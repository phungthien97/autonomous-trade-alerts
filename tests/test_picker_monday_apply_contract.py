from datetime import datetime, timezone

from app.paths import LivePaths, PickerPaths
from app.picker.apply import maybe_apply_pending
from app.picker.pending import PendingSelection, PendingSymbol, load_pending, save_pending


def _pending(path):
    save_pending(
        path,
        PendingSelection(
            run_id="weekly-1",
            computed_at="2026-10-17T16:00:00+00:00",
            apply_after="2026-10-19T13:30:00+00:00",
            symbols=[PendingSymbol("AAPL", 0.02, 0.04, 0.1, 0.2)],
        ),
    )


def test_pending_selection_waits_until_monday_apply_time(tmp_path):
    picker = PickerPaths(project_root=tmp_path)
    live = LivePaths(project_root=tmp_path)
    _pending(picker.pending_selection_path)

    before_open = maybe_apply_pending(
        picker, live, datetime(2026, 10, 19, 13, 29, tzinfo=timezone.utc), rth_ok=True
    )
    assert before_open.applied is False
    assert before_open.reason == "before_apply_after"
    assert load_pending(picker.pending_selection_path).status == "pending"


def test_pending_selection_waits_for_regular_market_hours(tmp_path):
    picker = PickerPaths(project_root=tmp_path)
    live = LivePaths(project_root=tmp_path)
    _pending(picker.pending_selection_path)

    outside_rth = maybe_apply_pending(
        picker, live, datetime(2026, 10, 19, 13, 30, tzinfo=timezone.utc), rth_ok=False
    )
    assert outside_rth.applied is False
    assert outside_rth.reason == "outside_rth"
    assert load_pending(picker.pending_selection_path).status == "pending"
