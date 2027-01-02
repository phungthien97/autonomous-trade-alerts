from datetime import datetime, timezone
from dataclasses import replace
import json

import pytest

from app.accounts import AccountRegistry, BotAccount
from app.audit.log import AuditLog
from app.broker import InMemoryBroker
from app.live.config import LiveConfig, SymbolParams, load_live_config, save_live_config
from app.live.modes import TradingMode
from app.live.baseline_validation import load_baseline_values, write_baseline_metadata
from app.live.queue import PendingIntent, PendingIntentStore
from app.live_worker import _early_rth_hourly_warmup, main, run_live_once
from app.paths import LivePaths
from app.risk import RiskController


def _ready(tmp_path, mode: TradingMode) -> LivePaths:
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    config = LiveConfig(
        mode=mode,
        symbols=["AAA"],
        total_cash=1000.0,
        trading_budget_usd=1000.0,
        assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
        allow_fractional_default=True,
    )
    save_live_config(paths.config_path, config)
    return paths


def _park_intent(
    paths: LivePaths,
    *,
    symbol: str = "AAA",
    side: str = "BUY",
    quantity: float = 999.0,
    bar_ts: str = "stale-bar",
) -> None:
    PendingIntentStore(paths.queue_path).enqueue(
        PendingIntent(
            symbol=symbol,
            side=side,
            bar_ts=bar_ts,
            created_at=bar_ts,
            reason=f"{side.lower()} signal",
            quantity=quantity,
            estimated_fees=1.0,
            expected_price=1.0,
        )
    )


def test_early_rth_hourly_warmup_window() -> None:
    assert _early_rth_hourly_warmup(datetime(2026, 12, 30, 14, 30, tzinfo=timezone.utc)) is True
    assert _early_rth_hourly_warmup(datetime(2026, 12, 30, 15, 44, tzinfo=timezone.utc)) is True
    assert _early_rth_hourly_warmup(datetime(2026, 12, 30, 15, 45, tzinfo=timezone.utc)) is False
    assert _early_rth_hourly_warmup(datetime(2026, 12, 30, 13, 30, tzinfo=timezone.utc)) is False
    assert _early_rth_hourly_warmup(datetime(2026, 9, 26, 14, 35, tzinfo=timezone.utc)) is False


def _prepare_cli_worker_root(tmp_path, monkeypatch, *, account_id: str = "DUR235447") -> None:
    import app.paths as paths_module
    from app import live_worker

    monkeypatch.setattr(live_worker, "ROOT", tmp_path)
    monkeypatch.setattr(paths_module, "ROOT", tmp_path)
    monkeypatch.setenv("BOT_DEPLOYMENT", "paper")
    monkeypatch.setenv("BOT_STATE_ROOT", str(tmp_path))
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        account_id: BotAccount(account_id, "Test", 1000.0, "automatic", "ready")
    })
    live_dir = tmp_path / "accounts" / account_id / "live"
    live_dir.mkdir(parents=True)
    save_live_config(
        live_dir / "config.json",
        LiveConfig(symbols=["AAA"], trading_budget_usd=1000.0),
    )


def _run_no_price_cli(tmp_path, monkeypatch, *, rth: bool) -> int:
    from app import live_worker

    account_id = "DUR235447"
    _prepare_cli_worker_root(tmp_path, monkeypatch, account_id=account_id)
    monkeypatch.setattr(live_worker, "is_us_equity_rth", lambda _now: rth)
    monkeypatch.setattr(live_worker, "_early_rth_hourly_warmup", lambda _now: False)
    monkeypatch.setattr(
        live_worker,
        "_latest_price_details",
        lambda *_args, **_kwargs: ({}, {}, {}, "ibkr_unavailable", {}),
    )
    return live_worker.main([
        "--mode", "broker_paper", "--broker", "memory", "--account-id", account_id
    ])


