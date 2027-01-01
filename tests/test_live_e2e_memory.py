from datetime import datetime, timezone
import json

from app.audit import AuditLog
from app.broker import InMemoryBroker
from app.live.config import LiveConfig, SymbolParams, save_live_config
from app.live.modes import TradingMode
from app.live_worker import run_live_once
from app.paths import LivePaths
from app.risk import RiskController


def test_memory_buy_sell_idempotent(tmp_path) -> None:
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            total_cash=1000.0,
            trading_budget_usd=1000.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
        ),
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 9, 23, 18, 0, tzinfo=timezone.utc)
    run_live_once(paths, broker, risk, audit, t1, {"AAA": 100.0}, {"AAA": "2026-09-23T13:00:00+00:00"})
    run_live_once(paths, broker, risk, audit, t2, {"AAA": 102.0}, {"AAA": "2026-09-23T14:00:00+00:00"})
    assert broker.get_positions().get("AAA", 0) > 0
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    state["positions_synced_at_utc"] = datetime.now(timezone.utc).isoformat()
    paths.state_path.write_text(json.dumps(state), encoding="utf-8")
    run_live_once(paths, broker, risk, audit, t3, {"AAA": 99.0}, {"AAA": "2026-09-23T17:00:00+00:00"})
    # Flat after selling below the 102 buy. Cash is the round-trip proceeds, not the starting 1000.
    assert broker.get_positions().get("AAA", 0) == 0
    cash = broker.get_account_snapshot().cash_usd
    assert 900 < cash < 1000
    assert risk.trading_enabled is True
    final_state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert final_state["cash_native"] == final_state["cash_usd"]
    assert final_state["available_funds_native"] == final_state["available_funds_usd"]
    assert final_state["spendable_native"] == final_state["cash_native"]
    assert final_state["broker_equity_native"] == final_state["broker_equity_usd"]
    assert "cash_usd" in final_state["currency_field_semantics"]["legacy_usd_suffixed_native_fields"]
    assert "trading_budget_usd" in final_state["currency_field_semantics"]["usd_amount_fields"]
    events = [row["event_type"] for row in audit.read_all()]
    assert "fill" in events or "order_submitted" in events
    cash_after = broker.get_account_snapshot().cash_usd
    run_live_once(paths, broker, risk, audit, t3, {"AAA": 99.0}, {"AAA": "2026-09-23T17:00:00+00:00"})
    assert broker.get_account_snapshot().cash_usd == cash_after
    run_live_once(paths, broker, risk, audit, t2, {"AAA": 102.0}, {"AAA": "2026-09-23T14:00:00+00:00"})
    assert broker.get_account_snapshot().cash_usd == cash_after


def test_signal_and_order_audit_record_distinct_hourly_and_allocation_provenance(tmp_path) -> None:
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            total_cash=1000.0,
            trading_budget_usd=1000.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
        ),
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)
    run_live_once(paths, broker, risk, audit, t1, {"AAA": 100.0}, {"AAA": "hour-1"})
    hourly_meta = {
        "AAA": {
            "price_source": "ibkr_confirmed_hourly_trade_close",
            "bar_start_at": "hour-2",
            "bar_end_at": "hour-2-end",
            "captured_at_utc": t2.isoformat(),
            "confirmation_method": "later_bar_present",
            "age_after_bar_end_seconds": 60.0,
            "bar_complete": True,
            "data_delay_class": "realtime_like",
        }
    }
    run_live_once(
        paths, broker, risk, audit, t2, {"AAA": 102.0}, {"AAA": "hour-2"},
        price_meta_by_symbol=hourly_meta,
    )

    decision = next(
        row for row in audit.read_all()
        if row["event_type"] == "signal_decision" and row["payload"].get("side") == "BUY"
    )
    payload = decision["payload"]
    assert payload["bar_complete"] is True
    assert payload["price_source"] == "ibkr_confirmed_hourly_trade_close"
    assert payload["price_confirmation"] == "later_bar_present"
    assert payload["order_reference_source"] == "broker_price_book"

    fill = next(row for row in audit.read_all() if row["event_type"] == "fill")
    assert fill["payload"]["price_source"] == "broker_price_book"
    assert fill["payload"]["price_data_delay_class"] == "controlled_test_or_memory"


def test_zero_quantity_buy_signal_is_audited(tmp_path) -> None:
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            total_cash=100.0,
            trading_budget_usd=100.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
        ),
    )
    broker = InMemoryBroker(100.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)
    run_live_once(paths, broker, risk, audit, t1, {"AAA": 100.0}, {"AAA": "hour-1"})
    run_live_once(paths, broker, risk, audit, t2, {"AAA": 102.0}, {"AAA": "hour-2"})

    decision = next(
        row for row in audit.read_all()
        if row["event_type"] == "signal_decision" and row["payload"].get("side") == "BUY"
    )
    assert decision["payload"]["quantity"] is None
    assert decision["payload"]["plan"] == "can't afford 1 share"
    assert not any(row["event_type"] == "fill" for row in audit.read_all())
    assert broker.get_positions().get("AAA", 0) == 0
