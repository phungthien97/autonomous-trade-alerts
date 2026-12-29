"""First-entry helpers for regular-hours hourly price history."""

from __future__ import annotations

from typing import Sequence


def seeded_bounce_entry(
    closes: Sequence[float], *, price: float, buy_rise: float, window: int = 20
) -> tuple[bool, float | None, bool]:
    """Return (history_ready, seed_low, buy_signal) for a new symbol.

    Uses the lowest of the latest completed regular-hours hourly closes. A
    current price already above the seed plus bounce qualifies immediately.
    """
    if len(closes) < window:
        return False, None, False
    history = [float(value) for value in closes[-window:]]
    if any(value <= 0 for value in history) or price <= 0:
        return False, None, False
    seed_low = min(history)
    return True, seed_low, float(price) >= seed_low * (1.0 + float(buy_rise))
