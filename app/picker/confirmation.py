"""Plain-language, read-only summaries shown before picker changes are confirmed."""

from __future__ import annotations

from typing import Mapping, Sequence

from app.fees import default_ibkr_us_stock_schedule, estimate_equity_order_fees
from app.live.allocation import initialize_allocation


def build_manual_change_summary(
    *,
    current_symbols: Sequence[str],
    proposed_rows: Sequence[Mapping[str, object]],
    budget_usd: float,
    apply_timing: str,
    held_positions: Mapping[str, Mapping[str, float]] | None = None,
    previous_settings: Mapping[str, Mapping[str, float]] | None = None,
) -> dict:
    """Summarize list, settings, indicative share counts and old holdings to exit.

    ``held_positions`` maps ticker to ``shares`` and ``price``. Values are only
    estimates from the latest quote; authoritative fixed-share targets are
    generated later from the live allocation snapshot. This summary never
    submits orders.
    """
    ordered = [str(row["symbol"]).upper() for row in proposed_rows]
    current = [str(symbol).upper() for symbol in current_symbols]
    current_set, proposed_set = set(current), set(ordered)
    prices = {
        str(row["symbol"]).upper(): float(row["price"])
        for row in proposed_rows
        if row.get("price") is not None and float(row["price"]) > 0
    }
    allocation = initialize_allocation(ordered, prices, float(budget_usd))
    has_picker_allocation = bool(proposed_rows) and all(
        row.get("shares_budget") is not None for row in proposed_rows
    )
    planned_shares = {
        str(row["symbol"]).upper(): int(row["shares_budget"])
        for row in proposed_rows
        if row.get("shares_budget") is not None
    }
    if has_picker_allocation:
        schedule = default_ibkr_us_stock_schedule()
        spent = sum(
            shares * prices[symbol]
            + estimate_equity_order_fees("BUY", shares, prices[symbol], schedule)["total"]
            for symbol, shares in planned_shares.items()
        )
        shared_extra_cash = max(0.0, float(budget_usd) - spent)
    else:
        shared_extra_cash = allocation.extra_cash_pool_usd
    holdings = held_positions or {}
    previous = previous_settings or {}
    removed_holdings = []
    planned_sells = []
    for symbol in current:
        holding = holdings.get(symbol) or {}
        shares = float(holding.get("shares", 0.0))
        price = float(holding.get("price", 0.0))
        if shares <= 0:
            continue
        if symbol not in proposed_set:
            removed_holdings.append({
                "symbol": symbol,
                "shares": shares,
                "price": price,
                "value_usd": shares * price if price > 0 else None,
            })
            sell_shares = shares
        else:
            target_shares = planned_shares.get(symbol, allocation.sleeves[symbol].base_shares)
            sell_shares = max(0, int(shares) - target_shares)
        if sell_shares > 0:
            planned_sells.append({
                "symbol": symbol,
                "shares": sell_shares,
                "price": price,
                "value_usd": sell_shares * price if price > 0 else None,
                "removed_from_list": symbol not in proposed_set,
            })

    settings = []
    for row in proposed_rows:
        symbol = str(row["symbol"]).upper()
        sleeve = allocation.sleeves[symbol]
        old = previous.get(symbol) or {}
        new_buy = row.get("buy_rise")
        new_sell = row.get("sell_drop")
        old_buy = old.get("buy_rise")
        old_sell = old.get("sell_drop")
        settings.append({
            "symbol": symbol,
            "buy_rise": new_buy,
            "sell_drop": new_sell,
            "previous_buy_rise": old_buy,
            "previous_sell_drop": old_sell,
            "buy_changed": old_buy is not None and new_buy is not None and float(old_buy) != float(new_buy),
            "sell_changed": old_sell is not None and new_sell is not None and float(old_sell) != float(new_sell),
            "price": prices.get(symbol),
            "base_shares": planned_shares.get(symbol, sleeve.base_shares),
            "base_cash_usd": (
                float(row.get("allocated_cash"))
                if has_picker_allocation and row.get("allocated_cash") is not None
                else float(budget_usd) / len(ordered)
            ),
        })
    return {
        "kept": [symbol for symbol in ordered if symbol in current_set],
        "added": [symbol for symbol in ordered if symbol not in current_set],
        "removed": [symbol for symbol in current if symbol not in proposed_set],
        "priority": ordered,
        "removed_holdings": removed_holdings,
        "planned_sells": planned_sells,
        "settings": settings,
        "budget_usd": float(budget_usd),
        "shared_extra_cash_usd": shared_extra_cash,
        "apply_timing": apply_timing,
        "extra_share_rule": (
            "After every active stock reaches its authoritative base-share target, "
            "an affordable extra whole share goes to the first stock in this list "
            "with a buy signal. The bot checks again on later five-minute cycles."
        ),
        "order_note": (
            "This review does not place orders. Share counts here are picker-price "
            "estimates; the authoritative target set is generated from fresh live "
            "prices when the allocation is applied. After confirmation, removed "
            "holdings and shares above a kept stock's authoritative target are "
            "sold in regular market hours."
        ),
    }
