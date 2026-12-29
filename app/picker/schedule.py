"""Weekly picker retry windows and per-account completion policy."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Mapping
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def weekly_cycle_id(value: date | datetime) -> str:
    """Identify the Monday opening associated with this Saturday/Monday run."""
    day = value.astimezone(ET).date() if isinstance(value, datetime) and value.tzinfo else value.date() if isinstance(value, datetime) else value
    days = (0 - day.weekday()) % 7
    monday = day + timedelta(days=days)
    return monday.isoformat()


def is_existing_account_retry_time(now: datetime) -> bool:
    """Existing accounts may retry through Monday 8:45 AM ET; 9:00 is reporting time."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(ET)
    if local.weekday() == 5 or local.weekday() == 6:
        return True
    return local.weekday() == 0 and local.time() < time(9, 0)


def should_run_account(
    now: datetime,
    *,
    is_new: bool,
    last_status: Mapping[str, object] | None = None,
) -> bool:
    """Retry new accounts without cutoff; retry other accounts through Monday 9."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    status = last_status or {}
    if status.get("cycle_id") == weekly_cycle_id(now) and status.get("status") in {
        "success", "review_ready"
    }:
        return False
    if is_new:
        return True
    return is_existing_account_retry_time(now)
