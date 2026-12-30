from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from math import floor
from typing import Any, Mapping, Sequence

from app.fees import FeeSchedule, default_ibkr_us_stock_schedule, estimate_equity_order_fees
from app.picker.soft_change import BaseSharePlan, plan_base_shares

TARGET_SET_VERSION = 1


class TargetGenerationError(ValueError):
    """Raised when an allocation target set cannot be built atomically."""

    def __init__(self, missing_symbols: Sequence[str] | str):
        if isinstance(missing_symbols, str):
            self.missing_symbols = []
            super().__init__(missing_symbols)
            return
        self.missing_symbols = [str(symbol).upper() for symbol in missing_symbols]
        joined = ", ".join(self.missing_symbols) or "unknown"
        super().__init__(f"missing valid reference prices for allocation targets: {joined}")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def allocation_signature(active_symbols: Sequence[str], budget_usd: float) -> dict[str, Any]:
    return {
        "symbols": [str(symbol).upper() for symbol in active_symbols],
        "budget_usd": float(budget_usd),
    }


def clean_symbols(symbols: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(str(symbol).strip().upper() for symbol in symbols if str(symbol).strip()))


def ordered_allocation_symbols(
    configured_symbols: Sequence[str],
    active_symbols: Sequence[str],
    exit_only_symbols: Sequence[str] = (),
) -> list[str]:
    """Stable row order: configured order first, then additional active/exit names."""
    ordered = clean_symbols(configured_symbols)
    seen = set(ordered)
    for symbol in [*clean_symbols(active_symbols), *clean_symbols(exit_only_symbols)]:
        if symbol not in seen:
            ordered.append(symbol)
            seen.add(symbol)
    return ordered


def _valid_price(value: Any) -> float | None:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None


def _round_money(value: float) -> float:
    return round(float(value) + 1e-12, 2)


def _positions_upper(positions: Mapping[str, float]) -> dict[str, float]:
    return {str(k).upper(): float(v) for k, v in (positions or {}).items()}


def allocation_price_policy(mode_value: str | None) -> tuple[str, timedelta]:
    """Freshness policy for allocation decision prices by execution mode."""
    if str(mode_value or "").strip() == "broker_paper":
        return "paper_delayed_accepted", timedelta(minutes=30)
    return "strict_realtime", timedelta(minutes=5)


