import json
import sys
from types import SimpleNamespace

import pytest

from app.accounts import AccountRegistry, BotAccount
from app.broker.connection_policy import (
    expected_api_port,
    validate_account_policy,
    validate_endpoint_policy,
)
from app.live.config import LiveConfig, save_live_config


def test_endpoint_policy_requires_mode_port_and_localhost() -> None:
    assert expected_api_port("paper") == 4002
    assert expected_api_port("live") == 4001
    assert validate_endpoint_policy("paper", "127.0.0.1", 4002) == []
    assert validate_endpoint_policy("live", "localhost", 4001) == []

    assert validate_endpoint_policy("paper", "127.0.0.1", 4001) == ["paper_requires_port_4002"]
    assert validate_endpoint_policy("live", "127.0.0.1", 4002) == ["live_requires_port_4001"]
    assert validate_endpoint_policy("paper", "10.0.0.2", 4002) == ["api_host_must_be_localhost"]


def test_account_policy_uses_explicit_identity_and_fail_closed_id_family() -> None:
    assert validate_account_policy("paper", "DUR235447", ["DUR235447"]) == []
    assert validate_account_policy("live", "U123456", ["U123456"]) == []

    assert "paper_requires_du_account_id" in validate_account_policy(
        "paper", "U123456", ["U123456"]
    )
    assert "live_rejects_paper_du_account_id" in validate_account_policy(
        "live", "DUR235447", ["DUR235447"]
    )
    assert "missing_expected_account_id" in validate_account_policy(
        "paper", None, ["DUR235447"]
    )
    assert "expected_account_not_managed" in validate_account_policy(
        "paper", "DUR235447", ["DUR999"]
    )
    assert "no_managed_accounts_visible" in validate_account_policy(
        "paper", "DUR235447", []
    )


def _prepare_worker_root(tmp_path, monkeypatch, *, deployment: str, account_id: str) -> None:
    import app.paths as paths_module
    from app import live_worker

    monkeypatch.setattr(live_worker, "ROOT", tmp_path)
    monkeypatch.setattr(paths_module, "ROOT", tmp_path)
    monkeypatch.setenv("BOT_DEPLOYMENT", deployment)
    monkeypatch.setenv("BOT_STATE_ROOT", str(tmp_path))
    if deployment == "live":
        (tmp_path / ".bot-deployment.json").write_text(
            json.dumps({"deployment": "live"}), encoding="utf-8"
        )
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        account_id: BotAccount(account_id, "Test", 1000.0, "automatic", "ready")
    })
    live_dir = tmp_path / "accounts" / account_id / "live"
    live_dir.mkdir(parents=True)
    save_live_config(
        live_dir / "config.json",
        LiveConfig(symbols=["AAA"], trading_budget_usd=1000.0),
    )


class _FakeIBApi:
    instances = []

    def __init__(self) -> None:
        self.connected = None
        self.disconnected = False
        type(self).instances.append(self)

    def connect(self, host, port, clientId):
        self.connected = (host, port, clientId)

    def isConnected(self):
        return True

    def disconnect(self):
        self.disconnected = True

    def managedAccounts(self):
        return self.accounts

    def accountSummary(self, account=""):
        return [
            SimpleNamespace(
                account=account or self.accounts[0],
                tag="AccountType",
                value="INDIVIDUAL",
                currency="",
            )
        ]


def _install_fake_ib(monkeypatch, accounts: list[str]) -> type[_FakeIBApi]:
    class FakeIB(_FakeIBApi):
        pass

    FakeIB.instances = []
    FakeIB.accounts = list(accounts)
    fake_module = SimpleNamespace(IB=FakeIB)
    monkeypatch.setitem(sys.modules, "ib_insync", fake_module)
    return FakeIB


