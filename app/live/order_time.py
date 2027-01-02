"""Last-moment regular-session checks for order-capable paths."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.live.session import is_us_equity_rth


def order_session_open_now() -> bool:
    """Whether the current wall-clock instant is inside the NYSE order window."""
    return is_us_equity_rth(datetime.now(timezone.utc))


def broker_requires_order_time_recheck(broker: Any) -> bool:
    """Whether this broker wrapper chain contains the real IBKR adapter.

    Tests commonly use in-memory brokers with a simulated logical clock. The
    real IBKR adapter opts in explicitly so production order paths re-check the
    wall-clock session immediately before submission without making those
    logical-clock tests host-time dependent.
    """
    current = broker
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if bool(getattr(current, "enforce_regular_session_order_boundary", False)):
            return True
        current = getattr(current, "inner", None)
    return False
