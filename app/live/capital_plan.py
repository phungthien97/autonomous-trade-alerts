"""Persisted, currency-aware requests to equalize the bot allocation.

The user saves an intention (for example ``600_000 CAD``), never a stale list
of share quantities.  The worker converts and re-plans only when it is ready
to trade during regular US hours.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from app.account_snapshot import convert_amount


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
    sell_targets: dict[str, float] | None = None
    supersedes: str | None = None
    superseded_symbols: list[str] | None = None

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
            sell_targets=(dict(raw["sell_targets"]) if isinstance(raw.get("sell_targets"), dict) else None),
            supersedes=(str(raw["supersedes"]) if raw.get("supersedes") else None),
            superseded_symbols=(list(raw["superseded_symbols"])
                                if isinstance(raw.get("superseded_symbols"), list) else None),
        )
    except (OSError, ValueError, TypeError, json.JSONDecodeError, KeyError):
        return None


def save_capital_plan(path: Path, plan: CapitalPlan) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(asdict(plan), indent=2), encoding="utf-8")
    tmp.replace(path)


def schedule_capital_plan(path: Path, *, amount: float, currency: str) -> CapitalPlan:
    plan = CapitalPlan(amount=amount, currency=currency, status=PENDING)
    save_capital_plan(path, plan)
    return plan


def reconcile_capital_plan_symbols(path: Path, symbols: list[str]) -> tuple[CapitalPlan | None, CapitalPlan | None]:
    """Rebind an active confirmed budget plan to the newly applied picker list.

    Returns (superseded plan snapshot, replacement plan). Completed/cancelled
    plans and plans already bound to the same ordered list are left untouched.
    """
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


def cancel_capital_plan(path: Path) -> CapitalPlan | None:
    plan = load_capital_plan(path)
    if plan is None or plan.status not in {PENDING, PARTIAL, DEFERRED}:
        return plan
    plan.status = CANCELLED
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