def _mock_successful_cycle(monkeypatch) -> dict:
    from app import live_worker

    called = {"price_fetch": False, "run": False, "price_kwargs": None}

    def fake_prices(*_args, **_kwargs):
        called["price_fetch"] = True
        called["price_kwargs"] = dict(_kwargs)
        return {"AAA": 100.0}, {"AAA": "bar"}, {"AAA": [100.0]}, "test", {}

    def fake_run(*_args, **_kwargs):
        called["run"] = True
        return {"actions": [], "mode": "broker_paper", "decisions": [], "rth_ok": False}

    monkeypatch.setattr(live_worker, "_latest_price_details", fake_prices)
    monkeypatch.setattr(live_worker, "run_live_once", fake_run)
    return called


def test_paper_worker_validates_connection_then_writes_attestation(tmp_path, monkeypatch) -> None:
    from app import live_worker

    account_id = "DUR235447"
    _prepare_worker_root(tmp_path, monkeypatch, deployment="paper", account_id=account_id)
    monkeypatch.setenv("IB_HOST", "127.0.0.1")
    monkeypatch.setenv("IB_PORT", "4002")
    fake_ib = _install_fake_ib(monkeypatch, [account_id])
    called = _mock_successful_cycle(monkeypatch)

    assert live_worker.main([
        "--mode", "broker_paper", "--broker", "ibkr", "--account-id", account_id
    ]) == 0
    assert fake_ib.instances[0].connected == ("127.0.0.1", 4002, 1)
    assert called["price_fetch"] is True
    assert called["run"] is True
    assert called["price_kwargs"]["enforce_hourly_freshness"] is True
    assert called["price_kwargs"]["mode_value"] == "broker_paper"
    assert called["price_kwargs"]["now_utc"] is not None

    attestation_path = (
        tmp_path / "accounts" / account_id / "live" / "ibkr_connection_attestation.json"
    )
    attestation = json.loads(attestation_path.read_text(encoding="utf-8"))
    assert attestation["ok"] is True
    assert attestation["deployment"] == "paper"
    assert attestation["mode"] == "broker_paper"
    assert attestation["host"] == "127.0.0.1"
    assert attestation["port"] == 4002
    assert attestation["expected_port"] == 4002
    assert attestation["account_id"] == account_id
    assert attestation["account_type"] == "INDIVIDUAL"
    assert attestation["errors"] == []


def test_paper_worker_wrong_port_fails_before_connecting(tmp_path, monkeypatch) -> None:
    from app import live_worker

    account_id = "DUR235447"
    _prepare_worker_root(tmp_path, monkeypatch, deployment="paper", account_id=account_id)
    monkeypatch.setenv("IB_HOST", "127.0.0.1")
    monkeypatch.setenv("IB_PORT", "4001")
    fake_ib = _install_fake_ib(monkeypatch, [account_id])
    called = _mock_successful_cycle(monkeypatch)

    assert live_worker.main([
        "--mode", "broker_paper", "--broker", "ibkr", "--account-id", account_id
    ]) == 1
    assert fake_ib.instances == []
    assert called["price_fetch"] is False
    assert called["run"] is False

    last_cycle = json.loads(
        (tmp_path / "accounts" / account_id / "live" / "last_cycle.json").read_text(encoding="utf-8")
    )
    assert last_cycle["ok"] is False
    assert last_cycle["error"] == "ibkr_connection_policy_failed"
    assert "paper_requires_port_4002" in last_cycle["reason"]
    attestation = json.loads(
        (tmp_path / "accounts" / account_id / "live" / "ibkr_connection_attestation.json").read_text(encoding="utf-8")
    )
    assert attestation["ok"] is False
    assert "paper_requires_port_4002" in attestation["errors"]


