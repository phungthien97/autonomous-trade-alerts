"""IBKR adapter via ib_insync.

A running IB Gateway (or TWS) must be up for real connections. Paper default
is 127.0.0.1:4002. Unit tests inject a fake client and never place orders.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.account_snapshot import AccountSnapshot, derive_usd_cad_rate
from app.broker.base import OrderResult
from app.broker.connection_policy import (
    ConnectionPolicyError,
    connection_attestation,
    validate_account_policy,
    validate_endpoint_policy,
)
from app.live.session import is_us_equity_rth

# IBKR may advertise sizeIncrement < 1 for US stocks, but the socket API rejects
# fractional equity orders with Error 10243 ("use desktop version"). Keep empty
# so live/paper API path sizes in whole shares; leftover cash stays cash (Q2.4).
DEFAULT_FRACTIONAL: frozenset[str] = frozenset()


def connection_settings() -> tuple[str, int, int]:
    host = os.environ.get("IB_HOST", "127.0.0.1")
    port = int(os.environ.get("IB_PORT", "4002"))
    client_id = int(os.environ.get("IB_CLIENT_ID", "1"))
    return host, port, client_id


class IbkrBroker:
    def __init__(
        self,
        ib=None,
        fractional_symbols: set[str] | frozenset[str] | None = None,
        dry_run: bool = False,
        host: str | None = None,
        port: int | None = None,
        account_id: str | None = None,
        required_deployment: str | None = None,
        enforce_order_session: bool | None = None,
    ) -> None:
        self.dry_run = dry_run
        self.enforce_regular_session_order_boundary = (
            bool(enforce_order_session) if enforce_order_session is not None else ib is None
        )
        self.fractional_symbols = set(DEFAULT_FRACTIONAL if fractional_symbols is None else fractional_symbols)
        env_host, default_port, client_id = connection_settings()
        self.host = host if host is not None else env_host
        self.port = port if port is not None else default_port
        self.connection_attestation: dict | None = None
        if required_deployment is not None:
            endpoint_errors = validate_endpoint_policy(required_deployment, self.host, self.port)
            if endpoint_errors:
                attestation = connection_attestation(
                    deployment=required_deployment,
                    host=self.host,
                    port=self.port,
                    account_id=account_id,
                    errors=endpoint_errors,
                )
                raise ConnectionPolicyError(endpoint_errors, attestation)
        if ib is None:
            from ib_insync import IB

            self.ib = IB()
            self.ib.connect(self.host, self.port, clientId=client_id)
        else:
            self.ib = ib
        self.account_id = account_id
        self.required_deployment = required_deployment
        self._required_account_id = account_id if required_deployment is not None else None
        if required_deployment is not None:
            self._validate_required_connection(required_deployment)

    def _validate_required_connection(self, deployment: str) -> None:
        """Validate post-connect identity before any market-data/order call."""
        managed: list[str] = []
        lookup_errors: list[str] = []
        try:
            managed = self.managed_accounts()
        except Exception:  # noqa: BLE001 - identity cannot be proven; fail closed below
            lookup_errors.append("managed_accounts_unavailable")
        account_type = self.account_type(self.account_id) if self.account_id else None
        errors = [
            *lookup_errors,
            *validate_account_policy(deployment, self.account_id, managed),
        ]
        attestation = connection_attestation(
            deployment=deployment,
            host=self.host,
            port=self.port,
            account_id=self.account_id,
            managed_accounts=managed,
            account_type=account_type,
            errors=errors,
        )
        self.connection_attestation = attestation
        if errors:
            disconnect = getattr(self.ib, "disconnect", None)
            if callable(disconnect):
                try:
                    disconnect()
                except Exception:  # noqa: BLE001 - preserve the policy failure
                    pass
            raise ConnectionPolicyError(errors, attestation)

    def managed_accounts(self) -> list[str]:
        managed_fn = getattr(self.ib, "managedAccounts", None)
        if not callable(managed_fn):
            raise ValueError("IBKR managed account list is unavailable")
        return [str(account) for account in (managed_fn() or []) if str(account)]

    def account_type(self, account_id: str | None = None) -> str | None:
        """Best-effort legal account-structure attestation (not a paper flag)."""
        summary_fn = getattr(self.ib, "accountSummary", None)
        if not callable(summary_fn):
            return None
        try:
            rows = summary_fn(account_id) if account_id else summary_fn()
        except TypeError:
            try:
                rows = summary_fn()
            except Exception:  # noqa: BLE001
                return None
        except Exception:  # noqa: BLE001
            return None
        for row in rows or []:
            if str(getattr(row, "tag", "")) != "AccountType":
                continue
            row_account = str(getattr(row, "account", "") or "")
            if account_id and row_account and row_account != account_id:
                continue
            value = str(getattr(row, "value", "") or "").strip()
            if value:
                return value
        return None

    def _account(self, account_id: str | None) -> str | None:
        requested = account_id if account_id is not None else self.account_id
        if (
            self.required_deployment is not None
            and self._required_account_id is not None
            and requested is not None
            and requested != self._required_account_id
        ):
            raise ValueError(
                f"IBKR account {requested!r} does not match validated account {self._required_account_id!r}"
            )
        managed_fn = getattr(self.ib, "managedAccounts", None)
        managed = list(managed_fn()) if callable(managed_fn) else []
        if requested is not None and managed and requested not in managed:
            raise ValueError(f"IBKR account {requested!r} is not managed by this Gateway")
        if requested is not None and not managed and hasattr(self.ib, "managedAccounts"):
            raise ValueError(f"IBKR account {requested!r} cannot be verified by this Gateway")
        return requested

    def get_positions(self, account_id: str | None = None) -> dict[str, float]:
        account_id = self._account(account_id)
        positions: dict[str, float] = {}
        for pos in self.ib.positions():
            if account_id is not None and getattr(pos, "account", account_id) != account_id:
                continue
            positions[pos.contract.symbol] = float(pos.position)
        return positions

    def get_open_orders(self, account_id: str | None = None) -> list[object]:
        account_id = self._account(account_id)
        # A restarted worker/dashboard normally uses a fresh API client. Prefer
        # the all-clients request so a still-open order submitted before a
        # process crash is visible to recovery review; openTrades alone can be
        # scoped to orders known by the current client/session.
        req_all = getattr(self.ib, "reqAllOpenOrders", None)
        if callable(req_all):
            rows = list(req_all() or [])
        else:
            rows = list(self.ib.openTrades())
        if account_id is None:
            return rows
        return [
            row for row in rows
            if getattr(
                row if hasattr(row, "account") else getattr(row, "order", None),
                "account",
                account_id,
            ) == account_id
        ]

    def search_us_symbols(self, query: str, *, limit: int = 20) -> list[dict[str, str]]:
        """Search IBKR's contract catalog for US-listed stocks and ETFs."""
        text = str(query).strip().upper()
        if not text:
            return []
        matcher = getattr(self.ib, "reqMatchingSymbols", None)
        details_fn = getattr(self.ib, "reqContractDetails", None)
        if not callable(matcher) or not callable(details_fn):
            raise RuntimeError("IBKR symbol search is unavailable")
        exchanges = {
            "NYSE", "NASDAQ", "NASDAQOM", "NASDAQGS", "NASDAQGM", "NASDAQCM",
            "NYSEARCA", "ARCA", "AMEX", "BATS", "CBOE", "IEX", "EDGX", "MEMX",
        }
        found: dict[tuple[str, str], dict[str, str]] = {}
        for match in matcher(text):
            contract = getattr(match, "contract", None)
            if contract is None or getattr(contract, "secType", "") != "STK":
                continue
            if str(getattr(contract, "currency", "")).upper() != "USD":
                continue
            try:
                details_rows = details_fn(contract)
            except Exception:
                continue
            for details in details_rows or []:
                item = getattr(details, "contract", None)
                if item is None:
                    continue
                symbol = str(getattr(item, "symbol", "")).strip().upper()
                exchange = str(
                    getattr(item, "primaryExchange", "") or getattr(item, "exchange", "")
                ).strip().upper()
                currency = str(getattr(item, "currency", "")).strip().upper()
                if not symbol or currency != "USD" or exchange not in exchanges:
                    continue
                found[(symbol, exchange)] = {
                    "symbol": symbol,
                    "name": str(getattr(details, "longName", "") or symbol),
                    "exchange": exchange,
                    "security_type": "STK",
                    "currency": "USD",
                }
        return list(found.values())[: max(1, int(limit))]

    def get_last_price(self, symbol: str, *, timeout_sec: float = 3.0) -> float | None:
        """Return IBKR's latest positive market price, or None if no quote arrives."""
        from math import isfinite

        qualified = self.ib.qualifyContracts(_stock_contract(symbol))
        if not qualified:
            return None
        contract = qualified[0]
        ticker = self.ib.reqMktData(contract, "", False, False)
        try:
            sleeper = getattr(self.ib, "sleep", None)
            if callable(sleeper):
                sleeper(float(timeout_sec))
            candidates = [getattr(ticker, "last", None), getattr(ticker, "marketPrice", lambda: None)()]
            for raw in candidates:
                try:
                    value = float(raw)
                except (TypeError, ValueError):
                    continue
                if value > 0 and isfinite(value):
                    return value
            return None
        finally:
            cancel = getattr(self.ib, "cancelMktData", None)
            if callable(cancel):
                cancel(contract)

    def get_account_snapshot(self, account_id: str | None = None) -> AccountSnapshot:
        """Map IB account values into snapshot fields (IBKR currency preserved).

        Preference: USD tags, then CAD/BASE/blank currency tags. Amounts remain
        in the selected IBKR currency even though the legacy snapshot fields use
        ``_usd`` names. Use the explicit ``*_native`` aliases for account-currency
        semantics and ``spendable_usd`` only for converted US-equity sizing.
        """
        account_id = self._account(account_id)
        by_tag: dict[str, dict[str, float]] = {}
        for item in self.ib.accountValues(account=account_id) if account_id else self.ib.accountValues():
            if account_id is not None and getattr(item, "account", account_id) != account_id:
                continue
            try:
                value = float(item.value)
            except (TypeError, ValueError):
                continue
            currency = item.currency or ""
            by_tag.setdefault(item.tag, {})[currency] = value

        cash, account_ccy = _pick_account_amount(by_tag, "TotalCashValue")
        available, avail_ccy = _pick_account_amount(by_tag, "AvailableFunds")
        if available <= 0:
            available, avail_ccy = cash, account_ccy
        # GrossPositionValue / AccruedCash may be absent on older stubs; treat
        # missing tags as 0 so flat paper accounts do not invent "stocks".
        has_gross = "GrossPositionValue" in by_tag
        has_accrued = "AccruedCash" in by_tag
        equity, eq_ccy = _pick_account_amount(by_tag, "NetLiquidation")
        bp, _bp_ccy = _pick_account_amount(by_tag, "BuyingPower")
        gross = None
        if has_gross:
            gross, _g = _pick_account_amount(by_tag, "GrossPositionValue")
        accrued = None
        if has_accrued:
            accrued, _a = _pick_account_amount(by_tag, "AccruedCash")
        # Prefer NetLiquidation currency as the bookkeeping currency.
        account_currency = eq_ccy or account_ccy or avail_ccy or "USD"
        fx_rates = _ledger_fx_rates(by_tag, account_currency=account_currency)
        usd_rate = derive_usd_cad_rate(fx_rates, account_currency=account_currency)
        return AccountSnapshot(
            cash_usd=cash,
            buying_power_usd=bp,
            equity_usd=equity,
            available_funds_usd=available,
            gross_position_value_usd=gross,
            accrued_cash_usd=accrued,
            account_currency=account_currency,
            usd_cad_rate=float(usd_rate) if usd_rate is not None and float(usd_rate) > 0 else None,
            fx_rates=fx_rates or None,
        )

    def supports_fractional(self, symbol: str) -> bool:
        return symbol in self.fractional_symbols

    def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        dry_run: bool | None = None,
        *,
        account_id: str | None = None,
        wait_timeout_sec: float = 45.0,
        poll_sec: float = 0.25,
    ) -> OrderResult:
        """Place a DAY RTH market order and wait for a terminal status."""
        account_id = self._account(account_id)
        contract, order = _market_order(symbol, side, quantity)
        return self._place_order_and_wait(
            contract,
            order,
            quantity=quantity,
            dry_run=dry_run,
            account_id=account_id,
            wait_timeout_sec=wait_timeout_sec,
            poll_sec=poll_sec,
        )

    def place_limit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        limit_price: float,
        dry_run: bool | None = None,
        *,
        account_id: str | None = None,
        wait_timeout_sec: float = 45.0,
        poll_sec: float = 0.25,
    ) -> OrderResult:
        """Place a DAY RTH limit order and wait for a terminal status."""
        if float(limit_price) <= 0:
            return OrderResult("", "rejected", 0.0, 0.0, float(quantity))
        account_id = self._account(account_id)
        contract, order = _limit_order(symbol, side, quantity, limit_price)
        return self._place_order_and_wait(
            contract,
            order,
            quantity=quantity,
            dry_run=dry_run,
            account_id=account_id,
            wait_timeout_sec=wait_timeout_sec,
            poll_sec=poll_sec,
        )

    def _place_order_and_wait(
        self,
        contract,
        order,
        *,
        quantity: float,
        dry_run: bool | None,
        account_id: str | None,
        wait_timeout_sec: float,
        poll_sec: float,
    ) -> OrderResult:
        """Shared terminal-status/cancel/commission handling for order types.

        IBKR often returns ``Submitted`` immediately. The live worker is a
        oneshot that ``disconnect()``s at end of cycle; unfilled DAY orders are
        then cancelled by the gateway. Waiting here is what lets liquid orders
        actually fill before teardown.
        """
        is_dry = self.dry_run if dry_run is None else dry_run
        if (
            not is_dry
            and self.enforce_regular_session_order_boundary
            and not is_us_equity_rth(datetime.now(timezone.utc))
        ):
            raise RuntimeError(
                "Refusing to submit an RTH-only order outside the scheduled US regular session"
            )
        if account_id is not None:
            order.account = account_id
        if is_dry:
            return OrderResult(order_id="dry", status="dry_run", filled_qty=0.0, avg_price=0.0, remaining_qty=0.0)
        qualify = getattr(self.ib, "qualifyContracts", None)
        if callable(qualify):
            qualified = qualify(contract)
            if not qualified:
                return OrderResult(
                    order_id="",
                    status="rejected",
                    filled_qty=0.0,
                    avg_price=0.0,
                    remaining_qty=float(quantity),
                )
            contract = qualified[0]
        trade = self.ib.placeOrder(contract, order)
        order_id = str(getattr(trade.order, "orderId", ""))
        broker_messages: list[str] = []
        error_event = getattr(self.ib, "errorEvent", None)
        error_handler = None
        if error_event is not None and hasattr(error_event, "connect"):
            def error_handler(req_id, error_code, error_string, contract=None):
                if str(req_id) == order_id:
                    broker_messages.append(f"IBKR {error_code}: {error_string}")
            error_event.connect(error_handler)
        status_obj, status, filled, remaining, avg = _wait_order_terminal(
            self.ib,
            trade,
            timeout_sec=float(wait_timeout_sec),
            poll_sec=float(poll_sec),
        )
        def cancel_working_order() -> None:
            """Send cancel using the original order object whenever possible.

            Open-order visibility can lag immediately after submission. Looking
            the order up again before cancelling can therefore silently skip the
            cancel exactly in the race this path is meant to close. Recovery
            paths still use the lookup-based public ``cancel_order`` because the
            original order object is unavailable after a process restart.
            """
            cancel_direct = getattr(self.ib, "cancelOrder", None)
            if callable(cancel_direct):
                cancel_direct(order)
                return
            self.cancel_order(order_id, account_id=account_id)

        mapped = _map_status(status, filled, remaining)
        if mapped == "submitted":
            # Still working after timeout — send a cancel so disconnect cannot
            # leave a zombie. Do not claim cancellation unless the broker later
            # confirms it; ``submitted`` is the truthful fail-closed result.
            cancel_working_order()
            status_obj, status, filled, remaining, avg = _wait_order_terminal(
                self.ib,
                trade,
                timeout_sec=min(5.0, float(wait_timeout_sec)),
                poll_sec=float(poll_sec),
            )
            mapped = _map_status(status, filled, remaining)
        if mapped == "partial" and remaining > 0:
            cancel_working_order()
            status_obj, status, filled, remaining, avg = _wait_order_terminal(
                self.ib,
                trade,
                timeout_sec=min(5.0, float(wait_timeout_sec)),
                poll_sec=float(poll_sec),
            )
            mapped = _map_status(status, filled, remaining)
        if error_handler is not None and hasattr(error_event, "disconnect"):
            error_event.disconnect(error_handler)
        for entry in list(getattr(trade, "log", []) or []):
            message = str(getattr(entry, "message", "") or "").strip()
            error_code = getattr(entry, "errorCode", None)
            if message and (error_code or "cancel" in message.lower() or "reject" in message.lower()):
                detail = f"IBKR {error_code}: {message}" if error_code else message
                if detail not in broker_messages:
                    broker_messages.append(detail)
        cancellation_reason = None
        if mapped in {"cancelled", "partial"} and (status in {"cancelled", "apicancelled", "inactive"} or remaining <= 0):
            cancellation_reason = "; ".join(broker_messages) or "IBKR reported cancellation without a specific reason"
        commission = 0.0
        commission_seen = False
        currency = None
        for fill in list(getattr(trade, "fills", []) or []):
            report = getattr(fill, "commissionReport", None)
            value = getattr(report, "commission", None)
            if value is not None:
                commission += float(value)
                commission_seen = True
                currency = getattr(report, "currency", currency)
        completed_at = datetime.now(timezone.utc)
        first_execution = _first_execution_time(trade, reference=completed_at) if filled > 0 else None
        filled_at = (first_execution or completed_at).isoformat() if filled > 0 else None
        return OrderResult(order_id, mapped, filled, avg, remaining,
                           commission if commission_seen else None, currency,
                           cancellation_reason, filled_at=filled_at)

    def cancel_order(self, order_id: str, account_id: str | None = None) -> None:
        account_id = self._account(account_id)
        for row in self.get_open_orders(account_id):
            order = row if hasattr(row, "account") else getattr(row, "order", None)
            if order is not None and str(getattr(order, "orderId", "")) == str(order_id):
                self.ib.cancelOrder(order)
                return

    @staticmethod
    def _parse_bar_start(stamp) -> datetime | None:
        if isinstance(stamp, datetime):
            parsed = stamp
        else:
            raw = str(stamp).strip()
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _bar_end_from_sequence(
        entries: list[tuple[object, datetime]],
        start: datetime,
        *,
        default_delta: timedelta,
    ) -> datetime:
        """Infer bar end from the next same-session bar start when possible."""
        et = ZoneInfo("America/New_York")
        session_date = start.astimezone(et).date()
        later = [
            other for _item, other in entries
            if other > start and other.astimezone(et).date() == session_date
        ]
        if later:
            return min(later)
        return start + default_delta

    def latest_hourly_close_details(
        self,
        symbols: list[str],
        *,
        use_rth: bool = True,
        duration: str = "5 D",
    ) -> tuple[dict[str, float], dict[str, str], dict[str, list[float]], dict[str, dict]]:
        """Latest confirmed-complete TRADES hourly close per symbol.

        IBKR includes the still-forming current hourly bar in historical
        responses. Wall-clock completion is not sufficient when the feed itself
        is delayed, so a current-session bar is eligible only after a later bar
        appears in the feed. Bars from prior sessions are already historical.
        Returns ``(prices, bar_starts, close_series, metadata)``.
        """
        prices: dict[str, float] = {}
        bars: dict[str, str] = {}
        closes: dict[str, list[float]] = {}
        meta: dict[str, dict] = {}
        now_utc = datetime.now(timezone.utc)
        captured_at = now_utc.isoformat()
        et = ZoneInfo("America/New_York")
        today_et = now_utc.astimezone(et).date()
        for symbol in symbols:
            contract = _stock_contract(symbol)
            qualified = self.ib.qualifyContracts(contract)
            if not qualified:
                continue
            hist = self.ib.reqHistoricalData(
                qualified[0],
                endDateTime="",
                durationStr=duration,
                barSizeSetting="1 hour",
                whatToShow="TRADES",
                useRTH=use_rth,
                formatDate=2,
                keepUpToDate=False,
            )
            if hasattr(self.ib, "sleep"):
                self.ib.sleep(0.5)
            entries: list[tuple[object, datetime]] = []
            for item in hist or []:
                parsed = self._parse_bar_start(getattr(item, "date", None))
                if parsed is not None:
                    entries.append((item, parsed))
            if not entries:
                continue
            latest_feed_start = max(start for _item, start in entries)
            complete: list[tuple[object, datetime]] = []
            for item, parsed in entries:
                session_date = parsed.astimezone(et).date()
                confirmed = session_date < today_et or latest_feed_start > parsed
                if confirmed:
                    complete.append((item, parsed))
            if not complete:
                continue
            series = [float(item.close) for item, _ in complete]
            key = str(symbol).upper()
            closes[key] = series
            # Completed history remains available for lookback calculations,
            # but order decisions require a confirmed bar from this session.
            current_session = [
                (item, start) for item, start in complete
                if start.astimezone(et).date() == today_et
            ]
            if not current_session:
                continue
            last, last_start = current_session[-1]
            last_end = self._bar_end_from_sequence(
                entries,
                last_start,
                default_delta=timedelta(hours=1),
            )
            age_after_end = max(0.0, (now_utc - last_end).total_seconds())
            prices[key] = float(last.close)
            bars[key] = last_start.isoformat()
            meta[key] = {
                "price_source": "ibkr_confirmed_hourly_trade_close",
                "bar_size": "1 hour",
                "bar_start_at": last_start.isoformat(),
                "bar_end_at": last_end.isoformat(),
                "captured_at_utc": captured_at,
                "confirmation_method": "later_bar_present",
                "age_after_bar_end_seconds": age_after_end,
                "bar_complete": True,
            }
        return prices, bars, closes, meta

    def latest_hourly_closes(
        self,
        symbols: list[str],
        *,
        use_rth: bool = True,
        duration: str = "5 D",
    ) -> tuple[dict[str, float], dict[str, str], dict[str, list[float]]]:
        """Backward-compatible wrapper for ``latest_hourly_close_details``."""
        prices, bars, closes, _meta = self.latest_hourly_close_details(
            symbols,
            use_rth=use_rth,
            duration=duration,
        )
        return prices, bars, closes

    def latest_intraday_close_details(
        self,
        symbols: list[str],
        *,
        use_rth: bool = True,
        duration: str = "2 D",
        bar_size: str = "1 min",
        max_age: timedelta = timedelta(minutes=25),
    ) -> tuple[dict[str, float], dict[str, str], dict[str, list[float]], dict[str, dict]]:
        """Latest mutually timestamped confirmed intraday closes per symbol.

        The newest visible intraday bar can still be forming, especially when
        Paper data is delayed. A bar is therefore eligible only when a later
        bar exists for the same symbol. The newest common confirmed timestamp
        must also satisfy ``max_age``, measured from bar end to wall-clock now.
        """
        try:
            bar_delta = timedelta(minutes=1) if bar_size == "1 min" else timedelta(hours=1)
        except Exception:  # noqa: BLE001
            bar_delta = timedelta(minutes=1)
        series_by_symbol: dict[str, dict[datetime, float]] = {}
        closes: dict[str, list[float]] = {}
        now_utc = datetime.now(timezone.utc)
        captured_at = now_utc.isoformat()
        et = ZoneInfo("America/New_York")
        today_et = now_utc.astimezone(et).date()
        for symbol in symbols:
            contract = _stock_contract(symbol)
            qualified = self.ib.qualifyContracts(contract)
            if not qualified:
                continue
            hist = self.ib.reqHistoricalData(
                qualified[0],
                endDateTime="",
                durationStr=duration,
                barSizeSetting=bar_size,
                whatToShow="TRADES",
                useRTH=use_rth,
                formatDate=2,
                keepUpToDate=False,
            )
            if hasattr(self.ib, "sleep"):
                self.ib.sleep(0.25)
            rows: dict[datetime, float] = {}
            for item in hist or []:
                parsed = self._parse_bar_start(getattr(item, "date", None))
                if parsed is None:
                    continue
                if parsed.astimezone(et).date() != today_et:
                    continue
                try:
                    close = float(item.close)
                except (TypeError, ValueError):
                    continue
                if close > 0:
                    rows[parsed] = close
            if rows:
                latest_visible = max(rows)
                confirmed = {
                    start: close for start, close in rows.items()
                    if start < latest_visible
                }
                key = str(symbol).upper()
                series_by_symbol[key] = confirmed
                closes[key] = [close for _start, close in sorted(confirmed.items())]
        wanted = [str(symbol).upper() for symbol in symbols]
        if not wanted or any(symbol not in series_by_symbol for symbol in wanted):
            return {}, {}, closes, {}
        common = set(series_by_symbol[wanted[0]])
        for symbol in wanted[1:]:
            common &= set(series_by_symbol[symbol])
        if not common:
            return {}, {}, closes, {}
        latest = max(common)
        bar_end = latest + bar_delta
        if bar_end < now_utc - max_age:
            return {}, {}, closes, {}
        prices = {symbol: series_by_symbol[symbol][latest] for symbol in wanted}
        bars = {symbol: latest.isoformat() for symbol in wanted}
        age_after_end = max(0.0, (now_utc - bar_end).total_seconds())
        meta = {
            symbol: {
                "price_source": "ibkr_confirmed_minute_trade_close",
                "bar_size": bar_size,
                "bar_start_at": latest.isoformat(),
                "bar_end_at": bar_end.isoformat(),
                "captured_at_utc": captured_at,
                "confirmation_method": "later_bar_present",
                "age_after_bar_end_seconds": age_after_end,
                "max_age_after_bar_end_seconds": max_age.total_seconds(),
                "bar_complete": True,
            }
            for symbol in wanted
        }
        return prices, bars, closes, meta

    def latest_intraday_closes(
        self,
        symbols: list[str],
        *,
        use_rth: bool = True,
        duration: str = "2 D",
        bar_size: str = "1 min",
        max_age: timedelta = timedelta(minutes=25),
    ) -> tuple[dict[str, float], dict[str, str], dict[str, list[float]]]:
        """Backward-compatible wrapper for ``latest_intraday_close_details``."""
        prices, bars, closes, _meta = self.latest_intraday_close_details(
            symbols,
            use_rth=use_rth,
            duration=duration,
            bar_size=bar_size,
            max_age=max_age,
        )
        return prices, bars, closes

    def historical_hourly_closes(
        self,
        symbol: str,
        *,
        start,
        end,
        use_rth: bool = True,
    ) -> list[tuple]:
        """Hourly TRADES closes for ``symbol`` covering ``[start, end]`` dates.

        Returns list of ``(timestamp, close)``. Empty list if unavailable.
        """
        from datetime import date as date_cls
        from datetime import datetime as datetime_cls
        from datetime import timezone as tz
        from zoneinfo import ZoneInfo

        et = ZoneInfo("America/New_York")
        start_d = start if isinstance(start, date_cls) else start
        end_d = end if isinstance(end, date_cls) else end
        days = max(1, (end_d - start_d).days + 7)
        duration = f"{min(days, 365)} D"
        end_dt = datetime_cls(end_d.year, end_d.month, end_d.day, 23, 59, 59, tzinfo=et)
        end_str = end_dt.astimezone(tz.utc).strftime("%Y%m%d %H:%M:%S")

        contract = _stock_contract(symbol)
        qualified = self.ib.qualifyContracts(contract)
        if not qualified:
            return []
        hist = self.ib.reqHistoricalData(
            qualified[0],
            endDateTime=end_str,
            durationStr=duration,
            barSizeSetting="1 hour",
            whatToShow="TRADES",
            useRTH=use_rth,
            formatDate=2,
            keepUpToDate=False,
        )
        if hasattr(self.ib, "sleep"):
            self.ib.sleep(0.5)
        out: list[tuple] = []
        for bar in hist or []:
            raw = bar.date
            if hasattr(raw, "isoformat"):
                ts = raw if isinstance(raw, datetime_cls) else datetime_cls.fromisoformat(str(raw))
            else:
                ts = datetime_cls.fromisoformat(str(raw).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=tz.utc)
            d = ts.astimezone(et).date()
            if start_d <= d <= end_d:
                out.append((ts, float(bar.close)))
        return out


