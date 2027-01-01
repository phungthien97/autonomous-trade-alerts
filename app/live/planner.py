from __future__ import annotations

from dataclasses import dataclass

from app.fees import estimate_equity_order_fees
from app.fees.model import FeeSchedule
from app.account_snapshot import AccountSnapshot
from app.live.order_protection import (
    buy_quantity_within_cost_cap,
    max_buy_limit_price,
    protection_details,
    reference_buy_cost_cap,
)
from app.live.risk_limits import sell_qty_would_short, would_create_debit
from app.live.sizing import sell_share_quantity
from app.strategy import StrategyState


@dataclass
class OrderIntent:
    symbol: str
    side: str
    quantity: float
    estimated_fees: float
    bar_ts: str
    reason: str
    limit_price: float | None = None
    expected_price: float | None = None
    source: str | None = None
    sleeve: str | None = None
    buy_setting: float | None = None
    sell_setting: float | None = None
    sizing_budget_usd: float | None = None
    sizing_context: dict | None = None
    price_source: str | None = None
    price_bar_start: str | None = None
    price_bar_end: str | None = None
    price_captured_at: str | None = None
    price_age_after_end_seconds: float | None = None
    price_confirmation: str | None = None
    price_data_delay_class: str | None = None
    decision_price: float | None = None
    decision_price_source: str | None = None
    decision_price_bar_ts: str | None = None
    decision_price_bar_end: str | None = None
    decision_price_captured_at: str | None = None
    decision_price_age_after_end_seconds: float | None = None
    decision_price_confirmation: str | None = None
    decision_price_data_delay_class: str | None = None
    signal_reason: str | None = None


def plan_from_signal(
    symbol: str,
    signal: str | None,
    strategy_state: StrategyState,
    price: float,
    allow_fractional: bool,
    account_snapshot: AccountSnapshot,
    fee_schedule: FeeSchedule,
    bar_ts: str,
    buy_cash_cap: float | None = None,
    broker_shares: float | None = None,
    sell_quantity: float | None = None,
    sizing_context: dict | None = None,
    price_metadata: dict | None = None,
) -> tuple[OrderIntent | None, str]:
    if signal not in ("BUY", "SELL"):
        return None, "no signal"
    meta = dict(price_metadata or {})
    oracle_fields = {
        "price_source": meta.get("price_source"),
        "price_bar_start": meta.get("bar_start_at"),
        "price_bar_end": meta.get("bar_end_at"),
        "price_captured_at": meta.get("captured_at_utc"),
        "price_age_after_end_seconds": meta.get("age_after_bar_end_seconds"),
        "price_confirmation": meta.get("confirmation_method"),
        "price_data_delay_class": meta.get("data_delay_class"),
    }
    held = float(strategy_state.shares)
    broker = float(broker_shares) if broker_shares is not None else held
    # Never trade the normal path while short; cover is ops / dedicated path only.
    if broker < -1e-9 or held < -1e-9:
        return None, "short_blocked"
    if signal == "BUY":
        # buy_cash_cap (equal free-cash sleeve) is the budget when set; do not
        # clamp to stale per-symbol sleeve cash that can block whole-share buys.
        cash = float(buy_cash_cap) if buy_cash_cap is not None else float(strategy_state.cash)
        budget = min(cash, account_snapshot.spendable_usd)
        qty = buy_quantity_within_cost_cap(budget, price, allow_fractional, fee_schedule)
        if qty <= 0:
            return None, "zero quantity"
        fees = estimate_equity_order_fees("BUY", qty, price, fee_schedule)["total"]
        if would_create_debit("BUY", qty * price, fees, account_snapshot):
            spendable = account_snapshot.spendable_usd - fees
            qty = buy_quantity_within_cost_cap(spendable, price, allow_fractional, fee_schedule)
            if qty <= 0:
                return None, "would borrow"
            fees = estimate_equity_order_fees("BUY", qty, price, fee_schedule)["total"]
            if would_create_debit("BUY", qty * price, fees, account_snapshot):
                return None, "would borrow"
        reference_cap = reference_buy_cost_cap(qty, price, fee_schedule)
        approved_cap = min(float(budget), reference_cap)
        limit_price = max_buy_limit_price(qty, approved_cap, fee_schedule)
        if limit_price is None:
            return None, "cost protection unavailable"
        protection_context = dict(sizing_context or {})
        protection_context.update(protection_details(qty, price, approved_cap, limit_price))
        return (
            OrderIntent(symbol, "BUY", qty, fees, bar_ts, "buy signal", expected_price=float(price),
                        limit_price=limit_price,
                        sizing_budget_usd=float(buy_cash_cap) if buy_cash_cap is not None else None,
                        sizing_context=protection_context, **oracle_fields),
            "planned",
        )
    # Cap sell to broker long shares so stacked submits cannot create a short.
    long_shares = min(max(0.0, held), max(0.0, broker))
    requested = max(0.0, float(sell_quantity)) if sell_quantity is not None else long_shares
    qty = min(long_shares, requested)
    if sell_quantity is None:
        qty = sell_share_quantity(qty, allow_fractional)
    if qty <= 0:
        return None, "zero quantity"
    if sell_qty_would_short(qty, broker):
        return None, "would short"
    fees = estimate_equity_order_fees("SELL", qty, price, fee_schedule)["total"]
    return OrderIntent(symbol, "SELL", qty, fees, bar_ts, "sell signal", expected_price=float(price), **oracle_fields), "planned"
