"""Read-only analysis of timestamped regular-session verification artifacts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _parse_utc(value: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _int_or_zero(value: object) -> int:
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _artifact_label(path: Path, payload: dict[str, Any]) -> str:
    value = payload.get("artifact_label")
    if isinstance(value, str) and value.strip():
        return value.strip()
    name = path.name
    if "-" in name:
        return name.split("-", 1)[1].removesuffix(".json")
    return path.stem


def _artifact_reference(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "file": row.get("file"),
        "label": row.get("label"),
        "generated_at_utc": row.get("generated_at_utc"),
        "last_cycle_at_utc": row.get("last_cycle_at_utc"),
    }


def _summarize_artifact(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    assessment = payload.get("assessment") if isinstance(payload.get("assessment"), dict) else {}
    queue = payload.get("queue") if isinstance(payload.get("queue"), dict) else {}
    audit = payload.get("audit") if isinstance(payload.get("audit"), dict) else {}
    cycle = payload.get("last_cycle") if isinstance(payload.get("last_cycle"), dict) else {}
    freshness = payload.get("hourly_freshness") if isinstance(payload.get("hourly_freshness"), dict) else {}
    file_errors = payload.get("file_errors") if isinstance(payload.get("file_errors"), dict) else {}
    generated = _parse_utc(payload.get("generated_at_utc"))
    stale_symbols = freshness.get("stale_symbols")
    return {
        "file": path.name,
        "label": _artifact_label(path, payload),
        "generated_at_utc": generated.isoformat() if generated else payload.get("generated_at_utc"),
        "_generated": generated,
        "collector_status": payload.get("status"),
        "queue_row_count": queue.get("row_count"),
        "last_cycle_at_utc": cycle.get("at_utc"),
        "price_source": cycle.get("price_source"),
        "regular_data_cycle_observed": bool(assessment.get("regular_data_cycle_observed")),
        "expiry_evidence_present": bool(assessment.get("expiry_evidence_present")),
        "queue_fill_detected": bool(assessment.get("queue_fill_detected")),
        "stale_decision_fill_detected": bool(assessment.get("stale_decision_fill_detected")),
        "stale_outside_rth_expiry_count": audit.get("stale_outside_rth_expiry_count"),
        "stale_decision_fill_count": audit.get("stale_decision_fill_count"),
        "file_error_count": len(file_errors),
        "file_errors": dict(file_errors),
        "hourly_freshness_present": bool(freshness.get("present")),
        "hourly_freshness_policy": freshness.get("policy"),
        "hourly_expected_bar_end_at": freshness.get("expected_bar_end_at"),
        "hourly_stale_symbols": list(stale_symbols) if isinstance(stale_symbols, list) else [],
        "fresh_regular_hourly_cycle_observed": bool(
            assessment.get("fresh_regular_hourly_cycle_observed") or freshness.get("fresh_regular_cycle_observed")
        ),
        "stale_hourly_rejection_observed": bool(
            assessment.get("stale_hourly_rejection_observed") or freshness.get("stale_rejection_observed")
        ),
        "regular_cycle_missing_hourly_freshness": bool(
            assessment.get("regular_cycle_missing_hourly_freshness") or freshness.get("regular_cycle_missing_metadata")
        ),
    }


def load_session_verification_artifacts(artifact_dir: Path) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Load timestamped collector artifacts, excluding rolling latest copies."""
    directory = Path(artifact_dir)
    rows: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    if not directory.exists():
        return rows, {str(directory): "artifact directory does not exist"}
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith("latest-") or path.name.startswith("session-open-analysis-"):
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - diagnostics should expose malformed evidence
            errors[path.name] = f"{type(exc).__name__}: {exc}"
            continue
        if not isinstance(payload, dict):
            errors[path.name] = "artifact JSON is not an object"
            continue
        rows.append(_summarize_artifact(path, payload))
    rows.sort(key=lambda row: (row.get("_generated") is None, row.get("_generated") or datetime.max.replace(tzinfo=timezone.utc), row.get("file") or ""))
    return rows, errors