def test_paper_worker_live_account_id_fails_before_market_data(tmp_path, monkeypatch) -> None:
    from app import live_worker

    account_id = "U123456"
    _prepare_worker_root(tmp_path, monkeypatch, deployment="paper", account_id=account_id)
    monkeypatch.setenv("IB_HOST", "127.0.0.1")
    monkeypatch.setenv("IB_PORT", "4002")
    fake_ib = _install_fake_ib(monkeypatch, [account_id])
    called = _mock_successful_cycle(monkeypatch)

    assert live_worker.main([
        "--mode", "broker_paper", "--broker", "ibkr", "--account-id", account_id
    ]) == 1
    assert fake_ib.instances[0].connected == ("127.0.0.1", 4002, 1)
    assert fake_ib.instances[0].disconnected is True
    assert called["price_fetch"] is False
    assert called["run"] is False

    last_cycle = json.loads(
        (tmp_path / "accounts" / account_id / "live" / "last_cycle.json").read_text(encoding="utf-8")
    )
    assert last_cycle["ok"] is False
    assert last_cycle["error"] == "ibkr_connection_policy_failed"
    assert "paper_requires_du_account_id" in last_cycle["reason"]


def test_live_worker_defaults_to_live_port_and_validates_live_account(tmp_path, monkeypatch) -> None:
    from app import live_worker

    account_id = "U123456"
    _prepare_worker_root(tmp_path, monkeypatch, deployment="live", account_id=account_id)
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    monkeypatch.setenv("IB_HOST", "127.0.0.1")
    monkeypatch.delenv("IB_PORT", raising=False)
    fake_ib = _install_fake_ib(monkeypatch, [account_id])
    called = _mock_successful_cycle(monkeypatch)

    assert live_worker.main([
        "--mode", "live", "--broker", "ibkr", "--account-id", account_id
    ]) == 0
    assert fake_ib.instances[0].connected == ("127.0.0.1", 4001, 1)
    assert called["price_fetch"] is True
    assert called["run"] is True
    assert called["price_kwargs"]["enforce_hourly_freshness"] is True
    assert called["price_kwargs"]["mode_value"] == "live"


def test_validated_broker_rejects_later_account_switch(monkeypatch) -> None:
    from app.broker.ibkr import IbkrBroker

    paper_account = "DUR235447"
    live_account = "U123456"
    fake_ib = _install_fake_ib(monkeypatch, [paper_account, live_account])
    monkeypatch.setenv("IB_HOST", "127.0.0.1")
    monkeypatch.delenv("IB_PORT", raising=False)
    broker = IbkrBroker(account_id=paper_account, required_deployment="paper")

    with pytest.raises(ValueError, match="does not match validated account"):
        broker.get_positions(live_account)
    broker.account_id = live_account
    with pytest.raises(ValueError, match="does not match validated account"):
        broker.get_positions()
    assert fake_ib.instances[0].disconnected is False


def test_deployment_from_env_is_explicit_for_order_paths(monkeypatch) -> None:
    from app.broker.connection_policy import deployment_from_env

    monkeypatch.setenv("BOT_DEPLOYMENT", "paper")
    assert deployment_from_env() == "paper"
    monkeypatch.setenv("BOT_DEPLOYMENT", "live")
    assert deployment_from_env() == "live"
    monkeypatch.delenv("BOT_DEPLOYMENT")
    with pytest.raises(ValueError, match="explicitly"):
        deployment_from_env()


def test_broker_constructor_validates_default_paper_endpoint_and_attests(monkeypatch) -> None:
    from app.broker.ibkr import IbkrBroker

    account_id = "DUR235447"
    fake_ib = _install_fake_ib(monkeypatch, [account_id])
    monkeypatch.setenv("IB_HOST", "127.0.0.1")
    monkeypatch.delenv("IB_PORT", raising=False)

    broker = IbkrBroker(account_id=account_id, required_deployment="paper")

    assert fake_ib.instances[0].connected == ("127.0.0.1", 4002, 1)
    assert broker.connection_attestation["ok"] is True
    assert broker.connection_attestation["deployment"] == "paper"
    assert broker.connection_attestation["account_type"] == "INDIVIDUAL"
