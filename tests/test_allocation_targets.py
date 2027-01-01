from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.broker import InMemoryBroker
from app.live.allocation_targets import (
    TargetGenerationError,
    ensure_allocation_target_set,
)
from app.live.budget import plan_rebalance_to_equal
from app.live.config import LiveConfig, SymbolParams, save_live_config
from app.live.control import approve_allocation_target_drift, execute_rebalance_to_equal
from app.paths import LivePaths
from tests.allocation_fixtures import seed_fixed_target_set


def test_target_generation_is_atomic_when_any_active_price_is_missing() -> None:
    raw = {
        "assets": {
            "AAA": {"base_target_shares": 7, "rebalance_signature": {"old": True}},
            "BBB": {"base_target_shares": 8, "rebalance_signature": {"old": True}},
        }
    }

    with pytest.raises(TargetGenerationError, match="BBB"):
        ensure_allocation_target_set(
            raw,
            configured_symbols=["AAA", "BBB"],
            active_symbols=["AAA", "BBB"],
            positions={},
            prices={"AAA": 100.0},
            budget_usd=1000.0,
            source="test",
        )

    assert "allocation_target_set" not in raw
    assert raw["assets"]["AAA"]["base_target_shares"] == 7
    assert raw["assets"]["BBB"]["base_target_shares"] == 8

    target_set, changed = ensure_allocation_target_set(
        raw,
        configured_symbols=["AAA", "BBB"],
        active_symbols=["AAA", "BBB"],
        positions={},
        prices={"AAA": 100.0, "BBB": 200.0},
        budget_usd=1000.0,
        source="test",
    )

    assert changed
    assert target_set["target_shares"]["AAA"] > 0
    assert target_set["target_shares"]["BBB"] > 0
    for symbol in ("AAA", "BBB"):
        row = raw["assets"][symbol]
        assert row["base_target_shares"] == target_set["target_shares"][symbol]
        assert row["target_set_id"] == target_set["target_set_id"]
        assert row["rebalance_signature"] == target_set["allocation_signature"]


def test_zero_budget_targets_zero_and_full_exit_even_without_buy_reference_prices() -> None:
    raw: dict = {"assets": {}}

    target_set, changed = ensure_allocation_target_set(
        raw,
        configured_symbols=["AAA"],
        active_symbols=["AAA"],
        positions={"AAA": 5.0},
        prices={},
        budget_usd=0.0,
        source="test",
    )

    assert changed
    assert target_set["budget_usd"] == 0.0
    assert target_set["target_shares"]["AAA"] == 0
    assert raw["assets"]["AAA"]["base_target_shares"] == 0
    assert raw["assets"]["AAA"]["required_sell_qty"] == 5.0


def test_target_set_does_not_retarget_when_prices_move() -> None:
    raw: dict = {"assets": {}}
    first, changed = ensure_allocation_target_set(
        raw,
        configured_symbols=["AAA"],
        active_symbols=["AAA"],
        positions={},
        prices={"AAA": 100.0},
        budget_usd=1000.0,
        source="test",
        created_at="2026-01-01T00:00:00+00:00",
    )
    assert changed
    first_target = first["target_shares"]["AAA"]

    second, changed_again = ensure_allocation_target_set(
        raw,
        configured_symbols=["AAA"],
        active_symbols=["AAA"],
        positions={},
        prices={"AAA": 50.0},
        budget_usd=1000.0,
        source="test",
        created_at="2026-01-01T01:00:00+00:00",
    )

    assert not changed_again
    assert second["target_set_id"] == first["target_set_id"]
    assert second["target_shares"]["AAA"] == first_target
    assert second["symbols"]["AAA"]["reference_price"] == 100.0

    replacement, replaced = ensure_allocation_target_set(
        raw,
        configured_symbols=["AAA"],
        active_symbols=["AAA"],
        positions={},
        prices={"AAA": 50.0},
        budget_usd=1200.0,
        source="test",
    )
    assert replaced
    assert replacement["target_set_id"] != first["target_set_id"]


def test_fixed_share_plan_uses_share_gap_not_dollar_deficit() -> None:
    plan = plan_rebalance_to_equal(
        ["AAA"],
        {"AAA": 5.0},
        {"AAA": 18.0},
        budget_usd=100.0,
        spendable_usd=1000.0,
        bounce_ok={"AAA": True},
        target_shares={"AAA": 10},
    )

    assert len(plan.buys) == 1
    assert plan.buys[0].shares == 5
    assert plan.buys[0].target_shares == 10


def test_fixed_share_plan_sells_exactly_to_target() -> None:
    plan = plan_rebalance_to_equal(
        ["AAA"],
        {"AAA": 12.0},
        {"AAA": 18.0},
        budget_usd=100.0,
        spendable_usd=0.0,
        bounce_ok={"AAA": True},
        target_shares={"AAA": 9},
    )

    assert len(plan.sells) == 1
    assert plan.sells[0].shares == 3
    assert plan.sells[0].target_shares == 9