def _first(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    return rows[0] if rows else None


def analyze_regular_session_evidence(artifact_dir: Path, *, now: datetime | None = None) -> dict[str, Any]:
    """Analyze timestamped artifacts without mutating trading or evidence state."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    rows, load_errors = load_session_verification_artifacts(artifact_dir)

    expiry_rows = [row for row in rows if row["expiry_evidence_present"]]
    queue_fill_rows = [row for row in rows if row["queue_fill_detected"]]
    stale_fill_rows = [row for row in rows if row["stale_decision_fill_detected"]]
    file_error_rows = [row for row in rows if row["file_error_count"]]
    regular_rows = [row for row in rows if row["regular_data_cycle_observed"]]
    fresh_rows = [row for row in rows if row["fresh_regular_hourly_cycle_observed"]]
    stale_hourly_rows = [row for row in rows if row["stale_hourly_rejection_observed"]]
    missing_freshness_rows = [row for row in rows if row["regular_cycle_missing_hourly_freshness"]]
    final_row = rows[-1] if rows else None
    final_queue_rows = _int_or_zero(final_row.get("queue_row_count")) if final_row else 0

    if queue_fill_rows:
        queue_status = "incident_queue_fill_detected"
    elif stale_fill_rows:
        queue_status = "incident_stale_decision_fill_detected"
    elif file_error_rows or load_errors:
        queue_status = "review_required_file_errors"
    elif expiry_rows:
        queue_status = "expiry_evidence_present"
    elif final_row and final_queue_rows and regular_rows:
        queue_status = "review_required_queue_still_present"
    elif regular_rows:
        queue_status = "no_positive_expiry_evidence"
    elif rows:
        queue_status = "waiting_for_regular_data_cycle"
    else:
        queue_status = "no_artifacts"

    if fresh_rows and stale_hourly_rows:
        freshness_status = "fresh_and_stale_rejection_evidence"
    elif fresh_rows:
        freshness_status = "fresh_regular_cycle_observed"
    elif stale_hourly_rows:
        freshness_status = "stale_rejection_evidence_only"
    elif missing_freshness_rows:
        freshness_status = "review_required_missing_freshness_metadata"
    elif regular_rows:
        freshness_status = "regular_cycle_without_freshness_evidence"
    elif rows:
        freshness_status = "waiting_for_regular_data_cycle"
    else:
        freshness_status = "no_artifacts"

    if queue_fill_rows or stale_fill_rows:
        overall_status = queue_status
    elif file_error_rows or load_errors or queue_status.startswith("review_required") or freshness_status.startswith("review_required"):
        overall_status = "review_required_evidence"
    elif expiry_rows and fresh_rows:
        overall_status = "positive_queue_and_freshness_evidence"
    elif expiry_rows:
        overall_status = "queue_expiry_evidence_waiting_for_freshness"
    elif fresh_rows:
        overall_status = "freshness_evidence_no_queue_expiry"
    elif regular_rows:
        overall_status = "regular_cycle_observed_waiting_for_evidence"
    elif rows:
        overall_status = "waiting_for_regular_data_cycle"
    else:
        overall_status = "no_artifacts"

    reasons: list[str] = []
    if queue_fill_rows:
        reasons.append("At least one artifact contains a queue-originated fill action; treat as an incident.")
    if stale_fill_rows:
        reasons.append("At least one artifact contains a current-session fill using a prior-session decision bar; treat as an incident.")
    if load_errors or file_error_rows:
        reasons.append("One or more evidence artifacts or source files could not be parsed cleanly.")
    if expiry_rows:
        reasons.append("Positive stale outside-RTH queue-expiry evidence is present.")
    elif regular_rows:
        reasons.append("No positive queue-expiry evidence is visible in the analyzed artifacts.")
    if fresh_rows:
        reasons.append("At least one artifact contains a fresh regular-session hourly decision snapshot.")
    if stale_hourly_rows:
        reasons.append("At least one artifact contains a stale-hourly rejection; inspect the per-symbol problems before judging whether the gate was correct.")
    if missing_freshness_rows:
        reasons.append("At least one regular data artifact is missing hourly freshness metadata.")
    if final_row and final_queue_rows and regular_rows:
        reasons.append("The final artifact still has parked queue rows after a regular data cycle.")
    if not rows:
        reasons.append("No timestamped verification artifacts were found.")
    if not reasons:
        reasons.append("Evidence artifacts are present but remain inconclusive.")

    stale_symbols = sorted({
        str(symbol)
        for row in stale_hourly_rows
        for symbol in row.get("hourly_stale_symbols") or []
    })
    policies = sorted({
        str(row.get("hourly_freshness_policy"))
        for row in rows
        if row.get("hourly_freshness_policy")
    })
    expected_bar_ends = sorted({
        str(row.get("hourly_expected_bar_end_at"))
        for row in rows
        if row.get("hourly_expected_bar_end_at")
    })

    public_rows = []
    for row in rows:
        public = {key: value for key, value in row.items() if not key.startswith("_")}
        public_rows.append(public)

    return {
        "generated_at_utc": moment.isoformat(),
        "artifact_dir": str(artifact_dir),
        "status": overall_status,
        "artifact_count": len(rows),
        "load_errors": load_errors,
        "assessment": {
            "queue_evidence_status": queue_status,
            "hourly_freshness_status": freshness_status,
            "queue_fill_detected": bool(queue_fill_rows),
            "stale_decision_fill_detected": bool(stale_fill_rows),
            "expiry_evidence_present": bool(expiry_rows),
            "regular_data_cycle_observed": bool(regular_rows),
            "fresh_regular_hourly_cycle_observed": bool(fresh_rows),
            "stale_hourly_rejection_observed": bool(stale_hourly_rows),
            "regular_cycle_missing_hourly_freshness": bool(missing_freshness_rows),
            "final_queue_row_count": final_queue_rows if final_row else None,
            "reasons": reasons,
        },
        "queue": {
            "first_expiry_evidence": _artifact_reference(_first(expiry_rows)),
            "first_queue_fill_incident": _artifact_reference(_first(queue_fill_rows)),
            "first_stale_decision_fill_incident": _artifact_reference(_first(stale_fill_rows)),
        },
        "hourly_freshness": {
            "policies_observed": policies,
            "expected_bar_ends_observed": expected_bar_ends,
            "fresh_artifact_count": len(fresh_rows),
            "stale_rejection_artifact_count": len(stale_hourly_rows),
            "missing_metadata_artifact_count": len(missing_freshness_rows),
            "stale_symbols_observed": stale_symbols,
            "first_fresh_evidence": _artifact_reference(_first(fresh_rows)),
            "first_stale_rejection": _artifact_reference(_first(stale_hourly_rows)),
            "first_missing_metadata": _artifact_reference(_first(missing_freshness_rows)),
        },
        "regular_data": {
            "first_regular_data_cycle": _artifact_reference(_first(regular_rows)),
            "regular_data_artifact_count": len(regular_rows),
        },
        "artifacts": public_rows,
    }


def evidence_analysis_exit_code(report: dict[str, Any]) -> int:
    status = str(report.get("status") or "")
    if status.startswith("incident_"):
        return 2
    if status.startswith("review_required"):
        return 1
    return 0
