"""Read and filter account-scoped bot decision events."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.audit.log import AuditLog
from app.audit.outages import classify_worker_outage
from app.live.capital_plan_audit import capital_plan_summary

EASTERN = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")

_COALESCE_EVENTS = {"capital_plan_result", "queued", "waiting"}
_BUDGET_INFERENCE_WINDOW_SECONDS = 120.0

_INFERRED_CAUSALITY = {
    "setting_change": ("user", "manual_control_change"),
    "stock_list_change": ("user", "manual_stock_list_change"),
    "source_change": ("user", "picker_selection_confirmation"),
    "capital_plan_scheduled": ("user", "capital_plan_schedule"),
    "capital_plan_cancelled": ("user", "capital_plan_cancel"),
    "capital_plan_retry_approved": ("user", "capital_plan_retry_approval"),
    "allocation_target_drift_approved": ("user", "allocation_drift_approval"),
    "allocation_target_set_created": ("worker", "allocation_target_creation"),
    "allocation_target_error": ("worker", "allocation_target_error"),
    "capital_plan_reconciled": ("worker", "picker_capital_plan_rebind"),
    "capital_plan_result": ("worker", "capital_plan_status"),
    "baseline_reset": ("system", "baseline_reset"),
    "worker_outage": ("worker", "broker_data_outage"),
    "outage_recovered": ("system_recovery", "outage_recovery"),
    "position_drift": ("worker", "position_drift_detected"),
    "signal_decision": ("worker", "strategy_signal"),
    "waiting": ("worker", "strategy_wait_state"),
    "wait_cleared": ("worker", "strategy_wait_state"),
    "queued": ("worker", "outside_rth_queue"),
    "dry_run": ("worker", "strategy_execution"),
    "order_submitted": ("worker", "strategy_execution"),
    "partial": ("worker", "strategy_execution"),
    "fill": ("worker", "strategy_execution"),
    "order_failed": ("worker", "strategy_execution_failed"),
    "sell_capped": ("worker", "strategy_execution"),
    "skipped": ("worker", "strategy_skipped"),
    "picker_run": ("scheduler", "picker_review"),
    "picker_applied": ("scheduler", "picker_apply"),
    "manual_simulation": ("scheduler", "manual_simulation"),
}

_ACTOR_LABELS = {
    "user": "User",
    "worker": "Worker",
    "scheduler": "Scheduler",
    "system": "System",
    "system_recovery": "System recovery",
}

_CAUSE_LABELS = {
    "manual_budget_edit": "Manual budget edit",
    "manual_control_change": "Manual control change",
    "manual_stock_list_change": "Manual stock-list change",
    "manual_rebalance": "Manual rebalance",
    "manual_reduce": "Manual budget reduction",
    "manual_full_exit": "Manual full exit",
    "manual_rebalance_target_set_created": "Manual rebalance target creation",
    "picker_selection_confirmation": "User confirmed picker selection",
    "capital_plan_schedule": "Capital plan scheduled",
    "capital_plan_cancel": "Capital plan cancelled",
    "capital_plan_execution": "Capital plan execution",
    "capital_plan_retry": "Capital plan retry",
    "capital_plan_retry_approval": "Capital plan retry approval",
    "capital_plan_recovery": "Capital plan crash recovery",
    "capital_plan_fx_conversion": "Capital plan currency conversion",
    "capital_plan_status": "Capital plan status",
    "capital_plan_queue_drop": "Capital plan queue drop",
    "capital_plan_update": "Capital plan update",
    "capital_plan_heartbeat": "Capital plan heartbeat",
    "capital_plan_target_set_created": "Capital plan target creation",
    "allocation_drift_approval": "Allocation drift approval",
    "allocation_target_creation": "Allocation target creation",
    "allocation_target_error": "Allocation target error",
    "worker_allocation_target_refresh": "Worker allocation target refresh",
    "picker_apply": "Picker apply",
    "picker_review": "Picker review",
    "picker_capital_plan_rebind": "Picker capital-plan rebind",
    "manual_simulation": "Manual-list simulation",
    "baseline_reset": "Baseline reset",
    "broker_data_outage": "Broker/data outage",
    "outage_recovery": "Outage recovery",
    "outage_recovery_cancel": "Outage-recovery cancellation",
    "outage_recovery_queue_drop": "Outage-recovery queue drop",
    "position_drift_detected": "Position drift detected",
    "strategy_signal": "Strategy signal",
    "strategy_execution": "Strategy execution",
    "strategy_execution_failed": "Strategy execution failed",
    "strategy_skipped": "Strategy skipped",
    "strategy_wait_state": "Strategy wait state",
    "outside_rth_queue": "Outside-hours order queue",
    "stale_outside_rth_queue": "Stale outside-hours queue entry expired",
    "queue_drop": "Queued order dropped",
    "control_plane_gate": "Control-plane trading gate",
    "control_plane_merge": "Control-plane state merge",
    "control_plane_reconciliation": "Control-plane divergence reconciliation",
    "corrupt_control_plane_file": "Corrupt control-plane file",
    "manual_order_drain_blocked": "Manual order drain blocked",
}


def _parse_ts(stamp: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _eastern_parts(stamp: str) -> tuple[str, date | None]:
    moment = _parse_ts(stamp)
    if moment is None:
        return str(stamp), None
    local = moment.astimezone(EASTERN)
    return local.strftime("%Y-%m-%d %I:%M:%S %p %Z"), local.date()


def _float_or_none(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _infer_budget_causality(rows: list[dict]) -> None:
    """Infer legacy budget authorship from the same-cycle capital-plan row.

    Older budget events did not record an actor. A same-budget capital-plan row
    within the same worker execution window is the worker applying a scheduled
    allocation; without that pattern the historical row is most consistent
    with a direct user edit.
    The display labels these as inferred rather than rewriting the audit log.
    """
    parsed = [_parse_ts(str(row.get("ts", ""))) for row in rows]
    for index, raw in enumerate(rows):
        if raw.get("event_type") != "budget_change" or raw.get("actor") or raw.get("cause"):
            continue
        payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
        current = _float_or_none(payload.get("current_usd"))
        actor, cause = "user", "manual_budget_edit"
        start = parsed[index]
        if start is not None and current is not None:
            for later_index in range(index + 1, len(rows)):
                later = rows[later_index]
                later_ts = parsed[later_index]
                if later_ts is None:
                    continue
                elapsed = (later_ts - start).total_seconds()
                if elapsed > _BUDGET_INFERENCE_WINDOW_SECONDS:
                    break
                if elapsed < 0 or later.get("event_type") != "capital_plan_result":
                    continue
                later_payload = later.get("payload") if isinstance(later.get("payload"), dict) else {}
                planned = _float_or_none(later_payload.get("budget_usd"))
                if planned is not None and abs(planned - current) <= 0.01:
                    actor, cause = "worker", "capital_plan_execution"
                    break
        raw["_inferred_actor"] = actor
        raw["_inferred_cause"] = cause


def _pair_outages(rows: list[dict]) -> None:
    open_outages: list[dict] = []
    for raw in rows:
        event = raw.get("event_type")
        if event == "worker_outage":
            open_outages.append(raw)
        elif event == "outage_recovered" and open_outages:
            outage = open_outages.pop(0)
            outage["_paired_recovery"] = raw
            raw["_paired_outage"] = outage


def _fallback_causality(event: str, payload: dict) -> tuple[str, str]:
    if event in {"cancel", "queue_dropped"}:
        if "outage recovery" in str(payload.get("reason", "")).lower():
            return (
                "system_recovery",
                "outage_recovery_cancel" if event == "cancel" else "outage_recovery_queue_drop",
            )
        return "worker", "queue_drop" if event == "queue_dropped" else "strategy_execution"
    return _INFERRED_CAUSALITY.get(event, ("unknown", "unknown"))


def _label_actor(actor: str, *, inferred: bool) -> str:
    label = _ACTOR_LABELS.get(str(actor), str(actor or "Unknown").replace("_", " ").title())
    return label + (" (inferred)" if inferred else "")


def _label_cause(cause: str) -> str:
    key = str(cause or "unknown")
    return _CAUSE_LABELS.get(key, key.replace("_", " ").capitalize())


def _causality(raw: dict, event: str, payload: dict) -> tuple[str, str, str, bool]:
    explicit = bool(raw.get("actor") or raw.get("cause"))
    actor = str(raw.get("actor") or raw.get("_inferred_actor") or "")
    cause = str(raw.get("cause") or raw.get("_inferred_cause") or "")
    if not actor or not cause or actor == "unknown" or cause == "unknown":
        fallback_actor, fallback_cause = _fallback_causality(event, payload)
        actor = actor if actor and actor != "unknown" else fallback_actor
        cause = cause if cause and cause != "unknown" else fallback_cause
    initiated = str(raw.get("initiated_by") or "")
    return actor, cause, initiated, not explicit


def _outage_details(raw: dict, event: str, payload: dict) -> dict | None:
    if event == "worker_outage":
        recovery = raw.get("_paired_recovery") if isinstance(raw.get("_paired_recovery"), dict) else None
        return classify_worker_outage(
            str(payload.get("reason") or payload.get("message") or ""),
            _parse_ts(str(raw.get("ts", ""))),
            recovered_at=_parse_ts(str((recovery or {}).get("ts", ""))) if recovery else None,
        )
    if event == "outage_recovered":
        outage = raw.get("_paired_outage") if isinstance(raw.get("_paired_outage"), dict) else None
        if outage is None:
            return None
        outage_payload = outage.get("payload") if isinstance(outage.get("payload"), dict) else {}
        return classify_worker_outage(
            str(outage_payload.get("reason") or outage_payload.get("message") or ""),
            _parse_ts(str(outage.get("ts", ""))),
            recovered_at=_parse_ts(str(raw.get("ts", ""))),
        )
    return None


def _canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _coalesce_rows(rows: list[dict]) -> list[dict]:
    grouped: list[dict] = []
    for row in rows:
        key = row.get("_coalesce_key")
        if key and grouped and grouped[-1].get("_coalesce_key") == key:
            target = grouped[-1]
            target["_occurrences"] += 1
            target["_group_count"] = target["_occurrences"]
            target["Occurrences"] = target["_occurrences"]
            target["First occurrence (Eastern)"] = target["_first_time_display"]
            target["_ts"] = row["_ts"]
            target["_last_ts"] = row["_ts"]
            target["_end_day"] = row["_day"]
            target["Time (Eastern)"] = row["Time (Eastern)"]
            continue
        row["_occurrences"] = 1
        row["_group_count"] = 1
        row["Occurrences"] = ""
        row["First occurrence (Eastern)"] = ""
        row["_first_time_display"] = row["Time (Eastern)"]
        row["_last_ts"] = row["_ts"]
        row["_first_day"] = row["_day"]
        row["_end_day"] = row["_day"]
        grouped.append(row)
    return grouped


def _row_matches_dates(row: dict, start_date: date | None, end_date: date | None) -> bool:
    first_day = row.get("_first_day") or row.get("_day")
    last_day = row.get("_end_day") or row.get("_day")
    if start_date and (last_day is None or last_day < start_date):
        return False
    if end_date and (first_day is None or first_day > end_date):
        return False
    return True


def load_decision_history(
    project_root: Path,
    *,
    account_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    symbol: str | None = None,
    decision_type: str | None = None,
    source: str | None = None,
) -> list[dict]:
    """Load newest-first rows, isolating each configured account's event log."""
    root = Path(project_root)
    logs = []
    if account_id:
        logs.append((account_id, root / "accounts" / account_id / "live" / "audit" / "events.jsonl"))
    else:
        accounts = root / "accounts"
        if accounts.is_dir():
            for folder in accounts.iterdir():
                path = folder / "live" / "audit" / "events.jsonl"
                if folder.is_dir() and path.exists():
                    logs.append((folder.name, path))
        legacy = root / "state_live" / "audit" / "events.jsonl"
        if legacy.exists():
            logs.append(("", legacy))

    rows: list[dict] = []
    for account, path in logs:
        audit = AuditLog(path)
        raw_rows = [dict(raw) for raw in audit.read_all()]
        _infer_budget_causality(raw_rows)
        _pair_outages(raw_rows)
        account_rows: list[dict] = []
        for raw in raw_rows:
            payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
            stamp = str(raw.get("ts", ""))
            stamp_display, day = _eastern_parts(stamp)
            event = str(raw.get("event_type", "event"))
            capital_summary = capital_plan_summary(payload) if event == "capital_plan_result" else None
            capital_symbols = list((capital_summary or {}).get("symbols") or [])
            actor, cause, initiated, inferred = _causality(raw, event, payload)
            outage = _outage_details(raw, event, payload)
            coalesce_key = None
            if event in _COALESCE_EVENTS:
                coalesce_key = _canonical_json({
                    "account": raw.get("account_id") or account or "Legacy",
                    "event": event,
                    "payload": payload,
                    "actor": actor,
                    "cause": cause,
                    "initiated_by": initiated,
                })
            row = {
                "Time (Eastern)": stamp_display,
                "Account": raw.get("account_id") or account or "Legacy",
                "Stock": (
                    ", ".join(capital_symbols) or "Portfolio"
                    if capital_summary is not None
                    else payload.get("symbol", payload.get("stock", ""))
                ),
                "Source": (
                    "Capital Plan"
                    if capital_summary is not None
                    else payload.get("source", "Unknown")
                ),
                "Sleeve": (
                    "Portfolio"
                    if capital_summary is not None
                    else payload.get("sleeve", "Unknown")
                ),
                "Decision": event.replace("_", " ").title(),
                "Actor": _label_actor(actor, inferred=inferred),
                "Cause": _label_cause(cause),
                "Initiated by": (_ACTOR_LABELS.get(initiated, initiated.replace("_", " ").title()) if initiated else ""),
                "Outage class": (outage or {}).get("outage_display", ""),
                "Price": payload.get("avg_price", payload.get("expected_price")),
                "Buy setting": payload.get("buy_setting"),
                "Sell setting": payload.get("sell_setting"),
                "Commission": payload.get("commission"),
                "Reason": (
                    str((capital_summary or {}).get("reason") or "")
                    if capital_summary is not None
                    else payload.get("reason", payload.get("message", ""))
                ),
                "_event": event,
                "_day": day,
                "_ts": stamp,
                "_payload": payload,
                "_coalesce_key": coalesce_key,
                "_symbols": {str(symbol).upper() for symbol in capital_symbols},
                "_actor": actor,
                "_cause": cause,
                "_initiated_by": initiated,
                "_causality_inferred": inferred,
                "_outage": outage or {},
            }
            account_rows.append(row)

        for row in _coalesce_rows(account_rows):
            if not _row_matches_dates(row, start_date, end_date):
                continue
            if symbol:
                wanted = symbol.upper()
                row_symbols = set(row.get("_symbols") or {str(row["Stock"]).upper()})
                if wanted not in row_symbols:
                    continue
            if decision_type and row["_event"] != decision_type:
                continue
            if source and str(row["Source"]).lower() != source.lower():
                continue
            rows.append(row)
    return sorted(rows, key=lambda row: row["_ts"], reverse=True)
