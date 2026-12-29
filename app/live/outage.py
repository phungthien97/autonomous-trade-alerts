"""Fail-closed recovery after an IBKR account or price outage."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.audit import AuditLog
from app.live.queue import PendingIntentStore
from app.paths import LivePaths


def mark_outage(paths: LivePaths, *, reason: str, now: datetime | None = None) -> None:
    """Persist one outage marker and log only the start of each outage window."""
    already_marked = paths.outage_path.exists()
    payload = {
        "started_at_utc": datetime.now(timezone.utc).isoformat() if now is None else now.astimezone(timezone.utc).isoformat(),
        "reason": str(reason),
    }
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    temp = paths.outage_path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temp.replace(paths.outage_path)
    if not already_marked:
        AuditLog(paths.audit_log_path).append("worker_outage", {
            "reason": str(reason), "decision": "Trading paused during broker/data outage",
            "message": "No orders will be sent until fresh account data is available.",
        })


def _open_order_id(row) -> str | None:
    if isinstance(row, dict):
        value = row.get("order_id", row.get("orderId", row.get("id")))
    else:
        order = getattr(row, "order", None)
        value = getattr(order, "orderId", getattr(row, "order_id", None))
    return str(value) if value not in (None, "") else None


def recover_from_outage(paths: LivePaths, broker, *, audit: AuditLog | None = None) -> dict:
    """Cancel old open orders, drop parked intents, then verify fresh broker state.

    The caller must first obtain current prices. A failed cancellation or fresh
    account read leaves the outage marker in place, so the worker retries later.
    """
    if not paths.outage_path.exists():
        return {"recovered": True, "needed": False, "cancelled": []}
    log = audit or AuditLog(paths.audit_log_path)
    try:
        getter = getattr(broker, "get_open_orders", None)
        if not callable(getter):
            return {"recovered": False, "needed": True, "reason": "cannot verify open orders", "cancelled": []}
        open_rows = list(getter() or [])
        ids = list(dict.fromkeys(value for row in open_rows if (value := _open_order_id(row))))
        for order_id in ids:
            broker.cancel_order(order_id)
            log.append("cancel", {"order_id": order_id, "reason": "outage recovery", "decision": "Pre-outage order cancelled"})
        inner = getattr(broker, "inner", broker)
        ib = getattr(inner, "ib", None)
        if ib is not None and hasattr(ib, "sleep"):
            ib.sleep(1)
        remaining_rows = list(getter() or [])
        remaining = [value for row in remaining_rows if (value := _open_order_id(row))]
        if remaining:
            return {"recovered": False, "needed": True, "reason": "orders still open", "cancelled": ids}
        positions = broker.get_positions()
        snapshot = broker.get_account_snapshot()
    except Exception as exc:  # account stays blocked until a later successful retry
        return {"recovered": False, "needed": True,
                "reason": f"{type(exc).__name__}: {exc}", "cancelled": []}

    queue = PendingIntentStore(paths.queue_path)
    old_intents = queue.list_pending()
    for row in old_intents:
        log.append("queue_dropped", {
            "symbol": row.symbol, "side": row.side, "bar_ts": row.bar_ts,
            "reason": "outage recovery; decision will be recalculated from fresh data",
            "source": row.source, "sleeve": row.sleeve,
        })
    queue.clear()
    paths.outage_path.unlink(missing_ok=True)
    log.append("outage_recovered", {
        "cancelled_order_ids": ids, "dropped_queue_count": len(old_intents),
        "positions": positions, "cash_usd": float(snapshot.cash_usd),
        "decision": "Fresh prices and account state are ready",
        "reason": "Old orders and queued decisions were cleared; the worker will decide again.",
    })
    return {"recovered": True, "needed": True, "cancelled": ids,
            "dropped_queue_count": len(old_intents)}
