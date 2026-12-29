"""Persisted base-sleeve and shared extra-share allocation accounting."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from math import floor
from pathlib import Path
from typing import Mapping, Sequence

from app.atomic import replace_with_retry
from app.fees import FeeSchedule, default_ibkr_us_stock_schedule, estimate_equity_order_fees


@dataclass
class BaseSleeve:
    base_shares: int = 0
    extra_shares: int = 0
    reserved_cash: float = 0.0


@dataclass
class AllocationState:
    configured_budget_usd: float
    priority: list[str]
    sleeves: dict[str, BaseSleeve] = field(default_factory=dict)
    extra_cash_pool_usd: float = 0.0
    version: int = 1

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "configured_budget_usd": self.configured_budget_usd,
            "priority": list(self.priority),
            "sleeves": {symbol: asdict(sleeve) for symbol, sleeve in self.sleeves.items()},
            "extra_cash_pool_usd": self.extra_cash_pool_usd,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "AllocationState":
        if int(raw.get("version", 0)) != 1:
            raise ValueError("unsupported allocation state version")
        return cls(
            configured_budget_usd=float(raw["configured_budget_usd"]),
            priority=[str(symbol).upper() for symbol in raw["priority"]],
            sleeves={str(symbol).upper(): BaseSleeve(**values) for symbol, values in raw["sleeves"].items()},
            extra_cash_pool_usd=float(raw.get("extra_cash_pool_usd", 0.0)),
        )


def _buy_cost(shares: int, price: float, schedule: FeeSchedule) -> float:
    if shares <= 0:
        return 0.0
    fees = estimate_equity_order_fees("BUY", shares, price, schedule)["total"]
    return shares * price + fees


def initialize_allocation(
    symbols: Sequence[str], prices: Mapping[str, float], budget_usd: float,
    *, schedule: FeeSchedule | None = None,
) -> AllocationState:
    ordered = list(dict.fromkeys(str(symbol).upper() for symbol in symbols))
    if not ordered or budget_usd <= 0:
        raise ValueError("at least one symbol and a positive USD budget are required")
    schedule = schedule or default_ibkr_us_stock_schedule()
    per_base = float(budget_usd) / len(ordered)
    sleeves: dict[str, BaseSleeve] = {}
    spent = 0.0
    for symbol in ordered:
        price = float(prices.get(symbol, 0.0))
        if price <= 0:
            raise ValueError(f"missing or invalid price for {symbol}")
        shares = floor(per_base / price)
        while shares > 0 and _buy_cost(shares, price, schedule) > per_base + 1e-8:
            shares -= 1
        if shares < 1:
            raise ValueError(f"base allocation cannot buy one whole share of {symbol} after fees")
        spent += _buy_cost(shares, price, schedule)
        sleeves[symbol] = BaseSleeve(base_shares=shares)
    return AllocationState(
        configured_budget_usd=float(budget_usd), priority=ordered, sleeves=sleeves,
        extra_cash_pool_usd=max(0.0, float(budget_usd) - spent),
    )


def buy_next_extra_share(
    state: AllocationState, *, prices: Mapping[str, float], bounce_signals: Mapping[str, bool],
    schedule: FeeSchedule | None = None,
) -> str | None:
    """Buy one affordable extra share for the first signaled priority symbol."""
    schedule = schedule or default_ibkr_us_stock_schedule()
    for symbol in state.priority:
        if not bounce_signals.get(symbol, False) or symbol not in state.sleeves:
            continue
        price = float(prices.get(symbol, 0.0))
        cost = _buy_cost(1, price, schedule) if price > 0 else float("inf")
        if cost <= state.extra_cash_pool_usd + 1e-8:
            state.extra_cash_pool_usd -= cost
            state.sleeves[symbol].extra_shares += 1
            return symbol
    return None


def record_normal_sell(
    state: AllocationState, symbol: str, *, price: float,
    current_holdings_value_after_sell: float, schedule: FeeSchedule | None = None,
    actual_fees_usd: float | None = None,
) -> dict[str, float]:
    """Close one combined position and attribute net proceeds to base/extra."""
    key = str(symbol).upper()
    sleeve = state.sleeves[key]
    total = sleeve.base_shares + sleeve.extra_shares
    if total <= 0 or price <= 0:
        raise ValueError("cannot record a sell without shares and a positive price")
    schedule = schedule or default_ibkr_us_stock_schedule()
    modeled_fees = estimate_equity_order_fees("SELL", total, price, schedule)
    fee = float(actual_fees_usd) if actual_fees_usd is not None else sum(
        value for key, value in modeled_fees.items() if key != "slippage"
    )
    net = max(0.0, total * float(price) - fee)
    base_proceeds = net * sleeve.base_shares / total
    extra_proceeds = net - base_proceeds
    reserved_cash = sum(row.reserved_cash for row in state.sleeves.values())
    available_room = max(0.0, state.configured_budget_usd - max(0.0, current_holdings_value_after_sell)
                        - reserved_cash - state.extra_cash_pool_usd)
    base_kept = min(base_proceeds, available_room)
    extra_kept = min(extra_proceeds, max(0.0, available_room - base_kept))
    sleeve.reserved_cash += base_kept
    state.extra_cash_pool_usd += extra_kept
    sleeve.base_shares = 0
    sleeve.extra_shares = 0
    return {"net_proceeds_usd": net, "base_proceeds_usd": base_kept, "extra_proceeds_usd": extra_kept}


def sync_allocation_state(
    *,
    priority: Sequence[str],
    targets: Mapping[str, int],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    cash_usd: float,
    budget_usd: float,
    existing: AllocationState | None = None,
    schedule: FeeSchedule | None = None,
) -> AllocationState:
    """Refresh share accounting and only pool budget left after all Base shares.

    ``cash_usd`` may include account cash above the user's bot budget. The
    Extra pool must therefore be capped by both available cash and the bot
    budget after reserving the full cost of missing Base shares.
    """
    schedule = schedule or default_ibkr_us_stock_schedule()
    ordered = list(dict.fromkeys(str(symbol).upper() for symbol in priority))
    sleeves: dict[str, BaseSleeve] = {}
    base_gap_value = 0.0
    invested = 0.0
    for symbol in ordered:
        held = max(0.0, float(positions.get(symbol, positions.get(symbol.lower(), 0.0)) or 0.0))
        target = max(0, int(targets.get(symbol, 0)))
        price = max(0.0, float(prices.get(symbol, prices.get(symbol.lower(), 0.0)) or 0.0))
        whole_held = int(floor(held + 1e-9))
        base_held = min(whole_held, target)
        extra_held = max(0, whole_held - target)
        old = existing.sleeves.get(symbol) if existing is not None else None
        reserved = max(0.0, float(old.reserved_cash)) if old is not None else 0.0
        gap_shares = max(0, target - base_held)
        gap_value = _buy_cost(gap_shares, price, schedule)
        # Keep this amount committed to the missing Base shares, including
        # their estimated fees, before assigning any money to Extra shares.
        reserved = min(reserved, gap_value)
        base_gap_value += gap_value
        invested += held * price
        sleeves[symbol] = BaseSleeve(base_shares=base_held, extra_shares=extra_held,
                                     reserved_cash=reserved)
    effective = min(max(0.0, float(budget_usd)), max(0.0, float(cash_usd)) + invested)
    remaining_after_base = max(0.0, effective - invested - base_gap_value)
    cash_after_base = max(0.0, float(cash_usd) - base_gap_value)
    if existing is None:
        extra_pool = min(
            cash_after_base,
            remaining_after_base,
        )
    else:
        # Keep the already-accounted shared pool across worker cycles. A
        # normal sell deliberately puts Extra proceeds in this pool while
        # keeping Base proceeds reserved; recomputing from the full target
        # gap would incorrectly absorb those Extra proceeds again.
        extra_pool = min(
            max(0.0, float(existing.extra_cash_pool_usd)),
            cash_after_base,
            remaining_after_base,
        )
    return AllocationState(
        configured_budget_usd=float(budget_usd), priority=ordered, sleeves=sleeves,
        extra_cash_pool_usd=extra_pool,
    )


def all_base_shares_funded(
    priority: Sequence[str],
    targets: Mapping[str, int],
    positions: Mapping[str, float],
) -> bool:
    """Whether every positive Base target in priority order is held in full."""
    required = [
        (str(symbol).upper(), max(0, int(targets.get(str(symbol).upper(), targets.get(str(symbol), 0)) or 0)))
        for symbol in priority
    ]
    required = [(symbol, target) for symbol, target in required if target > 0]
    if not required:
        return False
    return all(
        int(floor(max(0.0, float(positions.get(symbol, positions.get(symbol.lower(), 0.0)) or 0.0)) + 1e-9))
        >= target
        for symbol, target in required
    )


class AllocationStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> AllocationState | None:
        if not self.path.is_file():
            return None
        return AllocationState.from_dict(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self, state: AllocationState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(json.dumps(state.to_dict(), indent=2), encoding="utf-8")
        replace_with_retry(temp, self.path)
