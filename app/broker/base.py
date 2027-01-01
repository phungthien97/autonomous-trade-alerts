from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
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
    filled_at: str | None = None


def order_fill_timestamp(result, *, fallback: datetime | None = None) -> str:
    """Best available broker-fill timestamp as an ISO-8601 UTC string.

    ``fallback`` is normally the worker/allocation cycle timestamp for tests
    and non-timestamped broker implementations. Real IBKR results carry
    ``filled_at`` populated from execution data when it is credible.
    """
    value = getattr(result, "filled_at", None)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if value:
        return str(value)
    moment = fallback or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


class BrokerClient(Protocol):
    def get_account_snapshot(self, account_id: str | None = None) -> AccountSnapshot: ...

    def get_positions(self, account_id: str | None = None) -> dict[str, float]: ...

    def get_open_orders(self, account_id: str | None = None) -> list[object]: ...

    def place_market_order(
        self, symbol: str, side: str, quantity: float, account_id: str | None = None
    ) -> OrderResult: ...

    def place_limit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        limit_price: float,
        account_id: str | None = None,
    ) -> OrderResult: ...

    def cancel_order(self, order_id: str, account_id: str | None = None) -> None: ...

    def supports_fractional(self, symbol: str) -> bool: ...
