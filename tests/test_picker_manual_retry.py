import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.accounts import AccountRegistry, BotAccount
from app.picker.manual_retry import (
    begin_manual_attempt,
    finish_manual_attempt,
    manual_attempt_due,
    save_temporary_settings,
)
from app.picker.pending import load_pending
from app.paths import PickerPaths
from app.picker.bars import FixtureBarProvider
from app.picker.manual_retry import run_scheduled_manual_attempt

ET = ZoneInfo("America/New_York")


def _paths(tmp_path, *, rows=None):
    paths = PickerPaths(tmp_path, "A1")
    paths.state_dir.mkdir(parents=True)
    (paths.state_dir / "manual_list.json").write_text(json.dumps({
        "effective_budget_usd": 1000,
        "symbols": rows or [
            {"symbol": "A", "priority": 1},
            {"symbol": "B", "priority": 2, "buy_rise": .03, "sell_drop": .05},
        ],
    }), encoding="utf-8")
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        "A1": BotAccount("A1", "TFSA", 1000, "manual", "ready")
    })
    return paths


def test_market_hours_has_three_attempts_spaced_by_fifteen_minutes(tmp_path):
    paths = _paths(tmp_path)
    now = datetime(2026, 12, 8, 10, 0, tzinfo=ET)
    for expected in range(1, 4):
        allowed, bucket, state = begin_manual_attempt(paths, now=now, is_new_account=False)
        assert allowed and bucket == "market"
        assert state["market_attempts"] == expected
        finish_manual_attempt(paths, state=state, ready=False, unresolved_symbols=["A"])
        assert not manual_attempt_due(paths, now=now + timedelta(minutes=14), is_new_account=False)
        now += timedelta(minutes=15)
    allowed, reason, state = begin_manual_attempt(paths, now=now, is_new_account=False)
    assert not allowed and reason == "market_attempt_limit"
    assert state["status"] == "needs_temporary_settings"


def test_weekday_after_hours_has_ten_attempts(tmp_path):
    paths = _paths(tmp_path)
    now = datetime(2026, 12, 8, 18, 0, tzinfo=ET)
    for expected in range(1, 11):
        allowed, bucket, state = begin_manual_attempt(paths, now=now, is_new_account=False)
        assert allowed and bucket == "after_hours"
        assert state["after_hours_attempts"] == expected
        finish_manual_attempt(paths, state=state, ready=False, unresolved_symbols=["A"])
        now += timedelta(minutes=15)
    allowed, reason, _ = begin_manual_attempt(paths, now=now, is_new_account=False)
    assert not allowed and reason == "after_hours_attempt_limit"


def test_weekend_retries_through_monday_nine_and_new_accounts_have_no_cutoff(tmp_path):
    paths = _paths(tmp_path)
    now = datetime(2026, 12, 5, 10, 0, tzinfo=ET)
    for _ in range(12):
        allowed, bucket, state = begin_manual_attempt(paths, now=now, is_new_account=False)
        assert allowed and bucket == "weekend"
        finish_manual_attempt(paths, state=state, ready=False, unresolved_symbols=["A"])
        now += timedelta(minutes=15)
    monday_nine = datetime(2026, 12, 7, 8, 45, tzinfo=ET)
    # Continue on an independent path because the 15-minute minimum is persisted.
    paths2 = _paths(tmp_path / "other")
    allowed, bucket, state = begin_manual_attempt(paths2, now=monday_nine, is_new_account=False)
    assert allowed and bucket == "weekend"
    finish_manual_attempt(paths2, state=state, ready=False, unresolved_symbols=["A"])
    allowed, reason, _ = begin_manual_attempt(
        paths2, now=datetime(2026, 12, 7, 9, 0, tzinfo=ET), is_new_account=False
    )
    assert not allowed and reason == "cutoff"

    new_paths = _paths(tmp_path / "new")
    later = datetime(2026, 12, 10, 15, 0, tzinfo=ET)
    for _ in range(4):
        allowed, bucket, state = begin_manual_attempt(new_paths, now=later, is_new_account=True)
        assert allowed and bucket == "new"
        finish_manual_attempt(new_paths, state=state, ready=False, unresolved_symbols=["A"])
        later += timedelta(minutes=15)


def test_temporary_settings_require_all_unresolved_and_use_valid_steps(tmp_path):
    paths = _paths(tmp_path)
    now = datetime(2026, 12, 7, 8, 45, tzinfo=ET)
    allowed, _, state = begin_manual_attempt(paths, now=now, is_new_account=False)
    assert allowed
    finish_manual_attempt(paths, state=state, ready=False, unresolved_symbols=["A"])
    # Cutoff marks the unresolved stock for user supplied temporary settings.
    _, reason, workflow = begin_manual_attempt(
        paths, now=datetime(2026, 12, 7, 9, 0, tzinfo=ET), is_new_account=False
    )
    assert reason == "cutoff"
    assert workflow["status"] == "needs_temporary_settings"
    with pytest.raises(ValueError, match="every unresolved"):
        save_temporary_settings(tmp_path, "A1", {"B": (.02, .04)}, now=now, is_new_account=False)
    with pytest.raises(ValueError, match="0.5%"):
        save_temporary_settings(tmp_path, "A1", {"A": (.0175, .04)}, now=now, is_new_account=False)
    pending = save_temporary_settings(
        tmp_path, "A1", {"A": (.02, .04)}, now=now, is_new_account=False
    )
    assert pending.notes == "temporary manual settings"
    assert [row.symbol for row in load_pending(paths.pending_selection_path).symbols] == ["A", "B"]
    saved = json.loads((paths.state_dir / "manual_list.json").read_text(encoding="utf-8"))
    assert saved["symbols"][0]["settings_source"] == "temporary"
    assert saved["symbols"][1]["buy_rise"] == .03


