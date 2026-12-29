"""Compatibility scoring API backed by the realistic picker simulator."""

from __future__ import annotations

from typing import Sequence

from app.fees import FeeSchedule
from app.picker.simulator import SimulationResult, simulate_strategy

SymbolScore = SimulationResult


def score_symbol_series(
    closes: Sequence[float],
    buy_rise: float,
    sell_drop: float,
    initial_cash: float = 1000.0,
    schedule: FeeSchedule | None = None,
    *,
    seed_closes: Sequence[float] | None = None,
) -> SymbolScore:
    """Score after fees/slippage with whole shares and the USD budget cap.

    Calls that predate seeded bars use a repeated first close as a compatibility
    seed. The production ranking path always passes the 20 real prior RTH bars.
    """
    prices = [float(value) for value in closes]
    if not prices:
        value = max(0.0, float(initial_cash))
        return SimulationResult(value, value, 0.0, 0.0, 0.0, 0, cash=value)
    seed = list(seed_closes) if seed_closes is not None else [prices[0]] * 20
    return simulate_strategy(
        prices,
        seed_closes=seed,
        buy_rise=buy_rise,
        sell_drop=sell_drop,
        budget_usd=initial_cash,
        schedule=schedule,
    )
