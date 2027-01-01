"""Persisted, currency-aware requests to allocate the bot book.

The user saves an intention (for example ``600_000 CAD``). At regular-hours
execution the budget is converted once into an authoritative whole-share
target set, rather than maintaining dynamic dollar exposure.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from app.account_snapshot import convert_amount
from app.atomic import write_json_atomic
from app.live.control_plane import control_plane_lock


PENDING = "scheduled"
RUNNING = "running"
COMPLETED = "completed"
PARTIAL = "partial"
CANCELLED = "cancelled"
DEFERRED = "deferred"
SUPERSEDED = "superseded"


@dataclass
class CapitalPlan:
    amount: float
    currency: str
    status: str = PENDING
    created_at: str = ""
    id: str = ""
    result: dict[str, Any] | None = None
    note: str | None = None
    budget_usd: float | None = None
    symbols: list[str] | None = None
    target_set_id: str | None = None
    supersedes: str | None = None
    superseded_symbols: list[str] | None = None
    execution_started_at: str | None = None
    execution_heartbeat_at: str | None = None
    execution_attempt_id: str | None = None
    execution_phase: str | None = None

    def __post_init__(self) -> None:
        self.amount = max(0.0, float(self.amount))
        self.currency = str(self.currency or "USD").upper()
        if not self.created_at:
            self.created_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        if not self.id:
            self.id = uuid4().hex


def load_capital_plan(path: Path) -> CapitalPlan | None:
    if not Path(path).is_file():
        return None
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        return CapitalPlan(
            amount=float(raw["amount"]),
            currency=str(raw["currency"]),
            status=str(raw.get("status") or PENDING),
            created_at=str(raw.get("created_at") or ""),
            id=str(raw.get("id") or ""),
            result=raw.get("result") if isinstance(raw.get("result"), dict) else None,
            note=str(raw["note"]) if raw.get("note") is not None else None,
            budget_usd=(float(raw["budget_usd"]) if raw.get("budget_usd") is not None else None),
            symbols=(list(raw["symbols"]) if isinstance(raw.get("symbols"), list) else None),
            target_set_id=(str(raw["target_set_id"]) if raw.get("target_set_id") else None),
            supersedes=(str(raw["supersedes"]) if raw.get("supersedes") else None),
            superseded_symbols=(list(raw["superseded_symbols"])
                                if isinstance(raw.get("superseded_symbols"), list) else None),
            execution_started_at=(str(raw["execution_started_at"]) if raw.get("execution_started_at") else None),
            execution_heartbeat_at=(str(raw["execution_heartbeat_at"]) if raw.get("execution_heartbeat_at") else None),
            execution_attempt_id=(str(raw["execution_attempt_id"]) if raw.get("execution_attempt_id") else None),
            execution_phase=(str(raw["execution_phase"]) if raw.get("execution_phase") else None),
        )
    except (OSError, ValueError, TypeError, json.JSONDecodeError, KeyError):
        return None


def save_capital_plan(path: Path, plan: CapitalPlan) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, asdict(plan), backup=True)


def schedule_capital_plan(path: Path, *, amount: float, currency: str) -> CapitalPlan:
    with control_plane_lock(path):
        plan = CapitalPlan(amount=amount, currency=currency, status=PENDING)
        save_capital_plan(path, plan)
        return plan


def reconcile_capital_plan_symbols(path: Path, symbols: list[str]) -> tuple[CapitalPlan | None, CapitalPlan | None]:
    """Rebind an active confirmed budget plan to the newly applied picker list.

    Returns (superseded plan snapshot, replacement plan). Completed/cancelled
    plans and plans already bound to the same ordered list are left untouched.
    The read/check/rebind sequence shares the account control-plane lock so it
    cannot overwrite a concurrent cancel or execution transition.
    """
    with control_plane_lock(path):
        current = load_capital_plan(path)
        target = list(dict.fromkeys(str(symbol).upper() for symbol in symbols))
        if current is None or current.status not in {PENDING, PARTIAL, DEFERRED}:
            return None, current
        old_symbols = list(current.symbols or [])
        if old_symbols and [str(s).upper() for s in old_symbols] == target:
            return None, current

        old_id = current.id
        current.status = SUPERSEDED
        current.note = f"Superseded after picker apply; prior symbols={old_symbols}; target symbols={target}"
        save_capital_plan(path, current)

        replacement = CapitalPlan(
            amount=current.amount,
            currency=current.currency,
            status=PENDING,
            symbols=target,
            supersedes=old_id,
            superseded_symbols=old_symbols,
            note=f"Rebound from capital plan {old_id} after picker apply",
        )
        save_capital_plan(path, replacement)
        return current, replacement


def _parse_utc(value: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def mark_capital_plan_execution_started(plan: CapitalPlan, *, now: datetime | None = None) -> None:
    """Stamp one execution attempt before any broker/order work."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    stamp = moment.astimezone(timezone.utc).isoformat()
    plan.execution_started_at = stamp
    plan.execution_heartbeat_at = stamp
    plan.execution_attempt_id = uuid4().hex
    plan.execution_phase = "starting"


