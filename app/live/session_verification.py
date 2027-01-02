"""Read-only evidence collection for regular-session queue-expiry verification."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.live.session import NY, is_nyse_holiday, is_us_equity_rth, next_rth_open


def _parse_utc(value: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _read_json(path: Path) -> tuple[Any, str | None]:
    if not path.exists():
        return None, None
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except Exception as exc:  # noqa: BLE001 - diagnostics should report corruption, not hide it
        return None, f"{type(exc).__name__}: {exc}"


def _read_audit_rows(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    if not path.exists():
        return [], None
    rows: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception as exc:  # noqa: BLE001
        return [], f"{type(exc).__name__}: {exc}"
    bad_lines = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            bad_lines += 1
            continue
        if isinstance(row, dict):
            rows.append(row)
    if bad_lines:
        return rows, f"{bad_lines} malformed audit line(s)"
    return rows, None


def _queue_rows(queue_payload: object) -> list[dict[str, Any]]:
    if not isinstance(queue_payload, dict):
        return []
    rows = queue_payload.get("intents")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _queue_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "symbol": row.get("symbol"),
        "side": row.get("side"),
        "quantity": row.get("quantity"),
        "bar_ts": row.get("bar_ts"),
        "created_at": row.get("created_at"),
        "source": row.get("source"),
        "sleeve": row.get("sleeve"),
        "reason": row.get("reason"),
    }


def _audit_event_summary(row: dict[str, Any]) -> dict[str, Any]:
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    return {
        "ts": row.get("ts"),
        "event_type": row.get("event_type"),
        "cause": row.get("cause"),
        "actor": row.get("actor"),
        "symbol": payload.get("symbol"),
        "side": payload.get("side"),
        "quantity": payload.get("quantity"),
        "reason": payload.get("reason"),
        "bar_ts": payload.get("bar_ts"),
        "decision_price_bar_ts": payload.get("decision_price_bar_ts"),
        "created_at": payload.get("created_at"),
        "order_id": payload.get("order_id"),
        "status": payload.get("status"),
    }


def _most_recent_rth_open(moment: datetime) -> datetime | None:
    """Most recent NYSE regular-session open at or before ``moment``."""
    local = moment.astimezone(NY)
    for offset in range(14):
        day = local.date() - timedelta(days=offset)
        if day.weekday() >= 5 or is_nyse_holiday(day):
            continue
        open_local = datetime(day.year, day.month, day.day, 9, 30, tzinfo=NY)
        if open_local <= local:
            return open_local.astimezone(timezone.utc)
    return None


def _actions(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(row) for row in value]


def _is_queue_action(action: str, suffix: str) -> bool:
    parts = action.split(":")
    return len(parts) >= 3 and parts[0] == "queue" and parts[-1] == suffix


def build_regular_session_verification(
    state_root: Path,
    account_id: str,
    *,
    since_utc: datetime | None = None,
    since_hours: float = 72.0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a read-only evidence snapshot for queue expiry/open verification.

    The report intentionally does not prove more than the files show. In
    particular, absence of parked rows is reported distinctly from positive
    expiry evidence.
    """
    if now is None:
        moment = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        moment = now.replace(tzinfo=timezone.utc)
    else:
        moment = now.astimezone(timezone.utc)
    if since_utc is None:
        since = moment - timedelta(hours=float(since_hours))
    elif since_utc.tzinfo is None:
        since = since_utc.replace(tzinfo=timezone.utc)
    else:
        since = since_utc.astimezone(timezone.utc)

    live_dir = Path(state_root) / "accounts" / str(account_id) / "live"
    file_errors: dict[str, str] = {}

    queue_payload, error = _read_json(live_dir / "queue.json")
    if error:
        file_errors["queue.json"] = error
    last_cycle, error = _read_json(live_dir / "last_cycle.json")
    if error:
        file_errors["last_cycle.json"] = error
    state, error = _read_json(live_dir / "state.json")
    if error:
        file_errors["state.json"] = error
    outage, error = _read_json(live_dir / "outage.json")
    if error:
        file_errors["outage.json"] = error
    risk, error = _read_json(live_dir / "risk.json")
    if error:
        file_errors["risk.json"] = error
    baseline, error = _read_json(live_dir / "baseline_validation.json")
    if error:
        file_errors["baseline_validation.json"] = error
    audit_rows, audit_error = _read_audit_rows(live_dir / "audit" / "events.jsonl")
    if audit_error:
        file_errors["audit/events.jsonl"] = audit_error

    queue_rows = _queue_rows(queue_payload)
    last_cycle = last_cycle if isinstance(last_cycle, dict) else {}
    state = state if isinstance(state, dict) else {}
    outage = outage if isinstance(outage, dict) else None
    risk = risk if isinstance(risk, dict) else {}
    baseline = baseline if isinstance(baseline, dict) else {}

    actions = _actions(last_cycle.get("actions"))
    queue_expired_actions = [row for row in actions if _is_queue_action(row, "expired")]
    queue_filled_actions = [row for row in actions if _is_queue_action(row, "filled")]

    audit_since: list[dict[str, Any]] = []
    for row in audit_rows:
        stamp = _parse_utc(row.get("ts"))
        if stamp is None or stamp >= since:
            audit_since.append(row)
    event_counts = Counter(str(row.get("event_type")) for row in audit_since)
    queue_dropped = [row for row in audit_since if row.get("event_type") == "queue_dropped"]
    stale_dropped = [
        row for row in queue_dropped
        if isinstance(row.get("payload"), dict) and row["payload"].get("reason") == "stale_outside_rth_intent"
    ]
    fills = [row for row in audit_since if row.get("event_type") == "fill"]
    session_open = _most_recent_rth_open(moment)
    stale_decision_fills = []
    if session_open is not None:
        for row in fills:
            fill_at = _parse_utc(row.get("ts"))
            if fill_at is None or fill_at < session_open:
                continue
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            decision_bar = _parse_utc(
                payload.get("decision_price_bar_ts") or payload.get("price_bar_ts")
            )
            if decision_bar is not None and decision_bar < session_open:
                stale_decision_fills.append(row)
    outage_events = [row for row in audit_since if row.get("event_type") in {"worker_outage", "outage_recovered"}]

    cycle_at = _parse_utc(last_cycle.get("at_utc"))
    cycle_in_rth = bool(cycle_at and is_us_equity_rth(cycle_at))
    price_source = str(last_cycle.get("price_source") or "")
    regular_data_cycle_observed = bool(
        cycle_in_rth and price_source and price_source != "ibkr_unavailable"
    )
    raw_freshness = last_cycle.get("hourly_price_freshness")
    freshness = raw_freshness if isinstance(raw_freshness, dict) else {}
    freshness_symbols = freshness.get("symbols") if isinstance(freshness.get("symbols"), dict) else {}
    stale_hourly_symbols = [
        str(symbol)
        for symbol, row in sorted(freshness_symbols.items())
        if isinstance(row, dict) and row.get("status") != "fresh"
    ]
    freshness_present = bool(freshness)
    fresh_regular_hourly_cycle_observed = bool(
        regular_data_cycle_observed
        and freshness_present
        and not stale_hourly_symbols
        and price_source != "ibkr_stale_hourly"
    )
    stale_hourly_rejection_observed = bool(
        freshness_present and (stale_hourly_symbols or price_source == "ibkr_stale_hourly")
    )
    regular_cycle_missing_hourly_freshness = bool(regular_data_cycle_observed and not freshness_present)

    assets = state.get("assets") if isinstance(state.get("assets"), dict) else {}
    shares = {
        str(symbol): row.get("shares")
        for symbol, row in sorted(assets.items())
        if isinstance(row, dict)
    }

    expiry_evidence_present = bool(stale_dropped or queue_expired_actions)
    queue_fill_detected = bool(queue_filled_actions)
    stale_decision_fill_detected = bool(stale_decision_fills)
    queue_empty = not queue_rows
    if queue_fill_detected:
        status = "incident_queue_fill_detected"
    elif stale_decision_fill_detected:
        status = "incident_stale_decision_fill_detected"
    elif file_errors:
        status = "review_required_file_errors"
    elif expiry_evidence_present and queue_empty:
        status = "expiry_evidence_ok"
    elif queue_rows and not regular_data_cycle_observed:
        status = "waiting_for_regular_data_cycle"
    elif queue_rows and regular_data_cycle_observed:
        status = "review_required_queue_still_present"
    elif not regular_data_cycle_observed:
        status = "waiting_for_regular_data_cycle"
    else:
        status = "no_parked_queue_evidence"

    reasons = []
    if queue_fill_detected:
        reasons.append("A queue-originated fill action is present; treat as an incident.")
    if stale_decision_fill_detected:
        reasons.append("A current-session fill used a prior-session decision bar; treat as stale-queue evidence.")
    if file_errors:
        reasons.append("One or more evidence files could not be parsed cleanly.")
    if expiry_evidence_present:
        reasons.append("Stale outside-RTH queue expiry evidence is present.")
    if queue_rows:
        reasons.append("Parked queue rows are still present in queue.json.")
    if not regular_data_cycle_observed:
        reasons.append("No regular-session cycle with broker market data is visible yet.")
    if fresh_regular_hourly_cycle_observed:
        reasons.append("Hourly freshness metadata shows a fresh regular-session decision snapshot.")
    if stale_hourly_rejection_observed:
        reasons.append("Hourly freshness metadata shows a stale-input rejection; inspect whether that rejection was expected.")
    if regular_cycle_missing_hourly_freshness:
        reasons.append("A regular data cycle lacks hourly freshness metadata; review the item-41 deployment evidence.")
    if not expiry_evidence_present and queue_empty and regular_data_cycle_observed:
        reasons.append("Queue is empty but no parked-row expiry evidence exists; this may mean no row was parked.")
    if not reasons:
        reasons.append("No queue-expiry incident evidence detected.")

    try:
        next_open = next_rth_open(moment).isoformat()
    except (RuntimeError, ValueError):
        next_open = None

    return {
        "generated_at_utc": moment.isoformat(),
        "state_root": str(state_root),
        "account_id": str(account_id),
        "live_dir": str(live_dir),
        "market": {
            "now_in_regular_session": is_us_equity_rth(moment),
            "next_regular_open_utc": next_open,
        },
        "since_utc": since.isoformat(),
        "status": status,
        "assessment": {
            "queue_fill_detected": queue_fill_detected,
            "stale_decision_fill_detected": stale_decision_fill_detected,
            "expiry_evidence_present": expiry_evidence_present,
            "queue_empty": queue_empty,
            "regular_data_cycle_observed": regular_data_cycle_observed,
            "fresh_regular_hourly_cycle_observed": fresh_regular_hourly_cycle_observed,
            "stale_hourly_rejection_observed": stale_hourly_rejection_observed,
            "regular_cycle_missing_hourly_freshness": regular_cycle_missing_hourly_freshness,
            "reasons": reasons,
        },
        "file_errors": file_errors,
        "hourly_freshness": {
            "present": freshness_present,
            "policy": freshness.get("policy"),
            "evaluated_at_utc": freshness.get("evaluated_at_utc"),
            "reference_feed_time_utc": freshness.get("reference_feed_time_utc"),
            "expected_bar_end_at": freshness.get("expected_bar_end_at"),
            "checked_symbol_count": freshness.get("checked_symbol_count"),
            "stale_symbol_count": freshness.get("stale_symbol_count"),
            "stale_symbols": freshness.get("stale_symbols") if isinstance(freshness.get("stale_symbols"), list) else stale_hourly_symbols,
            "symbols": freshness_symbols,
            "fresh_regular_cycle_observed": fresh_regular_hourly_cycle_observed,
            "stale_rejection_observed": stale_hourly_rejection_observed,
            "regular_cycle_missing_metadata": regular_cycle_missing_hourly_freshness,
        },
        "operations": {
            "worker_pause_file_present": (Path(state_root) / "live-worker.pause").exists(),
            "integrity_incident_present": (live_dir / "integrity_incident.json").exists(),
        },
        "queue": {
            "exists": (live_dir / "queue.json").exists(),
            "row_count": len(queue_rows),
            "rows": [_queue_summary(row) for row in queue_rows],
        },
        "last_cycle": {
            "at_utc": last_cycle.get("at_utc"),
            "at_eastern": last_cycle.get("at_eastern"),
            "ok": last_cycle.get("ok"),
            "error": last_cycle.get("error"),
            "skipped": last_cycle.get("skipped"),
            "rth_ok": last_cycle.get("rth_ok"),
            "price_source": last_cycle.get("price_source"),
            "hourly_price_freshness": raw_freshness if isinstance(raw_freshness, dict) else None,
            "timestamp_in_regular_session": cycle_in_rth,
            "actions": actions,
            "queue_expired_actions": queue_expired_actions,
            "queue_filled_actions": queue_filled_actions,
        },
        "state": {
            "shares_by_symbol": shares,
            "orders_today": state.get("orders_today"),
            "orders_today_by_symbol": state.get("orders_today_by_symbol"),
            "invested_usd": state.get("invested_usd"),
            "positions_synced_at_utc": state.get("positions_synced_at_utc"),
        },
        "risk": {
            "trading_enabled": risk.get("trading_enabled"),
            "open_incident": risk.get("open_incident"),
        },
        "outage": outage,
        "baseline": {
            "status": baseline.get("status"),
            "start_at_utc": baseline.get("start_at_utc"),
            "initial_capital_usd": baseline.get("initial_capital_usd"),
        },
        "audit": {
            "rows_since": len(audit_since),
            "event_counts": dict(sorted(event_counts.items())),
            "queue_dropped_count": len(queue_dropped),
            "stale_outside_rth_expiry_count": len(stale_dropped),
            "stale_outside_rth_expiries": [_audit_event_summary(row) for row in stale_dropped],
            "fill_count": len(fills),
            "fills": [_audit_event_summary(row) for row in fills],
            "stale_decision_fill_count": len(stale_decision_fills),
            "stale_decision_fills": [_audit_event_summary(row) for row in stale_decision_fills],
            "most_recent_regular_open_utc": session_open.isoformat() if session_open else None,
            "outage_events": [_audit_event_summary(row) for row in outage_events],
        },
    }


def verification_exit_code(report: dict[str, Any]) -> int:
    status = str(report.get("status") or "")
    if status.startswith("incident_"):
        return 2
    if status.startswith("review_required"):
        return 1
    return 0