def test_non_rth_no_prices_is_successful_expected_skip(tmp_path, monkeypatch) -> None:
    assert _run_no_price_cli(tmp_path, monkeypatch, rth=False) == 0

    live_dir = tmp_path / "accounts" / "DUR235447" / "live"
    last_cycle = json.loads((live_dir / "last_cycle.json").read_text(encoding="utf-8"))
    assert last_cycle["ok"] is True
    assert last_cycle["error"] is None
    assert last_cycle["skipped"] == "expected_non_rth_data_unavailable"
    assert last_cycle["price_source"] == "ibkr_unavailable"
    outage = json.loads((live_dir / "outage.json").read_text(encoding="utf-8"))
    assert outage["outage_class"] == "expected_non_rth_data_unavailable"


def test_rth_no_prices_remains_a_failing_worker_cycle(tmp_path, monkeypatch) -> None:
    assert _run_no_price_cli(tmp_path, monkeypatch, rth=True) == 1

    live_dir = tmp_path / "accounts" / "DUR235447" / "live"
    last_cycle = json.loads((live_dir / "last_cycle.json").read_text(encoding="utf-8"))
    assert last_cycle["ok"] is False
    assert last_cycle["error"] == "no_prices"
    assert last_cycle["price_source"] == "ibkr_unavailable"


def test_buy_then_sell_memory(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    paths = _ready(tmp_path, TradingMode.live)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 9, 23, 18, 0, tzinfo=timezone.utc)
    run_live_once(paths, broker, risk, audit, t1, {"AAA": 100.0}, {"AAA": "2026-09-23T13:00:00+00:00"})
    run_live_once(paths, broker, risk, audit, t2, {"AAA": 102.0}, {"AAA": "2026-09-23T14:00:00+00:00"})
    assert broker.get_positions().get("AAA", 0) > 0

    # The persisted share counts include the completed BUY. Their checkpoint
    # must therefore be at or after the fill audit timestamp, so the next
    # cycle does not add that same fill to the saved position a second time.
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["assets"]["AAA"]["first_entry_filled_at"]
    assert state["assets"]["AAA"]["first_entry_order_id"]
    fills = [row for row in audit.read_all() if row.get("event_type") == "fill"]
    assert fills
    last_fill_at = datetime.fromisoformat(fills[-1]["ts"])
    checkpoint_at = datetime.fromisoformat(state["positions_synced_at_utc"])
    assert checkpoint_at >= last_fill_at

    t3 = datetime(2026, 9, 23, 18, 0, tzinfo=timezone.utc)
    result = run_live_once(paths, broker, risk, audit, t3, {"AAA": 99.0}, {"AAA": "2026-09-23T17:00:00+00:00"})
    assert result.get("position_drift") is None
    assert risk.trading_enabled is True
    assert broker.get_positions().get("AAA", 0) == 0


def test_baseline_value_snapshot_is_not_backdated_to_cycle_start(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    paths = _ready(tmp_path, TradingMode.live)
    write_baseline_metadata(
        paths.baseline_validation_path,
        start_at_utc=datetime(2026, 9, 23, 13, 0, tzinfo=timezone.utc),
        initial_capital_usd=1000.0,
        symbols=["AAA"],
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)
    run_live_once(paths, broker, risk, audit, t1, {"AAA": 100.0}, {"AAA": "2026-09-23T13:00:00+00:00"})
    run_live_once(paths, broker, risk, audit, t2, {"AAA": 102.0}, {"AAA": "2026-09-23T14:00:00+00:00"})

    rows = load_baseline_values(paths.baseline_value_path)
    assert rows
    assert any(row.get("event_type") == "fill" for row in audit.read_all())
    snapshot_at = datetime.fromisoformat(str(rows[-1]["at_utc"]))
    assert snapshot_at > t2


def test_baseline_valuation_prefers_confirmed_minute_marks(tmp_path, monkeypatch) -> None:
    import app.live_worker as live_worker

    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    paths = _ready(tmp_path, TradingMode.live)
    write_baseline_metadata(
        paths.baseline_validation_path,
        start_at_utc=datetime(2026, 9, 23, 13, 0, tzinfo=timezone.utc),
        initial_capital_usd=1000.0,
        symbols=["AAA"],
    )

    def fake_minute_snapshot(*_args, **_kwargs):
        return (
            {"AAA": 105.0},
            {"AAA": "ibkr_confirmed_minute_trade_close"},
            {"AAA": "2026-09-23T14:59:00+00:00"},
            {
                "source": "ibkr_confirmed_minute_trade_close",
                "symbols": {"AAA": {"bar_end_at": "2026-09-23T15:00:00+00:00"}},
            },
        )

    monkeypatch.setattr(live_worker, "broker_target_price_snapshot_details", fake_minute_snapshot)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)
    run_live_once(paths, broker, risk, audit, t1, {"AAA": 100.0}, {"AAA": "2026-09-23T13:00:00+00:00"})
    run_live_once(paths, broker, risk, audit, t2, {"AAA": 102.0}, {"AAA": "2026-09-23T14:00:00+00:00"})

    quantity = float(broker.get_positions().get("AAA", 0.0) or 0.0)
    assert quantity > 0
    rows = load_baseline_values(paths.baseline_value_path)
    assert rows[-1]["position_value_usd"] == pytest.approx(quantity * 105.0)
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["invested_usd"] == pytest.approx(quantity * 102.0)