def touch_capital_plan_execution(plan: CapitalPlan, phase: str, *, now: datetime | None = None) -> None:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    plan.execution_heartbeat_at = moment.astimezone(timezone.utc).isoformat()
    plan.execution_phase = str(phase)


def _capital_order_events_after(
    audit_path: Path,
    *,
    since: datetime | None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Return recorded capital-execution order events after one attempt start."""
    path = Path(audit_path)
    if not path.exists():
        return [], None
    events: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return [], f"audit_unreadable:{exc}"
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if str(row.get("event_type") or "") not in {"order_submitted", "fill", "partial", "cancel", "order_failed"}:
            continue
        if str(row.get("cause") or "") not in {"capital_plan_execution", "capital_plan_retry"}:
            continue
        stamp = _parse_utc(row.get("ts"))
        if since is not None and stamp is not None and stamp < since:
            continue
        events.append(row)
    return events, None


def recover_interrupted_capital_plan(
    path: Path,
    audit_path: Path,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Quarantine a stale ``running`` plan for explicit operator review.

    The worker is a single oneshot process. Therefore a plan already marked
    ``running`` at the start of a new worker invocation means the prior attempt
    did not reach its terminal Python handler (power loss, SIGKILL, or an
    overlapping/manual invocation). Recovery never retries automatically.
    """
    plan = load_capital_plan(path)
    if plan is None or plan.status != RUNNING:
        return None
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    recovered_at = moment.astimezone(timezone.utc).isoformat()
    started = _parse_utc(plan.execution_started_at) or _parse_utc(plan.created_at)
    events, audit_error = _capital_order_events_after(audit_path, since=started)
    order_ids = [
        str((row.get("payload") or {}).get("order_id"))
        for row in events
        if isinstance(row.get("payload"), dict) and (row.get("payload") or {}).get("order_id") is not None
    ]
    phase = str(plan.execution_phase or "")
    if audit_error:
        classification = "unknown_audit_unreadable"
    elif events:
        classification = "submitted_order_evidence"
    elif phase in {"starting", "preflight"}:
        classification = "never_started"
    elif phase == "execution_in_progress":
        classification = "unknown_no_recorded_order_evidence"
    else:
        classification = "unknown_legacy_running"

    if classification == "never_started":
        detail = "The interrupted attempt stopped before the order-execution phase; no order audit events were recorded."
    elif classification == "submitted_order_evidence":
        detail = "Order audit events exist for the interrupted attempt; broker outcome may be partial or unknown."
    elif classification == "unknown_no_recorded_order_evidence":
        detail = "The attempt reached the order-execution phase but has no recorded order events; a broker order may or may not have reached IBKR before the crash."
    else:
        detail = "The interrupted attempt lacks reliable phase/audit metadata; broker outcome is unknown."

    recovery = {
        "recovered_at_utc": recovered_at,
        "execution_started_at": plan.execution_started_at,
        "execution_heartbeat_at": plan.execution_heartbeat_at,
        "execution_attempt_id": plan.execution_attempt_id,
        "execution_phase": phase or None,
        "classification": classification,
        "detail": detail,
        "recorded_order_event_count": len(events),
        "recorded_order_ids": order_ids,
        "audit_error": audit_error,
        "review_required": True,
    }
    summary = {
        "status": DEFERRED,
        "error": "capital_plan_execution_interrupted",
        "allocation_id": plan.id,
        "allocation_amount": plan.amount,
        "allocation_currency": plan.currency,
        "execution_cause": "capital_plan_recovery",
        "recovery": recovery,
        "budget_usd": plan.budget_usd,
    }
    plan.status = DEFERRED
    plan.result = summary
    plan.note = (
        "Interrupted allocation requires operator review before retry: "
        f"{classification}. {detail}"
    )
    plan.execution_phase = "recovery_review_required"
    save_capital_plan(path, plan)
    return {"plan": plan, "summary": summary, "recovery": recovery}


def cancel_capital_plan(path: Path) -> CapitalPlan | None:
    with control_plane_lock(path):
        plan = load_capital_plan(path)
        if plan is None or plan.status not in {PENDING, PARTIAL, DEFERRED}:
            return plan
        prior_status = str(plan.status)
        plan.status = CANCELLED
        if prior_status == DEFERRED:
            plan.note = "Cancelled by user after deferred review; allocation will not retry."
        elif prior_status == PARTIAL:
            plan.note = "Cancelled by user while allocation completion was waiting; no further allocation retry will occur."
        else:
            plan.note = "Cancelled by user before execution"
        save_capital_plan(path, plan)
        return plan


def plan_budget_usd(plan: CapitalPlan, *, fx_rates: Mapping[str, float] | None, account_currency: str) -> float:
    """Convert a chosen target to USD for US-equity sizing; fail closed on FX."""
    amount = convert_amount(
        plan.amount,
        from_currency=plan.currency,
        to_currency="USD",
        fx_rates=fx_rates,
        account_currency=account_currency,
    )
    if plan.currency != "USD" and amount <= 0:
        raise ValueError(f"Cannot convert {plan.currency} allocation to USD with current IBKR FX")
    return float(amount)