def _ledger_fx_rates(
    by_tag: dict[str, dict[str, float]],
    *,
    account_currency: str | None = None,
) -> dict[str, float]:
    """IBKR ledger map: BASE units per 1 unit of each quoted currency.

    Merges ``$LEDGER-ExchangeRate`` and ``ExchangeRate`` (ledger wins on clash).
    Account currency and BASE are normalized to 1.0 for convert_amount.
    """
    rates: dict[str, float] = {}
    for tag in ("ExchangeRate", "$LEDGER-ExchangeRate"):
        row = by_tag.get(tag) or {}
        for ccy, raw in row.items():
            key = str(ccy or "BASE").upper()
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if value > 0:
                rates[key] = value
    rates["BASE"] = 1.0
    acct = str(account_currency or "").upper()
    if acct and acct != "USD":
        rates.setdefault(acct, 1.0)
    return rates


def _usd_exchange_rate(by_tag: dict[str, dict[str, float]]) -> float | None:
    """Compat: BASE units per 1 USD from the ledger map."""
    return derive_usd_cad_rate(_ledger_fx_rates(by_tag))


def _pick_account_amount(by_tag: dict[str, dict[str, float]], tag: str) -> tuple[float, str]:
    """Return (amount, IBKR currency) without FX conversion.

    Keep native account currency for portfolio display and account_nav Day P&L.
    Callers that size US equities convert via AccountSnapshot.spendable_usd.
    Preference: USD, CAD, BASE, blank, then any other IBKR currency key.
    """
    row = by_tag.get(tag) or {}
    for key, label in (("USD", "USD"), ("CAD", "CAD"), ("BASE", "BASE"), ("", "BASE")):
        if key in row:
            return row[key], label
    for key, value in row.items():
        ccy = str(key or "BASE").upper() or "BASE"
        return value, ccy
    return 0.0, "USD"


