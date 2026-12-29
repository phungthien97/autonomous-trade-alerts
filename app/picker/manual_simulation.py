"""Independent manual settings optimization and combined portfolio replay."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from math import floor
from pathlib import Path
from typing import Mapping, Sequence

from app.fees import FeeSchedule, default_ibkr_us_stock_schedule, estimate_equity_order_fees
from app.picker.bars import HourlyBarProvider, SkipSymbol, fetch_symbol_with_retries
from app.picker.rank_symbol import rank_one_symbol
from app.picker.simulator import SEED_BAR_COUNT, _buy_quantity, _commission_fees
from app.picker.windows import (
    DateWindow,
    filter_hourly_closes,
    filter_regular_hours_hourly_closes,
    ranking_windows,
)


@dataclass(frozen=True)
class ManualSymbolBars:
    symbol: str
    optimize_closes: tuple[float, ...]
    score_timestamps: tuple[datetime | date, ...]
    score_closes: tuple[float, ...]
    optimize_seed: tuple[float, ...]
    score_seed: tuple[float, ...]


@dataclass(frozen=True)
class CombinedPortfolioResult:
    budget_usd: float
    final_value_usd: float
    return_pct: float
    final_cash_usd: float
    shared_extra_cash_usd: float
    base_cash_usd: Mapping[str, float]
    base_shares: Mapping[str, int]
    extra_shares: Mapping[str, int]
    parked_profit_usd: float
    fees_paid_usd: float
    slippage_paid_usd: float
    orders: tuple[dict, ...]
    reasons: tuple[dict, ...]

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ManualSimulationReport:
    ready: bool
    reason: str
    unresolved_symbols: tuple[str, ...]
    optimize_window: str
    score_window: str
    effective_budget_usd: float
    per_symbol: tuple[dict, ...] = ()
    combined: CombinedPortfolioResult | None = None
    as_of: str = ""

    def as_dict(self) -> dict:
        return {
            "ready": self.ready,
            "reason": self.reason,
            "unresolved_symbols": list(self.unresolved_symbols),
            "optimize_window": self.optimize_window,
            "score_window": self.score_window,
            "effective_budget_usd": self.effective_budget_usd,
            "per_symbol": list(self.per_symbol),
            "combined": self.combined.as_dict() if self.combined else None,
            "as_of": self.as_of,
        }


def fetch_manual_bars(
    symbols: Sequence[str],
    provider: HourlyBarProvider,
    *,
    as_of: date | datetime,
    attempts: int = 3,
) -> tuple[dict[str, ManualSymbolBars], list[tuple[str, str]], DateWindow, DateWindow]:
    """Fetch manual symbols independently; preserve score timestamps for replay."""
    windows = ranking_windows(as_of)
    fetch_start = min(windows.optimize.start, windows.score.start) - timedelta(days=14)
    fetch_end = max(windows.optimize.end, windows.score.end)
    good: dict[str, ManualSymbolBars] = {}
    skipped: list[tuple[str, str]] = []
    for symbol in symbols:
        try:
            rows = fetch_symbol_with_retries(provider, symbol, fetch_start, fetch_end, attempts)
            rows.sort(key=lambda row: row[0].isoformat() if hasattr(row[0], "isoformat") else str(row[0]))
            times, prices = filter_regular_hours_hourly_closes(
                [row[0] for row in rows], [float(row[1]) for row in rows]
            )
            opt_times, opt = filter_hourly_closes(
                times, prices, windows.optimize.start, windows.optimize.end
            )
            score_times, score = filter_hourly_closes(
                times, prices, windows.score.start, windows.score.end
            )
            _, opt_seed = filter_hourly_closes(
                times, prices, fetch_start, windows.optimize.start - timedelta(days=1)
            )
            _, score_seed = filter_hourly_closes(
                times, prices, fetch_start, windows.score.start - timedelta(days=1)
            )
            if len(opt) < 2 or len(score) < 2:
                skipped.append((symbol, "insufficient_bars"))
                continue
            if len(opt_seed) < SEED_BAR_COUNT or len(score_seed) < SEED_BAR_COUNT:
                skipped.append((symbol, "insufficient_seed_bars"))
                continue
            good[symbol] = ManualSymbolBars(
                symbol=symbol,
                optimize_closes=tuple(opt),
                score_timestamps=tuple(score_times),
                score_closes=tuple(score),
                optimize_seed=tuple(opt_seed[-SEED_BAR_COUNT:]),
                score_seed=tuple(score_seed[-SEED_BAR_COUNT:]),
            )
        except SkipSymbol as exc:
            skipped.append((symbol, exc.reason))
    return good, skipped, windows.optimize, windows.score


def simulate_manual_portfolio(
    *,
    symbols: Sequence[str],
    bars: Mapping[str, ManualSymbolBars],
    settings: Mapping[str, tuple[float, float]],
    budget_usd: float,
    schedule: FeeSchedule | None = None,
) -> CombinedPortfolioResult:
    """Replay base sleeves and one shared extra-share pool in priority order."""
    fees = schedule or default_ibkr_us_stock_schedule()
    priority = list(symbols)
    budget = max(0.0, float(budget_usd))
    slot = budget / len(priority)
    first_price = {symbol: float(bars[symbol].score_closes[0]) for symbol in priority}
    base_targets: dict[str, int] = {}
    base_cash = {symbol: slot for symbol in priority}
    base_qty = {symbol: 0 for symbol in priority}
    extra_qty = {symbol: 0 for symbol in priority}
    base_basis = {symbol: 0.0 for symbol in priority}
    extra_basis = {symbol: 0.0 for symbol in priority}
    trough: dict[str, float | None] = {
        symbol: min(bars[symbol].score_seed[-SEED_BAR_COUNT:]) for symbol in priority
    }
    peak: dict[str, float | None] = {symbol: None for symbol in priority}
    last_price = dict(first_price)
    for symbol in priority:
        base_targets[symbol] = _buy_quantity(slot, first_price[symbol], fees)[0]

    all_times = sorted({stamp for symbol in priority for stamp in bars[symbol].score_timestamps})
    price_at: dict[datetime | date, dict[str, float]] = {}
    for symbol in priority:
        for stamp, price in zip(bars[symbol].score_timestamps, bars[symbol].score_closes, strict=True):
            price_at.setdefault(stamp, {})[symbol] = float(price)

    extra_pool = 0.0
    parked = fees_paid = slippage_paid = 0.0
    orders: list[dict] = []
    reasons: list[dict] = []

    def total_cash() -> float:
        return extra_pool + sum(base_cash.values())

    def invested_basis() -> float:
        return sum(base_basis.values()) + sum(extra_basis.values())

    def deposit(amount: float, destination: str, symbol: str | None = None) -> None:
        nonlocal extra_pool, parked
        capacity = max(0.0, budget - total_cash() - invested_basis())
        credited = min(max(0.0, amount), capacity)
        parked += max(0.0, amount - credited)
        if destination == "base" and symbol is not None:
            base_cash[symbol] += credited
        else:
            extra_pool += credited

    def buy(symbol: str, quantity: int, price: float, bucket: str, stamp: datetime | date) -> bool:
        nonlocal extra_pool, fees_paid, slippage_paid
        buy_slippage = fees.buy_slippage_bps if fees.buy_slippage_bps is not None else fees.slippage_bps
        fill = price * (1.0 + buy_slippage / 10_000.0)
        fee = _commission_fees("BUY", quantity, fill, fees)
        cost = quantity * fill + fee
        available = base_cash[symbol] if bucket == "base" else extra_pool
        if cost > available + 1e-9:
            return False
        if bucket == "base":
            base_cash[symbol] -= cost
            base_qty[symbol] += quantity
            base_basis[symbol] += cost
        else:
            extra_pool -= cost
            extra_qty[symbol] += quantity
            extra_basis[symbol] += cost
        slippage = (fill - price) * quantity
        fees_paid += fee
        slippage_paid += slippage
        orders.append({
            "timestamp": stamp.isoformat(), "symbol": symbol, "side": "BUY",
            "quantity": quantity, "reference_price": price, "fill_price": fill,
            "fees": fee, "slippage": slippage, "bucket": bucket,
        })
        return True

    for stamp in all_times:
        prices = price_at[stamp]
        for symbol in priority:
            if symbol in prices:
                last_price[symbol] = prices[symbol]
        # Existing positions sell first. Base proceeds return to their sleeve;
        # extra proceeds return to the one shared pool.
        for symbol in priority:
            if symbol not in prices or base_qty[symbol] + extra_qty[symbol] <= 0:
                continue
            price = prices[symbol]
            peak[symbol] = max(float(peak[symbol] or price), price)
            sell_drop = float(settings[symbol][1])
            trigger = float(peak[symbol]) * (1.0 - sell_drop)
            if price > trigger:
                continue
            base_sold, extra_sold = base_qty[symbol], extra_qty[symbol]
            quantity = base_sold + extra_sold
            sell_slippage = fees.sell_slippage_bps if fees.sell_slippage_bps is not None else fees.slippage_bps
            fill = price * (1.0 - sell_slippage / 10_000.0)
            fee = _commission_fees("SELL", quantity, fill, fees)
            proceeds = max(0.0, quantity * fill - fee)
            base_proceeds = proceeds * (base_sold / quantity) if quantity else 0.0
            extra_proceeds = proceeds - base_proceeds
            base_removed = base_basis[symbol]
            extra_removed = extra_basis[symbol]
            base_basis[symbol] = extra_basis[symbol] = 0.0
            base_qty[symbol] = extra_qty[symbol] = 0
            peak[symbol] = None
            trough[symbol] = price
            deposit(base_proceeds, "base", symbol)
            deposit(extra_proceeds, "extra")
            slippage = (price - fill) * quantity
            fees_paid += fee
            slippage_paid += slippage
            orders.append({
                "timestamp": stamp.isoformat(), "symbol": symbol, "side": "SELL",
                "quantity": quantity, "reference_price": price, "fill_price": fill,
                "fees": fee, "slippage": slippage, "bucket": "base_and_extra",
                "base_cost_basis_removed": base_removed,
                "extra_cost_basis_removed": extra_removed,
            })
            reasons.append({"timestamp": stamp.isoformat(), "symbol": symbol, "reason": "sell_signal"})

        buy_signals: list[str] = []
        for symbol in priority:
            if symbol not in prices or base_qty[symbol] + extra_qty[symbol] > 0:
                continue
            price = prices[symbol]
            trough[symbol] = min(float(trough[symbol] or price), price)
            buy_rise = float(settings[symbol][0])
            if price + 1e-9 < float(trough[symbol]) * (1.0 + buy_rise):
                continue
            target = base_targets[symbol]
            if target <= 0:
                reasons.append({"timestamp": stamp.isoformat(), "symbol": symbol,
                                "reason": "base_slice_cannot_buy_one_share"})
                continue
            if not buy(symbol, target, price, "base", stamp):
                reasons.append({"timestamp": stamp.isoformat(), "symbol": symbol,
                                "reason": "wait_for_full_base_position_budget"})
                continue
            # Any whole-share remainder from the base slice becomes shared cash.
            released = base_cash[symbol]
            base_cash[symbol] = 0.0
            extra_pool += released
            peak[symbol] = price
            trough[symbol] = None
            buy_signals.append(symbol)
            reasons.append({"timestamp": stamp.isoformat(), "symbol": symbol, "reason": "base_bounce_buy"})

        # At most one extra share per hourly signal event, in list priority.
        for symbol in priority:
            if symbol not in buy_signals:
                continue
            price = prices[symbol]
            if not _buy_quantity(extra_pool, price, fees)[0]:
                continue
            if buy(symbol, 1, price, "extra", stamp):
                reasons.append({"timestamp": stamp.isoformat(), "symbol": symbol, "reason": "priority_extra_buy"})
                break

    cash = total_cash()
    marked = sum((base_qty[symbol] + extra_qty[symbol]) * last_price[symbol] for symbol in priority)
    final_value = cash + marked + parked
    return CombinedPortfolioResult(
        budget_usd=budget,
        final_value_usd=final_value,
        return_pct=(final_value / budget - 1.0) if budget else 0.0,
        final_cash_usd=cash,
        shared_extra_cash_usd=extra_pool,
        base_cash_usd=dict(base_cash),
        base_shares=dict(base_qty),
        extra_shares=dict(extra_qty),
        parked_profit_usd=parked,
        fees_paid_usd=fees_paid,
        slippage_paid_usd=slippage_paid,
        orders=tuple(orders),
        reasons=tuple(reasons),
    )


def run_manual_simulation(
    symbols: Sequence[str],
    *,
    provider: HourlyBarProvider,
    budget_usd: float,
    as_of: date | datetime,
    attempts: int = 3,
    schedule: FeeSchedule | None = None,
) -> ManualSimulationReport:
    """Optimize symbols separately, then score their shared account portfolio."""
    ordered = list(dict.fromkeys(str(symbol).strip().upper() for symbol in symbols if str(symbol).strip()))
    if not ordered or len(ordered) > 5:
        return ManualSimulationReport(False, "choose_between_one_and_five_symbols", tuple(ordered), "", "", budget_usd, as_of=_as_of_text(as_of))
    bars, skipped, opt_window, score_window = fetch_manual_bars(
        ordered, provider, as_of=as_of, attempts=attempts
    )
    opt_label = f"{opt_window.start.isoformat()}..{opt_window.end.isoformat()}"
    score_label = f"{score_window.start.isoformat()}..{score_window.end.isoformat()}"
    if skipped:
        return ManualSimulationReport(
            False, "data_incomplete", tuple(symbol for symbol, _reason in skipped),
            opt_label, score_label, float(budget_usd),
            per_symbol=tuple({"symbol": s, "skipped": True, "reason": r} for s, r in skipped),
            as_of=_as_of_text(as_of),
        )
    slot = max(0.0, float(budget_usd)) / len(ordered)
    settings: dict[str, tuple[float, float]] = {}
    per_symbol: list[dict] = []
    for symbol in ordered:
        item = bars[symbol]
        result = rank_one_symbol(
            item.optimize_closes,
            item.score_closes,
            initial_cash=slot,
            opt_seed_closes=item.optimize_seed,
            score_seed_closes=item.score_seed,
        )
        if result.skipped:
            return ManualSimulationReport(
                False, "optimization_failed", (symbol,), opt_label, score_label,
                float(budget_usd), per_symbol=tuple(per_symbol + [{"symbol": symbol,
                    "skipped": True, "reason": result.reason}]), as_of=_as_of_text(as_of),
            )
        settings[symbol] = (float(result.buy_rise), float(result.sell_drop))
        per_symbol.append({
            "symbol": symbol,
            "skipped": False,
            "base_budget_usd": slot,
            "buy_rise": result.buy_rise,
            "sell_drop": result.sell_drop,
            "individual_return": result.strategy_return,
            "buy_and_hold_return": result.bh_return,
            "last_price": item.score_closes[-1],
            "fees_paid": result.fees_paid,
            "slippage_paid": result.slippage_paid,
            "orders": result.orders,
        })
    combined = simulate_manual_portfolio(
        symbols=ordered, bars=bars, settings=settings,
        budget_usd=budget_usd, schedule=schedule,
    )
    return ManualSimulationReport(
        True, "ready", (), opt_label, score_label, float(budget_usd),
        per_symbol=tuple(per_symbol), combined=combined, as_of=_as_of_text(as_of),
    )


def _as_of_text(as_of: date | datetime) -> str:
    return as_of.isoformat()


def persist_manual_simulation(
    paths, report: ManualSimulationReport, *, queue_pending: bool = False,
    apply_after: datetime | None = None,
    pending_notes: str = "manual settings refresh",
) -> None:
    """Save report and only write settings when every symbol completed."""
    import json

    report_path = Path(paths.state_dir) / "manual_simulation.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    manual_path = Path(paths.state_dir) / "manual_list.json"
    payload = json.loads(manual_path.read_text(encoding="utf-8"))
    previous_settings = {
        str(row.get("symbol")): {
            "buy_rise": row.get("buy_rise"), "sell_drop": row.get("sell_drop"),
        }
        for row in payload.get("symbols", [])
        if row.get("symbol")
    }
    report_payload = report.as_dict()
    if report.ready:
        report_payload["previous_settings"] = previous_settings
    temp_report = report_path.with_suffix(".json.tmp")
    temp_report.write_text(json.dumps(report_payload, indent=2) + "\n", encoding="utf-8")
    temp_report.replace(report_path)
    if report.ready:
        settings_by_symbol = {row["symbol"]: row for row in report.per_symbol}
        for row in payload.get("symbols", []):
            result = settings_by_symbol[row["symbol"]]
            row["buy_rise"] = result["buy_rise"]
            row["sell_drop"] = result["sell_drop"]
            row["settings_source"] = "simulation"
        payload["simulation_status"] = "ready"
        payload.pop("simulation_error", None)
        payload["simulation_results"] = list(report.per_symbol)
    else:
        payload["simulation_status"] = report.reason
        payload["simulation_error"] = list(report.unresolved_symbols)
    payload["simulation_run"] = report_path.name
    temp_manual = manual_path.with_suffix(".json.tmp")
    temp_manual.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temp_manual.replace(manual_path)
    if report.ready and queue_pending:
        from datetime import time
        from zoneinfo import ZoneInfo

        from app.picker.manual_retry import _queue_manual_pending

        as_of = datetime.fromisoformat(report.as_of) if report.as_of else datetime.now(ZoneInfo("America/New_York"))
        if isinstance(as_of, date) and not isinstance(as_of, datetime):
            as_of = datetime.combine(as_of, time(0), tzinfo=ZoneInfo("America/New_York"))
        _queue_manual_pending(
            paths, list(payload.get("symbols") or []), payload, as_of,
            notes=pending_notes, apply_after=apply_after,
        )
