"""Six-month candidate gates and deterministic selection rules."""

from __future__ import annotations

from dataclasses import dataclass
from math import prod
from typing import Mapping, Sequence

from app.fees import FeeSchedule, default_ibkr_us_stock_schedule, estimate_equity_order_fees
from app.picker.bars import MonthlyWindowCloses
from app.picker.rank_symbol import rank_one_symbol
from app.picker.sizing import allocate_priority_sleeves


@dataclass(frozen=True)
class SixMonthCandidate:
    symbol: str
    skipped: bool
    reason: str = ""
    buy_rise: float | None = None
    sell_drop: float | None = None
    monthly_returns: tuple[float, ...] = ()
    profitable_months: int = 0
    compounded_return: float | None = None
    latest_return: float | None = None
    latest_bh_return: float | None = None
    market_cap: float | None = None
    monthly_results: tuple[dict, ...] = ()

    def as_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "skipped": self.skipped,
            "reason": self.reason,
            "monthly_returns": list(self.monthly_returns),
            "profitable_months": self.profitable_months,
            "compounded_return": self.compounded_return,
            "latest_return": self.latest_return,
            "latest_bh_return": self.latest_bh_return,
            "buy_rise": self.buy_rise,
            "sell_drop": self.sell_drop,
            "market_cap": self.market_cap,
            "monthly_results": list(self.monthly_results),
        }


def can_buy_one_share_after_costs(
    price: float,
    budget: float,
    schedule: FeeSchedule | None = None,
) -> bool:
    """Check one share against the same adverse slippage and fees as simulation."""
    fees = schedule or default_ibkr_us_stock_schedule()
    buy_slippage = fees.buy_slippage_bps if fees.buy_slippage_bps is not None else fees.slippage_bps
    px = float(price) * (1.0 + buy_slippage / 10_000.0)
    if px <= 0 or float(budget) < px:
        return False
    cost = estimate_equity_order_fees("BUY", 1, px, fees)["total"]
    # The fee estimator includes slippage; price above already includes it.
    commission = max(0.0, cost - estimate_equity_order_fees("BUY", 1, px, fees)["slippage"])
    return px + commission <= float(budget) + 1e-9


def rank_six_month_candidate(
    symbol: str,
    monthly: Sequence[MonthlyWindowCloses],
    *,
    candidate_budget: float,
    latest_price: float,
) -> SixMonthCandidate:
    """Optimize and score each month independently, then apply agreed gates."""
    if len(monthly) != 6:
        return SixMonthCandidate(symbol, True, f"needs_six_months:got_{len(monthly)}")
    if not can_buy_one_share_after_costs(latest_price, candidate_budget):
        return SixMonthCandidate(symbol, True, "cannot_afford_one_share_after_costs")
    results = []
    for window in monthly:
        result = rank_one_symbol(
            window.opt_closes,
            window.score_closes,
            initial_cash=candidate_budget,
            opt_seed_closes=window.opt_seed_closes,
            score_seed_closes=window.score_seed_closes,
        )
        row = result.as_dict()
        row["month"] = window.month
        results.append(row)
        if result.skipped:
            return SixMonthCandidate(
                symbol, True, f"{window.month}:{result.reason}", monthly_results=tuple(results)
            )
    returns = tuple(float(row["strategy_return"]) for row in results)
    profitable = sum(value > 0 for value in returns)
    compounded = prod(1.0 + value for value in returns) - 1.0
    latest = returns[-1]
    common = dict(
        symbol=symbol,
        monthly_returns=returns,
        profitable_months=profitable,
        compounded_return=compounded,
        latest_return=latest,
        latest_bh_return=float(results[-1]["bh_return"]),
        buy_rise=float(results[-1]["buy_rise"]),
        sell_drop=float(results[-1]["sell_drop"]),
        monthly_results=tuple(results),
    )
    if profitable < 4:
        return SixMonthCandidate(skipped=True, reason="fewer_than_four_profitable_months", **common)
    if compounded <= 0:
        return SixMonthCandidate(skipped=True, reason="non_positive_compounded_return", **common)
    if latest <= 0:
        return SixMonthCandidate(skipped=True, reason="latest_month_not_positive", **common)
    return SixMonthCandidate(skipped=False, **common)


def rank_candidates(
    candidates: Sequence[SixMonthCandidate],
    *,
    market_caps: Mapping[str, float] | None = None,
) -> list[SixMonthCandidate]:
    """Sort passing candidates by return, profitable months, cap, then ticker."""
    caps = market_caps or {}
    rows = [c for c in candidates if not c.skipped]
    rows = [
        SixMonthCandidate(**{**c.__dict__, "market_cap": caps.get(c.symbol, c.market_cap)})
        for c in rows
    ]
    # Cap matters only when both leading measures tie exactly. Unknown cap falls
    # back to the explicitly agreed alphabetical order.
    groups: dict[tuple[float | None, int], list[SixMonthCandidate]] = {}
    for row in rows:
        groups.setdefault((row.compounded_return, row.profitable_months), []).append(row)
    out: list[SixMonthCandidate] = []
    for key in sorted(groups, key=lambda item: (-(item[0] or 0.0), -item[1])):
        group = groups[key]
        if all(c.market_cap is not None for c in group):
            group.sort(key=lambda c: (-float(c.market_cap), c.symbol))
        else:
            group.sort(key=lambda c: c.symbol)
        out.extend(group)
    return out


def select_six_month(
    candidates: Sequence[SixMonthCandidate],
    *,
    prices: Mapping[str, float],
    total_cash: float,
    max_n: int = 5,
    market_caps: Mapping[str, float] | None = None,
) -> list[tuple[SixMonthCandidate, float, float, int]]:
    """Choose ranked names and allocate full budget in priority order."""
    ranked = rank_candidates(candidates, market_caps=market_caps)
    allocations = allocate_priority_sleeves(
        [c.symbol for c in ranked], prices, total_cash, max_n=max_n
    )
    by_symbol = {c.symbol: c for c in ranked}
    return [
        (by_symbol[a.symbol], a.cash, a.price, a.shares)
        for a in allocations
    ]
