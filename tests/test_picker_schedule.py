from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.picker.schedule import is_existing_account_retry_time, should_run_account, weekly_cycle_id

ET = ZoneInfo("America/New_York")


def test_existing_account_retries_through_last_15_minute_slot_before_monday_nine():
    assert is_existing_account_retry_time(datetime(2026, 12, 5, 23, 45, tzinfo=ET))
    assert is_existing_account_retry_time(datetime(2026, 12, 7, 8, 45, tzinfo=ET))
    assert not is_existing_account_retry_time(datetime(2026, 12, 7, 9, 0, tzinfo=ET))
    assert not is_existing_account_retry_time(datetime(2026, 12, 7, 9, 15, tzinfo=ET))
    assert not is_existing_account_retry_time(datetime(2026, 12, 8, 8, 0, tzinfo=ET))


def test_new_account_retries_without_cutoff_and_stops_after_result():
    late = datetime(2026, 12, 12, 14, 0, tzinfo=ET)
    assert should_run_account(late, is_new=True)
    status = {"cycle_id": weekly_cycle_id(late), "status": "success"}
    assert not should_run_account(late, is_new=True, last_status=status)


def test_existing_account_retries_failed_work_until_cutoff():
    saturday = datetime(2026, 12, 5, 10, 0, tzinfo=ET)
    assert should_run_account(saturday, is_new=False, last_status={"status": "failed"})
    success = {"cycle_id": weekly_cycle_id(saturday), "status": "success"}
    assert not should_run_account(saturday, is_new=False, last_status=success)
    assert not should_run_account(datetime(2026, 12, 7, 9, 15, tzinfo=ET), is_new=False)


def test_schedule_rejects_naive_datetime():
    with pytest.raises(ValueError):
        is_existing_account_retry_time(datetime(2026, 12, 5, 10))
