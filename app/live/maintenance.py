"""Safe maintenance coordination around the oneshot live worker."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from app.atomic import FileLock
from app.live.paper_reset import systemctl


def maintenance_lock(project_root: Path, *, timeout_seconds: float = 10.0) -> FileLock:
    """Serialize order-capable maintenance actions for one deployment.

    The canonical lock deliberately lives at the deployment state root rather
    than inside one account directory so POSIX shell maintenance (``flock``)
    and dashboard Python maintenance coordinate with each other.
    """
    return FileLock(Path(project_root) / ".maintenance.lock", timeout_seconds=timeout_seconds)


def systemd_active_state(unit: str) -> str:
    out = subprocess.check_output(
        ["systemctl", "show", unit, "-p", "ActiveState", "--value"],
        text=True,
        stderr=subprocess.STDOUT,
    )
    return str(out).strip().lower()


def stop_worker_timer_and_wait_idle(
    *,
    dry_run: bool = False,
    timeout_seconds: float = 600.0,
    poll_seconds: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Stop future worker activations and wait for any active cycle to finish.

    Never stop/kill ``live-worker.service``: termination inside ``place_market_order``
    can make broker outcome unknowable. If the active cycle does not finish, the
    timer remains stopped and the caller must fail closed.
    """
    systemctl(["stop", "live-worker.timer"], dry_run=dry_run)
    if dry_run:
        return "dry_run"
    deadline = time.monotonic() + max(1.0, float(timeout_seconds))
    while True:
        state = systemd_active_state("live-worker.service")
        if state in {"inactive", "failed"}:
            return state
        if state not in {"active", "activating", "deactivating", "reloading"}:
            raise RuntimeError(f"cannot prove live-worker.service state (ActiveState={state or 'unknown'})")
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"live-worker.service did not become idle within {float(timeout_seconds):.0f}s; "
                "worker timer remains stopped"
            )
        sleep_fn(max(0.1, float(poll_seconds)))


def _open_orders(broker: Any, account_id: str | None) -> list[Any]:
    getter = getattr(broker, "get_open_orders", None)
    if not callable(getter):
        raise RuntimeError("broker cannot verify open orders")
    try:
        rows = getter(account_id=account_id)
    except TypeError:
        rows = getter()
    return list(rows or [])


def _positions(broker: Any, account_id: str | None) -> dict[str, float]:
    try:
        rows = broker.get_positions(account_id=account_id)
    except TypeError:
        rows = broker.get_positions()
    return {
        str(symbol).upper(): round(float(quantity or 0.0), 8)
        for symbol, quantity in dict(rows or {}).items()
        if abs(float(quantity or 0.0)) > 1e-9
    }


def _order_symbol(row: Any) -> str:
    if isinstance(row, dict):
        contract = row.get("contract") if isinstance(row.get("contract"), dict) else {}
        return str(row.get("symbol") or contract.get("symbol") or "").upper()
    contract = getattr(row, "contract", None)
    return str(getattr(contract, "symbol", getattr(row, "symbol", "")) or "").upper()


def _open_order_id(row: Any) -> str | None:
    if isinstance(row, dict):
        value = row.get("order_id", row.get("orderId", row.get("id")))
    else:
        order = getattr(row, "order", None)
        value = getattr(order, "orderId", None) if order is not None else None
        if value in (None, ""):
            value = getattr(row, "orderId", getattr(row, "order_id", None))
    return str(value) if value not in (None, "") else None


def _orders_in_scope(rows: list[Any], order_symbols: set[str] | None) -> list[Any]:
    if order_symbols is None:
        return list(rows)
    return [row for row in rows if _order_symbol(row) in order_symbols]


def _order_brief(row: Any) -> str:
    order = getattr(row, "order", row)
    order_id = _open_order_id(row) or "?"
    symbol = _order_symbol(row) or "?"
    side = getattr(order, "action", getattr(row, "side", "?"))
    qty = getattr(order, "totalQuantity", getattr(row, "quantity", "?"))
    return f"{side} {symbol} x{qty} (id {order_id})"


def verify_broker_ordering_quiescent(
    broker: Any,
    *,
    account_id: str | None = None,
    order_symbols: set[str] | None = None,
    settle_seconds: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Prove no open broker orders and stable positions before manual orders.

    The check is deliberately conservative: any open order, broker read failure,
    or position change fails closed. Positions are sampled across the settle
    window and open orders are checked both before and after it.
    """
    scoped_symbols = {str(symbol).upper() for symbol in order_symbols} if order_symbols is not None else None
    before_rows = _orders_in_scope(_open_orders(broker, account_id), scoped_symbols)
    if before_rows:
        raise RuntimeError(
            "broker order drain verification failed: "
            + ", ".join(_order_brief(row) for row in before_rows[:6])
        )
    first = _positions(broker, account_id)
    sleep_fn(max(0.0, float(settle_seconds)))
    second = _positions(broker, account_id)
    if first != second:
        changed = sorted(set(first) | set(second))
        detail = ", ".join(
            f"{symbol} {first.get(symbol, 0.0):g}->{second.get(symbol, 0.0):g}"
            for symbol in changed
            if first.get(symbol, 0.0) != second.get(symbol, 0.0)
        )
        raise RuntimeError(f"broker positions are not stable: {detail}")
    after_rows = _orders_in_scope(_open_orders(broker, account_id), scoped_symbols)
    if after_rows:
        raise RuntimeError(
            "broker order appeared during stability verification: "
            + ", ".join(_order_brief(row) for row in after_rows[:6])
        )
    return {
        "open_order_count": 0,
        "position_symbols": len(second),
        "settle_seconds": float(settle_seconds),
    }


def cancel_scoped_open_orders_and_verify(
    broker: Any,
    *,
    account_id: str | None,
    symbols: set[str] | list[str] | tuple[str, ...] | None,
    timeout_seconds: float = 30.0,
    poll_seconds: float = 1.0,
    settle_seconds: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Cancel scoped open orders, wait for terminal visibility, then prove stability.

    Cancellation is asynchronous at the broker. Merely issuing ``cancelOrder``
    is not sufficient before replacement flatten orders: the scoped rows must
    disappear from open-order state and positions must remain stable across a
    short settle window.
    """
    scoped = {str(symbol).upper() for symbol in (symbols or [])} if symbols is not None else None
    cancelled: list[str] = []
    deadline = time.monotonic() + max(1.0, float(timeout_seconds))
    first_pass = True
    while True:
        rows = _orders_in_scope(_open_orders(broker, account_id), scoped)
        if first_pass:
            for row in rows:
                order_id = _open_order_id(row)
                if order_id is None or order_id in cancelled:
                    continue
                try:
                    broker.cancel_order(order_id, account_id=account_id)
                except TypeError:
                    broker.cancel_order(order_id)
                cancelled.append(order_id)
            first_pass = False
        if not rows:
            result = verify_broker_ordering_quiescent(
                broker,
                account_id=account_id,
                order_symbols=scoped,
                settle_seconds=settle_seconds,
                sleep_fn=sleep_fn,
            )
            result["cancelled_order_ids"] = cancelled
            return result
        if time.monotonic() >= deadline:
            raise RuntimeError(
                "scoped broker orders did not reach terminal state: "
                + ", ".join(_order_brief(row) for row in rows[:6])
            )
        ib = getattr(broker, "ib", None)
        if ib is not None and hasattr(ib, "sleep"):
            ib.sleep(max(0.1, float(poll_seconds)))
        else:
            sleep_fn(max(0.1, float(poll_seconds)))