def test_hard_budget_drift_blocks_and_bounded_approval_allows(tmp_path) -> None:
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            symbols=["AAA"],
            assets=[SymbolParams("AAA", buy_rise_pct=0.0, sell_drop_pct=50.0)],
            trading_enabled=True,
            trading_budget_usd=1000.0,
            allow_fractional_default=False,
        ),
    )
    state = seed_fixed_target_set(
        {"assets": {"AAA": {"shares": 1.0, "cash": 0.0}}},
        symbols=["AAA"],
        budget_usd=1000.0,
        target_shares={"AAA": 4},
    )
    paths.state_path.write_text(json.dumps(state), encoding="utf-8")
    broker = InMemoryBroker(
        1000.0,
        positions={"AAA": 1.0},
        last_prices={"AAA": 300.0},
        fractional=False,
    )
    now = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)

    blocked = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=1000.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=now,
        allocation_id="drift-test",
    )

    assert blocked["skipped"]
    assert blocked["skipped"][0]["reason"] == "hard_budget_drift"
    assert not broker.orders
    approval = approve_allocation_target_drift(paths)
    assert approval["drift_status"] == "approved_over_budget"

    approved = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=1000.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=now,
        allocation_id="drift-test",
    )

    assert approved["orders"]
    assert approved["orders"][0]["side"] == "BUY"
    assert approved["orders"][0]["shares"] == 3


def test_worker_retries_target_generation_atomically_after_missing_price(tmp_path) -> None:
    from app.audit.log import AuditLog
    from app.live.modes import TradingMode
    from app.live_worker import run_live_once
    from app.risk import RiskController

    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA", "BBB"],
            assets=[SymbolParams("AAA"), SymbolParams("BBB")],
            trading_budget_usd=1000.0,
            total_cash=1000.0,
            trading_enabled=True,
        ),
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0}, fractional=False)
    when = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)

    run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        when,
        {"AAA": 100.0},
        {"AAA": "bar-1"},
    )
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert "allocation_target_set" not in state
    assert "allocation_signature" not in state

    broker.last_prices["BBB"] = 200.0
    run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        when,
        {"AAA": 100.0, "BBB": 200.0},
        {"AAA": "bar-2", "BBB": "bar-2"},
    )
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    target_set = state.get("allocation_target_set")
    assert isinstance(target_set, dict)
    assert state["allocation_signature"] == target_set["allocation_signature"]
    assert state["assets"]["AAA"]["target_set_id"] == target_set["target_set_id"]
    assert state["assets"]["BBB"]["target_set_id"] == target_set["target_set_id"]


def test_drift_approval_does_not_cover_a_worse_estimate() -> None:
    from app.live.allocation_targets import target_drift_approved

    target_set = {
        "budget_drift_approval": {"approved_estimated_cost_usd": 1100.0},
    }
    assert target_drift_approved(target_set, {"estimated_cost_usd": 1100.0})
    assert not target_drift_approved(target_set, {"estimated_cost_usd": 1100.02})


def test_flat_buy_pool_reserves_fixed_share_topups_not_dollar_gap() -> None:
    from app.live.budget import reserve_underweight_longs_usd

    reserved = reserve_underweight_longs_usd(
        1000.0,
        symbols=["AAA", "BBB"],
        positions={"AAA": 5.0, "BBB": 0.0},
        prices={"AAA": 100.0, "BBB": 100.0},
        target_shares={"AAA": 8, "BBB": 8},
    )

    assert reserved > 300.0
    assert reserved < 310.0


def test_broker_target_price_snapshot_rejects_unsequenced_quotes() -> None:
    from app.live.allocation_targets import broker_target_price_snapshot

    class QuoteOnlyBroker:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def get_last_price(self, symbol: str, *, timeout_sec: float = 3.0):
            self.calls.append(symbol)
            return {"AAA": 101.0, "BBB": 202.0}.get(symbol)

    broker = QuoteOnlyBroker()
    with pytest.raises(TargetGenerationError, match="confirmed minute-bar"):
        broker_target_price_snapshot(broker, ["AAA", "BBB"])
    assert broker.calls == []


def test_worker_waits_for_regular_hours_before_generating_targets(tmp_path) -> None:
    from app.audit.log import AuditLog
    from app.live.modes import TradingMode
    from app.live_worker import run_live_once
    from app.risk import RiskController

    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            assets=[SymbolParams("AAA")],
            trading_budget_usd=1000.0,
            total_cash=1000.0,
            trading_enabled=True,
        ),
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0}, fractional=False)

    run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 22, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "after-hours"},
    )
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert "allocation_target_set" not in state
    assert "regular market hours" in state["allocation_target_error"]

    run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 24, 14, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "rth"},
    )
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert isinstance(state.get("allocation_target_set"), dict)
    assert "allocation_target_error" not in state