def broker_target_price_snapshot_details(
    broker: Any,
    symbols: Sequence[str],
    *,
    timeout_sec: float = 3.0,
    captured_at: str | None = None,
    max_age: timedelta | None = None,
    delay_policy: str | None = None,
) -> tuple[dict[str, float], dict[str, str], dict[str, str], dict[str, Any]]:
    """Collect one dedicated confirmed-positive-price snapshot plus provenance.

    The function never mixes price sources inside one target set. It accepts a
    complete in-memory/test price book, or a mutually timestamped confirmed
    one-minute intraday snapshot. There is deliberately no portfolio-mark or
    streaming-quote fallback: delayed/unsequenced quote fields are not an
    authoritative allocation oracle. Missing prices fail atomically.
    """
    wanted = clean_symbols(symbols)
    if not wanted:
        raise TargetGenerationError("no active allocation symbols")
    captured = captured_at or utc_now_iso()
    quote_broker = getattr(broker, "inner", broker)
    effective_max_age = max_age or timedelta(minutes=25)
    effective_policy = delay_policy or (
        "paper_delayed_accepted" if effective_max_age >= timedelta(minutes=30) else "strict_or_default"
    )

    price_book = getattr(quote_broker, "last_prices", None) or {}
    book_prices: dict[str, float] = {}
    for symbol in wanted:
        try:
            value = float(price_book.get(symbol, 0.0) or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        if value > 0:
            book_prices[symbol] = value
    if len(book_prices) == len(wanted):
        symbol_meta = {
            symbol: {
                "price_source": "broker_price_book",
                "bar_size": "test_or_memory_snapshot",
                "bar_start_at": captured,
                "bar_end_at": captured,
                "captured_at_utc": captured,
                "confirmation_method": "explicit_price_book",
                "age_after_bar_end_seconds": 0.0,
                "bar_complete": True,
                "data_delay_class": "controlled_test_or_memory",
            }
            for symbol in wanted
        }
        snapshot_meta = {
            "price_oracle_version": 2,
            "source": "broker_price_book",
            "captured_at_utc": captured,
            "common_bar_start_at": captured,
            "confirmation_method": "explicit_price_book",
            "data_delay_policy": effective_policy,
            "data_delay_class": "controlled_test_or_memory",
            "symbols": symbol_meta,
        }
        return (
            {symbol: float(book_prices[symbol]) for symbol in wanted},
            {symbol: "broker_price_book" for symbol in wanted},
            {symbol: captured for symbol in wanted},
            snapshot_meta,
        )

    intraday_details = getattr(quote_broker, "latest_intraday_close_details", None)
    intraday = getattr(quote_broker, "latest_intraday_closes", None)
    historical: dict[str, float] = {}
    bars: dict[str, str] = {}
    symbol_meta: dict[str, dict[str, Any]] = {}
    try:
        if callable(intraday_details):
            result = intraday_details(wanted, use_rth=True, max_age=effective_max_age)
        elif callable(intraday):
            result = intraday(wanted, use_rth=True, max_age=effective_max_age)
        else:
            result = None
    except TypeError:
        try:
            result = intraday(wanted, use_rth=True) if callable(intraday) else None
        except Exception:  # noqa: BLE001
            result = None
    except Exception:  # noqa: BLE001
        result = None

    if result:
        price_map = result[0] if len(result) >= 1 else {}
        bar_map = result[1] if len(result) >= 2 else {}
        meta_map = result[3] if len(result) >= 4 else {}
        for symbol in wanted:
            try:
                px = float((price_map or {}).get(symbol, 0.0) or 0.0)
            except (TypeError, ValueError):
                px = 0.0
            bar_ts = str((bar_map or {}).get(symbol) or "")
            if px > 0 and bar_ts:
                historical[symbol] = px
                bars[symbol] = bar_ts
                raw_meta = dict((meta_map or {}).get(symbol) or {})
                raw_meta.setdefault("price_source", "ibkr_confirmed_minute_trade_close")
                raw_meta.setdefault("bar_size", "1 min")
                raw_meta.setdefault("bar_start_at", bar_ts)
                raw_meta.setdefault("captured_at_utc", captured)
                raw_meta.setdefault("confirmation_method", "later_bar_present")
                raw_meta.setdefault("bar_complete", True)
                age = raw_meta.get("age_after_bar_end_seconds")
                try:
                    age_f = float(age) if age is not None else None
                except (TypeError, ValueError):
                    age_f = None
                if age_f is not None and age_f <= 300:
                    raw_meta.setdefault("data_delay_class", "realtime_like")
                elif effective_policy == "paper_delayed_accepted":
                    raw_meta.setdefault("data_delay_class", "delayed_accepted")
                else:
                    raw_meta.setdefault("data_delay_class", "delayed_or_unknown")
                symbol_meta[symbol] = raw_meta
    common_bar_fresh = False
    if len(historical) == len(wanted) and len(set(bars.values())) == 1:
        common_bar = next(iter(set(bars.values())))
        try:
            bar_start = datetime.fromisoformat(common_bar.replace("Z", "+00:00"))
            if bar_start.tzinfo is None:
                bar_start = bar_start.replace(tzinfo=timezone.utc)
            captured_dt = datetime.fromisoformat(captured.replace("Z", "+00:00"))
            if captured_dt.tzinfo is None:
                captured_dt = captured_dt.replace(tzinfo=timezone.utc)
            bar_end = bar_start.astimezone(timezone.utc) + timedelta(minutes=1)
            common_bar_fresh = bar_end >= captured_dt.astimezone(timezone.utc) - effective_max_age
        except (TypeError, ValueError):
            common_bar_fresh = False
    if len(historical) == len(wanted) and len(set(bars.values())) == 1 and common_bar_fresh:
        common_bar = next(iter(set(bars.values())))
        ages = []
        for meta in symbol_meta.values():
            try:
                ages.append(float(meta.get("age_after_bar_end_seconds")))
            except (TypeError, ValueError):
                pass
        data_delay_class = next(iter(symbol_meta.values()), {}).get(
            "data_delay_class", "delayed_or_unknown"
        )
        snapshot_meta = {
            "price_oracle_version": 2,
            "source": "ibkr_confirmed_minute_trade_close",
            "captured_at_utc": captured,
            "common_bar_start_at": common_bar,
            "bar_end_at": next(iter(symbol_meta.values()), {}).get("bar_end_at"),
            "confirmation_method": "later_bar_present",
            "data_delay_policy": effective_policy,
            "data_delay_class": data_delay_class,
            "max_age_after_bar_end_seconds": effective_max_age.total_seconds(),
            "max_observed_age_after_end_seconds": max(ages) if ages else None,
            "symbols": symbol_meta,
        }
        return (
            {symbol: float(historical[symbol]) for symbol in wanted},
            {symbol: "ibkr_confirmed_minute_trade_close" for symbol in wanted},
            {symbol: bars[symbol] for symbol in wanted},
            snapshot_meta,
        )

    available = sorted(set(book_prices) | set(historical))
    missing = [symbol for symbol in wanted if symbol not in available]
    detail = ", ".join(missing or wanted)
    raise TargetGenerationError(
        "target generation requires one complete confirmed minute-bar price snapshot; missing: " + detail
    )


def broker_target_price_snapshot(
    broker: Any,
    symbols: Sequence[str],
    *,
    timeout_sec: float = 3.0,
) -> dict[str, float]:
    """Collect only the price mapping from ``broker_target_price_snapshot_details``."""
    prices, _sources, _bar_timestamps, _meta = broker_target_price_snapshot_details(
        broker, symbols, timeout_sec=timeout_sec
    )
    return prices


def calculate_allocation_target_set(
    *,
    configured_symbols: Sequence[str],
    active_symbols: Sequence[str],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    budget_usd: float,
    exit_only_symbols: Sequence[str] = (),
    entry_pending_symbols: Sequence[str] = (),
    exit_only_invested_usd: float = 0.0,
    fee_schedule: FeeSchedule | None = None,
    source: str,
    allocation_id: str | None = None,
    amount: float | None = None,
    currency: str | None = None,
    account_currency: str | None = None,
    usd_cad_rate: float | None = None,
    price_sources: Mapping[str, str] | None = None,
    price_bar_timestamps: Mapping[str, str] | None = None,
    price_snapshot_meta: Mapping[str, Any] | None = None,
    created_at: str | None = None,
) -> tuple[dict[str, Any], BaseSharePlan]:
    """Calculate one atomic fixed-share allocation target set.

    Either every active symbol receives a target from this single price mapping,
    or ``TargetGenerationError`` is raised before any state is mutated.
    """
    active = clean_symbols(active_symbols)
    exits = clean_symbols(exit_only_symbols)
    ordered = ordered_allocation_symbols(configured_symbols, active, exits)
    fees = fee_schedule or default_ibkr_us_stock_schedule()
    created = created_at or utc_now_iso()
    budget = max(0.0, float(budget_usd or 0.0))
    exit_invested = max(0.0, float(exit_only_invested_usd or 0.0))

    missing: list[str] = []
    reference_prices: dict[str, float] = {}
    if budget > 1e-9:
        for symbol in active:
            price = _valid_price((prices or {}).get(symbol))
            if price is None:
                missing.append(symbol)
            else:
                reference_prices[symbol] = price
    if missing:
        raise TargetGenerationError(missing)

    base_plan = plan_base_shares(
        ordered,
        _positions_upper(positions),
        reference_prices,
        budget,
        exit_only_symbols=exits,
        entry_pending_symbols=entry_pending_symbols,
        exit_only_invested_usd=0.0,
        fee_schedule=fees,
    )

    # Exit-only leftovers are transition inventory whose sale proceeds fund the
    # new targets. They are recorded for provenance but do not permanently
    # shrink the active allocation slots.
    deployable = budget
    slot = deployable / len(active) if active else 0.0
    target_shares: dict[str, int] = {}
    symbol_rows: dict[str, Any] = {}
    estimated_cost = 0.0
    for symbol in ordered:
        is_exit = symbol in exits
        target = 0 if is_exit else int(base_plan.base_shares.get(symbol, 0) or 0)
        target_shares[symbol] = target
        price = reference_prices.get(symbol)
        estimated_fees = 0.0
        estimated_symbol_cost = 0.0
        if not is_exit and target > 0 and price is not None:
            estimated_fees = float(estimate_equity_order_fees("BUY", target, price, fees)["total"])
            estimated_symbol_cost = target * price + estimated_fees
            estimated_cost += estimated_symbol_cost
        symbol_rows[symbol] = {
            "target_shares": target,
            "reference_price": price,
            "estimated_cost_usd": _round_money(estimated_symbol_cost),
            "estimated_fees_usd": round(estimated_fees, 6),
            "price_source": (price_sources or {}).get(symbol),
            "price_bar_timestamp": (price_bar_timestamps or {}).get(symbol),
            "price_metadata": dict(
                ((price_snapshot_meta or {}).get("symbols") or {}).get(symbol) or {}
            ),
        }

    signature = allocation_signature(active, budget)
    target_set = {
        "version": TARGET_SET_VERSION,
        "target_set_id": uuid.uuid4().hex,
        "source": str(source),
        "created_at_utc": created,
        "allocation_id": allocation_id,
        "amount": amount,
        "currency": str(currency).upper() if currency else None,
        "budget_usd": budget,
        "account_currency": account_currency,
        "usd_cad_rate": usd_cad_rate,
        "active_symbols": active,
        "exit_only_symbols": exits,
        "allocation_signature": signature,
        "deployable_usd": deployable,
        "slot_usd": slot,
        "exit_only_invested_usd": exit_invested,
        "target_shares": target_shares,
        "symbols": symbol_rows,
        "estimated_cost_usd": _round_money(estimated_cost),
        "estimated_unallocated_usd": _round_money(deployable - estimated_cost),
        "fee_model": {
            "plan": getattr(fees, "plan", None),
            "commission_min_usd": getattr(fees, "commission_min_usd", None),
            "commission_per_share": getattr(fees, "commission_per_share", None),
            "slippage_bps": getattr(fees, "slippage_bps", None),
            "buy_slippage_bps": getattr(fees, "buy_slippage_bps", None),
        },
        "rounding_rule": "floor whole shares; reduce until estimated buy cost fits slot",
        "price_snapshot": {
            **dict(price_snapshot_meta or {}),
            "captured_at_utc": (price_snapshot_meta or {}).get("captured_at_utc", created),
            "source_policy": "single_execution_price_snapshot",
        },
        "drift_status": "within_budget",
    }
    return target_set, base_plan


def target_set_signature(target_set: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(target_set, Mapping):
        return None
    signature = target_set.get("allocation_signature")
    return dict(signature) if isinstance(signature, Mapping) else None


def target_set_is_current(
    target_set: Mapping[str, Any] | None,
    active_symbols: Sequence[str],
    budget_usd: float,
) -> bool:
    return target_set_signature(target_set) == allocation_signature(active_symbols, budget_usd)


def _write_rows_from_plan(
    raw_state: dict[str, Any],
    *,
    target_set: Mapping[str, Any],
    ordered_symbols: Sequence[str],
    target_shares: Mapping[str, int],
    required_sells: Mapping[str, float],
    topups: Mapping[str, int],
    positions: Mapping[str, float],
    exit_only_symbols: Sequence[str],
    entry_pending_symbols: Sequence[str],
    reference_prices: Mapping[str, float],
) -> None:
    assets = raw_state.setdefault("assets", {})
    exits = set(clean_symbols(exit_only_symbols))
    entry_pending = set(clean_symbols(entry_pending_symbols))
    signature = target_set.get("allocation_signature")
    target_set_id = target_set.get("target_set_id")
    pos = _positions_upper(positions)
    for symbol in ordered_symbols:
        key = str(symbol).upper()
        row = assets.setdefault(key, {})
        held = max(0.0, float(pos.get(key, 0.0) or 0.0))
        target = max(0, int((target_shares or {}).get(key, 0) or 0))
        row["base_target_shares"] = target
        row["required_sell_qty"] = float((required_sells or {}).get(key, 0.0) or 0.0)
        if key in exits or key in entry_pending:
            row["topup_pending"] = False
            row["topup_trough"] = None
        elif int((topups or {}).get(key, 0) or 0) > 0 and held > 0:
            price = _valid_price((reference_prices or {}).get(key))
            row["topup_pending"] = True
            if price is not None:
                row["topup_trough"] = price
        else:
            row["topup_pending"] = False
            row["topup_trough"] = None
        row["rebalance_signature"] = dict(signature) if isinstance(signature, Mapping) else signature
        row["target_set_id"] = target_set_id


def apply_allocation_target_set(
    raw_state: dict[str, Any],
    *,
    target_set: Mapping[str, Any],
    base_plan: BaseSharePlan,
    configured_symbols: Sequence[str],
    active_symbols: Sequence[str],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    exit_only_symbols: Sequence[str] = (),
    entry_pending_symbols: Sequence[str] = (),
) -> None:
    active = clean_symbols(active_symbols)
    exits = clean_symbols(exit_only_symbols)
    ordered = ordered_allocation_symbols(configured_symbols, active, exits)
    raw_state["allocation_target_set"] = dict(target_set)
    _write_rows_from_plan(
        raw_state,
        target_set=target_set,
        ordered_symbols=ordered,
        target_shares=base_plan.base_shares,
        required_sells=base_plan.required_sell_shares,
        topups=base_plan.topup_shares,
        positions=positions,
        exit_only_symbols=exits,
        entry_pending_symbols=entry_pending_symbols,
        reference_prices=prices,
    )


def sync_rows_from_target_set(
    raw_state: dict[str, Any],
    *,
    target_set: Mapping[str, Any],
    configured_symbols: Sequence[str],
    active_symbols: Sequence[str],
    positions: Mapping[str, float],
    exit_only_symbols: Sequence[str] = (),
    entry_pending_symbols: Sequence[str] = (),
    reference_prices: Mapping[str, float] | None = None,
) -> None:
    """Repair per-symbol rows from an existing frozen target set.

    This deliberately does not recalculate targets from new prices.
    """
    active = clean_symbols(active_symbols)
    exits = clean_symbols(exit_only_symbols)
    entry_pending = set(clean_symbols(entry_pending_symbols))
    ordered = ordered_allocation_symbols(configured_symbols, active, exits)
    target_shares = target_set.get("target_shares") if isinstance(target_set, Mapping) else {}
    required: dict[str, float] = {}
    topups: dict[str, int] = {}
    pos = _positions_upper(positions)
    for symbol in ordered:
        held = max(0.0, float(pos.get(symbol, 0.0) or 0.0))
        whole_held = int(floor(held + 1e-9))
        target = max(0, int((target_shares or {}).get(symbol, 0) or 0))
        if symbol in exits:
            required[symbol] = held if held > 1e-9 else 0.0
        elif symbol not in entry_pending:
            if whole_held > target:
                required[symbol] = float(whole_held - target)
            elif whole_held < target:
                topups[symbol] = target - whole_held
    _write_rows_from_plan(
        raw_state,
        target_set=target_set,
        ordered_symbols=ordered,
        target_shares={str(k).upper(): int(v or 0) for k, v in (target_shares or {}).items()},
        required_sells=required,
        topups=topups,
        positions=positions,
        exit_only_symbols=exits,
        entry_pending_symbols=entry_pending_symbols,
        reference_prices=reference_prices or {},
    )


def rows_match_target_set(
    raw_state: Mapping[str, Any],
    target_set: Mapping[str, Any],
    active_symbols: Sequence[str],
) -> bool:
    assets = raw_state.get("assets") if isinstance(raw_state, Mapping) else {}
    if not isinstance(assets, Mapping):
        return False
    target_shares = target_set.get("target_shares") if isinstance(target_set, Mapping) else {}
    signature = target_set.get("allocation_signature") if isinstance(target_set, Mapping) else None
    target_set_id = target_set.get("target_set_id") if isinstance(target_set, Mapping) else None
    for symbol in clean_symbols(active_symbols):
        row = assets.get(symbol)
        if not isinstance(row, Mapping):
            return False
        if int(row.get("base_target_shares") or 0) != int((target_shares or {}).get(symbol, 0) or 0):
            return False
        if row.get("target_set_id") != target_set_id:
            return False
        if row.get("rebalance_signature") != signature:
            return False
    return True


def ensure_allocation_target_set(
    raw_state: dict[str, Any],
    *,
    configured_symbols: Sequence[str],
    active_symbols: Sequence[str],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    budget_usd: float,
    exit_only_symbols: Sequence[str] = (),
    entry_pending_symbols: Sequence[str] = (),
    exit_only_invested_usd: float = 0.0,
    fee_schedule: FeeSchedule | None = None,
    source: str,
    allocation_id: str | None = None,
    amount: float | None = None,
    currency: str | None = None,
    account_currency: str | None = None,
    usd_cad_rate: float | None = None,
    price_sources: Mapping[str, str] | None = None,
    price_bar_timestamps: Mapping[str, str] | None = None,
    price_snapshot_meta: Mapping[str, Any] | None = None,
    created_at: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Return the authoritative target set, creating or repairing state.

    A matching target set is reused even if prices have moved. It is replaced
    only when the ordered active symbol list or budget signature changes.
    """
    existing = raw_state.get("allocation_target_set")
    active = clean_symbols(active_symbols)
    if target_set_is_current(existing, active, budget_usd):
        if not rows_match_target_set(raw_state, existing, active):
            sync_rows_from_target_set(
                raw_state,
                target_set=existing,
                configured_symbols=configured_symbols,
                active_symbols=active,
                positions=positions,
                exit_only_symbols=exit_only_symbols,
                entry_pending_symbols=entry_pending_symbols,
                reference_prices={
                    symbol: ((existing.get("symbols") or {}).get(symbol) or {}).get("reference_price")
                    for symbol in active
                },
            )
            return dict(existing), True
        raw_state["allocation_target_set"] = dict(existing)
        return dict(existing), False

    target_set, base_plan = calculate_allocation_target_set(
        configured_symbols=configured_symbols,
        active_symbols=active,
        positions=positions,
        prices=prices,
        budget_usd=budget_usd,
        exit_only_symbols=exit_only_symbols,
        entry_pending_symbols=entry_pending_symbols,
        exit_only_invested_usd=exit_only_invested_usd,
        fee_schedule=fee_schedule,
        source=source,
        allocation_id=allocation_id,
        amount=amount,
        currency=currency,
        account_currency=account_currency,
        usd_cad_rate=usd_cad_rate,
        price_sources=price_sources,
        price_bar_timestamps=price_bar_timestamps,
        price_snapshot_meta=price_snapshot_meta,
        created_at=created_at,
    )
    apply_allocation_target_set(
        raw_state,
        target_set=target_set,
        base_plan=base_plan,
        configured_symbols=configured_symbols,
        active_symbols=active,
        positions=positions,
        prices=prices,
        exit_only_symbols=exit_only_symbols,
        entry_pending_symbols=entry_pending_symbols,
    )
    return target_set, True


def target_set_public_summary(target_set: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(target_set, Mapping):
        return None
    return json.loads(json.dumps(dict(target_set)))


def evaluate_target_budget_drift(
    target_set: Mapping[str, Any],
    *,
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    fee_schedule: FeeSchedule | None = None,
    evaluated_at: str | None = None,
) -> dict[str, Any]:
    """Conservatively estimate current cost to complete fixed targets.

    Existing shares are marked at the current reference price. That can slightly
    overstate already-incurred cost, but it fails closed for a hard budget.
    """
    fees = fee_schedule or default_ibkr_us_stock_schedule()
    pos = _positions_upper(positions)
    rows: dict[str, Any] = {}
    total = 0.0
    evaluable = True
    for symbol, raw_target in (target_set.get("target_shares") or {}).items():
        key = str(symbol).upper()
        target = max(0, int(raw_target or 0))
        if target <= 0:
            continue
        price = _valid_price((prices or {}).get(key))
        if price is None:
            evaluable = False
            rows[key] = {"target_shares": target, "evaluable": False}
            continue
        held = int(floor(max(0.0, float(pos.get(key, 0.0) or 0.0)) + 1e-9))
        remaining = max(0, target - held)
        estimated_fees = 0.0
        if remaining:
            estimated_fees = float(estimate_equity_order_fees("BUY", remaining, price, fees)["total"])
        estimated_cost = target * price + estimated_fees
        total += estimated_cost
        rows[key] = {
            "target_shares": target,
            "held_shares": held,
            "remaining_shares": remaining,
            "price": price,
            "estimated_cost_usd": _round_money(estimated_cost),
            "estimated_remaining_fees_usd": round(estimated_fees, 6),
            "evaluable": True,
        }
    budget = float(target_set.get("budget_usd") or 0.0)
    difference = total - budget
    return {
        "evaluated_at_utc": evaluated_at or utc_now_iso(),
        "evaluable": evaluable,
        "estimated_cost_usd": _round_money(total),
        "budget_usd": budget,
        "difference_usd": _round_money(difference),
        "over_budget": bool(evaluable and difference > 0.01),
        "symbols": rows,
    }


def target_drift_approved(target_set: Mapping[str, Any], evaluation: Mapping[str, Any]) -> bool:
    approval = target_set.get("budget_drift_approval")
    if not isinstance(approval, Mapping):
        return False
    try:
        approved_cost = float(approval.get("approved_estimated_cost_usd") or 0.0)
        current_cost = float(evaluation.get("estimated_cost_usd") or 0.0)
    except (TypeError, ValueError):
        return False
    return current_cost <= approved_cost + 0.01
