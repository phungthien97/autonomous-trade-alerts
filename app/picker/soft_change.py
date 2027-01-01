"""Pure comparison of a saved picker list with its next ordered list."""

from __future__ import annotations

from dataclasses import dataclass
from math import floor
from typing import Sequence

from app.fees import FeeSchedule, default_ibkr_us_stock_schedule, estimate_equity_order_fees


@dataclass(frozen=True)
class SoftChangePlan:
    prior: list[str]
    target: list[str]
    kept: list[str]
    added: list[str]
    removed: list[str]
    priority_changed: bool
    budget_changed: bool

    @property
    def list_changed(self) -> bool:
        return self.prior != self.target

    @property
    def requires_rebalance(self) -> bool:
        return self.list_changed or self.budget_changed

    @property
    def settings_only(self) -> bool:
        return not self.requires_rebalance


@dataclass(frozen=True)
class BaseSharePlan:
    base_shares: dict[str, int]
    required_sell_shares: dict[str, float]
    topup_shares: dict[str, int]


def plan_base_shares(
    symbols: Sequence[str],
    positions: dict[str, float],
    prices: dict[str, float],
    budget_usd: float,
    *,
    exit_only_symbols: Sequence[str] = (),
    entry_pending_symbols: Sequence[str] = (),
    exit_only_invested_usd: float = 0.0,
    fee_schedule: FeeSchedule | None = None,
) -> BaseSharePlan:
    """Build equal whole-share base targets; shared leftover stays unassigned."""
    ordered = list(dict.fromkeys(str(s).strip().upper() for s in symbols if str(s).strip()))
    exit_only = {str(s).strip().upper() for s in exit_only_symbols}
    entry_pending = {str(s).strip().upper() for s in entry_pending_symbols}
    active = [symbol for symbol in ordered if symbol not in exit_only]
    deployable = max(0.0, float(budget_usd) - max(0.0, float(exit_only_invested_usd)))
    slot = deployable / len(active) if active else 0.0
    targets: dict[str, int] = {}
    sells: dict[str, float] = {}
    topups: dict[str, int] = {}
    fees = fee_schedule or default_ibkr_us_stock_schedule()
    for symbol in ordered:
        held = max(0.0, float(positions.get(symbol, positions.get(symbol.lower(), 0.0)) or 0.0))
        if symbol in exit_only:
            if held > 1e-9:
                sells[symbol] = held
            continue
        try:
            price = float(prices.get(symbol, prices.get(symbol.lower(), 0.0)) or 0.0)
        except (TypeError, ValueError):
            price = 0.0
        if price <= 0 and slot > 1e-9:
            continue
        base = int(floor(slot / price + 1e-12)) if price > 0 else 0
        while (
            base > 0
            and base * price + estimate_equity_order_fees("BUY", base, price, fees)["total"]
            > slot + 1e-9
        ):
            base -= 1
        targets[symbol] = base
        if symbol in entry_pending:
            continue
        whole_held = int(floor(held + 1e-9))
        if whole_held > base:
            sells[symbol] = float(whole_held - base)
        elif whole_held < base:
            topups[symbol] = base - whole_held
    return BaseSharePlan(targets, sells, topups)


def plan_soft_change(
    prior_symbols: Sequence[str],
    target_symbols: Sequence[str],
    *,
    budget_changed: bool = False,
) -> SoftChangePlan:
    """Compare ordered active lists; callers supply only this account's state."""
    prior = list(dict.fromkeys(str(s).strip().upper() for s in prior_symbols if str(s).strip()))
    target = list(dict.fromkeys(str(s).strip().upper() for s in target_symbols if str(s).strip()))
    prior_set = set(prior)
    target_set = set(target)
    kept = [symbol for symbol in target if symbol in prior_set]
    added = [symbol for symbol in target if symbol not in prior_set]
    removed = [symbol for symbol in prior if symbol not in target_set]
    prior_kept_order = [symbol for symbol in prior if symbol in target_set]
    priority_changed = prior_kept_order != kept
    return SoftChangePlan(
        prior=prior,
        target=target,
        kept=kept,
        added=added,
        removed=removed,
        priority_changed=priority_changed,
        budget_changed=bool(budget_changed),
    )