def test_broker_target_price_snapshot_falls_back_to_common_intraday_bar() -> None:
    from app.live.allocation_targets import broker_target_price_snapshot

    bar_ts = (datetime.now(timezone.utc) - timedelta(seconds=90)).replace(microsecond=0).isoformat()

    class HistoricalOnlyBroker:
        def get_last_price(self, symbol: str, *, timeout_sec: float = 3.0):
            return None

        def latest_intraday_closes(self, symbols, use_rth=True):
            return (
                {symbol: 100.0 + index for index, symbol in enumerate(symbols)},
                {symbol: bar_ts for symbol in symbols},
                {},
            )

    prices = broker_target_price_snapshot(HistoricalOnlyBroker(), ["AAA", "BBB"])
    assert prices == {"AAA": 100.0, "BBB": 101.0}


def test_broker_target_price_snapshot_details_preserves_intraday_provenance() -> None:
    from app.live.allocation_targets import broker_target_price_snapshot_details

    bar_ts = (datetime.now(timezone.utc) - timedelta(seconds=90)).replace(microsecond=0).isoformat()

    class HistoricalOnlyBroker:
        def get_last_price(self, symbol: str, *, timeout_sec: float = 3.0):
            return None

        def latest_intraday_closes(self, symbols, use_rth=True):
            return (
                {symbol: 100.0 for symbol in symbols},
                {symbol: bar_ts for symbol in symbols},
                {},
            )

    prices, sources, bars, snapshot_meta = broker_target_price_snapshot_details(
        HistoricalOnlyBroker(), ["AAA"]
    )
    assert prices == {"AAA": 100.0}
    assert sources == {"AAA": "ibkr_confirmed_minute_trade_close"}
    assert bars == {"AAA": bar_ts}
    assert snapshot_meta["confirmation_method"] == "later_bar_present"
    assert snapshot_meta["symbols"]["AAA"]["bar_complete"] is True


def test_confirmed_minute_snapshot_rejects_mismatched_symbol_timestamps() -> None:
    from app.live.allocation_targets import broker_target_price_snapshot_details

    aaa_bar = (datetime.now(timezone.utc) - timedelta(seconds=90)).replace(microsecond=0).isoformat()
    bbb_bar = (datetime.now(timezone.utc) - timedelta(seconds=150)).replace(microsecond=0).isoformat()

    class MismatchedHistoricalBroker:
        def latest_intraday_closes(self, symbols, use_rth=True, max_age=None):
            bars = {"AAA": aaa_bar, "BBB": bbb_bar}
            return (
                {"AAA": 100.0, "BBB": 200.0},
                {symbol: bars[symbol] for symbol in symbols},
                {},
            )

    with pytest.raises(TargetGenerationError, match="confirmed minute-bar"):
        broker_target_price_snapshot_details(MismatchedHistoricalBroker(), ["AAA", "BBB"])


def test_confirmed_minute_snapshot_rejects_stale_common_timestamp() -> None:
    from app.live.allocation_targets import broker_target_price_snapshot_details

    stale_bar = (datetime.now(timezone.utc) - timedelta(hours=2)).replace(microsecond=0).isoformat()

    class StaleHistoricalBroker:
        def latest_intraday_closes(self, symbols, use_rth=True, max_age=None):
            return (
                {symbol: 100.0 for symbol in symbols},
                {symbol: stale_bar for symbol in symbols},
                {},
            )

    with pytest.raises(TargetGenerationError, match="confirmed minute-bar"):
        broker_target_price_snapshot_details(StaleHistoricalBroker(), ["AAA"])


def test_allocation_price_policy_is_delayed_only_for_paper() -> None:
    from app.live.allocation_targets import allocation_price_policy

    paper_policy, paper_age = allocation_price_policy("broker_paper")
    live_policy, live_age = allocation_price_policy("live")
    assert paper_policy == "paper_delayed_accepted"
    assert paper_age >= timedelta(minutes=30)
    assert live_policy == "strict_realtime"
    assert live_age <= timedelta(minutes=5)


def test_confirmed_minute_snapshot_enforces_mode_specific_freshness() -> None:
    from app.live.allocation_targets import broker_target_price_snapshot_details

    delayed_bar = (datetime.now(timezone.utc) - timedelta(minutes=16)).replace(microsecond=0).isoformat()

    class DelayedHistoricalBroker:
        def latest_intraday_closes(self, symbols, use_rth=True, max_age=None):
            return (
                {symbol: 100.0 for symbol in symbols},
                {symbol: delayed_bar for symbol in symbols},
                {},
            )

    broker = DelayedHistoricalBroker()
    with pytest.raises(TargetGenerationError):
        broker_target_price_snapshot_details(
            broker, ["AAA"], max_age=timedelta(minutes=5), delay_policy="strict_realtime"
        )
    prices, _sources, _bars, meta = broker_target_price_snapshot_details(
        broker, ["AAA"], max_age=timedelta(minutes=30), delay_policy="paper_delayed_accepted"
    )
    assert prices == {"AAA": 100.0}
    assert meta["data_delay_class"] == "delayed_accepted"
