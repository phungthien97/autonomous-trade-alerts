import json

import pytest

from app.deployment import configured_deployment, prepare_deployment_root


def test_paper_and_live_cannot_reuse_the_same_state_root(tmp_path):
    assert prepare_deployment_root(tmp_path, "broker_paper", env={"BOT_DEPLOYMENT": "paper"}) == "paper"
    assert configured_deployment(tmp_path) == "paper"
    with pytest.raises(RuntimeError, match="belongs to the Paper deployment"):
        prepare_deployment_root(tmp_path, "live", env={"BOT_DEPLOYMENT": "live", "BOT_STATE_ROOT": str(tmp_path)})


def test_live_requires_an_explicit_clean_separate_root(tmp_path):
    with pytest.raises(RuntimeError, match="dedicated BOT_STATE_ROOT"):
        prepare_deployment_root(tmp_path, "live", env={"BOT_DEPLOYMENT": "live"})
    assert prepare_deployment_root(tmp_path, "live", env={"BOT_DEPLOYMENT": "live", "BOT_STATE_ROOT": str(tmp_path)}) == "live"
    assert json.loads((tmp_path / ".bot-deployment.json").read_text())["deployment"] == "live"


def test_live_rejects_existing_account_or_paper_state(tmp_path):
    (tmp_path / "accounts").mkdir()
    with pytest.raises(RuntimeError, match="not empty"):
        prepare_deployment_root(tmp_path, "live", env={"BOT_DEPLOYMENT": "live", "BOT_STATE_ROOT": str(tmp_path)})


def test_environment_and_worker_mode_must_match(tmp_path):
    with pytest.raises(RuntimeError, match="marked paper"):
        prepare_deployment_root(tmp_path, "live_dry_run", env={"BOT_DEPLOYMENT": "paper", "BOT_STATE_ROOT": str(tmp_path)})


def test_paper_worker_cli_missing_explicit_budget_fails_before_broker_startup(tmp_path, monkeypatch):
    import app.paths as paths_module
    from app import live_worker

    monkeypatch.setattr(live_worker, "ROOT", tmp_path)
    monkeypatch.setattr(paths_module, "ROOT", tmp_path)
    monkeypatch.setenv("BOT_DEPLOYMENT", "paper")
    monkeypatch.setenv("BOT_STATE_ROOT", str(tmp_path))

    assert live_worker.main(["--mode", "broker_paper", "--broker", "memory"]) == 1
    assert configured_deployment(tmp_path) == "paper"
    last_cycle = json.loads((tmp_path / "state_live" / "last_cycle.json").read_text())
    assert last_cycle["ok"] is False
    assert last_cycle["error"] == "missing_trading_budget"
    assert not (tmp_path / "state_live" / "outage.json").exists()


def test_paper_worker_cli_stamps_deployment_root_before_price_fetch(tmp_path, monkeypatch):
    import app.paths as paths_module
    from app import live_worker

    monkeypatch.setattr(live_worker, "ROOT", tmp_path)
    monkeypatch.setattr(paths_module, "ROOT", tmp_path)
    monkeypatch.setenv("BOT_DEPLOYMENT", "paper")
    monkeypatch.setenv("BOT_STATE_ROOT", str(tmp_path))
    monkeypatch.setattr(live_worker, "is_us_equity_rth", lambda _now: True)
    monkeypatch.setattr(live_worker, "_early_rth_hourly_warmup", lambda _now: False)
    monkeypatch.setattr(
        live_worker,
        "_latest_price_details",
        lambda *_args, **_kwargs: ({}, {}, {}, "ibkr_unavailable", {}),
    )

    from app.live.config import LiveConfig, save_live_config

    state_dir = tmp_path / "state_live"
    state_dir.mkdir()
    save_live_config(state_dir / "config.json", LiveConfig(trading_budget_usd=1000.0))

    assert live_worker.main(["--mode", "broker_paper", "--broker", "memory"]) == 1
    assert configured_deployment(tmp_path) == "paper"
    assert (tmp_path / "state_live" / "outage.json").is_file()
