from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.account_snapshot import AccountSnapshot


@dataclass
class OrderResult:
    order_id: str
    status: str
    filled_qty: float
    avg_price: float
    remaining_qty: float = 0.0
    commission: float | None = None
    commission_currency: str | None = None
    cancellation_reason: str | None = None


class BrokerClient(Protocol):
    def get_account_snapshot(self, account_id: str | None = None) -> AccountSnapshot: ...

    def get_positions(self, account_id: str | None = None) -> dict[str, float]: ...

    def get_open_orders(self, account_id: str | None = None) -> list[object]: ...

    def place_market_order(
        self, symbol: str, side: str, quantity: float, account_id: str | None = None
    ) -> OrderResult: ...

    def cancel_order(self, order_id: str, account_id: str | None = None) -> None: ...

    def supports_fractional(self, symbol: str) -> bool: ...
