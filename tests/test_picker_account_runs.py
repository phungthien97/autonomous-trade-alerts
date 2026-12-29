from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.accounts import AccountRegistry, BotAccount
from app.picker.account_runs import run_configured_account_rankings
from app.picker.run import RankingRunResult

ET = ZoneInfo("America/New_York")


def _result(ok=True):
    return RankingRunResult(ok, not ok, False, "run", [], None, "subject", "body", ok)


def test_account_runs_are_isolated_and_manual_is_review_only(tmp_path: Path):
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({
        "AUTO1": BotAccount("AUTO1", "Retirement", 1200, "automatic", "inactive"),
        "MANUAL2": BotAccount("MANUAL2", "TFSA", 800, "manual", "ready"),
    })
    calls = []

    def run_one(**kwargs):
        calls.append(kwargs)
        if kwargs["picker_paths"].account_id == "AUTO1":
            raise RuntimeError("isolated fixture failure")
        return _result()

    outcomes = run_configured_account_rankings(
        tmp_path,
        now=datetime(2026, 12, 5, 10, tzinfo=ET),
        sp500_loader=lambda: ["AAPL"],
        bar_provider=object(),
        run_one=run_one,
    )
    assert [row.status for row in outcomes] == ["failed", "review_ready"]
    assert [call["picker_paths"].account_id for call in calls] == ["AUTO1", "MANUAL2"]
    assert [call["queue_pending"] for call in calls] == [True, False]
    assert [call["book_cash"] for call in calls] == [1200, 800]
    assert registry.load()["AUTO1"].setup_status == "inactive"


def test_new_automatic_account_becomes_ready_after_valid_initial_result(tmp_path: Path):
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"PAPER1": BotAccount("PAPER1", "Paper", 1000, "automatic", "inactive")})
    outcomes = run_configured_account_rankings(
        tmp_path,
        now=datetime(2026, 12, 5, 10, tzinfo=ET),
        sp500_loader=lambda: [],
        bar_provider=object(),
        run_one=lambda **kwargs: _result(),
    )
    assert outcomes[0].status == "success"
    assert registry.load()["PAPER1"].setup_status == "ready"


def test_successful_account_is_not_repeated_in_same_week(tmp_path: Path):
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"READY1": BotAccount("READY1", "Ready", 1000, "automatic", "ready")})
    calls = []
    run_configured_account_rankings(
        tmp_path,
        now=datetime(2026, 12, 5, 10, tzinfo=ET),
        sp500_loader=lambda: [],
        bar_provider=object(),
        run_one=lambda **kwargs: calls.append(kwargs) or _result(),
    )
    again = run_configured_account_rankings(
        tmp_path,
        now=datetime(2026, 12, 5, 10, 15, tzinfo=ET),
        sp500_loader=lambda: [],
        bar_provider=object(),
        run_one=lambda **kwargs: calls.append(kwargs) or _result(),
    )
    assert len(calls) == 1
    assert again[0].status == "not_due"


def test_manual_blocked_email_is_account_scoped_and_sent_once(tmp_path: Path):
    import json
    from app.paths import PickerPaths
    from app.picker.account_runs import notify_manual_settings_required

    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"MANUAL1": BotAccount("MANUAL1", "TFSA Bot", 1000, "manual", "ready")})
    paths = PickerPaths(tmp_path, "MANUAL1")
    paths.state_dir.mkdir(parents=True)
    (paths.state_dir / "manual_workflow.json").write_text(json.dumps({
        "status": "needs_temporary_settings", "unresolved_symbols": ["XYZ"],
    }))
    sent = []
    sender = lambda root, account_id, event, details: sent.append((account_id, event, details)) or True
    now = datetime(2026, 12, 7, 9, 0, tzinfo=ET)

    assert notify_manual_settings_required(tmp_path, now=now, sender=sender) == ["MANUAL1"]
    assert notify_manual_settings_required(tmp_path, now=now, sender=sender) == []
    assert len(sent) == 1 and sent[0][0] == "MANUAL1"
    assert "XYZ" in sent[0][2]
