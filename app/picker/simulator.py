"""Whole-share, fee-aware picker simulation with a hard USD cash cap."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import floor
from typing import Sequence

from app.fees import FeeSchedule, default_ibkr_us_stock_schedule, estimate_equity_order_fees

SEED_BAR_COUNT = 20


@dataclass(frozen=True)
class SimulationResult:
    strategy_final_value: float
    bh_final_value: float
    strategy_return: float
    bh_return: float
    edge: float
    round_trips: int
    orders: list[dict] = field(default_factory=list)
    fees_paid: float = 0.0
    slippage_paid: float = 0.0
    parked_profit: float = 0.0
    cash: float = 0.0
    shares: int = 0
    reasons: list[dict] = field(default_factory=list)


def _commission_fees(side: str, quantity: int, price: float, schedule: FeeSchedule) -> float:
    components = estimate_equity_order_fees(side, quantity, price, schedule)
    # Execution prices already include the shared slippage assumption.
    return max(0.0, components["total"] - components["slippage"])


def _buy_quantity(cash: float, reference_price: float, schedule: FeeSchedule) -> tuple[int, float, float]:
    buy_slippage = schedule.buy_slippage_bps if schedule.buy_slippage_bps is not None else schedule.slippage_bps
    fill_price = reference_price * (1.0 + buy_slippage / 10_000.0)
    quantity = int(floor(max(0.0, cash) / fill_price)) if fill_price > 0 else 0
    while quantity > 0:
        fee = _commission_fees("BUY", quantity, fill_price, schedule)
        if quantity * fill_price + fee <= cash + 1e-9:
            return quantity, fee, fill_price
        quantity -= 1
    return 0, 0.0, fill_price


def simulate_strategy(
    prices: Sequence[float],
    *,
    seed_closes: Sequence[float],
    buy_rise: float,
    sell_drop: float,
    budget_usd: float,
    schedule: FeeSchedule | None = None,
) -> SimulationResult:
    """Replay one symbol; require its 20 preceding RTH hourly closes."""
    fees = schedule or default_ibkr_us_stock_schedule()
    seed = [float(x) for x in seed_closes]
    values = [float(x) for x in prices]
    if len(seed) < SEED_BAR_COUNT:
        raise ValueError(f"need {SEED_BAR_COUNT} prior RTH hourly closes")
    if any(x <= 0 for x in seed + values):
        raise ValueError("simulation prices must be positive")
    budget = max(0.0, float(budget_usd))
    cash = budget
    shares = 0
    peak: float | None = None
    trough: float | None = min(seed[-SEED_BAR_COUNT:])
    parked_profit = 0.0
    fees_paid = 0.0
    slippage_paid = 0.0
    round_trips = 0
    orders: list[dict] = []
    reasons: list[dict] = []

    for index, reference_price in enumerate(values):
        if shares > 0:
            peak = max(float(peak or reference_price), reference_price)
            trigger = peak * (1.0 - float(sell_drop))
            if reference_price <= trigger:
                sell_slippage = fees.sell_slippage_bps if fees.sell_slippage_bps is not None else fees.slippage_bps
                fill_price = reference_price * (1.0 - sell_slippage / 10_000.0)
                fee = _commission_fees("SELL", shares, fill_price, fees)
                slippage = (reference_price - fill_price) * shares
                proceeds = max(0.0, shares * fill_price - fee)
                total_cash = cash + proceeds
                parked = max(0.0, total_cash - budget)
                cash = min(budget, total_cash)
                parked_profit += parked
                fees_paid += fee
                slippage_paid += slippage
                orders.append({
                    "bar_index": index,
                    "side": "SELL",
                    "quantity": shares,
                    "reference_price": reference_price,
                    "fill_price": fill_price,
                    "fees": fee,
                    "slippage": slippage,
                    "parked_profit": parked,
                    "reason": f"price fell to/below {trigger:.8f} from peak {peak:.8f}",
                })
                reasons.append({"bar_index": index, "reason": "sell_trigger_filled"})
                shares = 0
                peak = None
                trough = reference_price
                round_trips += 1
            else:
                reasons.append({"bar_index": index, "reason": "holding_above_sell_trigger"})
            continue

        trough = min(float(trough or reference_price), reference_price)
        trigger = trough * (1.0 + float(buy_rise))
        if reference_price < trigger:
            reasons.append({"bar_index": index, "reason": "waiting_for_bounce", "trigger": trigger})
            continue
        quantity, fee, fill_price = _buy_quantity(cash, reference_price, fees)
        if quantity <= 0:
            reasons.append({"bar_index": index, "reason": "cannot_afford_one_share_after_costs"})
            continue
        slippage = (fill_price - reference_price) * quantity
        cash -= quantity * fill_price + fee
        shares = quantity
        peak = reference_price
        trough = None
        fees_paid += fee
        slippage_paid += slippage
        orders.append({
            "bar_index": index,
            "side": "BUY",
            "quantity": quantity,
            "reference_price": reference_price,
            "fill_price": fill_price,
            "fees": fee,
            "slippage": slippage,
            "parked_profit": 0.0,
            "reason": f"price bounced to/above {trigger:.8f} from seeded low",
        })
        reasons.append({"bar_index": index, "reason": "buy_trigger_filled"})

    mark = values[-1] if values else (seed[-1] if seed else 0.0)
    strategy_final = cash + shares * mark + parked_profit
    bh_shares, bh_fee, bh_fill = _buy_quantity(budget, values[0], fees) if values else (0, 0.0, 0.0)
    bh_cash = max(0.0, budget - bh_shares * bh_fill - bh_fee) if values else budget
    bh_final = bh_cash + bh_shares * mark
    denom = budget if budget > 0 else 1.0
    strategy_return = strategy_final / denom - 1.0 if budget > 0 else 0.0
    bh_return = bh_final / denom - 1.0 if budget > 0 else 0.0
    return SimulationResult(
        strategy_final_value=strategy_final,
        bh_final_value=bh_final,
        strategy_return=strategy_return,
        bh_return=bh_return,
        edge=strategy_return - bh_return,
        round_trips=round_trips,
        orders=orders,
        fees_paid=fees_paid,
        slippage_paid=slippage_paid,
        parked_profit=parked_profit,
        cash=cash,
        shares=shares,
        reasons=reasons,
    )


def optimize_strategy(
    prices: Sequence[float],
    *,
    seed_closes: Sequence[float],
    budget_usd: float,
    buy_grid: Sequence[float],
    sell_grid: Sequence[float],
    schedule: FeeSchedule | None = None,
) -> tuple[float, float, float]:
    """Choose the threshold pair with the highest realistic final value."""
    best: tuple[float, float, float] | None = None
    for buy_rise in buy_grid:
        for sell_drop in sell_grid:
            result = simulate_strategy(
                prices,
                seed_closes=seed_closes,
                buy_rise=float(buy_rise),
                sell_drop=float(sell_drop),
                budget_usd=budget_usd,
                schedule=schedule,
            )
            candidate = (float(buy_rise), float(sell_drop), result.strategy_final_value)
            if best is None or candidate[2] > best[2]:
                best = candidate
    if best is None:
        raise ValueError("optimization grid is empty")
    return best