def _pick_usd_amount(by_tag: dict[str, dict[str, float]], tag: str) -> float:
    """Amount only (tests / callers that ignore currency)."""
    amount, _ccy = _pick_account_amount(by_tag, tag)
    return amount


def _stock_contract(symbol: str):
    from ib_insync import Stock

    return Stock(symbol, "SMART", "USD")


def _market_order(symbol: str, side: str, quantity: float):
    """US equity market order: DAY TIF, RTH only (avoids IBKR Error 10349).

    Error 10349 fires when a DAY market order is tagged for extended hours /
    overnight. Worker and rebalance already require US RTH; pin outsideRth=False
    so Gateway cannot widen the session.
    """
    from ib_insync import MarketOrder

    order = MarketOrder(side, quantity, tif="DAY")
    order.outsideRth = False
    return _stock_contract(symbol), order


def _limit_order(symbol: str, side: str, quantity: float, limit_price: float):
    """US equity DAY RTH limit order used as a cost-capped marketable order."""
    from ib_insync import LimitOrder

    order = LimitOrder(side, quantity, float(limit_price), tif="DAY")
    order.outsideRth = False
    return _stock_contract(symbol), order


_TERMINAL_ORDER_STATUSES = frozenset(
    {
        "filled",
        "cancelled",
        "apicancelled",
        "inactive",
        "rejected",
    }
)


