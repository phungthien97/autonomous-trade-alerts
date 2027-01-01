"""Fail-closed recovery after an IBKR account or price outage."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.atomic import write_json_atomic
from app.audit import AuditLog
from app.audit.outages import classify_worker_outage
from app.live.queue import PendingIntentStore
from app.paths import LivePaths


def _parse_utc(value) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def mark_outage(paths: LivePaths, *, reason: str, now: datetime | None = None) -> None:
    """Persist one outage marker and log only the start of each outage window.

    Repeated failure cycles refresh ``last_seen_at_utc`` but must not move the
    original start forward; recovery classification depends on the true outage
    duration, especially when a non-RTH data gap extends into regular hours.
    """
    already_marked = paths.outage_path.exists()
    if now is None:
        moment = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        moment = now.replace(tzinfo=timezone.utc)
    else:
        moment = now.astimezone(timezone.utc)
    started_moment = moment
    started_at_text = moment.isoformat()
    if already_marked:
        try:
            existing = json.loads(paths.outage_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            existing = {}
        if isinstance(existing, dict):
            existing_started = _parse_utc(existing.get("started_at_utc"))
            if existing_started is not None:
                started_moment = existing_started
                started_at_text = str(existing.get("started_at_utc"))
    classification = classify_worker_outage(str(reason), started_moment)
    payload = {
        "started_at_utc": started_at_text,
        "last_seen_at_utc": moment.isoformat(),
        "reason": str(reason),
        **classification,
    }
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(paths.outage_path, payload, backup=True)
    if not already_marked:
        AuditLog(paths.audit_log_path).append(
            "worker_outage",
            {
                "reason": str(reason), "decision": "Trading paused during broker/data outage",
                "message": "No orders will be sent until fresh account data is available.",
                **classification,
            },
            actor="worker",
            cause="broker_data_outage",
        )


def _open_order_id(row) -> str | None:
    if isinstance(row, dict):
        value = row.get("order_id", row.get("orderId", row.get("id")))
    else:
        order = getattr(row, "order", None)
        value = getattr(order, "orderId", None) if order is not None else None
        if value in (None, ""):
            value = getattr(row, "orderId", getattr(row, "order_id", None))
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
        if any(_open_order_id(row) is None for row in open_rows):
            return {
                "recovered": False,
                "needed": True,
                "reason": "unidentifiable broker open-order row; refusing to treat unverifiable orders as closed",
                "cancelled": [],
            }
        for order_id in ids:
            broker.cancel_order(order_id)
            log.append(
                "cancel",
                {"order_id": order_id, "reason": "outage recovery", "decision": "Pre-outage order cancelled"},
                actor="system_recovery",
                cause="outage_recovery_cancel",
            )
        inner = getattr(broker, "inner", broker)
        ib = getattr(inner, "ib", None)
        if ib is not None and hasattr(ib, "sleep"):
            ib.sleep(1)
        remaining_rows = list(getter() or [])
        remaining = [value for row in remaining_rows if (value := _open_order_id(row))]
        if any(_open_order_id(row) is None for row in remaining_rows):
            return {
                "recovered": False,
                "needed": True,
                "reason": "unidentifiable broker open-order row after cancellation; refusing recovery",
                "cancelled": ids,
            }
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
        log.append(
            "queue_dropped",
            {
                "symbol": row.symbol, "side": row.side, "bar_ts": row.bar_ts,
                "reason": "outage recovery; decision will be recalculated from fresh data",
                "source": row.source, "sleeve": row.sleeve,
            },
            actor="system_recovery",
            cause="outage_recovery_queue_drop",
        )
    queue.clear()
    outage_record: dict = {}
    try:
        raw_outage = json.loads(paths.outage_path.read_text(encoding="utf-8"))
        if isinstance(raw_outage, dict):
            outage_record = raw_outage
    except (OSError, json.JSONDecodeError):
        outage_record = {}
    recovery_moment = datetime.now(timezone.utc)
    outage_reason = str(outage_record.get("reason") or "")
    outage_started = _parse_utc(outage_record.get("started_at_utc"))
    final_classification = (
        classify_worker_outage(outage_reason, outage_started, recovered_at=recovery_moment)
        if outage_reason
        else {}
    )
    paths.outage_path.unlink(missing_ok=True)
    log.append(
        "outage_recovered",
        {
            "cancelled_order_ids": ids, "dropped_queue_count": len(old_intents),
            "positions": positions, "cash_usd": float(snapshot.cash_usd),
            "decision": "Fresh prices and account state are ready",
            "reason": "Old orders and queued decisions were cleared; the worker will decide again.",
            "outage_started_at_utc": outage_record.get("started_at_utc"),
            "outage_reason": outage_reason or None,
            **final_classification,
        },
        actor="system_recovery",
        cause="outage_recovery",
    )
    return {"recovered": True, "needed": True, "cancelled": ids,
            "dropped_queue_count": len(old_intents)}
