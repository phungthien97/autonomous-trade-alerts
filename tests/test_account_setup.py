from types import SimpleNamespace

import pytest

from app.account_setup import add_bot_account, discover_accounts
from app.account_snapshot import AccountSnapshot
from app.accounts import AccountRegistry
from app.live.config import load_live_config


class FakeBroker:
    def __init__(self, positions=None, orders=None, available=5000):
        self.positions = positions or {}
        self.orders = orders or []
        self.available = available

    def get_positions(self, account_id=None):
        assert account_id in {"U1", "U2"}
        return dict(self.positions)

    def get_open_orders(self, account_id=None):
        assert account_id in {"U1", "U2"}
        return list(self.orders)

    def get_account_snapshot(self, account_id=None):
        assert account_id in {"U1", "U2"}
        return AccountSnapshot(
            available_funds_usd=self.available,
            cash_usd=self.available,
            buying_power_usd=self.available,
            equity_usd=self.available,
        )


def test_discovery_lists_managed_ids_and_aliases():
    fake = SimpleNamespace(ib=SimpleNamespace(
        managedAccounts=lambda: ["U1", "U2"],
        accountAliases=lambda: {"U1": "Paper"},
    ))
    found = discover_accounts(fake)
    assert [row.label for row in found] == ["Paper (U1)", "U2"]


def test_newly_discovered_account_is_not_registered_automatically(tmp_path):
    found = discover_accounts(SimpleNamespace(ib=SimpleNamespace(managedAccounts=lambda: ["U1"])))
    assert found[0].account_id == "U1"
    assert AccountRegistry(tmp_path / "bot_accounts.json").load() == {}


def test_add_requires_dedicated_confirmation(tmp_path):
    result = add_bot_account(tmp_path, FakeBroker(), account_id="U1", dedicated_confirmed=False,
                             budget_usd=1000, stock_source="automatic")
    assert result.ok is False and result.reason == "dedicated_account_confirmation_required"
    assert AccountRegistry(tmp_path / "bot_accounts.json").load() == {}


def test_add_rejects_existing_positions_and_open_orders(tmp_path):
    broker = FakeBroker(positions={"AAPL": 2}, orders=[SimpleNamespace(order=SimpleNamespace(orderId=9))])
    result = add_bot_account(tmp_path, broker, account_id="U1", dedicated_confirmed=True,
                             budget_usd=1000, stock_source="manual")
    assert result.reason == "account_must_be_empty"
    assert result.blocking_positions == ("AAPL",)
    assert result.blocking_orders == ("9",)
    assert AccountRegistry(tmp_path / "bot_accounts.json").load() == {}


def test_add_rejects_budget_and_reports_usd_shortfall(tmp_path):
    result = add_bot_account(tmp_path, FakeBroker(available=800), account_id="U1", alias="Tax Free",
                             dedicated_confirmed=True, budget_usd=1000, stock_source="automatic")
    assert result.reason == "budget_exceeds_available_usd"
    assert result.additional_usd_required == 200
    assert AccountRegistry(tmp_path / "bot_accounts.json").load() == {}


def test_failed_registry_write_removes_budgeted_account_state(tmp_path, monkeypatch):
    def fail_save(_self, _accounts):
        raise OSError("simulated registry failure")

    monkeypatch.setattr(AccountRegistry, "save", fail_save)
    with pytest.raises(OSError, match="simulated registry failure"):
        add_bot_account(
            tmp_path, FakeBroker(), account_id="U1", dedicated_confirmed=True,
            budget_usd=1000, stock_source="automatic",
        )

    assert not (tmp_path / "accounts/U1").exists()
    assert AccountRegistry(tmp_path / "bot_accounts.json").load() == {}


def test_success_adds_isolated_inactive_account_only_after_checks(tmp_path):
    result = add_bot_account(tmp_path, FakeBroker(), account_id="U1", alias="Bot",
                             dedicated_confirmed=True, budget_usd=1000, stock_source="manual")
    assert result.ok is True
    record = AccountRegistry(tmp_path / "bot_accounts.json").load()["U1"]
    assert record.setup_status == "inactive"
    assert record.alias == "Bot"
    assert (tmp_path / "accounts/U1/live").is_dir()
    assert (tmp_path / "accounts/U1/picker").is_dir()
    live_config = load_live_config(tmp_path / "accounts/U1/live/config.json")
    assert live_config.trading_budget_usd == 1000.0
    assert live_config.trading_budget_usd == record.budget_usd
    assert not (tmp_path / "accounts/U2").exists()
