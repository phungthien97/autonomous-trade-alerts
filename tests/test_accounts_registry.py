import json

import pytest

from app.accounts import AccountRegistry, BotAccount, display_account_name, migrate_legacy_account
from app.paths import LivePaths, PickerPaths
from app.picker.active import ActiveSelection, ActiveSymbol, save_active
from app.remote.status import load_bot_accounts_status
from app.remote.ui import _rebalance_symbols


def test_registry_round_trip_and_account_path_isolation(tmp_path):
    registry = AccountRegistry(tmp_path / "bot_accounts.json")
    registry.save({"U1234567": BotAccount("U1234567", "Paper", 5000, "manual", "ready")})
    assert registry.load()["U1234567"].alias == "Paper"
    assert LivePaths(tmp_path, "U1234567").state_dir == tmp_path / "accounts/U1234567/live"
    assert PickerPaths(tmp_path, "U1234567").state_dir == tmp_path / "accounts/U1234567/picker"
    assert LivePaths(tmp_path, "U1234567").state_dir != LivePaths(tmp_path, "U7654321").state_dir


@pytest.mark.parametrize("value", ["../bad", "U/123", "", "U 123"])
def test_registry_rejects_unsafe_account_ids(tmp_path, value):
    with pytest.raises(ValueError):
        LivePaths(tmp_path, value).state_dir


def test_migration_requires_explicit_id_and_preserves_legacy_files(tmp_path):
    (tmp_path / "state_live").mkdir()
    (tmp_path / "state_live/config.json").write_text('{"mode":"broker_paper"}')
    (tmp_path / "state_picker").mkdir()
    (tmp_path / "state_picker/pending_selection.json").write_text('{"status":"pending"}')
    with pytest.raises(ValueError):
        migrate_legacy_account(tmp_path, "../bad")
    account = migrate_legacy_account(tmp_path, "U1234567", alias="Main", budget_usd=1000)
    assert account.setup_status == "ready"
    assert account.account_id == "U1234567"
    assert (tmp_path / "state_live/config.json").is_file()
    assert (tmp_path / "accounts/U1234567/live/config.json").is_file()
    assert (tmp_path / "accounts/U1234567/picker/pending_selection.json").is_file()
    assert migrate_legacy_account(tmp_path, "U1234567") == account


def test_failed_registry_write_rolls_back_account_copy_and_keeps_legacy(tmp_path, monkeypatch):
    (tmp_path / "state_live").mkdir()
    legacy = tmp_path / "state_live/config.json"
    legacy.write_text('{"mode":"broker_paper"}')

    def fail_save(_self, _accounts):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(AccountRegistry, "save", fail_save)
    with pytest.raises(OSError, match="simulated disk failure"):
        migrate_legacy_account(tmp_path, "U1234567")
    assert legacy.read_text() == '{"mode":"broker_paper"}'
    assert not (tmp_path / "accounts/U1234567").exists()
    assert not (tmp_path / "bot_accounts.json").exists()


def test_dashboard_registry_status_handles_empty_and_migrated(tmp_path):
    assert load_bot_accounts_status(tmp_path) == {
        "configured": False,
        "message": "No bot accounts configured",
        "accounts": [],
    }
    migrate_legacy_account(tmp_path, "U1234567", alias="Main")
    status = load_bot_accounts_status(tmp_path)
    assert status["configured"] is True
    assert status["accounts"][0]["account_id"] == "U1234567"
    assert status["accounts"][0]["alias"] == "Main"


def test_registry_write_is_parseable_json(tmp_path):
    path = tmp_path / "bot_accounts.json"
    AccountRegistry(path).save({"U1": BotAccount("U1")})
    assert json.loads(path.read_text())["version"] == 1


def test_display_account_name_does_not_repeat_id_without_alias():
    assert display_account_name("", "U123") == "U123"
    assert display_account_name("U123", "U123") == "U123"
    assert display_account_name("TFSA", "U123") == "TFSA (U123)"


def test_allocation_symbol_summary_uses_selected_accounts_picker_list(tmp_path):
    selected = PickerPaths(tmp_path, "A123")
    selected.state_dir.mkdir(parents=True)
    save_active(selected.active_selection_path, ActiveSelection(
        "now", "selected", [ActiveSymbol("AAA", .02, .04)]
    ))
    legacy = PickerPaths(tmp_path)
    legacy.state_dir.mkdir(parents=True)
    save_active(legacy.active_selection_path, ActiveSelection(
        "now", "legacy", [ActiveSymbol("OLD", .02, .04)]
    ))

    symbols = _rebalance_symbols(
        {}, {"symbols": ["CONFIG"]}, LivePaths(tmp_path, "A123")
    )

    assert symbols == ["AAA", "CONFIG"]
