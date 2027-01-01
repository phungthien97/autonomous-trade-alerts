"""Cost-capped order submission helpers for BUY orders.

The production hard budget is an ex-ante cash-use budget. A market order can
fill at an arbitrarily adverse price, so BUYs use a marketable DAY limit whose
maximum modeled cost does not exceed the approved cost cap. If price moves
beyond that cap, the order is allowed to cancel instead of chasing the move.
"""

from __future__ import annotations

from math import floor, isfinite
from typing import Any

from app.broker.base import OrderResult
from app.fees import estimate_equity_order_fees
from app.fees.model import FeeSchedule
from app.live.sizing import buy_share_quantity


def modeled_buy_cost_without_slippage(
    quantity: float,
    price: float,
    fee_schedule: FeeSchedule,
) -> float:
    """Modeled cash cost at one execution price, excluding slippage markup.

    Slippage is not a separate broker fee; it is the difference between the
    reference and execution price. The limit price controls that component.
    """
    components = estimate_equity_order_fees("BUY", quantity, price, fee_schedule)
    return float(quantity) * float(price) + float(components["total"]) - float(components["slippage"])


def buy_quantity_within_cost_cap(
    cash: float,
    price: float,
    allow_fractional: bool,
    fee_schedule: FeeSchedule,
) -> float:
    """Largest BUY quantity whose modeled reference cost fits ``cash``.

    This differs from plain notional sizing: commission-like fees and the
    configured slippage budget consume cash before the order is submitted.
    """
    qty = buy_share_quantity(float(cash), float(price), allow_fractional)
    if qty <= 0:
        return 0.0

    def fits(candidate: float) -> bool:
        return reference_buy_cost_cap(candidate, price, fee_schedule) <= float(cash)

    if fits(qty):
        return qty
    if not allow_fractional:
        whole = int(floor(qty))
        while whole >= 1 and not fits(float(whole)):
            whole -= 1
        return float(whole) if whole >= 1 else 0.0
    low = 0.0
    high = qty
    for _ in range(80):
        mid = (low + high) / 2.0
        if fits(mid):
            low = mid
        else:
            high = mid
    return low if fits(low) and low > 0 else 0.0


def reference_buy_cost_cap(
    quantity: float,
    reference_price: float,
    fee_schedule: FeeSchedule,
) -> float:
    """Approved modeled cost at the reference price including slippage budget."""
    fees = estimate_equity_order_fees("BUY", quantity, reference_price, fee_schedule)
    return float(quantity) * float(reference_price) + float(fees["total"])


def max_buy_limit_price(
    quantity: float,
    cost_cap_usd: float,
    fee_schedule: FeeSchedule,
) -> float | None:
    """Largest cent-denominated BUY limit whose modeled cost fits the cap."""
    qty = float(quantity)
    cap = float(cost_cap_usd)
    if qty <= 0 or cap <= 0 or not isfinite(qty) or not isfinite(cap):
        return None

    def fits(price: float) -> bool:
        return modeled_buy_cost_without_slippage(qty, price, fee_schedule) <= cap

    if not fits(0.0):
        return None
    low = 0.0
    high = cap / qty
    for _ in range(70):
        mid = (low + high) / 2.0
        if fits(mid):
            low = mid
        else:
            high = mid
    limit = floor((low + 1e-9) * 100.0) / 100.0
    while limit > 0 and not fits(limit):
        limit = round(limit - 0.01, 2)
    return limit if limit > 0 else None


def protection_details(
    quantity: float,
    reference_price: float,
    cost_cap_usd: float,
    limit_price: float | None,
) -> dict[str, float | None]:
    return {
        "approved_cost_cap_usd": float(cost_cap_usd),
        "reference_price_usd": float(reference_price),
        "limit_price_usd": float(limit_price) if limit_price is not None else None,
    }


def submit_order_with_cost_protection(
    broker: Any,
    symbol: str,
    side: str,
    quantity: float,
    *,
    limit_price: float | None = None,
) -> OrderResult:
    """Submit an order, failing closed if a BUY lacks limit-cost protection."""
    if str(side).upper() != "BUY":
        return broker.place_market_order(symbol, side, quantity)
    limit = float(limit_price) if limit_price is not None else 0.0
    if limit <= 0 or not isfinite(limit):
        return OrderResult(
            order_id="blocked",
            status="rejected",
            filled_qty=0.0,
            avg_price=0.0,
            remaining_qty=float(quantity),
        )
    method = getattr(broker, "place_limit_order", None)
    if not callable(method):
        return OrderResult(
            order_id="unsupported",
            status="rejected",
            filled_qty=0.0,
            avg_price=0.0,
            remaining_qty=float(quantity),
        )
    return method(symbol, side, quantity, limit)
