"""Optional IBKR mark overlay for the remote dashboard (dedicated client id)."""

from __future__ import annotations

import os
from typing import Any, Callable

from app.account_snapshot import currency_field_semantics

# Must not collide with live-worker (1) or picker-rank (7).
DASHBOARD_IB_CLIENT_ID_DEFAULT = 9


def dashboard_ib_client_id() -> int:
    raw = os.environ.get("DASHBOARD_IB_CLIENT_ID", str(DASHBOARD_IB_CLIENT_ID_DEFAULT))
    try:
        return int(raw)
    except ValueError:
        return DASHBOARD_IB_CLIENT_ID_DEFAULT


def overlay_ibkr_marks(
    live_status: dict[str, Any],
    *,
    broker_factory: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Return a copy of live_status with IBKR marks when reachable.

    On failure, returns the original file-based marks and ``marks_source="files"``.
    """
    out = dict(live_status)
    out["marks_source"] = "files"
    factory = broker_factory
    if factory is None:
        return out

    broker = None
    try:
        # Dedicated client id before IbkrBroker reads env (not worker=1 / picker=7).
        os.environ["IB_CLIENT_ID"] = str(dashboard_ib_client_id())
        broker = factory()
        snapshot = broker.get_account_snapshot()
        positions = broker.get_positions()
        out["cash_usd"] = getattr(snapshot, "cash_usd", out.get("cash_usd"))
        out["cash_native"] = getattr(snapshot, "cash_native", out.get("cash_native"))
        equity = getattr(snapshot, "equity_usd", None)
        if equity is not None:
            out["broker_equity_usd"] = float(equity)
            out["broker_equity_native"] = float(getattr(snapshot, "equity_native", equity))
        gross = getattr(snapshot, "gross_position_value_usd", None)
        if gross is not None:
            out["gross_position_value_usd"] = float(gross)
            out["gross_position_value_native"] = float(getattr(snapshot, "gross_position_value_native", gross))
        accrued = getattr(snapshot, "accrued_cash_usd", None)
        if accrued is not None:
            out["accrued_cash_usd"] = float(accrued)
            out["accrued_cash_native"] = float(getattr(snapshot, "accrued_cash_native", accrued))
        avail = getattr(snapshot, "available_funds_usd", None)
        if avail is not None:
            out["available_funds_usd"] = float(avail)
            out["available_funds_native"] = float(getattr(snapshot, "available_funds_native", avail))
        spendable = getattr(snapshot, "spendable_usd", None)
        if spendable is not None:
            out["spendable_usd"] = float(spendable)
        spendable_native = getattr(snapshot, "spendable_native", None)
        if spendable_native is not None:
            out["spendable_native"] = float(spendable_native)
        account_ccy = getattr(snapshot, "account_currency", None)
        if account_ccy:
            out["account_currency"] = str(account_ccy)
            out["currency_field_semantics"] = currency_field_semantics(str(account_ccy))
        rate = getattr(snapshot, "usd_cad_rate", None)
        if rate is not None:
            out["usd_cad_rate"] = float(rate)
        fx_map = getattr(snapshot, "fx_rates", None)
        if isinstance(fx_map, dict) and fx_map:
            out["fx_rates"] = {
                str(k).upper(): float(v) for k, v in fx_map.items() if float(v) > 0
            }
        price_book = getattr(broker, "last_prices", None) or {}
        rows = []
        for row in out.get("positions") or []:
            sym = row["symbol"]
            updated = dict(row)
            if sym in positions:
                updated["shares"] = float(positions[sym])
            if sym in price_book:
                updated["last_price"] = float(price_book[sym])
            rows.append(updated)
        # Include broker longs not yet in file state (still held after a drop).
        # Skip zero-share broker noise (flat symbols outside file state).
        known = {r["symbol"] for r in rows}
        for sym, shares in positions.items():
            qty = float(shares)
            if sym in known or qty <= 0:
                continue
            rows.append(
                {
                    "symbol": sym,
                    "shares": qty,
                    "cash": 0.0,
                    "last_price": float(price_book[sym]) if sym in price_book else None,
                    "peak": None,
                    "trough": None,
                }
            )
        out["positions"] = sorted(rows, key=lambda r: r["symbol"])
        out["marks_source"] = "ibkr"
    except Exception as exc:  # noqa: BLE001 — dashboard must fail soft
        out["marks_source"] = "files"
        out["marks_error"] = str(exc)
    finally:
        if broker is not None and hasattr(broker, "ib") and hasattr(broker.ib, "disconnect"):
            try:
                broker.ib.disconnect()
            except Exception:  # noqa: BLE001
                pass
    return out
