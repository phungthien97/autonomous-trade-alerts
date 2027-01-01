"""Submit guard around a broker client.

broker_paper may submit (default paper port 4002).
live submits only when LIVE_TRADING_CONFIRM=YES (typical live port 4001).
live_dry_run and sim never call place_market_order.
"""

from __future__ import annotations

import os

from app.broker.base import OrderResult
from app.live.modes import TradingMode


class BrokerGateway:
    def __init__(self, inner, mode: TradingMode, account_id: str | None = None) -> None:
        self.inner = inner
        self.mode = mode
        self.submit_count = 0
        self.account_id = account_id

    def get_account_snapshot(self, account_id: str | None = None):
        selected = account_id or self.account_id
        return self.inner.get_account_snapshot(selected) if selected is not None else self.inner.get_account_snapshot()

    def get_positions(self, account_id: str | None = None):
        selected = account_id or self.account_id
        return self.inner.get_positions(selected) if selected is not None else self.inner.get_positions()

    def get_open_orders(self, account_id: str | None = None):
        selected = account_id or self.account_id
        if selected is not None:
            return self.inner.get_open_orders(selected)
        method = getattr(self.inner, "get_open_orders", None)
        return method() if callable(method) else []

    def supports_fractional(self, symbol: str) -> bool:
        return self.inner.supports_fractional(symbol)

    def cancel_order(self, order_id: str, account_id: str | None = None) -> None:
        selected = account_id or self.account_id
        if selected is None:
            self.inner.cancel_order(order_id)
        else:
            self.inner.cancel_order(order_id, selected)

    def place_market_order(self, symbol: str, side: str, quantity: float, dry_run: bool | None = None, *, account_id: str | None = None) -> OrderResult:
        selected = account_id or self.account_id
        if self.mode in (TradingMode.sim, TradingMode.live_dry_run) or dry_run:
            return OrderResult("blocked", "dry_run", 0.0, 0.0, float(quantity))
        if self.mode is TradingMode.live and os.environ.get("LIVE_TRADING_CONFIRM") != "YES":
            return OrderResult("blocked", "rejected", 0.0, 0.0, float(quantity))
        if self.mode not in (TradingMode.broker_paper, TradingMode.live):
            return OrderResult("blocked", "rejected", 0.0, 0.0, float(quantity))
        self.submit_count += 1
        if selected is None:
            return self.inner.place_market_order(symbol, side, quantity)
        return self.inner.place_market_order(symbol, side, quantity, account_id=selected)

    def place_limit_order(self, symbol: str, side: str, quantity: float, limit_price: float, dry_run: bool | None = None, *, account_id: str | None = None) -> OrderResult:
        selected = account_id or self.account_id
        if self.mode in (TradingMode.sim, TradingMode.live_dry_run) or dry_run:
            return OrderResult("blocked", "dry_run", 0.0, 0.0, float(quantity))
        if self.mode is TradingMode.live and os.environ.get("LIVE_TRADING_CONFIRM") != "YES":
            return OrderResult("blocked", "rejected", 0.0, 0.0, float(quantity))
        if self.mode not in (TradingMode.broker_paper, TradingMode.live):
            return OrderResult("blocked", "rejected", 0.0, 0.0, float(quantity))
        method = getattr(self.inner, "place_limit_order", None)
        if not callable(method):
            return OrderResult("unsupported", "rejected", 0.0, 0.0, float(quantity))
        self.submit_count += 1
        if selected is None:
            return method(symbol, side, quantity, limit_price)
        return method(symbol, side, quantity, limit_price, account_id=selected)
