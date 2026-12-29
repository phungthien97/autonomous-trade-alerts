"""Optimize thresholds on one window; score after-fee edge on another."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Sequence

from app.picker.score import score_symbol_series
from app.picker.simulator import SEED_BAR_COUNT, optimize_strategy
from app.strategy import DEFAULT_BUY_GRID, DEFAULT_SELL_GRID

MIN_BARS = 2


@dataclass(frozen=True)
class SymbolRankResult:
    skipped: bool
    reason: str = ""
    buy_rise: float | None = None
    sell_drop: float | None = None
    edge: float | None = None
    strategy_return: float | None = None
    bh_return: float | None = None
    strategy_final_value: float | None = None
    bh_final_value: float | None = None
    round_trips: int | None = None
    orders: list[dict] | None = None
    fees_paid: float | None = None
    slippage_paid: float | None = None
    parked_profit: float | None = None
    final_cash: float | None = None
    final_shares: int | None = None
    reasons: list[dict] | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def rank_one_symbol(
    opt_closes: Sequence[float],
    score_closes: Sequence[float],
    initial_cash: float = 1000.0,
    *,
    opt_seed_closes: Sequence[float] | None = None,
    score_seed_closes: Sequence[float] | None = None,
) -> SymbolRankResult:
    """Optimize on ``opt_closes``, score after-fee edge on ``score_closes``."""
    opt = [float(x) for x in opt_closes]
    score = [float(x) for x in score_closes]
    # Compatibility for direct callers of the old API. Production data loading
    # supplies and validates actual prior bars for both periods.
    opt_seed = (
        list(opt_seed_closes)
        if opt_seed_closes is not None
        else ([opt[0]] * SEED_BAR_COUNT if opt else [])
    )
    score_seed = (
        list(score_seed_closes)
        if score_seed_closes is not None
        else ([score[0]] * SEED_BAR_COUNT if score else [])
    )
    if len(opt) < MIN_BARS:
        return SymbolRankResult(skipped=True, reason="opt_window_too_short")
    if len(score) < MIN_BARS:
        return SymbolRankResult(skipped=True, reason="score_window_too_short")
    if len(opt_seed) < SEED_BAR_COUNT:
        return SymbolRankResult(skipped=True, reason="opt_seed_too_short")
    if len(score_seed) < SEED_BAR_COUNT:
        return SymbolRankResult(skipped=True, reason="score_seed_too_short")

    try:
        buy_rise, sell_drop, _ = optimize_strategy(
            opt,
            seed_closes=opt_seed,
            budget_usd=float(initial_cash),
            buy_grid=DEFAULT_BUY_GRID,
            sell_grid=DEFAULT_SELL_GRID,
        )
        scored = score_symbol_series(
            score,
            buy_rise=float(buy_rise),
            sell_drop=float(sell_drop),
            initial_cash=float(initial_cash),
            seed_closes=score_seed,
        )
    except Exception as exc:  # noqa: BLE001 — surface as skipped for batch ranking
        return SymbolRankResult(skipped=True, reason=f"rank_error:{type(exc).__name__}")

    return SymbolRankResult(
        skipped=False,
        buy_rise=float(buy_rise),
        sell_drop=float(sell_drop),
        edge=float(scored.edge),
        strategy_return=float(scored.strategy_return),
        bh_return=float(scored.bh_return),
        strategy_final_value=float(scored.strategy_final_value),
        bh_final_value=float(scored.bh_final_value),
        round_trips=int(scored.round_trips),
        orders=list(scored.orders),
        fees_paid=float(scored.fees_paid),
        slippage_paid=float(scored.slippage_paid),
        parked_profit=float(scored.parked_profit),
        final_cash=float(scored.cash),
        final_shares=int(scored.shares),
        reasons=list(scored.reasons),
    )
