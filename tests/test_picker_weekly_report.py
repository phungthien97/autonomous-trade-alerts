import gzip
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.accounts import AccountRegistry, BotAccount
from app.paths import LivePaths, PickerPaths
from app.picker.active import ActiveSelection, ActiveSymbol, save_active
from app.picker.pending import PendingSelection, PendingSymbol, save_pending
from app.picker.weekly_report import build_monday_summary, send_monday_summary_if_due

ET = ZoneInfo("America/New_York")


def _write(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_monday_summary_aggregates_accounts_and_shows_fresh_fx_and_waiting_account(tmp_path):
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({
        "A1": BotAccount("A1", "TFSA Bot", 1000, "manual", "ready"),
        "B2": BotAccount("B2", "RRSP Bot", 500, "automatic", "inactive"),
    })
    live = LivePaths(tmp_path, "A1")
    _write(live.state_path, {
        "spendable_usd": 600, "invested_usd": 400,
        "effective_budget_usd": 1000, "unallocated_profit_usd": 0,
        "account_currency": "CAD", "fx_rates": {"USD": 1.36, "CAD": 1.0},
        "fx_rate_at_utc": "2026-12-06T12:00:00+00:00",
    })
    picker = PickerPaths(tmp_path, "A1")
    save_active(picker.active_selection_path, ActiveSelection(
        "old", "r0", [ActiveSymbol("AAA", .02, .04)],
    ))
    save_pending(picker.pending_selection_path, PendingSelection(
        "r1", "2026-12-05T14:00:00+00:00", "2026-12-07T14:30:00+00:00",
        [PendingSymbol("BBB", .03, .05, .1, .2, allocated_cash=1000, last_price=50, shares_budget=20)],
        notes="weekend ranking",
    ))
    _write(picker.state_dir / "manual_list.json", {
        "symbols": [{"symbol": "AAA", "priority": 1, "buy_rise": .02, "sell_drop": .04}]
    })
    _write(picker.state_dir / "manual_simulation.json", {
        "ready": True, "reason": "ready", "optimize_window": "week",
        "score_window": "month", "per_symbol": [],
        "combined": {"return_pct": .01, "fees_paid_usd": 2, "slippage_paid_usd": 1},
    })

    report = build_monday_summary(
        tmp_path, now=datetime(2026, 12, 7, 9, 0, tzinfo=ET)
    )

    assert "TFSA Bot (A1)" in report["body"]
    assert "RRSP Bot (B2)" in report["body"]
    assert "waiting for a valid first simulation" in report["body"]
    assert "Combined bot value (USD): at least $1,000.00" in report["body"]
    assert "Combined bot value (CAD): $1,360.00 (stale last-known rate)" in report["body"]
    assert "1 USD = 1.36000 CAD" in report["body"]
    assert "manual settings" in report["body"].lower() or "Manual list and priority" in report["body"]


def test_monday_summary_omits_cad_when_fx_is_older_than_five_days(tmp_path):
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        "A1": BotAccount("A1", "Paper", 1000, "automatic", "ready"),
    })
    _write(LivePaths(tmp_path, "A1").state_path, {
        "spendable_usd": 500, "invested_usd": 500,
        "fx_rates": {"USD": 1.35, "CAD": 1.0},
        "account_currency": "CAD",
        "fx_rate_at_utc": "2026-12-01T14:00:00+00:00",
    })
    report = build_monday_summary(
        tmp_path, now=datetime(2026, 12, 7, 9, 0, tzinfo=ET)
    )
    assert "Combined bot value (USD): $1,000.00" in report["body"]
    assert "Combined bot value (CAD): omitted" in report["body"]


def test_monday_summary_sends_once_and_retries_only_when_send_failed(tmp_path):
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        "A1": BotAccount("A1", "Paper", 1000, "automatic", "ready"),
    })
    now = datetime(2026, 12, 7, 9, 0, tzinfo=ET)
    calls = []
    assert send_monday_summary_if_due(
        tmp_path, now=now, sender=lambda subject, body: calls.append((subject, body)) or False
    ) == "send_failed"
    assert send_monday_summary_if_due(
        tmp_path, now=now + timedelta(minutes=15), sender=lambda subject, body: calls.append((subject, body)) or True
    ) == "sent"
    assert send_monday_summary_if_due(
        tmp_path, now=now + timedelta(minutes=16), sender=lambda *_: True
    ) == "already_sent"
    assert len(calls) == 2
    assert "A1" in calls[-1][1]


def test_monday_report_scheduler_uses_eastern_dst_clock_and_not_weekends(tmp_path):
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        "A1": BotAccount("A1", "Paper", 1000, "automatic", "ready"),
    })
    calls = []
    assert send_monday_summary_if_due(
        tmp_path, now=datetime(2026, 3, 9, 9, 0, tzinfo=ET),
        sender=lambda *_: calls.append(True) or True,
    ) == "sent"
    assert send_monday_summary_if_due(
        tmp_path, now=datetime(2026, 3, 15, 9, 0, tzinfo=ET), sender=lambda *_: True,
    ) == "not_due"
    assert len(calls) == 1


def test_one_corrupt_account_does_not_hide_the_other_account(tmp_path, monkeypatch):
    import app.picker.weekly_report as module

    AccountRegistry(tmp_path / "bot_accounts.json").save({
        "A1": BotAccount("A1", "Good", 1000, "automatic", "ready"),
        "B2": BotAccount("B2", "Broken", 1000, "automatic", "ready"),
    })
    def one_fails(root, account, now):
        if account.account_id == "B2":
            raise OSError("bad account state")
        return ["Good (A1)", "  ready"], 1000, None

    monkeypatch.setattr(module, "_account_report", one_fails)
    report = build_monday_summary(tmp_path, now=datetime(2026, 12, 7, 9, 0, tzinfo=ET))
    assert "Good (A1)" in report["body"]
    assert "Broken (B2)" in report["body"]
    assert "bad account state" in report["body"]


def test_monday_summary_shows_diagnostic_edge_and_ranked_cost_details(tmp_path):
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        "A1": BotAccount("A1", "Paper", 1000, "automatic", "ready"),
    })
    picker = PickerPaths(tmp_path, "A1")
    picker.ranking_runs_dir.mkdir(parents=True, exist_ok=True)
    (picker.ranking_runs_dir / "20261226_054501.json.gz").write_bytes(gzip.compress(json.dumps({
        "run_id": "20261226_054501",
        "dry_run": False,
        "selected": [{
            "symbol": "AAA", "buy_rise": .01, "sell_drop": .02,
            "strategy_return": .10, "compounded_return": .20, "edge": .05,
            "shares_budget": 10,
        }],
        "ranked": [{
            "symbol": "AAA",
            "monthly_results": [{"fees_paid": 12.0, "slippage_paid": 34.0}],
        }],
    }).encode("utf-8")))

    report = build_monday_summary(
        tmp_path, now=datetime(2026, 12, 28, 9, 0, tzinfo=ET)
    )

    assert "diagnostic only, not a selection gate" in report["body"]
    assert "edge +5.00% vs B&H" in report["body"]
    assert "latest-month fees $12.00" in report["body"]
    assert "slippage $34.00" in report["body"]
