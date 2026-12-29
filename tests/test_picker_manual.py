import json
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.accounts import AccountRegistry, BotAccount
from app.picker.manual import (
    BrokerSymbol,
    save_confirmed_manual_list,
    use_picker_recommendation,
    validate_manual_list,
)
from app.picker.pending import PendingSelection, PendingSymbol, load_pending, save_pending
from app.paths import PickerPaths


def _finder(items):
    return lambda symbol: items.get(symbol)


def _symbols():
    return {
        "AAPL": BrokerSymbol("AAPL", "Apple Inc.", "NASDAQ", last_price=100),
        "XYZ": BrokerSymbol("XYZ", "Example ETF", "NYSEARCA", last_price=100),
        "BAD": BrokerSymbol("BAD", "Bad Foreign Listing", "LSE", last_price=10),
    }


def test_manual_validation_accepts_etf_outside_sp500_and_preserves_order():
    result = validate_manual_list(
        ["xyz", "aapl"], search_exact=_finder(_symbols()), budget_usd=1000
    )
    assert result.valid
    assert [item.symbol for item in result.symbols] == ["XYZ", "AAPL"]


@pytest.mark.parametrize(
    ("symbols", "reason"),
    [
        (["AAPL", "aapl"], "duplicate_symbols"),
        (["AAPL", "UNKNOWN"], "unsupported_symbol:UNKNOWN"),
        (["BAD"], "unsupported_security:BAD"),
        (["AAPL", "XYZ"], "cannot_afford_base_share:AAPL"),
        (["AAPL", "XYZ", "A", "B", "C", "D"], "choose_between_one_and_five_symbols"),
    ],
)
def test_any_invalid_or_unaffordable_entry_rejects_whole_list(symbols, reason):
    budget = 150 if reason.startswith("cannot_afford") else 1000
    result = validate_manual_list(symbols, search_exact=_finder(_symbols()), budget_usd=budget)
    assert not result.valid
    assert reason in result.errors


def test_unconfirmed_save_changes_no_state(tmp_path: Path):
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"ONE": BotAccount("ONE", "Account", 1000, "automatic", "ready")})
    paths = PickerPaths(tmp_path, "ONE")
    pending = PendingSelection("r", "now", "later", [PendingSymbol("AAPL", .02, .04, .1, .2)])
    save_pending(paths.pending_selection_path, pending)
    result = save_confirmed_manual_list(
        tmp_path, "ONE", ["AAPL"], search_exact=_finder(_symbols()), confirmed=False, budget_usd=1000
    )
    assert not result.saved and result.reason == "confirmation_required"
    assert registry.load()["ONE"].stock_source == "automatic"
    assert load_pending(paths.pending_selection_path).status == "pending"
    assert not (paths.state_dir / "manual_list.json").exists()


def test_confirmed_save_cancels_auto_change_and_keeps_settings_on_reorder(tmp_path: Path):
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"ONE": BotAccount("ONE", "Account", 1000, "automatic", "ready")})
    paths = PickerPaths(tmp_path, "ONE")
    payload = {"symbols": [
        {"symbol": "AAPL", "buy_rise": .02, "sell_drop": .04},
        {"symbol": "XYZ", "buy_rise": .03, "sell_drop": .05},
    ], "simulation_status": "ready"}
    paths.state_dir.mkdir(parents=True)
    (paths.state_dir / "manual_list.json").write_text(json.dumps(payload), encoding="utf-8")
    save_pending(paths.pending_selection_path, PendingSelection(
        "r", "now", "later", [PendingSymbol("AUTO", .02, .04, .1, .2)]
    ))
    result = save_confirmed_manual_list(
        tmp_path, "ONE", ["XYZ", "AAPL"], search_exact=_finder(_symbols()),
        confirmed=True, budget_usd=1000,
    )
    assert result.saved and result.reorder_only
    assert not result.simulation_required
    assert result.symbols == ("XYZ", "AAPL")
    assert registry.load()["ONE"].stock_source == "manual"
    assert load_pending(paths.pending_selection_path).status == "aborted"
    saved = json.loads((paths.state_dir / "manual_list.json").read_text(encoding="utf-8"))
    assert saved["simulation_status"] == "preserved"
    assert [row["priority"] for row in saved["symbols"]] == [1, 2]
    assert saved["symbols"][1]["buy_rise"] == .02


def test_manual_save_is_scoped_to_selected_account(tmp_path: Path):
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({
        "ONE": BotAccount("ONE", "One", 1000, "automatic", "ready"),
        "TWO": BotAccount("TWO", "Two", 1000, "automatic", "ready"),
    })
    save_confirmed_manual_list(
        tmp_path, "ONE", ["XYZ"], search_exact=_finder(_symbols()), confirmed=True, budget_usd=1000
    )
    assert registry.load()["ONE"].stock_source == "manual"
    assert registry.load()["TWO"].stock_source == "automatic"
    assert (PickerPaths(tmp_path, "TWO").state_dir / "manual_list.json").exists() is False


def test_manual_save_rejects_an_unconfigured_account(tmp_path: Path):
    result = save_confirmed_manual_list(
        tmp_path, "MISSING", ["XYZ"], search_exact=_finder(_symbols()),
        confirmed=True, budget_usd=1000,
    )
    assert not result.saved and result.reason == "account_not_configured"


def test_review_only_picker_result_switches_source_only_after_confirmation(tmp_path: Path):
    from datetime import timezone

    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"ONE": BotAccount("ONE", "Account", 1000, "manual", "ready")})
    now = datetime(2026, 12, 8, 10, 0, tzinfo=ZoneInfo("America/New_York"))
    selected = [{
        "symbol": "VOO", "buy_rise": .02, "sell_drop": .04, "strategy_return": .1,
        "bh_return": .05, "edge": .05, "allocated_cash": 1000, "last_price": 600,
        "shares_budget": 1,
    }]
    assert not use_picker_recommendation(
        tmp_path, "ONE", selected, run_id="r1", now=now, confirmed=False
    )
    assert registry.load()["ONE"].stock_source == "manual"
    assert load_pending(PickerPaths(tmp_path, "ONE").pending_selection_path) is None
    assert use_picker_recommendation(
        tmp_path, "ONE", selected, run_id="r1", now=now, confirmed=True
    )
    assert registry.load()["ONE"].stock_source == "automatic"
    pending = load_pending(PickerPaths(tmp_path, "ONE").pending_selection_path)
    assert pending is not None and pending.symbols[0].symbol == "VOO"
    assert pending.apply_after == now.astimezone(timezone.utc).isoformat()


def test_picker_result_queues_for_next_rth_when_market_is_closed(tmp_path: Path):
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"ONE": BotAccount("ONE", "Account", 1000, "manual", "ready")})
    now = datetime(2026, 12, 5, 10, 0, tzinfo=ZoneInfo("America/New_York"))
    use_picker_recommendation(
        tmp_path, "ONE", [{"symbol": "VOO", "buy_rise": .02, "sell_drop": .04}],
        run_id="r1", now=now, confirmed=True,
    )
    pending = load_pending(PickerPaths(tmp_path, "ONE").pending_selection_path)
    assert pending.apply_after.startswith("2026-12-07T14:30:00")
