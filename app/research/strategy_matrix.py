"""Offline strategy-variant matrix for item-7 research.

The runner evaluates whole-share, fee-aware variants on the same regular-hours
hourly bars. It is a research harness, not live-trading code. The default
sizing model treats each symbol as an independent equal-dollar sleeve; this is
an approximation of the live fixed-target system and is documented in output.
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

from app.atomic import write_text_atomic
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from app.data import download_daily_actions, download_half_hourly, download_hourly
from app.fees import FeeSchedule, default_ibkr_us_stock_schedule, ibkr_us_stock_schedule
from app.live.config import load_live_config
from app.live.session import trading_seconds_between
from app.picker.simulator import SEED_BAR_COUNT, _buy_quantity, _commission_fees
from app.picker.windows import is_regular_hours_hourly_timestamp

ET = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class StrategyVariant:
    name: str
    buy_rise: float | None = None
    sell_drop: float | None = None
    use_symbol_settings: bool = False
    entry_start_minutes_after_open: int = 0
    entry_confirmations: int = 1
    min_holding_bars: int = 0
    cooldown_bars_after_sell: int = 0
    hard_stop_from_entry: float | None = None
    breakeven_stop_after_gain: float | None = None


DEFAULT_VARIANTS = (
    StrategyVariant("current_symbol_settings", use_symbol_settings=True),
    StrategyVariant("uniform_1_2", buy_rise=0.01, sell_drop=0.02),
    StrategyVariant("uniform_2_3", buy_rise=0.02, sell_drop=0.03),
    StrategyVariant("uniform_3_5", buy_rise=0.03, sell_drop=0.05),
    StrategyVariant("uniform_5_5", buy_rise=0.05, sell_drop=0.05),
    StrategyVariant("uniform_3_5_open30", buy_rise=0.03, sell_drop=0.05, entry_start_minutes_after_open=30),
    StrategyVariant("uniform_3_5_open60", buy_rise=0.03, sell_drop=0.05, entry_start_minutes_after_open=60),
    StrategyVariant("uniform_3_5_confirm2", buy_rise=0.03, sell_drop=0.05, entry_confirmations=2),
    StrategyVariant("uniform_3_5_open30_confirm2", buy_rise=0.03, sell_drop=0.05, entry_start_minutes_after_open=30, entry_confirmations=2),
    StrategyVariant("current_settings_open30", use_symbol_settings=True, entry_start_minutes_after_open=30),
)


@dataclass(frozen=True)
class SymbolBars:
    timestamps: list[datetime]
    closes: list[float]
    seed_closes: list[float]
    dividends_by_date: Mapping[date, float] = field(default_factory=dict)
    splits_by_date: Mapping[date, float] = field(default_factory=dict)
    corporate_actions_enabled: bool = False
    opens: list[float] | None = None
    open_timestamps: list[datetime] | None = None
    estimated_shortened_session_dates: list[date] = field(default_factory=list)
    skipped_shortened_session_dates: list[date] = field(default_factory=list)
    highs: list[float] | None = None
    lows: list[float] | None = None
    bar_alignment: str = "yahoo_hourly"
    live_alignment_incomplete_bar_count: int = 0
    live_alignment_missing_component_count: int = 0
    live_alignment_unexpected_component_count: int = 0


@dataclass
class ControlledSimulationResult:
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
    zero_quantity_signals: int = 0
    rapid_whipsaw_loss_count: int = 0
    large_cycle_loss_count: int = 0
    closed_roundtrip_pnls: list[float] = field(default_factory=list)
    closed_roundtrip_hours: list[float] = field(default_factory=list)
    bars_held: int = 0
    bars_total: int = 0
    dividends_received: float = 0.0
    bh_dividends_received: float = 0.0
    max_drawdown: float = 0.0
    bh_max_drawdown: float = 0.0
    equity_curve: list[float] = field(default_factory=list)
    bh_equity_curve: list[float] = field(default_factory=list)
    intrabar_hard_stop_exit_count: int = 0
    intrabar_hard_stop_close_confirmed_exit_count: int = 0
    intrabar_hard_stop_intraday_recovery_exit_count: int = 0
    intrabar_hard_stop_gap_through_exit_count: int = 0
    unfilled_orders: list[dict] = field(default_factory=list)

    @property
    def time_in_market_pct(self) -> float:
        return self.bars_held / self.bars_total if self.bars_total else 0.0


def _max_drawdown(equity_curve: Sequence[float]) -> float:
    peak = 0.0
    worst = 0.0
    for equity in equity_curve:
        value = float(equity)
        peak = max(peak, value)
        if peak > 0:
            worst = max(worst, 1.0 - value / peak)
    return worst


def _bar_local_date(ts: datetime) -> date:
    return ts.astimezone(ET).date() if isinstance(ts, datetime) and ts.tzinfo else ts.date()


def _strategy_equity_curve(
    timestamps: Sequence[datetime],
    prices: Sequence[float],
    *,
    budget_usd: float,
    orders: Sequence[Mapping[str, Any]],
    dividends_by_date: Mapping[date, float] | None = None,
) -> list[float]:
    """Post-transaction close equity curve reconstructed from orders plus dividends."""
    orders_by_index: dict[int, list[Mapping[str, Any]]] = {}
    for order in orders:
        try:
            index = int(order.get("bar_index"))
        except (TypeError, ValueError):
            continue
        orders_by_index.setdefault(index, []).append(order)
    cash = float(budget_usd)
    shares = 0.0
    parked = 0.0
    curve: list[float] = []
    dividends = dividends_by_date or {}
    credited_dividends: set[date] = set()
    for index, (ts, raw_price) in enumerate(zip(timestamps, prices, strict=True)):
        day = _bar_local_date(ts)
        dividend = float(dividends.get(day, 0.0))
        if dividend and day not in credited_dividends:
            cash += shares * dividend
            credited_dividends.add(day)
        for order in orders_by_index.get(index, []):
            quantity = float(order.get("quantity") or 0.0)
            fill_price = float(order.get("fill_price") or 0.0)
            fee = float(order.get("fees") or 0.0)
            if order.get("side") == "BUY":
                cash -= quantity * fill_price + fee
                shares += quantity
            elif order.get("side") == "SELL":
                cash += quantity * fill_price - fee
                excess_cash = max(0.0, cash - float(budget_usd))
                cash -= excess_cash
                parked += excess_cash
                shares = max(0.0, shares - quantity)
        curve.append(cash + shares * float(raw_price) + parked)
    return curve


def _forward_aligned_curve(
    timestamps: Sequence[datetime],
    equity_curve: Sequence[float],
    all_timestamps: Sequence[datetime],
    *,
    initial_value: float,
) -> list[float]:
    """Align one sleeve curve on a union calendar by forward-filling equity."""
    by_timestamp = dict(zip(timestamps, equity_curve, strict=True))
    last = float(initial_value)
    aligned: list[float] = []
    for ts in all_timestamps:
        if ts in by_timestamp:
            last = float(by_timestamp[ts])
        aligned.append(last)
    return aligned


def _minutes_after_open(ts: datetime) -> float | None:
    if not isinstance(ts, datetime):
        return None
    local = ts.astimezone(ET) if ts.tzinfo else ts.replace(tzinfo=ET)
    open_at = local.replace(hour=9, minute=30, second=0, microsecond=0)
    return (local - open_at).total_seconds() / 60.0


def _trading_duration_hours(start: object, end: object) -> float | None:
    """Regular-session trading hours between two execution timestamps.

    This matches the live round-trip report's rapid-whipsaw accounting rather
    than counting overnight/weekend wall-clock time as time in market.
    """
    if not isinstance(start, datetime) or not isinstance(end, datetime):
        return None
    seconds = trading_seconds_between(start, end)
    return seconds / 3600.0 if seconds is not None else None


def _modeled_session_duration_hours(
    start: object,
    end: object,
    timestamps: Sequence[datetime],
    open_timestamps: Sequence[datetime] | None,
) -> float | None:
    """Time in market measured from the actual bars available to the model.

    Entry and exit times are bar-close decision times in the primary model and
    bar-open execution times in the recursive model. In both cases, overlap
    with the inferred session intervals gives the intended exposure time. This naturally
    excludes overnight/holiday time, preserves shortened-session end times, and
    does not treat a missing intermediate bar as market closure. The inference
    still depends on the first/last available bars being present.
    """
    if not isinstance(start, datetime) or not isinstance(end, datetime):
        return None
    if open_timestamps is None or len(open_timestamps) != len(timestamps):
        return None
    sessions: dict[date, list[tuple[datetime, datetime]]] = {}
    for open_ts, end_ts in zip(open_timestamps, timestamps, strict=True):
        if not isinstance(open_ts, datetime) or not isinstance(end_ts, datetime):
            return None
        sessions.setdefault(_bar_local_date(end_ts), []).append((open_ts, end_ts))
    total = 0.0
    try:
        for rows in sessions.values():
            session_start = min(row[0] for row in rows)
            session_end = max(row[1] for row in rows)
            overlap_start = max(start, session_start)
            overlap_end = min(end, session_end)
            if overlap_start < overlap_end:
                total += (overlap_end - overlap_start).total_seconds()
    except TypeError:
        return None
    return total / 3600.0


def _simulation_duration_hours(
    start: object,
    end: object,
    timestamps: Sequence[datetime],
    open_timestamps: Sequence[datetime] | None,
) -> float | None:
    measured = _modeled_session_duration_hours(start, end, timestamps, open_timestamps)
    if measured is not None:
        return measured
    return _trading_duration_hours(start, end)


def estimate_next_open_execution_cost(
    closes: Sequence[float],
    opens: Sequence[float] | None,
    orders: Sequence[Mapping[str, Any]],
    *,
    budget_usd: float,
) -> dict[str, float | int | None]:
    """First-order estimate of moving same-close fills to the next bar open.

    This does not recursively resimulate state or signals. It values each
    logged order at the next hourly open and reports signed market movement
    cost: positive means adverse, negative means favorable.
    """
    if opens is None:
        return {
            "next_open_order_count": 0,
            "next_open_missing_count": 0,
            "next_open_net_market_cost": 0.0,
            "next_open_adverse_market_cost": 0.0,
            "next_open_favorable_market_offset": 0.0,
            "estimated_next_open_return_delta": None,
        }
    net_cost = 0.0
    adverse_cost = 0.0
    favorable_offset = 0.0
    counted = 0
    missing = 0
    for order in orders:
        try:
            index = int(order.get("bar_index"))
            quantity = float(order.get("quantity") or 0.0)
        except (TypeError, ValueError):
            missing += 1
            continue
        if index < 0 or index + 1 >= len(closes) or index + 1 >= len(opens) or quantity <= 0:
            missing += 1
            continue
        close_price = float(closes[index])
        next_open = float(opens[index + 1])
        if order.get("side") == "BUY":
            signed_cost = (next_open - close_price) * quantity
        elif order.get("side") == "SELL":
            signed_cost = (close_price - next_open) * quantity
        else:
            missing += 1
            continue
        counted += 1
        net_cost += signed_cost
        if signed_cost >= 0:
            adverse_cost += signed_cost
        else:
            favorable_offset += -signed_cost
    budget = float(budget_usd)
    return {
        "next_open_order_count": counted,
        "next_open_missing_count": missing,
        "next_open_net_market_cost": net_cost,
        "next_open_adverse_market_cost": adverse_cost,
        "next_open_favorable_market_offset": favorable_offset,
        "estimated_next_open_return_delta": -net_cost / budget if budget > 0 else None,
    }


def simulate_controlled_strategy(
    timestamps: Sequence[datetime],
    prices: Sequence[float],
    *,
    seed_closes: Sequence[float],
    buy_rise: float,
    sell_drop: float,
    budget_usd: float,
    schedule: FeeSchedule | None = None,
    entry_start_minutes_after_open: int = 0,
    entry_confirmations: int = 1,
    min_holding_bars: int = 0,
    cooldown_bars_after_sell: int = 0,
    hard_stop_from_entry: float | None = None,
    breakeven_stop_after_gain: float | None = None,
    dividends_by_date: Mapping[date, float] | None = None,
    bar_open_timestamps: Sequence[datetime] | None = None,
) -> ControlledSimulationResult:
    """Replay one symbol with optional entry timing/confirmation/cooldown controls."""
    fees = schedule or default_ibkr_us_stock_schedule()
    seed = [float(x) for x in seed_closes]
    values = [float(x) for x in prices]
    if len(seed) < SEED_BAR_COUNT:
        raise ValueError(f"need {SEED_BAR_COUNT} prior RTH hourly closes")
    if len(timestamps) != len(values):
        raise ValueError("timestamps and prices must have the same length")
    if bar_open_timestamps is not None and len(bar_open_timestamps) != len(values):
        raise ValueError("bar open timestamps and prices must have the same length")
    if any(x <= 0 for x in seed + values):
        raise ValueError("simulation prices must be positive")
    if entry_confirmations < 1:
        raise ValueError("entry_confirmations must be >= 1")
    if hard_stop_from_entry is not None and not 0 <= float(hard_stop_from_entry) < 1:
        raise ValueError("hard_stop_from_entry must be in [0, 1)")
    if breakeven_stop_after_gain is not None and not 0 <= float(breakeven_stop_after_gain) < 1:
        raise ValueError("breakeven_stop_after_gain must be in [0, 1)")

    budget = max(0.0, float(budget_usd))
    cash = budget
    shares = 0
    peak: float | None = None
    trough: float | None = min(seed[-SEED_BAR_COUNT:])
    parked_profit = 0.0
    fees_paid = 0.0
    slippage_paid = 0.0
    dividends_received = 0.0
    round_trips = 0
    zero_quantity_signals = 0
    orders: list[dict] = []
    closed_pnls: list[float] = []
    closed_hours: list[float] = []
    rapid_whipsaws = 0
    large_losses = 0
    bars_held = 0
    confirmation_count = 0
    entry_bar_index: int | None = None
    entry_timestamp: datetime | None = None
    entry_cost_basis = 0.0
    entry_fill_price: float | None = None
    last_sell_bar_index: int | None = None

    dividends = dividends_by_date or {}
    credited_dividends: set[date] = set()
    for index, (ts, reference_price) in enumerate(zip(timestamps, values, strict=True)):
        day = _bar_local_date(ts)
        dividend = float(dividends.get(day, 0.0))
        if dividend and day not in credited_dividends:
            if shares > 0:
                dividend_cash = shares * dividend
                cash += dividend_cash
                dividends_received += dividend_cash
            credited_dividends.add(day)
        if shares > 0:
            bars_held += 1
            peak = max(float(peak or reference_price), reference_price)
            trigger = peak * (1.0 - float(sell_drop))
            if hard_stop_from_entry is not None and entry_fill_price:
                trigger = max(trigger, float(entry_fill_price) * (1.0 - float(hard_stop_from_entry)))
            if (
                breakeven_stop_after_gain is not None
                and entry_fill_price
                and peak >= float(entry_fill_price) * (1.0 + float(breakeven_stop_after_gain))
            ):
                trigger = max(trigger, float(entry_fill_price))
            held_bars = index - int(entry_bar_index or 0)
            if reference_price <= trigger and held_bars >= max(0, int(min_holding_bars)):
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
                cycle_pnl = proceeds - entry_cost_basis
                closed_pnls.append(cycle_pnl)
                hours = _simulation_duration_hours(entry_timestamp, ts, timestamps, bar_open_timestamps)
                if hours is not None:
                    closed_hours.append(hours)
                    if hours <= 2.0 and cycle_pnl < -0.01 * budget:
                        rapid_whipsaws += 1
                if cycle_pnl < -0.03 * budget:
                    large_losses += 1
                orders.append({
                    "bar_index": index,
                    "timestamp": ts.isoformat() if isinstance(ts, datetime) else str(ts),
                    "side": "SELL",
                    "quantity": shares,
                    "reference_price": reference_price,
                    "fill_price": fill_price,
                    "fees": fee,
                    "slippage": slippage,
                    "parked_profit": parked,
                    "cycle_net_pnl": cycle_pnl,
                    "reason": f"price fell to/below {trigger:.8f} from peak {peak:.8f}",
                })
                shares = 0
                peak = None
                trough = reference_price
                round_trips += 1
                entry_bar_index = None
                entry_timestamp = None
                entry_cost_basis = 0.0
                entry_fill_price = None
                last_sell_bar_index = index
                confirmation_count = 0
            continue

        if last_sell_bar_index is not None and index - last_sell_bar_index < max(0, int(cooldown_bars_after_sell)):
            continue
        trough = min(float(trough or reference_price), reference_price)
        trigger = trough * (1.0 + float(buy_rise))
        minutes_after_open = _minutes_after_open(ts)
        if (
            entry_start_minutes_after_open > 0
            and minutes_after_open is not None
            and minutes_after_open < entry_start_minutes_after_open
        ):
            confirmation_count = 0
            continue
        if reference_price < trigger:
            confirmation_count = 0
            continue
        confirmation_count += 1
        if confirmation_count < entry_confirmations:
            continue
        quantity, fee, fill_price = _buy_quantity(cash, reference_price, fees)
        if quantity <= 0:
            zero_quantity_signals += 1
            continue
        slippage = (fill_price - reference_price) * quantity
        cost = quantity * fill_price + fee
        cash -= cost
        shares = quantity
        peak = reference_price
        trough = None
        fees_paid += fee
        slippage_paid += slippage
        entry_bar_index = index
        entry_timestamp = ts if isinstance(ts, datetime) else None
        entry_cost_basis = cost
        entry_fill_price = float(fill_price)
        confirmation_count = 0
        orders.append({
            "bar_index": index,
            "timestamp": ts.isoformat() if isinstance(ts, datetime) else str(ts),
            "side": "BUY",
            "quantity": quantity,
            "reference_price": reference_price,
            "fill_price": fill_price,
            "fees": fee,
            "slippage": slippage,
            "parked_profit": 0.0,
            "reason": f"price bounced to/above {trigger:.8f} from seeded low",
        })

    equity_curve = _strategy_equity_curve(
        timestamps,
        values,
        budget_usd=budget,
        orders=orders,
        dividends_by_date=dividends,
    )
    bh_shares, bh_fee, bh_fill = _buy_quantity(budget, values[0], fees) if values else (0, 0.0, 0.0)
    bh_cash = max(0.0, budget - bh_shares * bh_fill - bh_fee) if values else budget
    bh_dividends_received = 0.0
    bh_credited_dividends: set[date] = set()
    bh_equity_curve: list[float] = []
    bh_entry_day = _bar_local_date(timestamps[0]) if timestamps else None
    for ts, price in zip(timestamps, values, strict=True):
        day = _bar_local_date(ts)
        dividend = float(dividends.get(day, 0.0))
        # The buy-and-hold sleeve enters at the first evaluation close, so it
        # is not entitled to a dividend whose ex-date is that same day.
        if dividend and day != bh_entry_day and bh_shares > 0 and day not in bh_credited_dividends:
            dividend_cash = bh_shares * dividend
            bh_cash += dividend_cash
            bh_dividends_received += dividend_cash
            bh_credited_dividends.add(day)
        bh_equity_curve.append(bh_cash + bh_shares * price)
    max_drawdown = _max_drawdown(equity_curve)
    bh_max_drawdown = _max_drawdown(bh_equity_curve)
    mark = values[-1] if values else (seed[-1] if seed else 0.0)
    strategy_final = cash + shares * mark + parked_profit
    bh_final = bh_cash + bh_shares * mark
    denom = budget if budget > 0 else 1.0
    strategy_return = strategy_final / denom - 1.0 if budget > 0 else 0.0
    bh_return = bh_final / denom - 1.0 if budget > 0 else 0.0
    return ControlledSimulationResult(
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
        zero_quantity_signals=zero_quantity_signals,
        rapid_whipsaw_loss_count=rapid_whipsaws,
        large_cycle_loss_count=large_losses,
        closed_roundtrip_pnls=closed_pnls,
        closed_roundtrip_hours=closed_hours,
        bars_held=bars_held,
        bars_total=len(values),
        dividends_received=dividends_received,
        bh_dividends_received=bh_dividends_received,
        max_drawdown=max_drawdown,
        bh_max_drawdown=bh_max_drawdown,
        equity_curve=equity_curve,
        bh_equity_curve=bh_equity_curve,
    )


def simulate_controlled_strategy_next_open(
    timestamps: Sequence[datetime],
    prices: Sequence[float],
    *,
    opens: Sequence[float],
    open_timestamps: Sequence[datetime] | None = None,
    highs: Sequence[float] | None = None,
    lows: Sequence[float] | None = None,
    intrabar_hard_stops: bool = False,
    seed_closes: Sequence[float],
    buy_rise: float,
    sell_drop: float,
    budget_usd: float,
    schedule: FeeSchedule | None = None,
    entry_start_minutes_after_open: int = 0,
    entry_confirmations: int = 1,
    min_holding_bars: int = 0,
    cooldown_bars_after_sell: int = 0,
    hard_stop_from_entry: float | None = None,
    breakeven_stop_after_gain: float | None = None,
    dividends_by_date: Mapping[date, float] | None = None,
) -> ControlledSimulationResult:
    """Replay close-generated signals with fills at the next hourly bar open.

    This is a recursive sensitivity model: fills alter cash, quantity, cost
    basis, future exits, and later re-entries. Signals are still generated only
    from completed-bar closes and are not revalidated at the open. Buy quantity
    is recomputed from available cash at the fill open, approximating live
    execution-time sizing. Peak/trough signal state remains close-based; the
    open fill affects accounting and hard-stop entry price, not the close-only
    trailing reference. Orders signaled after the final available close remain
    unfilled and are reported separately.
    """
    fees = schedule or default_ibkr_us_stock_schedule()
    seed = [float(x) for x in seed_closes]
    values = [float(x) for x in prices]
    open_values = [float(x) for x in opens]
    if len(seed) < SEED_BAR_COUNT:
        raise ValueError(f"need {SEED_BAR_COUNT} prior RTH hourly closes")
    if len(timestamps) != len(values):
        raise ValueError("timestamps and prices must have the same length")
    if len(open_values) != len(values):
        raise ValueError("opens and prices must have the same length")
    if open_timestamps is not None and len(open_timestamps) != len(values):
        raise ValueError("open timestamps and prices must have the same length")
    if intrabar_hard_stops:
        if hard_stop_from_entry is None:
            raise ValueError("intrabar hard stops require hard_stop_from_entry")
        if highs is None or lows is None:
            raise ValueError("intrabar hard stops require highs and lows")
        if len(highs) != len(values) or len(lows) != len(values):
            raise ValueError("highs, lows, and prices must have the same length")
    positive_values = seed + values + open_values
    if highs is not None:
        positive_values += [float(x) for x in highs]
    if lows is not None:
        positive_values += [float(x) for x in lows]
    if any(x <= 0 for x in positive_values):
        raise ValueError("simulation prices must be positive")
    if entry_confirmations < 1:
        raise ValueError("entry_confirmations must be >= 1")
    if hard_stop_from_entry is not None and not 0 <= float(hard_stop_from_entry) < 1:
        raise ValueError("hard_stop_from_entry must be in [0, 1)")
    if breakeven_stop_after_gain is not None and not 0 <= float(breakeven_stop_after_gain) < 1:
        raise ValueError("breakeven_stop_after_gain must be in [0, 1)")

    budget = max(0.0, float(budget_usd))
    cash = budget
    shares = 0
    peak: float | None = None
    trough: float | None = min(seed[-SEED_BAR_COUNT:])
    parked_profit = 0.0
    fees_paid = 0.0
    slippage_paid = 0.0
    dividends_received = 0.0
    round_trips = 0
    zero_quantity_signals = 0
    orders: list[dict] = []
    unfilled_orders: list[dict] = []
    closed_pnls: list[float] = []
    closed_hours: list[float] = []
    rapid_whipsaws = 0
    large_losses = 0
    intrabar_hard_stop_exits = 0
    intrabar_close_confirmed_exits = 0
    intrabar_recovery_exits = 0
    intrabar_gap_through_exits = 0
    bars_held = 0
    confirmation_count = 0
    entry_bar_index: int | None = None
    entry_timestamp: datetime | None = None
    entry_cost_basis = 0.0
    entry_fill_price: float | None = None
    last_sell_bar_index: int | None = None
    pending_order: dict[str, Any] | None = None

    dividends = dividends_by_date or {}
    credited_dividends: set[date] = set()
    for index, (ts, reference_price) in enumerate(zip(timestamps, values, strict=True)):
        day = _bar_local_date(ts)
        dividend = float(dividends.get(day, 0.0))
        if dividend and day not in credited_dividends:
            # Ex-date entitlement is determined before any same-day open fill.
            if shares > 0:
                dividend_cash = shares * dividend
                cash += dividend_cash
                dividends_received += dividend_cash
            credited_dividends.add(day)

        if pending_order is not None and int(pending_order["fill_bar_index"]) == index:
            reference_open = open_values[index]
            execution_ts = open_timestamps[index] if open_timestamps is not None else ts
            decision_reference = float(pending_order["decision_reference_price"])
            if pending_order["side"] == "BUY":
                quantity, fee, fill_price = _buy_quantity(cash, reference_open, fees)
                if quantity <= 0:
                    zero_quantity_signals += 1
                else:
                    slippage = (fill_price - reference_open) * quantity
                    cost = quantity * fill_price + fee
                    cash -= cost
                    shares = quantity
                    peak = decision_reference
                    trough = None
                    fees_paid += fee
                    slippage_paid += slippage
                    entry_bar_index = index
                    entry_timestamp = execution_ts if isinstance(execution_ts, datetime) else None
                    entry_cost_basis = cost
                    entry_fill_price = float(fill_price)
                    market_cost = (reference_open - decision_reference) * quantity
                    orders.append({
                        "bar_index": index,
                        "timestamp": execution_ts.isoformat() if isinstance(execution_ts, datetime) else str(execution_ts),
                        "side": "BUY",
                        "quantity": quantity,
                        "reference_price": reference_open,
                        "fill_price": fill_price,
                        "fees": fee,
                        "slippage": slippage,
                        "parked_profit": 0.0,
                        "decision_bar_index": pending_order["decision_bar_index"],
                        "decision_timestamp": pending_order["decision_timestamp"],
                        "decision_reference_price": decision_reference,
                        "next_open_market_cost": market_cost,
                        "reason": (
                            f"next-open fill after price bounced to/above "
                            f"{pending_order['trigger']:.8f} from seeded low"
                        ),
                    })
            else:
                quantity = shares
                if quantity > 0:
                    sell_slippage = fees.sell_slippage_bps if fees.sell_slippage_bps is not None else fees.slippage_bps
                    fill_price = reference_open * (1.0 - sell_slippage / 10_000.0)
                    fee = _commission_fees("SELL", quantity, fill_price, fees)
                    slippage = (reference_open - fill_price) * quantity
                    proceeds = max(0.0, quantity * fill_price - fee)
                    total_cash = cash + proceeds
                    parked = max(0.0, total_cash - budget)
                    cash = min(budget, total_cash)
                    parked_profit += parked
                    fees_paid += fee
                    slippage_paid += slippage
                    cycle_pnl = proceeds - entry_cost_basis
                    closed_pnls.append(cycle_pnl)
                    hours = _simulation_duration_hours(entry_timestamp, execution_ts, timestamps, open_timestamps)
                    if hours is not None:
                        closed_hours.append(hours)
                        if hours <= 2.0 and cycle_pnl < -0.01 * budget:
                            rapid_whipsaws += 1
                    if cycle_pnl < -0.03 * budget:
                        large_losses += 1
                    market_cost = (decision_reference - reference_open) * quantity
                    orders.append({
                        "bar_index": index,
                        "timestamp": execution_ts.isoformat() if isinstance(execution_ts, datetime) else str(execution_ts),
                        "side": "SELL",
                        "quantity": quantity,
                        "reference_price": reference_open,
                        "fill_price": fill_price,
                        "fees": fee,
                        "slippage": slippage,
                        "parked_profit": parked,
                        "cycle_net_pnl": cycle_pnl,
                        "decision_bar_index": pending_order["decision_bar_index"],
                        "decision_timestamp": pending_order["decision_timestamp"],
                        "decision_reference_price": decision_reference,
                        "next_open_market_cost": market_cost,
                        "reason": (
                            f"next-open fill after price fell to/below "
                            f"{pending_order['trigger']:.8f} from peak {pending_order['peak']:.8f}"
                        ),
                    })
                    shares = 0
                    peak = None
                    trough = decision_reference
                    round_trips += 1
                    entry_bar_index = None
                    entry_timestamp = None
                    entry_cost_basis = 0.0
                    entry_fill_price = None
                    last_sell_bar_index = index
                    confirmation_count = 0
            pending_order = None

        if shares > 0:
            bars_held += 1
            if (
                intrabar_hard_stops
                and hard_stop_from_entry is not None
                and entry_fill_price
                and lows is not None
            ):
                hard_trigger = float(entry_fill_price) * (1.0 - float(hard_stop_from_entry))
                held_bars = index - int(entry_bar_index or 0)
                bar_low = float(lows[index])
                if bar_low <= hard_trigger and held_bars >= max(0, int(min_holding_bars)):
                    # A resting stop-market order would trigger when the bar's low
                    # trades through the stop. If the bar opens through the stop,
                    # use the open as the gap-fill reference; otherwise use the
                    # stop price. The exact intrabar time is unknown, so duration
                    # accounting uses the bar end as a conservative upper bound.
                    reference_execution = min(hard_trigger, float(open_values[index]))
                    execution_ts = ts
                    sell_slippage = fees.sell_slippage_bps if fees.sell_slippage_bps is not None else fees.slippage_bps
                    fill_price = reference_execution * (1.0 - sell_slippage / 10_000.0)
                    quantity = shares
                    fee = _commission_fees("SELL", quantity, fill_price, fees)
                    slippage = (reference_execution - fill_price) * quantity
                    proceeds = max(0.0, quantity * fill_price - fee)
                    total_cash = cash + proceeds
                    parked = max(0.0, total_cash - budget)
                    cash = min(budget, total_cash)
                    parked_profit += parked
                    fees_paid += fee
                    slippage_paid += slippage
                    cycle_pnl = proceeds - entry_cost_basis
                    closed_pnls.append(cycle_pnl)
                    hours = _simulation_duration_hours(entry_timestamp, execution_ts, timestamps, open_timestamps)
                    if hours is not None:
                        closed_hours.append(hours)
                        if hours <= 2.0 and cycle_pnl < -0.01 * budget:
                            rapid_whipsaws += 1
                    if cycle_pnl < -0.03 * budget:
                        large_losses += 1
                    orders.append({
                        "bar_index": index,
                        "timestamp": execution_ts.isoformat() if isinstance(execution_ts, datetime) else str(execution_ts),
                        "timestamp_basis": "bar_end_upper_bound_intrabar_time_unknown",
                        "side": "SELL",
                        "quantity": quantity,
                        "reference_price": reference_execution,
                        "fill_price": fill_price,
                        "fees": fee,
                        "slippage": slippage,
                        "parked_profit": parked,
                        "cycle_net_pnl": cycle_pnl,
                        "intrabar": True,
                        "intrabar_low": bar_low,
                        "hard_stop_trigger": hard_trigger,
                        "bar_close_reference_price": reference_price,
                        "close_confirmed_stop": reference_price <= hard_trigger,
                        "gap_through_open": reference_execution < hard_trigger,
                        "reason": f"intrabar low {bar_low:.8f} reached hard stop {hard_trigger:.8f}",
                    })
                    shares = 0
                    peak = None
                    trough = reference_price
                    round_trips += 1
                    entry_bar_index = None
                    entry_timestamp = None
                    entry_cost_basis = 0.0
                    entry_fill_price = None
                    last_sell_bar_index = index
                    confirmation_count = 0
                    intrabar_hard_stop_exits += 1
                    if reference_price <= hard_trigger:
                        intrabar_close_confirmed_exits += 1
                    else:
                        intrabar_recovery_exits += 1
                    if reference_execution < hard_trigger:
                        intrabar_gap_through_exits += 1

        if shares > 0:
            peak = max(float(peak or reference_price), reference_price)
            trigger = peak * (1.0 - float(sell_drop))
            if hard_stop_from_entry is not None and entry_fill_price:
                trigger = max(trigger, float(entry_fill_price) * (1.0 - float(hard_stop_from_entry)))
            if (
                breakeven_stop_after_gain is not None
                and entry_fill_price
                and peak >= float(entry_fill_price) * (1.0 + float(breakeven_stop_after_gain))
            ):
                trigger = max(trigger, float(entry_fill_price))
            held_bars = index - int(entry_bar_index or 0)
            if reference_price <= trigger and held_bars >= max(0, int(min_holding_bars)):
                decision = {
                    "side": "SELL",
                    "decision_bar_index": index,
                    "decision_timestamp": ts.isoformat() if isinstance(ts, datetime) else str(ts),
                    "decision_reference_price": reference_price,
                    "trigger": trigger,
                    "peak": peak,
                }
                if index + 1 < len(values):
                    pending_order = {**decision, "fill_bar_index": index + 1}
                else:
                    unfilled_orders.append({**decision, "reason": "no next bar open"})
                confirmation_count = 0
            continue

        if last_sell_bar_index is not None and index - last_sell_bar_index < max(0, int(cooldown_bars_after_sell)):
            continue
        trough = min(float(trough or reference_price), reference_price)
        trigger = trough * (1.0 + float(buy_rise))
        minutes_after_open = _minutes_after_open(ts)
        if (
            entry_start_minutes_after_open > 0
            and minutes_after_open is not None
            and minutes_after_open < entry_start_minutes_after_open
        ):
            confirmation_count = 0
            continue
        if reference_price < trigger:
            confirmation_count = 0
            continue
        confirmation_count += 1
        if confirmation_count < entry_confirmations:
            continue
        decision = {
            "side": "BUY",
            "decision_bar_index": index,
            "decision_timestamp": ts.isoformat() if isinstance(ts, datetime) else str(ts),
            "decision_reference_price": reference_price,
            "trigger": trigger,
        }
        if index + 1 < len(values):
            pending_order = {**decision, "fill_bar_index": index + 1}
        else:
            unfilled_orders.append({**decision, "reason": "no next bar open"})
        confirmation_count = 0

    equity_curve = _strategy_equity_curve(
        timestamps,
        values,
        budget_usd=budget,
        orders=orders,
        dividends_by_date=dividends,
    )
    bh_shares, bh_fee, bh_fill = _buy_quantity(budget, values[0], fees) if values else (0, 0.0, 0.0)
    bh_cash = max(0.0, budget - bh_shares * bh_fill - bh_fee) if values else budget
    bh_dividends_received = 0.0
    bh_credited_dividends: set[date] = set()
    bh_equity_curve: list[float] = []
    bh_entry_day = _bar_local_date(timestamps[0]) if timestamps else None
    for ts, price in zip(timestamps, values, strict=True):
        day = _bar_local_date(ts)
        dividend = float(dividends.get(day, 0.0))
        # Keep the buy-and-hold benchmark identical to the primary close-based
        # comparison; the next-open mode is a strategy execution sensitivity.
        if dividend and day != bh_entry_day and bh_shares > 0 and day not in bh_credited_dividends:
            dividend_cash = bh_shares * dividend
            bh_cash += dividend_cash
            bh_dividends_received += dividend_cash
            bh_credited_dividends.add(day)
        bh_equity_curve.append(bh_cash + bh_shares * price)
    max_drawdown = _max_drawdown(equity_curve)
    bh_max_drawdown = _max_drawdown(bh_equity_curve)
    mark = values[-1] if values else (seed[-1] if seed else 0.0)
    strategy_final = cash + shares * mark + parked_profit
    bh_final = bh_cash + bh_shares * mark
    denom = budget if budget > 0 else 1.0
    strategy_return = strategy_final / denom - 1.0 if budget > 0 else 0.0
    bh_return = bh_final / denom - 1.0 if budget > 0 else 0.0
    return ControlledSimulationResult(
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
        zero_quantity_signals=zero_quantity_signals,
        rapid_whipsaw_loss_count=rapid_whipsaws,
        large_cycle_loss_count=large_losses,
        closed_roundtrip_pnls=closed_pnls,
        closed_roundtrip_hours=closed_hours,
        bars_held=bars_held,
        bars_total=len(values),
        dividends_received=dividends_received,
        bh_dividends_received=bh_dividends_received,
        max_drawdown=max_drawdown,
        bh_max_drawdown=bh_max_drawdown,
        equity_curve=equity_curve,
        bh_equity_curve=bh_equity_curve,
        intrabar_hard_stop_exit_count=intrabar_hard_stop_exits,
        intrabar_hard_stop_close_confirmed_exit_count=intrabar_close_confirmed_exits,
        intrabar_hard_stop_intraday_recovery_exit_count=intrabar_recovery_exits,
        intrabar_hard_stop_gap_through_exit_count=intrabar_gap_through_exits,
        unfilled_orders=unfilled_orders,
    )


def _positive_number(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return number if number > 0 and number == number else 0.0


def _extract_corporate_actions(frame: Any) -> tuple[dict[date, float], dict[date, float]]:
    """Extract positive dividend and split events keyed by ex-date."""
    dividends: dict[date, float] = {}
    splits: dict[date, float] = {}
    for row in frame.to_dict("records"):
        day = row.get("Date")
        if not isinstance(day, date):
            continue
        dividend = _positive_number(row.get("Dividends"))
        split = _positive_number(row.get("Stock Splits"))
        if dividend:
            dividends[day] = dividends.get(day, 0.0) + dividend
        if split:
            splits[day] = split
    return dividends, splits


def _dividends_in_split_adjusted_units(
    dividends_by_date: Mapping[date, float],
    splits_by_date: Mapping[date, float],
) -> dict[date, float]:
    """Convert cash dividends into the same post-split share units as adjusted prices."""
    adjusted: dict[date, float] = {}
    for ex_date, amount in dividends_by_date.items():
        factor = 1.0
        for split_day, ratio in splits_by_date.items():
            if split_day > ex_date:
                factor *= float(ratio)
        adjusted[ex_date] = float(amount) / factor
    return adjusted


def aggregate_live_aligned_hourly_rows(
    raw_rows: Sequence[tuple[datetime, float, float, float, float]],
) -> tuple[list[tuple[datetime, float, float, float, float]], dict[str, int]]:
    """Aggregate Yahoo 30-minute rows to the production IBKR hourly boundaries.

    IBKR ``1 hour`` regular-session bars start with the 09:30-10:00 opening
    half hour and then use 10:00-11:00 through 15:00-16:00. On an early close
    the final complete production-aligned bar is 12:00-13:00. Yahoo's direct
    hourly series instead uses 09:30-10:30 and then half-hour-shifted hourly
    boundaries, so the direct series cannot answer the production-alignment
    sensitivity question.
    """
    by_day: dict[date, list[tuple[datetime, float, float, float, float]]] = {}
    for row in raw_rows:
        by_day.setdefault(_bar_local_date(row[0]), []).append(row)
    aggregated: list[tuple[datetime, float, float, float, float]] = []
    incomplete_bars = 0
    missing_components = 0
    unexpected_components = 0
    for _day, rows in sorted(by_day.items()):
        rows = sorted(rows, key=lambda row: row[0])

        def local_time(ts: datetime) -> time:
            local = ts.astimezone(ET) if isinstance(ts, datetime) and ts.tzinfo else ts.replace(tzinfo=ET)
            return local.time().replace(tzinfo=None)

        rows_by_time: dict[time, tuple[datetime, float, float, float, float]] = {}
        for row in rows:
            rows_by_time[local_time(row[0])] = row
        latest = max(rows_by_time) if rows_by_time else time(0, 0)
        final_hour = 12 if latest <= time(12, 30) else 15
        groups: list[tuple[time, ...]] = [(time(9, 30),)]
        for hour in range(10, final_hour + 1):
            groups.append((time(hour, 0), time(hour, 30)))
        expected = {component for group in groups for component in group}
        unexpected_components += sum(1 for component in rows_by_time if component not in expected)
        for group in groups:
            missing = [component for component in group if component not in rows_by_time]
            if missing:
                incomplete_bars += 1
                missing_components += len(missing)
                continue
            constituents = [rows_by_time[component] for component in group]
            aggregated.append((
                constituents[0][0],
                float(constituents[-1][1]),
                float(constituents[0][2]),
                max(float(row[3]) for row in constituents),
                min(float(row[4]) for row in constituents),
            ))
    aggregated.sort(key=lambda row: row[0])
    return aggregated, {
        "incomplete_bar_count": incomplete_bars,
        "missing_component_count": missing_components,
        "unexpected_component_count": unexpected_components,
    }


def _infer_hourly_bar_end_timestamps(timestamps: Sequence[datetime]) -> list[datetime]:
    """Infer decision-time bar ends from Yahoo's bar-start hourly timestamps.

    Regular-session Yahoo hourly bars are labeled by their start. A bar normally
    ends at the next bar's start; the final full-session 15:30 bar ends at
    16:00. On shortened sessions the final 12:30 bar ends at 13:00. The
    shortened-session inference is only used when that day has at most four
    regular bars, avoiding a dependency on a market-calendar package.
    """
    rows = list(timestamps)
    by_date: dict[date, int] = {}
    local_rows: list[tuple[datetime, date]] = []
    for ts in rows:
        local = ts.astimezone(ET) if ts.tzinfo else ts.replace(tzinfo=ET)
        day = local.date()
        local_rows.append((local, day))
        by_date[day] = by_date.get(day, 0) + 1
    ends: list[datetime] = []
    for index, ts in enumerate(rows):
        local, day = local_rows[index]
        next_end = None
        if index + 1 < len(rows):
            next_local, next_day = local_rows[index + 1]
            if next_day == day:
                next_end = rows[index + 1]
        if next_end is not None:
            ends.append(next_end)
            continue
        local_time = local.time().replace(tzinfo=None)
        if local_time >= time(15, 30):
            close_local = local.replace(hour=16, minute=0, second=0, microsecond=0)
        elif local_time >= time(12, 30) and by_date.get(day, 0) <= 4:
            close_local = local.replace(hour=13, minute=0, second=0, microsecond=0)
        else:
            close_local = local + timedelta(hours=1)
        if ts.tzinfo:
            ends.append(close_local.astimezone(ts.tzinfo))
        else:
            ends.append(close_local.replace(tzinfo=None))
    return ends


def _complete_shortened_session_rows(
    raw_rows: Sequence[tuple[datetime, float, float, float, float]],
    daily_closes: Mapping[date, float],
) -> tuple[list[tuple[datetime, float, float, float, float]], list[date], list[date]]:
    """Append estimated final early-close bars when Yahoo omits them.

    Yahoo hourly data for tested NYSE early-close sessions stops at the
    11:30-start bar (inferred 12:30 end), omitting 12:30-13:00. When enabled,
    use the daily close as the final bar close and the prior bar close as the
    final bar open estimate. Only the exact three-bar Yahoo early-close shape
    is completed; other incomplete sessions are left untouched. Rows whose
    daily close is implausibly far from the last hourly close are skipped as
    inconsistent input units rather than silently introducing a bad price.
    """
    by_day: dict[date, list[tuple[datetime, float, float, float, float]]] = {}
    for row in raw_rows:
        ts = row[0]
        day = _bar_local_date(ts)
        by_day.setdefault(day, []).append(row)
    completed = list(raw_rows)
    estimated_dates: list[date] = []
    skipped_dates: list[date] = []
    expected_times = [time(9, 30), time(10, 30), time(11, 30)]
    for day, rows in sorted(by_day.items()):
        if len(rows) != 3 or day not in daily_closes:
            continue
        local_times = []
        for ts, _close, _open, _high, _low in rows:
            local = ts.astimezone(ET) if isinstance(ts, datetime) and ts.tzinfo else ts.replace(tzinfo=ET)
            local_times.append(local.time().replace(tzinfo=None))
        if local_times != expected_times:
            continue
        daily_close = float(daily_closes[day])
        last_ts, last_close, _last_open, _last_high, _last_low = rows[-1]
        if daily_close <= 0 or float(last_close) <= 0 or not (0.8 <= daily_close / float(last_close) <= 1.2):
            skipped_dates.append(day)
            continue
        synthetic_local = datetime.combine(day, time(12, 30), tzinfo=ET)
        if isinstance(last_ts, datetime) and last_ts.tzinfo:
            synthetic_ts = synthetic_local.astimezone(last_ts.tzinfo)
        else:
            synthetic_ts = synthetic_local.replace(tzinfo=None)
        synthetic_open = float(last_close)
        completed.append((
            synthetic_ts,
            daily_close,
            synthetic_open,
            max(synthetic_open, daily_close),
            min(synthetic_open, daily_close),
        ))
        estimated_dates.append(day)
    completed.sort(key=lambda row: row[0])
    return completed, estimated_dates, skipped_dates


def _daily_closes_in_hourly_units(
    daily_closes: Mapping[date, float],
    raw_splits: Mapping[date, float],
    *,
    evaluation_end: date,
) -> dict[date, float]:
    """Convert backward-adjusted daily closes to the hourly series' split units.

    Yahoo/yfinance backward-adjusts daily bars through all known splits. For
    hourly requests, pre-split bars are backward-adjusted only when the split
    occurs inside that hourly request. Therefore a split after the evaluation
    window can leave daily closes scaled down relative to the loaded hourly
    bars; multiply those daily closes back up by the outside-request split
    factor. Splits inside the hourly request are already reflected in both
    series and must not be applied again.
    """
    adjusted: dict[date, float] = {}
    for day, close in daily_closes.items():
        factor = 1.0
        for split_day, ratio in raw_splits.items():
            if split_day > day and split_day > evaluation_end:
                factor *= float(ratio)
        adjusted[day] = float(close) * factor
    return adjusted


def load_yahoo_symbol_bars(
    symbol: str,
    *,
    start: date,
    end: date,
    include_corporate_actions: bool = False,
    complete_shortened_sessions: bool = False,
    bar_alignment: str = "yahoo_hourly",
) -> SymbolBars:
    """Download RTH hourly bars plus the preceding 20-bar seed window.

    Yahoo hourly pre-split closes are backward-adjusted when the split occurs
    inside the hourly request, but not merely because a later split is known.
    When ``include_corporate_actions`` is enabled, split events inside that
    request are therefore used to express pre-split cash dividends in matching
    share units; prices are not adjusted a second time. Dividend cash is still
    credited on the ex-date rather than the payment date, and whole-share
    sizing remains approximate across split boundaries. When
    ``complete_shortened_sessions`` is enabled for direct Yahoo hourly bars,
    the final omitted 12:30-13:00 early-close bar is estimated from the daily
    close plus the prior hourly close as its open, after reconciling
    request-dependent split units.

    ``bar_alignment='ibkr_aligned'`` instead downloads Yahoo 30-minute bars
    and aggregates them to production IBKR boundaries (09:30-10:00, then
    on-the-hour bars). Yahoo 30-minute history is limited to a recent short
    window, so this mode is a sensitivity input rather than a replacement for
    the multi-year hourly matrix. Early-close completion is unnecessary in
    that mode because the observed 12:30 half-hour component is present.
    """
    if bar_alignment not in {"yahoo_hourly", "ibkr_aligned"}:
        raise ValueError("bar_alignment must be 'yahoo_hourly' or 'ibkr_aligned'")
    use_ibkr_alignment = bar_alignment == "ibkr_aligned"
    complete_shortened = bool(complete_shortened_sessions and not use_ibkr_alignment)
    fetch_start = start - timedelta(days=21)
    downloader = download_half_hourly if use_ibkr_alignment else download_hourly
    frame = downloader(symbol, start=fetch_start.isoformat(), end=(end + timedelta(days=1)).isoformat())
    high_low_available = "High" in frame.columns and "Low" in frame.columns
    high_source = frame["High"] if "High" in frame.columns else frame["Close"]
    low_source = frame["Low"] if "Low" in frame.columns else frame["Close"]
    raw_rows = [
        (ts, float(close), float(open_price), float(high), float(low))
        for ts, close, open_price, high, low in zip(
            frame["Datetime"], frame["Close"], frame["Open"], high_source, low_source, strict=True
        )
        if is_regular_hours_hourly_timestamp(ts)
    ]
    alignment_diagnostics = {
        "incomplete_bar_count": 0,
        "missing_component_count": 0,
        "unexpected_component_count": 0,
    }
    if use_ibkr_alignment:
        raw_rows, alignment_diagnostics = aggregate_live_aligned_hourly_rows(raw_rows)
    timestamps = [row[0] for row in raw_rows]
    closes = [row[1] for row in raw_rows]
    opens = [row[2] for row in raw_rows]
    highs = [row[3] for row in raw_rows]
    lows = [row[4] for row in raw_rows]
    dividends: dict[date, float] = {}
    splits: dict[date, float] = {}
    daily_closes: dict[date, float] = {}
    action_frame = None
    if include_corporate_actions or complete_shortened:
        # Fetch actions through the current date as well so the loader can
        # distinguish splits inside the hourly request from later splits that
        # affect daily-bar units but not the downloaded hourly-bar units.
        action_frame = download_daily_actions(
            symbol,
            start=fetch_start.isoformat(),
            end=(max(end, date.today()) + timedelta(days=1)).isoformat(),
        )
        daily_closes = {
            row["Date"]: float(row["Close"])
            for row in action_frame.to_dict("records")
            if isinstance(row.get("Date"), date) and _positive_number(row.get("Close")) > 0
        }
    raw_splits: dict[date, float] = {}
    if action_frame is not None:
        raw_dividends, raw_splits = _extract_corporate_actions(action_frame)
    if include_corporate_actions and action_frame is not None:
        splits = dict(raw_splits)
        # Yahoo hourly OHLC closes are already backward-adjusted for splits
        # when those splits fall inside the hourly request. Do not adjust them
        # again; only convert dividend cash amounts into matching share units.
        request_adjusted_splits = {
            split_day: ratio for split_day, ratio in splits.items() if split_day <= end
        }
        dividends = _dividends_in_split_adjusted_units(raw_dividends, request_adjusted_splits)
    estimated_dates: list[date] = []
    skipped_dates: list[date] = []
    if complete_shortened:
        hourly_unit_daily_closes = _daily_closes_in_hourly_units(
            daily_closes,
            raw_splits,
            evaluation_end=end,
        )
        raw_rows, estimated_dates, skipped_dates = _complete_shortened_session_rows(raw_rows, hourly_unit_daily_closes)
        timestamps = [row[0] for row in raw_rows]
        closes = [row[1] for row in raw_rows]
        opens = [row[2] for row in raw_rows]
        highs = [row[3] for row in raw_rows]
        lows = [row[4] for row in raw_rows]
    seed: list[float] = []
    eval_ts: list[datetime] = []
    eval_closes: list[float] = []
    eval_opens: list[float] = []
    eval_highs: list[float] = []
    eval_lows: list[float] = []
    eval_estimated_dates: list[date] = []
    eval_skipped_dates: list[date] = []
    for ts, close, open_price, high, low in zip(timestamps, closes, opens, highs, lows, strict=True):
        local_day = ts.astimezone(ET).date() if isinstance(ts, datetime) and ts.tzinfo else ts.date()
        if local_day < start:
            seed.append(float(close))
        elif start <= local_day <= end:
            eval_ts.append(ts)
            eval_closes.append(float(close))
            eval_opens.append(float(open_price))
            eval_highs.append(float(high))
            eval_lows.append(float(low))
            if local_day in estimated_dates and local_day not in eval_estimated_dates:
                eval_estimated_dates.append(local_day)
            if local_day in skipped_dates and local_day not in eval_skipped_dates:
                eval_skipped_dates.append(local_day)
    if len(seed) < SEED_BAR_COUNT:
        raise ValueError(f"{symbol}: insufficient seed bars ({len(seed)} < {SEED_BAR_COUNT})")
    if len(eval_closes) < 2:
        raise ValueError(f"{symbol}: insufficient evaluation bars")
    return SymbolBars(
        timestamps=_infer_hourly_bar_end_timestamps(eval_ts),
        closes=eval_closes,
        seed_closes=seed[-SEED_BAR_COUNT:],
        dividends_by_date=dividends,
        splits_by_date=splits,
        corporate_actions_enabled=include_corporate_actions,
        opens=eval_opens,
        open_timestamps=list(eval_ts),
        estimated_shortened_session_dates=eval_estimated_dates,
        skipped_shortened_session_dates=eval_skipped_dates,
        highs=eval_highs if high_low_available else None,
        lows=eval_lows if high_low_available else None,
        bar_alignment=bar_alignment,
        live_alignment_incomplete_bar_count=int(alignment_diagnostics.get("incomplete_bar_count") or 0),
        live_alignment_missing_component_count=int(alignment_diagnostics.get("missing_component_count") or 0),
        live_alignment_unexpected_component_count=int(alignment_diagnostics.get("unexpected_component_count") or 0),
    )


def load_symbol_settings(path: Path | None, symbols: Sequence[str]) -> dict[str, dict[str, float]]:
    if path is None:
        return {}
    config = load_live_config(path)
    settings: dict[str, dict[str, float]] = {}
    for row in config.assets:
        symbol = str(row.symbol).upper()
        settings[symbol] = {
            "buy_rise": float(row.buy_rise_pct) / 100.0,
            "sell_drop": float(row.sell_drop_pct) / 100.0,
        }
    missing = [str(symbol).upper() for symbol in symbols if str(symbol).upper() not in settings]
    if missing:
        raise ValueError(f"live config missing settings for: {', '.join(missing)}")
    return settings


def _variant_parameters(variant: StrategyVariant, symbol: str, symbol_settings: Mapping[str, Mapping[str, float]]) -> tuple[float, float]:
    if variant.use_symbol_settings:
        row = symbol_settings.get(symbol.upper())
        if row is None:
            raise ValueError(f"missing current settings for {symbol}")
        return float(row["buy_rise"]), float(row["sell_drop"])
    if variant.buy_rise is None or variant.sell_drop is None:
        raise ValueError(f"variant {variant.name} needs thresholds or use_symbol_settings")
    return float(variant.buy_rise), float(variant.sell_drop)


def _metrics_row(symbol: str, result: ControlledSimulationResult) -> dict[str, Any]:
    closed = result.closed_roundtrip_pnls
    return {
        "symbol": symbol,
        "strategy_final_value": result.strategy_final_value,
        "bh_final_value": result.bh_final_value,
        "strategy_return": result.strategy_return,
        "bh_return": result.bh_return,
        "edge_vs_own_buyhold": result.edge,
        "round_trips": result.round_trips,
        "orders": len(result.orders),
        "fees_paid": result.fees_paid,
        "slippage_paid": result.slippage_paid,
        "zero_quantity_signals": result.zero_quantity_signals,
        "rapid_whipsaw_loss_count": result.rapid_whipsaw_loss_count,
        "large_cycle_loss_count": result.large_cycle_loss_count,
        "intrabar_hard_stop_exit_count": result.intrabar_hard_stop_exit_count,
        "intrabar_hard_stop_close_confirmed_exit_count": result.intrabar_hard_stop_close_confirmed_exit_count,
        "intrabar_hard_stop_intraday_recovery_exit_count": result.intrabar_hard_stop_intraday_recovery_exit_count,
        "intrabar_hard_stop_gap_through_exit_count": result.intrabar_hard_stop_gap_through_exit_count,
        "dividends_received": result.dividends_received,
        "bh_dividends_received": result.bh_dividends_received,
        "time_in_market_pct": result.time_in_market_pct,
        "max_drawdown": result.max_drawdown,
        "bh_max_drawdown": result.bh_max_drawdown,
        "mean_closed_roundtrip_pnl": sum(closed) / len(closed) if closed else None,
        "cash": result.cash,
        "shares": result.shares,
    }


def _input_data_quality(bars_by_symbol: Mapping[str, SymbolBars]) -> dict[str, Any]:
    """Summarize session coverage limitations in the effective input bars."""
    quality: dict[str, Any] = {}
    for symbol, bars in bars_by_symbol.items():
        bar_times = bars.open_timestamps if bars.open_timestamps is not None else bars.timestamps
        counts: dict[date, int] = {}
        for ts in bar_times:
            day = _bar_local_date(ts)
            counts[day] = counts.get(day, 0) + 1
        ordered_counts = {day.isoformat(): counts[day] for day in sorted(counts)}
        quality[str(symbol).upper()] = {
            "evaluation_bar_count": len(bars.closes),
            "session_bar_counts": ordered_counts,
            "nonstandard_session_dates": [
                day.isoformat() for day in sorted(counts) if counts[day] != 7
            ],
            "open_timestamps_available": bars.open_timestamps is not None,
            "high_low_available": bars.highs is not None and bars.lows is not None,
            "bar_alignment": bars.bar_alignment,
            "live_alignment_incomplete_bar_count": bars.live_alignment_incomplete_bar_count,
            "live_alignment_missing_component_count": bars.live_alignment_missing_component_count,
            "live_alignment_unexpected_component_count": bars.live_alignment_unexpected_component_count,
            "estimated_shortened_session_dates": [
                day.isoformat() for day in bars.estimated_shortened_session_dates
            ],
            "skipped_shortened_session_dates": [
                day.isoformat() for day in bars.skipped_shortened_session_dates
            ],
            "first_decision_timestamp": bars.timestamps[0].isoformat() if bars.timestamps else None,
            "last_decision_timestamp": bars.timestamps[-1].isoformat() if bars.timestamps else None,
        }
    return quality


def run_strategy_matrix(
    *,
    bars_by_symbol: Mapping[str, SymbolBars],
    variants: Sequence[StrategyVariant],
    symbol_settings: Mapping[str, Mapping[str, float]],
    budget_usd: float = 10_000.0,
    sleeve_count: int | None = None,
    include_orders: bool = False,
    fee_schedule: FeeSchedule | None = None,
    intrabar_hard_stops: bool = False,
) -> dict[str, Any]:
    symbols = [str(symbol).upper() for symbol in bars_by_symbol]
    sleeves = int(sleeve_count or len(symbols) or 1)
    sleeve_budget = float(budget_usd) / max(1, sleeves)
    fees = fee_schedule or default_ibkr_us_stock_schedule()
    rows: list[dict[str, Any]] = []
    for variant in variants:
        per_symbol: list[dict[str, Any]] = []
        simulations: list[tuple[SymbolBars, ControlledSimulationResult]] = []
        recursive_simulations: list[tuple[SymbolBars, ControlledSimulationResult]] = []
        for symbol in symbols:
            bars = bars_by_symbol[symbol]
            buy_rise, sell_drop = _variant_parameters(variant, symbol, symbol_settings)
            result = simulate_controlled_strategy(
                bars.timestamps,
                bars.closes,
                seed_closes=bars.seed_closes,
                buy_rise=buy_rise,
                sell_drop=sell_drop,
                budget_usd=sleeve_budget,
                schedule=fees,
                entry_start_minutes_after_open=variant.entry_start_minutes_after_open,
                entry_confirmations=variant.entry_confirmations,
                min_holding_bars=variant.min_holding_bars,
                cooldown_bars_after_sell=variant.cooldown_bars_after_sell,
                hard_stop_from_entry=variant.hard_stop_from_entry,
                breakeven_stop_after_gain=variant.breakeven_stop_after_gain,
                dividends_by_date=bars.dividends_by_date,
                bar_open_timestamps=bars.open_timestamps,
            )
            recursive_result = None
            if bars.opens is not None:
                recursive_result = simulate_controlled_strategy_next_open(
                    bars.timestamps,
                    bars.closes,
                    opens=bars.opens,
                    open_timestamps=bars.open_timestamps,
                    highs=bars.highs,
                    lows=bars.lows,
                    intrabar_hard_stops=intrabar_hard_stops and variant.hard_stop_from_entry is not None,
                    seed_closes=bars.seed_closes,
                    buy_rise=buy_rise,
                    sell_drop=sell_drop,
                    budget_usd=sleeve_budget,
                    schedule=fees,
                    entry_start_minutes_after_open=variant.entry_start_minutes_after_open,
                    entry_confirmations=variant.entry_confirmations,
                    min_holding_bars=variant.min_holding_bars,
                    cooldown_bars_after_sell=variant.cooldown_bars_after_sell,
                    hard_stop_from_entry=variant.hard_stop_from_entry,
                    breakeven_stop_after_gain=variant.breakeven_stop_after_gain,
                    dividends_by_date=bars.dividends_by_date,
                )
                recursive_simulations.append((bars, recursive_result))
            simulations.append((bars, result))
            row = _metrics_row(symbol, result)
            row["entry_start_minutes_after_open"] = int(variant.entry_start_minutes_after_open)
            row["opening_exclusion_binding"] = (
                any(
                    minutes is not None and minutes < variant.entry_start_minutes_after_open
                    for minutes in (_minutes_after_open(ts) for ts in bars.timestamps)
                )
                if variant.entry_start_minutes_after_open > 0 else None
            )
            row.update(estimate_next_open_execution_cost(
                bars.closes,
                bars.opens,
                result.orders,
                budget_usd=sleeve_budget,
            ))
            row["estimated_next_open_return"] = (
                float(row["strategy_return"]) + float(row["estimated_next_open_return_delta"])
                if row.get("estimated_next_open_return_delta") is not None else None
            )
            row["estimated_next_open_edge"] = (
                float(row["estimated_next_open_return"]) - float(row["bh_return"])
                if row.get("estimated_next_open_return") is not None else None
            )
            if recursive_result is not None:
                recursive_metrics = _metrics_row(symbol, recursive_result)
                recursive_metrics.pop("symbol", None)
                row["recursive_next_open"] = recursive_metrics
                row["recursive_next_open_return"] = recursive_result.strategy_return
                row["recursive_next_open_edge"] = recursive_result.edge
                row["recursive_next_open_return_delta"] = recursive_result.strategy_return - result.strategy_return
                row["recursive_next_open_edge_delta"] = recursive_result.edge - result.edge
                row["recursive_next_open_round_trips"] = recursive_result.round_trips
                row["recursive_next_open_orders"] = len(recursive_result.orders)
                row["recursive_next_open_unfilled_order_count"] = len(recursive_result.unfilled_orders)
                row["recursive_next_open_zero_quantity_signals"] = recursive_result.zero_quantity_signals
                row["recursive_next_open_rapid_whipsaw_loss_count"] = recursive_result.rapid_whipsaw_loss_count
                row["recursive_next_open_large_cycle_loss_count"] = recursive_result.large_cycle_loss_count
                row["recursive_next_open_intrabar_hard_stop_exit_count"] = recursive_result.intrabar_hard_stop_exit_count
                row["recursive_next_open_intrabar_hard_stop_close_confirmed_exit_count"] = recursive_result.intrabar_hard_stop_close_confirmed_exit_count
                row["recursive_next_open_intrabar_hard_stop_intraday_recovery_exit_count"] = recursive_result.intrabar_hard_stop_intraday_recovery_exit_count
                row["recursive_next_open_intrabar_hard_stop_gap_through_exit_count"] = recursive_result.intrabar_hard_stop_gap_through_exit_count
                row["recursive_next_open_fees_paid"] = recursive_result.fees_paid
                row["recursive_next_open_slippage_paid"] = recursive_result.slippage_paid
                row["recursive_next_open_time_in_market_pct"] = recursive_result.time_in_market_pct
                row["recursive_next_open_max_drawdown"] = recursive_result.max_drawdown
            if include_orders:
                row["order_log"] = result.orders
                row["closed_roundtrip_pnls"] = result.closed_roundtrip_pnls
                row["closed_roundtrip_hours"] = result.closed_roundtrip_hours
                if recursive_result is not None:
                    row["recursive_next_open_order_log"] = recursive_result.orders
                    row["recursive_next_open_unfilled_orders"] = recursive_result.unfilled_orders
            per_symbol.append(row)
        invested_symbols = len(per_symbol)
        final_total = sum(float(row["strategy_final_value"]) for row in per_symbol)
        bh_total = sum(float(row["bh_final_value"]) for row in per_symbol)
        assigned_capital = sleeve_budget * invested_symbols
        unassigned_cash = max(0.0, float(budget_usd) - assigned_capital)
        final_total += unassigned_cash
        bh_total += unassigned_cash
        capital_total = float(budget_usd)
        portfolio_max_drawdown = None
        portfolio_bh_max_drawdown = None
        if simulations:
            all_timestamps = sorted({
                ts
                for bars, _result in simulations
                for ts in bars.timestamps
            })
            if all_timestamps:
                portfolio_curve = [float(unassigned_cash)] * len(all_timestamps)
                portfolio_bh_curve = [float(unassigned_cash)] * len(all_timestamps)
                for bars, result in simulations:
                    aligned = _forward_aligned_curve(
                        bars.timestamps,
                        result.equity_curve,
                        all_timestamps,
                        initial_value=sleeve_budget,
                    )
                    aligned_bh = _forward_aligned_curve(
                        bars.timestamps,
                        result.bh_equity_curve,
                        all_timestamps,
                        initial_value=sleeve_budget,
                    )
                    portfolio_curve = [total + value for total, value in zip(portfolio_curve, aligned, strict=True)]
                    portfolio_bh_curve = [total + value for total, value in zip(portfolio_bh_curve, aligned_bh, strict=True)]
                portfolio_max_drawdown = _max_drawdown(portfolio_curve)
                portfolio_bh_max_drawdown = _max_drawdown(portfolio_bh_curve)
        recursive_portfolio_max_drawdown = None
        if recursive_simulations:
            all_recursive_timestamps = sorted({
                ts
                for bars, _result in recursive_simulations
                for ts in bars.timestamps
            })
            if all_recursive_timestamps:
                recursive_curve = [float(unassigned_cash)] * len(all_recursive_timestamps)
                for bars, result in recursive_simulations:
                    aligned = _forward_aligned_curve(
                        bars.timestamps,
                        result.equity_curve,
                        all_recursive_timestamps,
                        initial_value=sleeve_budget,
                    )
                    recursive_curve = [total + value for total, value in zip(recursive_curve, aligned, strict=True)]
                recursive_portfolio_max_drawdown = _max_drawdown(recursive_curve)
        recursive_rows = [row for row in per_symbol if isinstance(row.get("recursive_next_open"), dict)]
        recursive_returns = [float(row["recursive_next_open_return"]) for row in recursive_rows]
        recursive_edges = [float(row["recursive_next_open_edge"]) for row in recursive_rows]
        recursive_return_deltas = [float(row["recursive_next_open_return_delta"]) for row in recursive_rows]
        recursive_edge_deltas = [float(row["recursive_next_open_edge_delta"]) for row in recursive_rows]
        recursive_complete = bool(per_symbol) and len(recursive_rows) == len(per_symbol)
        recursive_final_total = (
            sum(float(row["recursive_next_open"]["strategy_final_value"]) for row in recursive_rows) + unassigned_cash
            if recursive_complete else None
        )
        estimated_nextopen_returns = [
            float(row["estimated_next_open_return"])
            for row in per_symbol
            if row.get("estimated_next_open_return") is not None
        ]
        estimated_nextopen_edges = [
            float(row["estimated_next_open_edge"])
            for row in per_symbol
            if row.get("estimated_next_open_edge") is not None
        ]
        rows.append({
            "variant": variant.name,
            "parameters": {key: value for key, value in asdict(variant).items() if key != "name"},
            "portfolio_final_value": final_total,
            "unassigned_cash_usd": unassigned_cash,
            "portfolio_return": final_total / capital_total - 1.0 if capital_total > 0 else 0.0,
            "buyhold_final_value": bh_total,
            "buyhold_return": bh_total / capital_total - 1.0 if capital_total > 0 else 0.0,
            "mean_edge_vs_own_buyhold": (
                sum(float(row["edge_vs_own_buyhold"]) for row in per_symbol) / invested_symbols if invested_symbols else 0.0
            ),
            "round_trips": sum(int(row["round_trips"]) for row in per_symbol),
            "orders": sum(int(row["orders"]) for row in per_symbol),
            "fees_paid": sum(float(row["fees_paid"]) for row in per_symbol),
            "slippage_paid": sum(float(row["slippage_paid"]) for row in per_symbol),
            "dividends_received": sum(float(row.get("dividends_received") or 0.0) for row in per_symbol),
            "bh_dividends_received": sum(float(row.get("bh_dividends_received") or 0.0) for row in per_symbol),
            "next_open_order_count": sum(int(row.get("next_open_order_count") or 0) for row in per_symbol),
            "next_open_missing_count": sum(int(row.get("next_open_missing_count") or 0) for row in per_symbol),
            "next_open_net_market_cost": sum(float(row.get("next_open_net_market_cost") or 0.0) for row in per_symbol),
            "next_open_adverse_market_cost": sum(float(row.get("next_open_adverse_market_cost") or 0.0) for row in per_symbol),
            "next_open_favorable_market_offset": sum(float(row.get("next_open_favorable_market_offset") or 0.0) for row in per_symbol),
            "mean_estimated_next_open_return": (
                sum(estimated_nextopen_returns) / len(estimated_nextopen_returns)
                if estimated_nextopen_returns else None
            ),
            "mean_estimated_next_open_edge": (
                sum(estimated_nextopen_edges) / len(estimated_nextopen_edges)
                if estimated_nextopen_edges else None
            ),
            "recursive_next_open_portfolio_final_value": recursive_final_total,
            "recursive_next_open_portfolio_return": (
                recursive_final_total / capital_total - 1.0
                if recursive_final_total is not None and capital_total > 0 else None
            ),
            "mean_recursive_next_open_return": (
                sum(recursive_returns) / len(recursive_returns)
                if recursive_returns else None
            ),
            "mean_recursive_next_open_edge": (
                sum(recursive_edges) / len(recursive_edges)
                if recursive_edges else None
            ),
            "mean_recursive_next_open_return_delta": (
                sum(recursive_return_deltas) / len(recursive_return_deltas)
                if recursive_return_deltas else None
            ),
            "mean_recursive_next_open_edge_delta": (
                sum(recursive_edge_deltas) / len(recursive_edge_deltas)
                if recursive_edge_deltas else None
            ),
            "recursive_next_open_round_trips": sum(int(row.get("recursive_next_open_round_trips") or 0) for row in per_symbol),
            "recursive_next_open_orders": sum(int(row.get("recursive_next_open_orders") or 0) for row in per_symbol),
            "recursive_next_open_unfilled_order_count": sum(int(row.get("recursive_next_open_unfilled_order_count") or 0) for row in per_symbol),
            "recursive_next_open_zero_quantity_signals": sum(int(row.get("recursive_next_open_zero_quantity_signals") or 0) for row in per_symbol),
            "recursive_next_open_rapid_whipsaw_loss_count": sum(int(row.get("recursive_next_open_rapid_whipsaw_loss_count") or 0) for row in per_symbol),
            "recursive_next_open_large_cycle_loss_count": sum(int(row.get("recursive_next_open_large_cycle_loss_count") or 0) for row in per_symbol),
            "recursive_next_open_intrabar_hard_stop_exit_count": sum(int(row.get("recursive_next_open_intrabar_hard_stop_exit_count") or 0) for row in per_symbol),
            "recursive_next_open_intrabar_hard_stop_close_confirmed_exit_count": sum(int(row.get("recursive_next_open_intrabar_hard_stop_close_confirmed_exit_count") or 0) for row in per_symbol),
            "recursive_next_open_intrabar_hard_stop_intraday_recovery_exit_count": sum(int(row.get("recursive_next_open_intrabar_hard_stop_intraday_recovery_exit_count") or 0) for row in per_symbol),
            "recursive_next_open_intrabar_hard_stop_gap_through_exit_count": sum(int(row.get("recursive_next_open_intrabar_hard_stop_gap_through_exit_count") or 0) for row in per_symbol),
            "recursive_next_open_fees_paid": sum(float(row.get("recursive_next_open_fees_paid") or 0.0) for row in per_symbol),
            "recursive_next_open_slippage_paid": sum(float(row.get("recursive_next_open_slippage_paid") or 0.0) for row in per_symbol),
            "mean_recursive_next_open_time_in_market_pct": (
                sum(float(row["recursive_next_open"]["time_in_market_pct"]) for row in recursive_rows) / len(recursive_rows)
                if recursive_rows else None
            ),
            "mean_recursive_next_open_max_drawdown": (
                sum(float(row["recursive_next_open"]["max_drawdown"]) for row in recursive_rows) / len(recursive_rows)
                if recursive_rows else None
            ),
            "recursive_next_open_portfolio_max_drawdown": recursive_portfolio_max_drawdown if recursive_complete else None,
            "recursive_next_open_symbol_count": len(recursive_rows),
            "opening_exclusion_binding_symbol_count": sum(1 for row in per_symbol if row.get("opening_exclusion_binding") is True),
            "opening_exclusion_nonbinding_symbol_count": sum(1 for row in per_symbol if row.get("opening_exclusion_binding") is False),
            "zero_quantity_signals": sum(int(row["zero_quantity_signals"]) for row in per_symbol),
            "rapid_whipsaw_loss_count": sum(int(row["rapid_whipsaw_loss_count"]) for row in per_symbol),
            "large_cycle_loss_count": sum(int(row["large_cycle_loss_count"]) for row in per_symbol),
            "mean_time_in_market_pct": (
                sum(float(row["time_in_market_pct"]) for row in per_symbol) / invested_symbols if invested_symbols else 0.0
            ),
            "mean_max_drawdown": (
                sum(float(row["max_drawdown"]) for row in per_symbol) / invested_symbols if invested_symbols else 0.0
            ),
            "mean_bh_max_drawdown": (
                sum(float(row["bh_max_drawdown"]) for row in per_symbol) / invested_symbols if invested_symbols else 0.0
            ),
            "worst_symbol_max_drawdown": max((float(row["max_drawdown"]) for row in per_symbol), default=0.0),
            "worst_symbol_bh_max_drawdown": max((float(row["bh_max_drawdown"]) for row in per_symbol), default=0.0),
            "portfolio_max_drawdown": portfolio_max_drawdown,
            "portfolio_bh_max_drawdown": portfolio_bh_max_drawdown,
            "per_symbol": per_symbol,
        })
    corporate_actions_included = any(bars.corporate_actions_enabled for bars in bars_by_symbol.values())
    return {
        "status": "ok",
        "budget_usd": float(budget_usd),
        "sleeve_count": sleeves,
        "sleeve_budget_usd": sleeve_budget,
        "symbols": symbols,
        "input_data_quality": _input_data_quality(bars_by_symbol),
        "corporate_action_model": (
            "Yahoo hourly closes plus ex-date cash dividends in request-matched split units"
            if corporate_actions_included else "not included"
        ),
        "sizing_model": "independent equal-dollar whole-share sleeves; approximation of live fixed-target machinery",
        "execution_model": (
            "primary fills use the same completed-bar close plus configured slippage; "
            "next-open metrics include both first-order order repricing and a recursive next-open "
            "simulation. Recursive fills use the next hourly open, recompute whole-share buy quantity "
            "from cash at that open, do not revalidate the close-generated signal, keep peak/trough "
            "signal state close-based, and leave final-bar signals unfilled"
        ),
        "intrabar_hard_stop_model": (
            "recursive next-open hard stops use hourly lows; gap-through opens fill at the open, otherwise at the stop; exact intrabar time unknown"
            if intrabar_hard_stops else "not enabled"
        ),
        "cost_model": {
            "description": (
                "shared IBKR fee schedule plus configured slippage; hourly reference prices at inferred "
                "bar-end decision times. Primary close fills have no opening-gap model; recursive "
                "next-open rows approximate hourly open execution but still omit live queueing, "
                "minute-oracle timing, partial fills, and intrabar risk. Rapid-whipsaw duration "
                "uses modeled session intervals when bar opens are available, otherwise "
                "regular-session trading hours. Dividend cash is credited on ex-dates when corporate actions "
                "are enabled, not on payment dates."
            ),
            "commission_plan": fees.plan,
            "commission_min_usd": fees.commission_min_usd,
            "commission_per_share": fees.commission_per_share,
            "buy_slippage_bps": fees.buy_slippage_bps if fees.buy_slippage_bps is not None else fees.slippage_bps,
            "sell_slippage_bps": fees.sell_slippage_bps if fees.sell_slippage_bps is not None else fees.slippage_bps,
        },
        "variants": rows,
    }


def flatten_matrix_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for variant in report.get("variants") or []:
        for symbol_row in variant.get("per_symbol") or []:
            row = {
                "variant": variant.get("variant"),
                "symbol": symbol_row.get("symbol"),
            }
            for key in (
                "strategy_return", "bh_return", "edge_vs_own_buyhold", "round_trips",
                "orders", "fees_paid", "slippage_paid", "zero_quantity_signals",
                "rapid_whipsaw_loss_count", "large_cycle_loss_count", "dividends_received",
                "bh_dividends_received", "next_open_net_market_cost",
                "estimated_next_open_return", "estimated_next_open_edge",
                "recursive_next_open_return", "recursive_next_open_edge",
                "recursive_next_open_return_delta", "recursive_next_open_edge_delta",
                "recursive_next_open_round_trips", "recursive_next_open_orders",
                "recursive_next_open_unfilled_order_count",
                "recursive_next_open_rapid_whipsaw_loss_count",
                "recursive_next_open_large_cycle_loss_count",
                "recursive_next_open_time_in_market_pct", "recursive_next_open_max_drawdown",
                "entry_start_minutes_after_open", "opening_exclusion_binding",
                "time_in_market_pct",
                "max_drawdown", "bh_max_drawdown", "mean_closed_roundtrip_pnl",
                "strategy_final_value", "bh_final_value",
            ):
                row[key] = symbol_row.get(key)
            rows.append(row)
    return rows


def write_matrix_report(report: Mapping[str, Any], *, json_path: Path, csv_path: Path | None = None) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(json_path, json.dumps(report, indent=2))
    if csv_path is None:
        return
    rows = flatten_matrix_rows(report)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0]) if rows else ["variant", "symbol"]
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def load_custom_variants(path: Path | None) -> list[StrategyVariant]:
    if path is None:
        return []
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("variant spec must be a JSON list")
    return [StrategyVariant(**row) for row in raw]


def resolve_strategy_variants(
    *,
    variant_spec: Path | None = None,
    variant_names: str | None = None,
) -> list[StrategyVariant]:
    """Resolve default-name selection plus an optional custom JSON variant list."""
    custom = load_custom_variants(variant_spec)
    if variant_names:
        wanted = {part.strip() for part in variant_names.split(",") if part.strip()}
        variants = [variant for variant in DEFAULT_VARIANTS if variant.name in wanted]
    else:
        variants = list(DEFAULT_VARIANTS)
    variants.extend(custom)
    if not variants:
        raise ValueError("no variants selected")
    return variants


def fee_schedule_from_overrides(
    *,
    commission_plan: str | None = None,
    buy_slippage_bps: float | None = None,
    sell_slippage_bps: float | None = None,
) -> FeeSchedule | None:
    """Build an explicit research fee schedule, or ``None`` for the default."""
    if not (commission_plan or buy_slippage_bps is not None or sell_slippage_bps is not None):
        return None
    base = ibkr_us_stock_schedule(commission_plan) if commission_plan else default_ibkr_us_stock_schedule()
    return replace(
        base,
        buy_slippage_bps=buy_slippage_bps if buy_slippage_bps is not None else base.buy_slippage_bps,
        sell_slippage_bps=sell_slippage_bps if sell_slippage_bps is not None else base.sell_slippage_bps,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run offline whole-share strategy-variant matrix")
    parser.add_argument("--symbols", required=True, help="Comma-separated symbols")
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--config", type=Path, help="Live config used for current_symbol_settings")
    parser.add_argument("--variant-spec", type=Path, help="Optional JSON list of StrategyVariant objects")
    parser.add_argument("--variants", help="Comma-separated default variant names; default all plus custom spec")
    parser.add_argument("--budget-usd", type=float, default=10_000.0)
    parser.add_argument("--sleeve-count", type=int)
    parser.add_argument("--commission-plan", choices=("fixed", "tiered"), help="Override commission plan instead of the calibrated/default schedule")
    parser.add_argument("--buy-slippage-bps", type=float, help="Override adverse BUY slippage assumption")
    parser.add_argument("--sell-slippage-bps", type=float, help="Override adverse SELL slippage assumption")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--include-orders", action="store_true")
    parser.add_argument("--corporate-actions", action="store_true", help="Model ex-date cash dividends in request-matched split units")
    parser.add_argument("--complete-shortened-sessions", action="store_true", help="Estimate omitted final 12:30-13:00 early-close bars from daily closes")
    parser.add_argument("--bar-alignment", choices=("yahoo_hourly", "ibkr_aligned"), default="yahoo_hourly", help="Use direct Yahoo hourly bars or aggregate recent Yahoo 30-minute bars to production IBKR boundaries")
    parser.add_argument("--intrabar-hard-stops", action="store_true", help="Use hourly lows for recursive hard-stop sensitivity")
    args = parser.parse_args(argv)

    symbols = [part.strip().upper() for part in args.symbols.split(",") if part.strip()]
    if not symbols:
        raise SystemExit("--symbols must contain at least one symbol")
    try:
        variants = resolve_strategy_variants(
            variant_spec=args.variant_spec,
            variant_names=args.variants,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    bars = {
        symbol: load_yahoo_symbol_bars(
            symbol,
            start=args.start,
            end=args.end,
            include_corporate_actions=args.corporate_actions,
            complete_shortened_sessions=args.complete_shortened_sessions,
            bar_alignment=args.bar_alignment,
        )
        for symbol in symbols
    }
    needs_settings = any(variant.use_symbol_settings for variant in variants)
    settings = load_symbol_settings(args.config, symbols) if needs_settings else {}
    fee_schedule = fee_schedule_from_overrides(
        commission_plan=args.commission_plan,
        buy_slippage_bps=args.buy_slippage_bps,
        sell_slippage_bps=args.sell_slippage_bps,
    )
    report = run_strategy_matrix(
        bars_by_symbol=bars,
        variants=variants,
        symbol_settings=settings,
        budget_usd=args.budget_usd,
        sleeve_count=args.sleeve_count,
        include_orders=args.include_orders,
        fee_schedule=fee_schedule,
        intrabar_hard_stops=args.intrabar_hard_stops,
    )
    report["window"] = {"start": args.start.isoformat(), "end": args.end.isoformat()}
    report["generated_at_utc"] = datetime.now(ZoneInfo("UTC")).isoformat()
    write_matrix_report(report, json_path=args.out, csv_path=args.csv)
    for row in report["variants"]:
        print(
            f"{row['variant']}: return={row['portfolio_return']:.2%} "
            f"edge={row['mean_edge_vs_own_buyhold']:.2%} trips={row['round_trips']} "
            f"rapid_whipsaws={row['rapid_whipsaw_loss_count']} zero_qty={row['zero_quantity_signals']}"
        )
    print(f"wrote {args.out}")
    if args.csv:
        print(f"wrote {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