def test_invalid_temporary_value_does_not_save_any_symbol(tmp_path):
    paths = _paths(tmp_path, rows=[
        {"symbol": "A", "priority": 1}, {"symbol": "B", "priority": 2},
    ])
    now = datetime(2026, 12, 7, 8, 45, tzinfo=ET)
    _, _, state = begin_manual_attempt(paths, now=now, is_new_account=False)
    finish_manual_attempt(paths, state=state, ready=False, unresolved_symbols=["A", "B"])
    begin_manual_attempt(
        paths, now=now + timedelta(minutes=15), is_new_account=False
    )
    before = (paths.state_dir / "manual_list.json").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="0.5%"):
        save_temporary_settings(
            tmp_path, "A1", {"A": (.02, .04), "B": (.0175, .04)},
            now=now, is_new_account=False,
        )
    assert (paths.state_dir / "manual_list.json").read_text(encoding="utf-8") == before
    assert load_pending(paths.pending_selection_path) is None


def test_initial_new_account_cannot_use_temporary_values(tmp_path):
    with pytest.raises(ValueError, match="initial account setup"):
        save_temporary_settings(
            tmp_path, "A1", {"A": (.02, .04)}, now=datetime.now(ET), is_new_account=True
        )


def test_new_manual_account_stays_inactive_and_retries_missing_data(tmp_path):
    paths = _paths(tmp_path, rows=[{"symbol": "A", "priority": 1}])
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"A1": BotAccount("A1", "TFSA", 1000, "manual", "inactive")})
    now = datetime(2026, 12, 5, 10, 0, tzinfo=ET)
    outcome, report = run_scheduled_manual_attempt(
        tmp_path, registry.load()["A1"], now=now,
        provider=FixtureBarProvider(series={}, fail_symbols={"A"}),
    )
    assert outcome == "failed" and report is not None
    assert registry.load()["A1"].setup_status == "inactive"
    assert load_pending(paths.pending_selection_path) is None
    state = json.loads((paths.state_dir / "manual_workflow.json").read_text(encoding="utf-8"))
    assert state["status"] == "failed"
    assert manual_attempt_due(paths, now=now + timedelta(minutes=15), is_new_account=True)


def test_successful_saturday_refresh_queues_settings_for_monday(tmp_path):
    from app.picker.pending import load_pending

    paths = _paths(tmp_path, rows=[{"symbol": "A", "priority": 1}])
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"A1": BotAccount("A1", "TFSA", 1000, "manual", "inactive")})
    start = datetime(2026, 6, 25, tzinfo=ET).date()
    bars = []
    price = 50.0
    for index in range(115):
        day = start + timedelta(days=index)
        if day.weekday() >= 5:
            continue
        price *= 1.0005
        for hour in range(10, 16):
            bars.append((datetime(day.year, day.month, day.day, hour, 30, tzinfo=ET), price))
    now = datetime(2026, 10, 17, 10, 0, tzinfo=ET)
    outcome, report = run_scheduled_manual_attempt(
        tmp_path, registry.load()["A1"], now=now,
        provider=FixtureBarProvider(series={"A": bars}),
    )
    assert outcome == "ready" and report is not None and report.ready
    assert registry.load()["A1"].setup_status == "ready"
    pending = load_pending(paths.pending_selection_path)
    assert pending is not None and pending.notes == "manual settings refresh"
    assert pending.apply_after.startswith("2026-10-19T13:30:00")
    saved = json.loads((paths.state_dir / "manual_list.json").read_text(encoding="utf-8"))
    assert saved["symbols"][0]["settings_source"] == "simulation"


def test_failed_existing_refresh_keeps_current_active_list(tmp_path):
    from app.picker.active import ActiveSelection, ActiveSymbol, load_active, save_active

    paths = _paths(tmp_path, rows=[{"symbol": "NEW", "priority": 1}])
    previous = ActiveSelection(
        applied_at="before", run_id="previous",
        symbols=[ActiveSymbol("OLD", .02, .04, entry_pending=False)],
    )
    save_active(paths.active_selection_path, previous)
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"A1": BotAccount("A1", "TFSA", 1000, "manual", "ready")})
    now = datetime(2026, 12, 5, 10, 0, tzinfo=ET)

    outcome, report = run_scheduled_manual_attempt(
        tmp_path, registry.load()["A1"], now=now,
        provider=FixtureBarProvider(series={}, fail_symbols={"NEW"}),
    )

    assert outcome == "failed" and report is not None
    current = load_active(paths.active_selection_path)
    assert current == previous
    assert load_pending(paths.pending_selection_path) is None
