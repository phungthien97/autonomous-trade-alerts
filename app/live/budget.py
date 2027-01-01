"""Trading budget: wallet size for live buys (separate from full IBKR equity).

effective buy pool = min(max(0, budget - invested), spendable_usd)
Save+REBALANCE equalizes active sleeves to deployable/N where
deployable = budget - exit_only invested (orders). Reduce is cash-out-only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import floor
from typing import Any, Mapping, Sequence

from app.fees import default_ibkr_us_stock_schedule, estimate_equity_order_fees
from app.live.order_protection import reference_buy_cost_cap


def invested_usd(
    positions: Mapping[str, float],
    prices: Mapping[str, float],
) -> float:
    """USD mark of current long stock (share prices are USD)."""
    total = 0.0
    for sym, qty in positions.items():
        shares = float(qty)
        if shares <= 1e-9:
            continue
        try:
            px = float(prices[sym])
        except (KeyError, TypeError, ValueError):
            continue
        if px > 0:
            total += shares * px
    return max(0.0, total)


def unused_budget(budget_usd: float, invested: float) -> float:
    """Room left in the wallet before cash clamp."""
    return max(0.0, float(budget_usd) - max(0.0, float(invested)))


@dataclass(frozen=True)
class BudgetState:
    configured_usd: float
    available_bot_usd: float
    effective_usd: float
    unallocated_profit_usd: float


def budget_state(configured_usd: float, *, cash_usd: float, invested_usd: float) -> BudgetState:
    """Apply the hard cap to current bot money, after market gains or losses."""
    configured = max(0.0, float(configured_usd))
    available = max(0.0, float(cash_usd)) + max(0.0, float(invested_usd))
    return BudgetState(
        configured_usd=configured,
        available_bot_usd=available,
        effective_usd=min(configured, available),
        unallocated_profit_usd=max(0.0, available - configured),
    )


def deployable_budget_usd(
    budget_usd: float,
    exit_only_invested_usd: float = 0.0,
) -> float:
    """Wallet still available for active (non-exit-only) sleeves.

    Soft-rotate keeps dropped names long until a SELL; that capital still
    counts against the trading budget, so Save & rebalance / equal targets
    must size from what is left.
    """
    return max(0.0, float(budget_usd) - max(0.0, float(exit_only_invested_usd)))


def effective_buy_pool(
    budget_usd: float,
    *,
    invested_usd: float,
    spendable_usd: float,
) -> float:
    """USD available for new flat BUYs from an explicit hard wallet.

    Missing budgets must be rejected by the caller before order sizing; this
    helper deliberately has no whole-account-cash fallback. Explicit zero is
    a real budget and therefore leaves no buy pool.
    """
    spendable = max(0.0, float(spendable_usd))
    unused = max(0.0, float(budget_usd) - max(0.0, float(invested_usd)))
    return min(unused, spendable)


def equal_sleeve_target_usd(
    budget_usd: float,
    n_symbols: int,
    *,
    exit_only_invested_usd: float = 0.0,
) -> float:
    """Per-sleeve equal target = deployable budget / N."""
    n = int(n_symbols)
    if n <= 0:
        return 0.0
    return deployable_budget_usd(float(budget_usd), exit_only_invested_usd) / float(n)


def reserve_underweight_longs_usd(
    budget_usd: float,
    *,
    symbols: Sequence[str],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    exit_only_invested_usd: float = 0.0,
    target_shares: Mapping[str, int] | None = None,
) -> float:
    """USD that must stay free to top underweight longs up to deployable/N.

    Without this, flat signal buys spend the gap that belongs to names like P
    sitting at 70k of a 100k sleeve target.
    """
    syms = [str(s).upper() for s in symbols if str(s).strip()]
    if not syms or float(budget_usd) <= 0:
        return 0.0
    target = equal_sleeve_target_usd(
        float(budget_usd),
        len(syms),
        exit_only_invested_usd=exit_only_invested_usd,
    )
    reserved = 0.0
    for sym in syms:
        shares = float(positions.get(sym, 0.0) or 0.0)
        if shares <= 1e-9:
            continue
        try:
            px = float(prices[sym])
        except (KeyError, TypeError, ValueError):
            continue
        if px <= 0:
            continue
        if target_shares is not None:
            target_qty = max(0, int((target_shares or {}).get(sym, 0) or 0))
            whole_held = int(floor(shares + 1e-9))
            gap_shares = max(0, target_qty - whole_held)
            if gap_shares > 0:
                reserved += gap_shares * px + estimate_equity_order_fees(
                    "BUY",
                    gap_shares,
                    px,
                    default_ibkr_us_stock_schedule(),
                )["total"]
            continue
        gap = target - shares * px
        if gap > 1e-6:
            reserved += gap
    return reserved


def flat_buy_pool_usd(
    budget_usd: float | None,
    *,
    symbols: Sequence[str],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    invested_usd: float,
    spendable_usd: float,
    exit_only_invested_usd: float = 0.0,
    target_shares: Mapping[str, int] | None = None,
) -> float:
    """Signal-buy pool for flats after reserving fixed-share long top-ups."""
    raw = effective_buy_pool(
        budget_usd,
        invested_usd=invested_usd,
        spendable_usd=spendable_usd,
    )
    if budget_usd is None:
        return raw
    reserved = reserve_underweight_longs_usd(
        float(budget_usd),
        symbols=symbols,
        positions=positions,
        prices=prices,
        exit_only_invested_usd=exit_only_invested_usd,
        target_shares=target_shares,
    )
    return max(0.0, raw - reserved)


def withdrawable_cash_usd(
    *,
    cash_usd: float,
    budget_usd: float | None,
    invested_usd: float,
) -> float:
    """Rough IBKR cash not needed to support the current budget.

    After a reduce, invested <= budget; idle cash above that support is
    withdrawable. Conservative: cash minus max(0, budget - invested) reserved.
    """
    cash = max(0.0, float(cash_usd))
    if budget_usd is None:
        return 0.0
    reserved = max(0.0, float(budget_usd) - max(0.0, float(invested_usd)))
    return max(0.0, cash - reserved)


@dataclass(frozen=True)
class ReduceSell:
    symbol: str
    shares: float
    price: float
    notional: float


def plan_reduce_to_budget(
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    *,
    budget_usd: float,
    invested: float | None = None,
) -> list[ReduceSell]:
    """Whole-share SELLs to bring invested USD down to ``budget_usd``.

    Budget 0 → sell all longs. Otherwise pro-rata by current notional, rounded
    to whole shares (may leave a few dollars of residual over-invest).
    """
    target = max(0.0, float(budget_usd))
    longs: list[tuple[str, float, float, float]] = []
    for sym, qty in positions.items():
        shares = float(qty)
        if shares <= 1e-9:
            continue
        try:
            px = float(prices[sym])
        except (KeyError, TypeError, ValueError):
            continue
        if px <= 0:
            continue
        longs.append((str(sym), shares, px, shares * px))
    if not longs:
        return []
    current = float(invested) if invested is not None else sum(n for *_, n in longs)
    if current <= target + 1e-6:
        return []
    if target <= 1e-9:
        return [
            ReduceSell(symbol=sym, shares=shares, price=px, notional=shares * px)
            for sym, shares, px, _ in longs
        ]

    excess = current - target
    sells: list[ReduceSell] = []
    # First pass: pro-rata floor shares.
    planned: list[tuple[str, float, float, float]] = []  # sym, sell_shares, px, notional
    for sym, shares, px, notional in longs:
        weight = notional / current if current > 0 else 0.0
        raw_sell = excess * weight / px
        sell_shares = float(floor(raw_sell))
        sell_shares = min(sell_shares, shares)
        if sell_shares >= 1:
            planned.append((sym, sell_shares, px, sell_shares * px))
    sold = sum(n for *_, n in planned)
    # If still short of excess due to flooring, sell 1 more share from largest leftovers.
    remain = excess - sold
    if remain > px_eps(longs):
        leftovers = sorted(
            (
                (sym, shares, px, notional)
                for sym, shares, px, notional in longs
                if shares - _sold_shares(planned, sym) >= 1
            ),
            key=lambda row: -(row[3]),
        )
        for sym, shares, px, _ in leftovers:
            if remain <= 1e-6:
                break
            already = _sold_shares(planned, sym)
            if already + 1 > shares + 1e-9:
                continue
            planned = _bump_sell(planned, sym, px, already + 1.0)
            remain -= px
    for sym, sell_shares, px, notional in planned:
        if sell_shares >= 1:
            sells.append(
                ReduceSell(symbol=sym, shares=float(sell_shares), price=px, notional=notional)
            )
    return sells


def px_eps(longs: Sequence[tuple[str, float, float, float]]) -> float:
    if not longs:
        return 0.0
    return min(px for _, _, px, _ in longs) * 0.5


def _sold_shares(planned: Sequence[tuple[str, float, float, float]], symbol: str) -> float:
    for sym, sh, _, _ in planned:
        if sym == symbol:
            return float(sh)
    return 0.0


def _bump_sell(
    planned: list[tuple[str, float, float, float]],
    symbol: str,
    price: float,
    new_shares: float,
) -> list[tuple[str, float, float, float]]:
    out: list[tuple[str, float, float, float]] = []
    found = False
    for sym, sh, px, _ in planned:
        if sym == symbol:
            out.append((sym, new_shares, price, new_shares * price))
            found = True
        else:
            out.append((sym, sh, px, sh * px))
    if not found:
        out.append((symbol, new_shares, price, new_shares * price))
    return out


@dataclass(frozen=True)
class RebalanceOrder:
    symbol: str
    side: str  # "BUY" | "SELL"
    shares: float
    price: float
    notional: float
    target_usd: float
    current_usd: float
    target_shares: float | None = None


@dataclass(frozen=True)
class RebalanceSkip:
    symbol: str
    reason: str
    target_usd: float
    current_usd: float
    price: float | None = None
    target_shares: float | None = None


@dataclass(frozen=True)
class RebalancePlanResult:
    """Rebalance plan toward authoritative whole-share targets."""

    orders: list[RebalanceOrder] = field(default_factory=list)
    skipped: list[RebalanceSkip] = field(default_factory=list)
    target_per_sleeve: float = 0.0
    n_symbols: int = 0
    deployable_budget_usd: float = 0.0
    exit_only_invested_usd: float = 0.0
    target_shares: dict[str, int] = field(default_factory=dict)

    @property
    def sells(self) -> list[RebalanceOrder]:
        return [o for o in self.orders if o.side == "SELL"]

    @property
    def buys(self) -> list[RebalanceOrder]:
        return [o for o in self.orders if o.side == "BUY"]


def plan_rebalance_to_equal(
    symbols: Sequence[str],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    *,
    budget_usd: float,
    spendable_usd: float,
    bounce_ok: Mapping[str, bool] | None = None,
    gate_reasons: Mapping[str, str] | None = None,
    exit_only_invested_usd: float = 0.0,
    target_shares: Mapping[str, int] | None = None,
) -> RebalancePlanResult:
    """Plan whole-share orders toward authoritative share targets.

    ``target_shares`` is the fixed allocation contract when supplied. Prices are
    used only to value and gate the orders; they never retarget the number of
    shares. Without ``target_shares`` this falls back to the legacy equal-dollar
    calculation for compatibility with older callers.
    """
    syms = [str(s).upper() for s in symbols if str(s).strip()]
    seen: set[str] = set()
    ordered: list[str] = []
    for s in syms:
        if s not in seen:
            seen.add(s)
            ordered.append(s)
    n = len(ordered)
    exit_only_inv = max(0.0, float(exit_only_invested_usd))
    if n == 0:
        return RebalancePlanResult(exit_only_invested_usd=exit_only_inv)

    wallet = max(0.0, float(budget_usd))
    fixed_targets = (
        {str(k).upper(): max(0, int(v or 0)) for k, v in target_shares.items()}
        if target_shares is not None
        else None
    )
    budget = deployable_budget_usd(wallet, exit_only_inv)
    spendable = max(0.0, float(spendable_usd))
    target = 0.0 if budget <= 1e-9 else budget / float(n)
    gate = {str(k).upper(): bool(v) for k, v in (bounce_ok or {}).items()}
    reasons = {str(k).upper(): str(v) for k, v in (gate_reasons or {}).items()}

    skipped: list[RebalanceSkip] = []
    sells: list[RebalanceOrder] = []
    buy_wants: list[RebalanceOrder] = []

    for sym in ordered:
        target_qty: int | None = fixed_targets.get(sym) if fixed_targets is not None else None
        try:
            px = float(prices[sym])
        except (KeyError, TypeError, ValueError):
            skipped.append(
                RebalanceSkip(
                    symbol=sym,
                    reason="missing_price",
                    target_usd=target,
                    current_usd=0.0,
                    target_shares=target_qty,
                )
            )
            continue
        if px <= 0:
            skipped.append(
                RebalanceSkip(
                    symbol=sym,
                    reason="invalid_price",
                    target_usd=target,
                    current_usd=0.0,
                    price=px,
                    target_shares=target_qty,
                )
            )
            continue

        shares = max(0.0, float(positions.get(sym, 0.0) or 0.0))
        whole_held = int(floor(shares + 1e-9))
        current = shares * px

        if fixed_targets is not None and sym not in fixed_targets and budget > 1e-9:
            skipped.append(
                RebalanceSkip(
                    symbol=sym,
                    reason="missing_target_shares",
                    target_usd=target,
                    current_usd=current,
                    price=px,
                )
            )
            continue

        if budget <= 1e-9:
            if shares >= 1:
                sells.append(
                    RebalanceOrder(
                        symbol=sym,
                        side="SELL",
                        shares=float(floor(shares)),
                        price=px,
                        notional=float(floor(shares)) * px,
                        target_usd=0.0,
                        current_usd=current,
                        target_shares=0,
                    )
                )
            continue

        if fixed_targets is not None:
            assert target_qty is not None
            if whole_held > target_qty:
                sell_shares = float(whole_held - target_qty)
                if sell_shares >= 1:
                    sells.append(
                        RebalanceOrder(
                            symbol=sym,
                            side="SELL",
                            shares=sell_shares,
                            price=px,
                            notional=sell_shares * px,
                            target_usd=target,
                            current_usd=current,
                            target_shares=target_qty,
                        )
                    )
                continue

            if whole_held < target_qty:
                buy_shares = float(target_qty - whole_held)
                if not gate.get(sym, False):
                    skipped.append(
                        RebalanceSkip(
                            symbol=sym,
                            reason=reasons.get(sym, "bounce_gate"),
                            target_usd=target,
                            current_usd=current,
                            price=px,
                            target_shares=target_qty,
                        )
                    )
                    continue
                buy_wants.append(
                    RebalanceOrder(
                        symbol=sym,
                        side="BUY",
                        shares=buy_shares,
                        price=px,
                        notional=buy_shares * px,
                        target_usd=target,
                        current_usd=current,
                        target_shares=target_qty,
                    )
                )
            continue

        # Legacy fallback for callers that have not yet been migrated.
        if current > target + 1e-6:
            excess = current - target
            sell_shares = min(float(floor(excess / px)), float(floor(shares)))
            if sell_shares >= 1:
                sells.append(
                    RebalanceOrder(
                        symbol=sym,
                        side="SELL",
                        shares=sell_shares,
                        price=px,
                        notional=sell_shares * px,
                        target_usd=target,
                        current_usd=current,
                    )
                )
            continue

        if current < target - 1e-6:
            deficit = target - current
            buy_shares = float(floor(deficit / px))
            if buy_shares < 1:
                skipped.append(
                    RebalanceSkip(
                        symbol=sym,
                        reason="zero_quantity",
                        target_usd=target,
                        current_usd=current,
                        price=px,
                    )
                )
                continue
            if not gate.get(sym, False):
                skipped.append(
                    RebalanceSkip(
                        symbol=sym,
                        reason=reasons.get(sym, "bounce_gate"),
                        target_usd=target,
                        current_usd=current,
                        price=px,
                    )
                )
                continue
            buy_wants.append(
                RebalanceOrder(
                    symbol=sym,
                    side="BUY",
                    shares=buy_shares,
                    price=px,
                    notional=buy_shares * px,
                    target_usd=target,
                    current_usd=current,
                )
            )

    sell_proceeds = sum(o.notional for o in sells)
    available = spendable + sell_proceeds
    buys = _clamp_buys_to_cash(buy_wants, available)
    bought_syms = {o.symbol for o in buys}
    for want in buy_wants:
        if want.symbol not in bought_syms:
            skipped.append(
                RebalanceSkip(
                    symbol=want.symbol,
                    reason="cash_clamp",
                    target_usd=want.target_usd,
                    current_usd=want.current_usd,
                    price=want.price,
                    target_shares=want.target_shares,
                )
            )

    orders = list(sells) + list(buys)
    return RebalancePlanResult(
        orders=orders,
        skipped=skipped,
        target_per_sleeve=target,
        n_symbols=n,
        deployable_budget_usd=budget,
        exit_only_invested_usd=exit_only_inv,
        target_shares=fixed_targets or {},
    )

def _clamp_buys_to_cash(
    wants: Sequence[RebalanceOrder],
    available_usd: float,
) -> list[RebalanceOrder]:
    """Shrink whole-share BUY legs until modeled all-in cost fits cash.

    The limit-order cost cap includes modeled fees/slippage. Clamping only raw
    notional would leave no room for those modeled costs and would weaken the
    hard-budget guarantee exactly at the cap boundary.
    """
    cash = max(0.0, float(available_usd))
    if not wants or cash <= 1e-9:
        return []
    schedule = default_ibkr_us_stock_schedule()
    # Mutable working set: symbol -> shares, price, meta
    work: list[list[Any]] = [
        [o.symbol, float(o.shares), float(o.price), float(o.target_usd), float(o.current_usd), o.target_shares]
        for o in wants
    ]

    def modeled_cost(shares: float, price: float) -> float:
        if shares < 1:
            return 0.0
        return reference_buy_cost_cap(shares, price, schedule)

    while True:
        total = sum(modeled_cost(sh, px) for _, sh, px, _, _, _ in work)
        if total <= cash + 1e-6:
            break
        # Drop 1 share from the largest modeled-cost leg.
        candidates = [(i, modeled_cost(sh, px)) for i, (_, sh, px, _, _, _) in enumerate(work) if sh >= 1]
        if not candidates:
            break
        i, _ = max(candidates, key=lambda row: row[1])
        work[i][1] -= 1.0

    out: list[RebalanceOrder] = []
    for sym, sh, px, tgt, cur, target_qty in work:
        if sh < 1:
            continue
        out.append(
            RebalanceOrder(
                symbol=sym,
                side="BUY",
                shares=sh,
                price=px,
                notional=sh * px,
                target_usd=tgt,
                current_usd=cur,
                target_shares=target_qty,
            )
        )
    return out
