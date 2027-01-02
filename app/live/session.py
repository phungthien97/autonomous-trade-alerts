"""US equity regular session helpers (NYSE RTH, holidays, and early closes)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")

# Legacy override shape: (month, day). Prefer ``is_nyse_holiday`` for live gates.
DEFAULT_HOLIDAYS: frozenset[tuple[int, int]] = frozenset({(1, 1), (7, 4), (12, 25)})

REGULAR_OPEN_ET = time(9, 30)
REGULAR_CLOSE_ET = time(16, 0)
EARLY_CLOSE_ET = time(13, 0)

# Reviewed NYSE early closes announced by NYSE/ICE. Sources:
# https://ir.theice.com/press/news-details/2022/NYSE-Group-Announces-2023-2024-and-2025-Holiday-and-Early-Closings-Calendar/default.aspx
# https://ir.theice.com/press/news-details/2024/NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar/default.aspx
# https://www.nyse.com/trade/hours-calendars (2027-2029 calendar)
# NYSE does not publish a permanent forward rule for every holiday-adjacent
# early close; update this reviewed set when the official calendar is extended.
ANNOUNCED_NYSE_EARLY_CLOSES: frozenset[date] = frozenset(
    {
        date(2023, 7, 3),
        date(2023, 11, 24),
        date(2024, 7, 3),
        date(2024, 11, 29),
        date(2024, 12, 24),
        date(2025, 7, 3),
        date(2025, 11, 28),
        date(2025, 12, 24),
        date(2026, 11, 27),
        date(2026, 12, 24),
        date(2027, 11, 26),
        date(2028, 7, 3),
        date(2028, 11, 24),
        date(2029, 7, 3),
        date(2029, 11, 23),
        date(2029, 12, 24),
    }
)
ANNOUNCED_EARLY_CLOSE_START = date(2023, 1, 1)
ANNOUNCED_EARLY_CLOSE_END = date(2029, 12, 31)


def _as_utc(now_utc: datetime) -> datetime:
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=UTC)
    return now_utc.astimezone(UTC)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """Nth weekday in month (weekday: Mon=0 … Sun=6)."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, month + 1, 1)
    d = nxt - timedelta(days=1)
    while d.weekday() != weekday:
        d -= timedelta(days=1)
    return d


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month = (h + el - 7 * m + 114) // 31
    day = ((h + el - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed(d: date) -> date:
    """NYSE Saturday→Friday, Sunday→Monday observation for fixed-date holidays."""
    if d.weekday() == 5:  # Saturday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday
        return d + timedelta(days=1)
    return d


def _observed_new_years(year: int) -> date | None:
    """New Year's Day closure for ``year``.

    NYSE does not observe New Year's Day on the preceding Friday when January
    1 falls on Saturday (that would close the prior year's final trading day).
    """
    actual = date(year, 1, 1)
    if actual.weekday() == 5:
        return None
    return _observed(actual)


def nyse_holidays_for_year(year: int) -> frozenset[date]:
    """Full NYSE full-day closures for ``year`` (no early-close half days)."""
    good_friday = _easter_sunday(year) - timedelta(days=2)
    candidates = {
        _nth_weekday(year, 1, 0, 3),  # MLK Day
        _nth_weekday(year, 2, 0, 3),  # Presidents Day
        good_friday,
        _last_weekday(year, 5, 0),  # Memorial Day
        _observed(date(year, 6, 19)),  # Juneteenth
        _observed(date(year, 7, 4)),  # Independence Day
        _nth_weekday(year, 9, 0, 1),  # Labor Day
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
        _observed(date(year, 12, 25)),  # Christmas
    }
    new_years = _observed_new_years(year)
    if new_years is not None:
        candidates.add(new_years)
    return frozenset(day for day in candidates if day.year == year)


def is_nyse_early_close(day: date) -> bool:
    """Whether ``day`` is a scheduled 13:00 ET early-close session.

    Explicit announced dates are authoritative through 2029. Beyond that
    published calendar, recurring holiday-adjacent candidates are treated
    conservatively as early closes rather than assuming a full 16:00 session.
    This may forgo some post-13:00 trading in a future year, but it does not
    fail open by submitting decisions after a shortened session has ended.
    """
    if day.weekday() >= 5 or is_nyse_holiday(day):
        return False
    if day in ANNOUNCED_NYSE_EARLY_CLOSES:
        return True
    if ANNOUNCED_EARLY_CLOSE_START <= day <= ANNOUNCED_EARLY_CLOSE_END:
        return False
    if day > ANNOUNCED_EARLY_CLOSE_END:
        thanksgiving = _nth_weekday(day.year, 11, 3, 4)
        if day == thanksgiving + timedelta(days=1):
            return True
        if (day.month, day.day) in {(7, 3), (12, 24)}:
            return True
    return False


def regular_session_close_et(day: date) -> time | None:
    """Scheduled regular-session close for ``day`` in America/New_York."""
    if day.weekday() >= 5 or is_nyse_holiday(day):
        return None
    return EARLY_CLOSE_ET if is_nyse_early_close(day) else REGULAR_CLOSE_ET


def is_nyse_holiday(day: date) -> bool:
    """True when NYSE is closed for a full session on ``day``."""
    return day in nyse_holidays_for_year(day.year)


def trading_seconds_between(start: datetime | None, end: datetime | None) -> float | None:
    """Elapsed time intersected with NYSE regular sessions.

    This prevents an overnight round trip from looking like a long hold merely
    because most of the wall-clock elapsed time was outside market hours.
    Scheduled early-close sessions use their exact 13:00 ET close.
    """
    if start is None or end is None:
        return None
    start = _as_utc(start)
    end = _as_utc(end)
    if end <= start:
        return 0.0
    total = 0.0
    day = start.astimezone(NY).date()
    last_day = end.astimezone(NY).date()
    while day <= last_day:
        close_et = regular_session_close_et(day)
        if close_et is not None:
            open_local = datetime.combine(day, REGULAR_OPEN_ET, tzinfo=NY)
            close_local = datetime.combine(day, close_et, tzinfo=NY)
            open_utc = open_local.astimezone(UTC)
            close_utc = close_local.astimezone(UTC)
            overlap_start = max(start, open_utc)
            overlap_end = min(end, close_utc)
            if overlap_end > overlap_start:
                total += (overlap_end - overlap_start).total_seconds()
        day += timedelta(days=1)
    return total


def _day_closed(
    local_day: date,
    holidays: frozenset[tuple[int, int]] | set[tuple[int, int]] | None,
) -> bool:
    if holidays is not None:
        return (local_day.month, local_day.day) in holidays
    return is_nyse_holiday(local_day)


def is_us_equity_rth(
    now_utc: datetime,
    holidays: frozenset[tuple[int, int]] | set[tuple[int, int]] | None = None,
) -> bool:
    """True during the scheduled NYSE regular session in America/New_York.

    The interval is 09:30 inclusive through 16:00 exclusive on full sessions
    and through 13:00 exclusive on scheduled early-close sessions. When
    ``holidays`` is None, uses the full NYSE calendar (year-aware). When
    provided, uses the legacy (month, day) override set (tests / ops).
    """
    local = _as_utc(now_utc).astimezone(NY)
    if local.weekday() >= 5:
        return False
    if _day_closed(local.date(), holidays):
        return False
    close_et = EARLY_CLOSE_ET if is_nyse_early_close(local.date()) else REGULAR_CLOSE_ET
    open_at = local.replace(
        hour=REGULAR_OPEN_ET.hour,
        minute=REGULAR_OPEN_ET.minute,
        second=0,
        microsecond=0,
    )
    close_at = local.replace(
        hour=close_et.hour,
        minute=close_et.minute,
        second=0,
        microsecond=0,
    )
    return open_at <= local < close_at


def next_rth_open(
    now_utc: datetime,
    holidays: frozenset[tuple[int, int]] | set[tuple[int, int]] | None = None,
) -> datetime:
    """Next regular-session open as UTC. If already inside RTH, the following session."""
    local = _as_utc(now_utc).astimezone(NY)
    candidate = local.replace(hour=9, minute=30, second=0, microsecond=0)
    if local >= candidate:
        candidate = candidate + timedelta(days=1)
    for _ in range(21):
        probe = candidate.replace(tzinfo=NY) if candidate.tzinfo is None else candidate
        if probe.weekday() < 5 and not _day_closed(probe.date(), holidays):
            return probe.astimezone(UTC)
        candidate = probe + timedelta(days=1)
        candidate = candidate.replace(hour=9, minute=30, second=0, microsecond=0)
    raise RuntimeError("no RTH open found within 21 days")