@pytest.mark.parametrize(("stock_source", "expected"), [("automatic", "Automatic"), ("manual", "Manual")])
def test_worker_fill_source_uses_state_root_account_registry(tmp_path, monkeypatch, stock_source, expected) -> None:
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    account_id = "DUR235447"
    paths = LivePaths(project_root=tmp_path, account_id=account_id)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.live,
            symbols=["AAA"],
            total_cash=1000.0,
            trading_budget_usd=1000.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
            allow_fractional_default=True,
        ),
    )
    AccountRegistry(paths.registry_path).save({
        account_id: BotAccount(account_id, "Test", 1000.0, stock_source, "ready")
    })
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)
    run_live_once(paths, broker, risk, audit, t1, {"AAA": 100.0}, {"AAA": "2026-09-23T13:00:00+00:00"})
    run_live_once(paths, broker, risk, audit, t2, {"AAA": 102.0}, {"AAA": "2026-09-23T14:00:00+00:00"})

    fills = [row for row in audit.read_all() if row.get("event_type") == "fill"]
    assert fills
    assert fills[-1]["payload"]["source"] == expected


@pytest.mark.parametrize("use_account_cash", [True, False])
def test_missing_explicit_budget_fails_closed_in_broker_mode(tmp_path, use_account_cash) -> None:
    paths = _ready(tmp_path, TradingMode.broker_paper)
    config = load_live_config(paths.config_path)
    config.trading_budget_usd = None
    config.use_account_cash = use_account_cash
    save_live_config(paths.config_path, config)
    broker = InMemoryBroker(5000.0, last_prices={"AAA": 100.0})

    result = run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "2026-09-23T14:00:00+00:00"},
    )

    assert result["skipped"] == "missing_trading_budget"
    assert result["trading_enabled"] is False
    assert broker.get_positions() == {}
    assert load_live_config(paths.config_path).trading_budget_usd is None


def test_explicit_zero_budget_is_not_replaced_by_total_cash_and_full_exits(tmp_path) -> None:
    paths = _ready(tmp_path, TradingMode.broker_paper)
    config = load_live_config(paths.config_path)
    config.total_cash = 1000.0
    config.trading_budget_usd = 0.0
    save_live_config(paths.config_path, config)
    paths.state_path.write_text(
        json.dumps({
            "assets": {
                "AAA": {
                    "cash": 0.0,
                    "shares": 10.0,
                    "peak": 100.0,
                    "trough": None,
                    "last_price": 100.0,
                    "first_entry_filled_at": "2026-09-23T13:30:00+00:00",
                    "first_entry_order_id": "entry-1",
                }
            }
        }),
        encoding="utf-8",
    )
    broker = InMemoryBroker(0.0, positions={"AAA": 10.0}, last_prices={"AAA": 100.0})

    result = run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 16, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "2026-09-23T15:00:00+00:00"},
    )

    assert broker.get_positions().get("AAA", 0.0) == 0.0
    assert "AAA:filled" in result["actions"]
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    target_set = state["allocation_target_set"]
    assert target_set["budget_usd"] == 0.0
    assert target_set["target_shares"]["AAA"] == 0
    assert state["assets"]["AAA"]["base_target_shares"] == 0


