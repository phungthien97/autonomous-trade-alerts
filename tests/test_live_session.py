from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.live import is_us_equity_rth, next_rth_open
from app.live.session import (
    ANNOUNCED_NYSE_EARLY_CLOSES,
    is_nyse_early_close,
    is_nyse_holiday,
    nyse_holidays_for_year,
    regular_session_close_et,
    trading_seconds_between,
)

NY = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")


def _utc(year, month, day, hour, minute) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=NY).astimezone(UTC)


def test_rth_true_inside_session() -> None:
    # Wednesday 2026-09-23 10:00 ET
    assert is_us_equity_rth(_utc(2026, 9, 23, 10, 0)) is True


def test_rth_false_before_open_and_at_close() -> None:
    assert is_us_equity_rth(_utc(2026, 9, 23, 9, 29)) is False
    assert is_us_equity_rth(_utc(2026, 9, 23, 9, 30)) is True
    assert is_us_equity_rth(_utc(2026, 9, 23, 16, 0)) is False


def test_rth_false_weekend_and_holiday() -> None:
    # Saturday
    assert is_us_equity_rth(_utc(2026, 9, 26, 11, 0)) is False
    # Christmas
    assert is_us_equity_rth(_utc(2026, 12, 25, 11, 0)) is False
    # Memorial Day 2026 (May 25) — must not look like RTH
    assert is_us_equity_rth(_utc(2026, 5, 25, 11, 0)) is False
    # Thanksgiving 2026 (Nov 26)
    assert is_us_equity_rth(_utc(2026, 11, 26, 11, 0)) is False


def test_nyse_holidays_include_floating_days() -> None:
    days = nyse_holidays_for_year(2026)
    assert date(2026, 1, 1) in days
    assert date(2026, 1, 19) in days  # MLK
    assert date(2026, 5, 25) in days  # Memorial
    assert date(2026, 7, 3) in days  # Independence observed (Sat Jul 4 → Fri)
    assert is_nyse_holiday(date(2026, 4, 3))  # Good Friday 2026


def test_next_open_before_session_is_today() -> None:
    now = _utc(2026, 9, 23, 8, 0)
    opened = next_rth_open(now).astimezone(NY)
    assert opened.hour == 9 and opened.minute == 30
    assert opened.date().isoformat() == "2026-09-23"


def test_next_open_during_session_is_next_day() -> None:
    now = _utc(2026, 9, 23, 10, 0)
    opened = next_rth_open(now).astimezone(NY)
    assert opened.date().isoformat() == "2026-09-24"
    assert opened.hour == 9 and opened.minute == 30


def test_next_open_skips_memorial_day() -> None:
    # Friday May 22 2026 during RTH → next open is Tuesday May 26 (skip weekend + Memorial).
    now = _utc(2026, 5, 22, 10, 0)
    opened = next_rth_open(now).astimezone(NY)
    assert opened.date().isoformat() == "2026-05-26"


def test_announced_early_closes_end_at_13_et() -> None:
    assert date(2026, 11, 27) in ANNOUNCED_NYSE_EARLY_CLOSES
    assert date(2026, 12, 24) in ANNOUNCED_NYSE_EARLY_CLOSES
    assert date(2027, 11, 26) in ANNOUNCED_NYSE_EARLY_CLOSES
    assert date(2028, 7, 3) in ANNOUNCED_NYSE_EARLY_CLOSES
    assert date(2029, 12, 24) in ANNOUNCED_NYSE_EARLY_CLOSES
    assert is_nyse_early_close(date(2026, 11, 27)) is True
    assert regular_session_close_et(date(2026, 11, 27)).hour == 13
    assert regular_session_close_et(date(2026, 11, 30)).hour == 16


def test_rth_false_at_early_close_even_when_full_session_clock_would_be_open() -> None:
    # Day after Thanksgiving 2026: 12:59 ET is open, 13:00 ET is closed.
    assert is_us_equity_rth(_utc(2026, 11, 27, 12, 59)) is True
    assert is_us_equity_rth(_utc(2026, 11, 27, 13, 0)) is False
    assert is_us_equity_rth(_utc(2026, 11, 27, 15, 0)) is False


def test_non_early_close_friday_after_thanksgiving_week_remains_full_session() -> None:
    # Monday after the 2026 Thanksgiving early close remains a normal session.
    assert is_us_equity_rth(_utc(2026, 11, 30, 15, 30)) is True
    assert is_us_equity_rth(_utc(2026, 11, 30, 16, 0)) is False


def test_early_close_trading_seconds_use_shortened_session() -> None:
    start = _utc(2026, 11, 27, 9, 30)
    end = _utc(2026, 11, 27, 16, 0)
    assert trading_seconds_between(start, end) == 3.5 * 3600


def test_new_years_saturday_is_not_observed_on_previous_final_trading_day() -> None:
    # January 1, 2028 is a Saturday; NYSE explicitly does not observe it on
    # Friday 2027-12-31 because that is the prior year's final trading day.
    assert date(2027, 12, 31) not in nyse_holidays_for_year(2028)
    assert is_nyse_holiday(date(2027, 12, 31)) is False


def test_future_recurring_early_close_candidates_fail_conservatively() -> None:
    # Beyond the reviewed announced calendar, known holiday-adjacent candidates
    # close at 13:00 rather than assuming a full session. This is intentionally
    # conservative until the official calendar is updated.
    assert is_nyse_early_close(date(2030, 7, 3)) is True
    assert is_nyse_early_close(date(2030, 11, 29)) is True  # day after Thanksgiving
    assert is_nyse_early_close(date(2030, 12, 24)) is True
    assert is_nyse_early_close(date(2030, 9, 23)) is False