def _first_execution_time(trade, *, reference: datetime, max_skew_sec: float = 600.0) -> datetime | None:
    times: list[datetime] = []
    for fill in list(getattr(trade, "fills", []) or []):
        execution = getattr(fill, "execution", None)
        value = getattr(execution, "time", None)
        if not isinstance(value, datetime):
            continue
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        times.append(value.astimezone(timezone.utc))
    if not times:
        return None
    first = min(times)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    if abs((first - reference.astimezone(timezone.utc)).total_seconds()) > float(max_skew_sec):
        return None
    return first


def _order_snapshot(trade) -> tuple[object, str, float, float, float]:
    status_obj = trade.orderStatus
    status = str(getattr(status_obj, "status", "submitted") or "submitted").lower()
    filled = float(getattr(status_obj, "filled", 0.0) or 0.0)
    remaining = float(getattr(status_obj, "remaining", 0.0) or 0.0)
    avg = float(getattr(status_obj, "avgFillPrice", 0.0) or 0.0)
    return status_obj, status, filled, remaining, avg


def _wait_order_terminal(ib, trade, *, timeout_sec: float, poll_sec: float):
    """Poll until IB reports a terminal status or timeout."""
    import time

    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    status_obj, status, filled, remaining, avg = _order_snapshot(trade)
    while time.monotonic() < deadline:
        status_obj, status, filled, remaining, avg = _order_snapshot(trade)
        if status in _TERMINAL_ORDER_STATUSES:
            break
        if filled > 0 and remaining <= 1e-9:
            break
        sleeper = getattr(ib, "sleep", None)
        if callable(sleeper):
            sleeper(max(0.01, float(poll_sec)))
        else:
            time.sleep(max(0.01, float(poll_sec)))
    return _order_snapshot(trade)


def _map_status(status: str, filled: float, remaining: float) -> str:
    if status in {"cancelled", "apicancelled", "inactive"} and filled <= 0:
        return "cancelled"
    if status in {"cancelled", "apicancelled"} and filled > 0:
        return "partial"
    if remaining > 1e-9 and filled > 0:
        return "partial"
    if status in {"filled"} or (filled > 0 and remaining <= 1e-9):
        return "filled"
    if status in {"rejected"}:
        return "rejected"
    return "submitted"