def test_stale_queued_buy_expires_without_execution_or_bookkeeping(tmp_path) -> None:
    paths = _ready(tmp_path, TradingMode.broker_paper)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    _park_intent(paths, quantity=999.0)

    result = run_live_once(
        paths,
        broker,
        risk,
        audit,
        datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "2026-09-23T14:00:00+00:00"},
    )

    assert "queue:AAA:expired" in result["actions"]
    assert broker.get_positions() == {}
    assert PendingIntentStore(paths.queue_path).list_pending() == []
    assert result.get("position_drift") is None
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = state["assets"]["AAA"]
    assert row["shares"] == 0.0
    assert row["first_entry_filled_at"] is None
    assert row["first_entry_order_id"] is None
    assert int(state.get("orders_today") or 0) == 0
    dropped = next(row for row in audit.read_all() if row["event_type"] == "queue_dropped")
    assert dropped["payload"]["reason"] == "stale_outside_rth_intent"


def test_stale_queued_removed_symbol_cannot_create_unmanaged_position(tmp_path) -> None:
    paths = _ready(tmp_path, TradingMode.broker_paper)
    config = LiveConfig(
        mode=TradingMode.broker_paper,
        symbols=["BBB"],
        total_cash=1000.0,
        trading_budget_usd=1000.0,
        assets=[SymbolParams("BBB", buy_rise_pct=1.0, sell_drop_pct=2.0)],
        allow_fractional_default=True,
    )
    save_live_config(paths.config_path, config)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0, "BBB": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    _park_intent(paths, symbol="AAA", quantity=2.0)

    result = run_live_once(
        paths,
        broker,
        risk,
        audit,
        datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc),
        {"BBB": 100.0},
        {"BBB": "2026-09-23T14:00:00+00:00"},
    )

    assert "queue:AAA:expired" in result["actions"]
    assert broker.get_positions().get("AAA", 0.0) == 0.0
    assert result.get("position_drift") is None
    assert result.get("skipped") != "unexplained_position_drift"
    assert risk.trading_enabled is True


def test_expired_queue_does_not_block_fresh_recalculated_order(tmp_path) -> None:
    paths = _ready(tmp_path, TradingMode.broker_paper)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    run_live_once(
        paths,
        broker,
        risk,
        audit,
        datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "2026-09-23T13:00:00+00:00"},
    )
    _park_intent(paths, quantity=999.0, bar_ts="2026-09-23T14:00:00+00:00")

    result = run_live_once(
        paths,
        broker,
        risk,
        audit,
        datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc),
        {"AAA": 102.0},
        {"AAA": "2026-09-23T14:00:00+00:00"},
    )

    position = float(broker.get_positions().get("AAA", 0.0))
    assert "queue:AAA:expired" in result["actions"]
    assert "AAA:filled" in result["actions"]
    assert 0.0 < position < 999.0
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = state["assets"]["AAA"]
    assert row["first_entry_filled_at"]
    assert row["first_entry_order_id"]
    assert int(state.get("orders_today") or 0) == 1


def test_stale_queued_sell_expires_without_reducing_position(tmp_path) -> None:
    paths = _ready(tmp_path, TradingMode.broker_paper)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            total_cash=1100.0,
            trading_budget_usd=1100.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
            allow_fractional_default=True,
        ),
    )
    paths.state_path.write_text(
        json.dumps({
            "assets": {
                "AAA": {
                    "cash": 0.0,
                    "shares": 10.0,
                    "peak": 100.0,
                    "trough": None,
                    "last_price": 100.0,
                    "first_entry_filled_at": "2026-09-23T14:30:00+00:00",
                    "first_entry_order_id": "entry-1",
                }
            }
        }),
        encoding="utf-8",
    )
    broker = InMemoryBroker(0.0, positions={"AAA": 10.0}, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    _park_intent(paths, side="SELL", quantity=10.0)

    result = run_live_once(
        paths,
        broker,
        risk,
        audit,
        datetime(2026, 9, 23, 16, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "2026-09-23T15:00:00+00:00"},
    )

    assert "queue:AAA:expired" in result["actions"]
    assert broker.get_positions()["AAA"] == 10.0
    assert int(json.loads(paths.state_path.read_text(encoding="utf-8")).get("orders_today") or 0) == 0


def test_worker_persists_timestamp_for_valid_usd_cad_quote(tmp_path):
    import json

    paths = _ready(tmp_path, TradingMode.live_dry_run)
    class FxBroker(InMemoryBroker):
        def get_account_snapshot(self):
            snapshot = super().get_account_snapshot()
            return replace(
                snapshot, account_currency="CAD", usd_cad_rate=1.37,
                fx_rates={"USD": 1.37, "CAD": 1.0},
            )

    broker = FxBroker(1000.0, last_prices={"AAA": 100.0})
    now = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
    run_live_once(
        paths, broker, RiskController(paths.risk_path), AuditLog(paths.audit_log_path),
        now, {"AAA": 100.0}, {"AAA": "bar-fx"},
    )
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["usd_cad_rate"] == 1.37
    assert state["fx_rate_at_utc"] == now.isoformat()


def test_unexplained_broker_position_change_still_pauses_trading(tmp_path):
    paths = _ready(tmp_path, TradingMode.live_dry_run)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    now = datetime.now(timezone.utc)
    run_live_once(paths, broker, risk, audit, now, {"AAA": 100.0}, {"AAA": "bar-1"})

    # Simulate a position change made outside the bot after the saved snapshot.
    broker.positions["AAA"] = 2.0
    result = run_live_once(
        paths, broker, risk, audit, now, {"AAA": 100.0}, {"AAA": "bar-2"}
    )

    assert result["skipped"] == "unexplained_position_drift"
    assert result["position_drift"][0]["symbol"] == "AAA"
    assert result["position_drift"][0]["broker_shares"] == 2.0
    assert risk.trading_enabled is False


def test_open_order_keeps_saved_shares_and_checkpoint_together(tmp_path):
    class BrokerWithOpenOrders(InMemoryBroker):
        def __init__(self):
            super().__init__(1000.0, last_prices={"AAA": 100.0})
            self.open_orders = []

        def get_open_orders(self):
            return list(self.open_orders)

    paths = _ready(tmp_path, TradingMode.live_dry_run)
    broker = BrokerWithOpenOrders()
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    now = datetime.now(timezone.utc)
    run_live_once(paths, broker, risk, audit, now, {"AAA": 100.0}, {"AAA": "bar-1"})
    saved_before = json.loads(paths.state_path.read_text(encoding="utf-8"))
    broker.open_orders = [{"order_id": "pending-1"}]

    result = run_live_once(
        paths, broker, risk, audit, now, {"AAA": 100.0}, {"AAA": "bar-2"}
    )
    saved_after = json.loads(paths.state_path.read_text(encoding="utf-8"))

    assert result["skipped"] == "open_orders_pending"
    assert saved_after["positions_synced_at_utc"] == saved_before["positions_synced_at_utc"]
    assert saved_after["assets"]["AAA"]["shares"] == saved_before["assets"]["AAA"]["shares"]
    assert paths.outage_path.exists()


def test_preexisting_open_order_blocks_new_worker_decisions_before_trading(tmp_path):
    class BrokerWithOpenOrders(InMemoryBroker):
        def __init__(self):
            super().__init__(1000.0, last_prices={"AAA": 100.0})
            self.open_orders = [{"order_id": "stale-1"}]

        def get_open_orders(self):
            return list(self.open_orders)

    paths = _ready(tmp_path, TradingMode.broker_paper)
    broker = BrokerWithOpenOrders()
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    now = datetime.now(timezone.utc)

    result = run_live_once(paths, broker, risk, audit, now, {"AAA": 100.0}, {"AAA": "bar-1"})

    assert result["skipped"] == "preexisting_open_orders"
    assert result["open_order_ids"] == ["stale-1"]
    assert broker.orders == []
    assert paths.outage_path.exists()
    assert "stale-1" in paths.outage_path.read_text(encoding="utf-8")


def test_unidentifiable_open_order_row_is_treated_as_unverified(tmp_path):
    class BrokerWithMalformedOpenOrders(InMemoryBroker):
        def get_open_orders(self):
            return [{"unexpected": "row"}]

    paths = _ready(tmp_path, TradingMode.broker_paper)
    broker = BrokerWithMalformedOpenOrders(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    now = datetime.now(timezone.utc)

    result = run_live_once(paths, broker, risk, audit, now, {"AAA": 100.0}, {"AAA": "bar-1"})

    assert result["skipped"] == "preexisting_open_orders"
    assert result["open_order_ids"] is None
    assert broker.orders == []
    assert paths.outage_path.exists()
    assert "Could not verify broker open orders" in paths.outage_path.read_text(encoding="utf-8")


def test_live_cli_requires_confirm(monkeypatch) -> None:
    monkeypatch.delenv("LIVE_TRADING_CONFIRM", raising=False)
    try:
        main(["--mode", "live", "--broker", "memory"])
        raised = False
    except SystemExit as exc:
        raised = exc.code == 1
    assert raised is True


def test_dry_run_cli_does_not_submit(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    # main uses LivePaths() repo root, not chdir. Call run via mocked path by invoking main's refusal path only.
    from app.live.executor import execute_intent
    from app.live.idempotency import IdempotencyStore
    from app.live.planner import OrderIntent
    from app.live.queue import PendingIntentStore
    from app.live.modes import TradingMode

    broker = InMemoryBroker(1000.0, last_prices={"AAA": 10.0})
    execute_intent(
        OrderIntent("AAA", "BUY", 1, 0.1, "b", "r"),
        broker,
        IdempotencyStore(tmp_path / "i.json"),
        AuditLog(tmp_path / "a.jsonl"),
        TradingMode.live_dry_run,
        True,
        PendingIntentStore(tmp_path / "q.json"),
    )
    assert broker.get_positions() == {}
    assert "place" not in capsys.readouterr().out


def test_first_entry_trailing_sell_waits_for_post_entry_bar_then_can_sell(tmp_path) -> None:
    paths = _ready(tmp_path, TradingMode.broker_paper)
    paths.state_path.write_text(
        json.dumps({
            "assets": {
                "AAA": {
                    "cash": 0.0,
                    "shares": 10.0,
                    "peak": 100.0,
                    "trough": None,
                    "last_price": 100.0,
                    "first_entry_filled_at": "2026-09-23T14:30:00+00:00",
                    "first_entry_order_id": "entry-1",
                }
            }
        }),
        encoding="utf-8",
    )
    broker = InMemoryBroker(0.0, positions={"AAA": 10.0}, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)

    overlapping = run_live_once(
        paths,
        broker,
        risk,
        audit,
        datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc),
        {"AAA": 97.0},
        {"AAA": "2026-09-23T14:00:00+00:00"},
    )
    overlapping_decision = next(row for row in overlapping["decisions"] if row["symbol"] == "AAA")
    assert overlapping_decision["signal"] is None
    assert overlapping_decision["signal_reason"] == "First-entry trailing sell waits for a completed post-entry bar"
    assert broker.get_positions()["AAA"] == 10.0

    post_entry = run_live_once(
        paths,
        broker,
        risk,
        audit,
        datetime(2026, 9, 23, 16, 0, tzinfo=timezone.utc),
        {"AAA": 97.0},
        {"AAA": "2026-09-23T15:00:00+00:00"},
    )
    post_entry_decision = next(row for row in post_entry["decisions"] if row["symbol"] == "AAA")
    assert post_entry_decision["signal"] == "SELL"
    assert broker.get_positions().get("AAA", 0.0) == 0.0


def test_worker_first_entry_uses_broker_fill_timestamp(tmp_path) -> None:
    class TimestampedBroker(InMemoryBroker):
        def place_market_order(self, symbol: str, side: str, quantity: float):
            result = super().place_market_order(symbol, side, quantity)
            if side == "BUY":
                result.filled_at = "2026-09-23T14:05:00+00:00"
            return result

    paths = _ready(tmp_path, TradingMode.broker_paper)
    broker = TimestampedBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    run_live_once(
        paths, broker, risk, audit,
        datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        {"AAA": 100.0}, {"AAA": "2026-09-23T13:00:00+00:00"},
    )
    run_live_once(
        paths, broker, risk, audit,
        datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc),
        {"AAA": 102.0}, {"AAA": "2026-09-23T14:00:00+00:00"},
    )

    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = state["assets"]["AAA"]
    assert broker.get_positions()["AAA"] > 0
    assert row["first_entry_filled_at"] == "2026-09-23T14:05:00+00:00"
    assert row["peak"] == 102.0
