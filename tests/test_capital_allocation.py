from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.account_snapshot import AccountSnapshot
from app.audit.log import AuditLog
from app.broker import InMemoryBroker
from app.live.capital_plan import (
    COMPLETED,
    DEFERRED,
    PARTIAL,
    PENDING,
    RUNNING,
    load_capital_plan,
    recover_interrupted_capital_plan,
)
from app.live.config import LiveConfig, SymbolParams, load_live_config, save_live_config
from app.live.control import execute_scheduled_allocation, retry_deferred_allocation, schedule_allocation
from app.live.modes import TradingMode
from app.live.capital_plan import save_capital_plan
from app.live_worker import run_live_once
from app.paths import LivePaths
from app.paths import PickerPaths
from app.picker.active import ActiveSelection, ActiveSymbol, save_active
from app.risk import RiskController


def _paths(tmp_path) -> LivePaths:
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            symbols=["AAA"], assets=[SymbolParams("AAA")], trading_enabled=True,
            trading_budget_usd=1000.0,
        ),
    )
    return paths


def test_schedule_allocation_persists_cad_and_rejects_other_currency(tmp_path) -> None:
    paths = _paths(tmp_path)

    saved = schedule_allocation(paths, amount=600_000, currency="cad")

    assert saved["currency"] == "CAD"
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None
    assert plan.amount == 600_000
    assert plan.currency == "CAD"
    assert plan.status == PENDING
    with pytest.raises(ValueError, match="CAD or USD"):
        schedule_allocation(paths, amount=1, currency="EUR")


def test_scheduled_allocation_uses_fresh_cad_fx_and_completes(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=140.0, currency="CAD")

    class CadBroker:
        def get_account_snapshot(self) -> AccountSnapshot:
            return AccountSnapshot(
                cash_usd=140.0,
                buying_power_usd=140.0,
                equity_usd=140.0,
                available_funds_usd=140.0,
                gross_position_value_usd=0.0,
                account_currency="CAD",
                fx_rates={"USD": 1.4, "CAD": 1.0, "BASE": 1.0},
            )

    received: dict[str, object] = {}

    def fake_rebalance(broker, **kwargs):
        received.update(kwargs)
        return {"orders": [], "skipped": [], "executed": True}

    monkeypatch.setattr("app.live.control.execute_rebalance_to_equal", fake_rebalance)
    result = execute_scheduled_allocation(
        CadBroker(), paths=paths, now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    )

    assert result is not None
    assert result["status"] == COMPLETED
    assert received["budget_usd"] == pytest.approx(100.0)
    assert received["symbols"] == ["AAA"]
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None and plan.status == COMPLETED


def test_scheduled_allocation_uses_account_scoped_picker_list(tmp_path, monkeypatch) -> None:
    paths = LivePaths(project_root=tmp_path, account_id="DUR123")
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(symbols=["FALLBACK"], assets=[SymbolParams("FALLBACK")], trading_enabled=True),
    )
    account_picker = PickerPaths(project_root=tmp_path, account_id="DUR123")
    account_picker.state_dir.mkdir(parents=True)
    save_active(account_picker.active_selection_path, ActiveSelection(
        applied_at="now", run_id="account", symbols=[ActiveSymbol("ACCOUNT", .02, .04)]
    ))
    legacy_picker = PickerPaths(project_root=tmp_path)
    legacy_picker.state_dir.mkdir(parents=True)
    save_active(legacy_picker.active_selection_path, ActiveSelection(
        applied_at="now", run_id="legacy", symbols=[ActiveSymbol("LEGACY", .02, .04)]
    ))
    schedule_allocation(paths, amount=100.0, currency="USD")

    received: dict[str, object] = {}

    def fake_rebalance(broker, **kwargs):
        received.update(kwargs)
        return {"orders": [], "skipped": [], "executed": True}

    monkeypatch.setattr("app.live.control.execute_rebalance_to_equal", fake_rebalance)
    result = execute_scheduled_allocation(InMemoryBroker(1000.0), paths=paths)

    assert result is not None
    assert received["symbols"] == ["ACCOUNT"]


def test_failed_allocation_is_deferred_and_never_retried_automatically(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=100.0, currency="USD")
    calls = 0

    def fail_rebalance(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr("app.live.control.execute_rebalance_to_equal", fail_rebalance)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    first = execute_scheduled_allocation(broker, paths=paths)
    second = execute_scheduled_allocation(broker, paths=paths)

    assert first is not None and first["status"] == DEFERRED
    assert second is None
    assert calls == 1
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None and plan.status == DEFERRED


def test_partial_bounce_gated_allocation_retries_until_it_completes(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=100.0, currency="USD")
    calls = 0

    def rebalance_when_ready(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "orders": [],
                "skipped": [{"symbol": "AAA", "reason": "bounce_gate"}],
                "executed": True,
            }
        return {"orders": [{"symbol": "AAA", "side": "BUY"}], "skipped": [], "executed": True}

    monkeypatch.setattr("app.live.control.execute_rebalance_to_equal", rebalance_when_ready)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    first = execute_scheduled_allocation(broker, paths=paths)
    waiting = load_capital_plan(paths.capital_plan_path)
    second = execute_scheduled_allocation(broker, paths=paths)
    completed = load_capital_plan(paths.capital_plan_path)

    assert first is not None and first["status"] == PARTIAL
    assert waiting is not None and waiting.status == PARTIAL
    assert second is not None and second["status"] == COMPLETED
    assert completed is not None and completed.status == COMPLETED
    assert calls == 2


def test_after_hours_plan_is_saved_without_submitting_orders(tmp_path) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        # 22:00 UTC is after the US regular session in late September.
        datetime(2026, 9, 23, 22, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "after-hours-bar"},
        {"AAA": [98.0] * 20},
    )

    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None and plan.status == PENDING
    assert broker.orders == []
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    preview = state["capital_allocation_gate_preview"]
    assert preview["details"]["AAA"]["gate"] == "first_entry_20h"
    assert preview["allowed"]["AAA"] is True
    assert "AAA" not in state.get("rebalance_troughs", {})


def test_worker_preserves_allocation_state_written_during_cycle(tmp_path) -> None:
    paths = _paths(tmp_path)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            total_cash=1000.0,
            trading_budget_usd=1000.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
            trading_enabled=True,
        ),
    )
    paths.state_path.write_text(
        json.dumps({
            "assets": {
                "AAA": {
                    "cash": 0.0,
                    "shares": 0.0,
                    "peak": None,
                    "trough": None,
                    "last_price": 100.0,
                }
            },
            "rebalance_troughs": {"AAA": 98.0},
        }),
        encoding="utf-8",
    )
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "2026-09-23T13:00:00+00:00"},
        {"AAA": [98.0] * 20},
    )

    assert broker.get_positions().get("AAA", 0.0) > 0.0
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = state["assets"]["AAA"]
    assert row["first_entry_filled_at"]
    assert row["first_entry_order_id"]
    assert row["peak"] == pytest.approx(100.0)
    assert "AAA" not in state["rebalance_troughs"]
    assert "rebalance_trough" not in row


def test_partial_allocation_allows_protective_strategy_sell(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            trading_budget_usd=1000.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=4.0)],
            trading_enabled=True,
        ),
    )
    schedule_allocation(paths, amount=500.0, currency="USD")
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None
    plan.status = PARTIAL
    plan.note = "Waiting to complete: BBB (bounce_gate)"
    save_capital_plan(paths.capital_plan_path, plan)
    paths.state_path.write_text(
        '{"assets": {"AAA": {"cash": 0, "shares": 10, "peak": 100, "trough": null, "last_price": 100}}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "app.live_worker.execute_scheduled_allocation",
        lambda *_args, **_kwargs: {"status": PARTIAL, "orders": [], "skipped": [{"reason": "bounce_gate"}]},
    )
    broker = InMemoryBroker(0.0, positions={"AAA": 10.0}, last_prices={"AAA": 90.0})

    out = run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        {"AAA": 90.0},
        {"AAA": "drop-bar"},
    )

    decision = next(row for row in out["decisions"] if row["symbol"] == "AAA")
    assert decision["signal"] == "SELL"
    assert broker.get_positions().get("AAA", 0.0) == 0.0


def test_allocation_flat_fill_uses_broker_fill_metadata_not_reference(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    paths.state_path.write_text(
        json.dumps({
            "assets": {
                "AAA": {
                    "cash": 0.0,
                    "shares": 0.0,
                    "peak": None,
                    "trough": None,
                    "last_price": 100.0,
                }
            },
            "rebalance_troughs": {"AAA": 98.0},
        }),
        encoding="utf-8",
    )

    class FillMetadataBroker(InMemoryBroker):
        def place_market_order(self, symbol: str, side: str, quantity: float):
            result = super().place_market_order(symbol, side, quantity)
            if side == "BUY":
                result.avg_price = 99.5
                result.filled_at = "2026-09-23T13:37:11+00:00"
            return result

    broker = FillMetadataBroker(1000.0, last_prices={"AAA": 100.0})
    execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [98.0] * 20},
    )

    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = state["assets"]["AAA"]
    assert broker.get_positions()["AAA"] > 0
    assert row["first_entry_filled_at"] == "2026-09-23T13:37:11+00:00"
    assert row["first_entry_order_id"] == broker.orders[-1].order_id
    assert row["peak"] == pytest.approx(99.5)


def test_allocation_topup_does_not_reset_existing_first_entry(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    original_fill = "2026-09-23T13:10:00+00:00"
    paths.state_path.write_text(
        json.dumps({
            "assets": {
                "AAA": {
                    "cash": 0.0,
                    "shares": 1.0,
                    "peak": 101.0,
                    "trough": None,
                    "last_price": 100.0,
                    "first_entry_filled_at": original_fill,
                    "first_entry_order_id": "original-order",
                }
            },
            "rebalance_troughs": {"AAA": 98.0},
            "rebalance_trough_meta": {
                "AAA": {
                    "plan_id": "plan-1",
                    "started_at": "2026-09-23T13:00:00+00:00",
                    "updated_at": "2026-09-23T13:00:00+00:00",
                }
            },
        }),
        encoding="utf-8",
    )
    broker = InMemoryBroker(1000.0, positions={"AAA": 1.0}, last_prices={"AAA": 100.0})

    execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        allocation_id="plan-1",
    )

    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = state["assets"]["AAA"]
    assert broker.get_positions()["AAA"] > 1.0
    assert row["first_entry_filled_at"] == original_fill
    assert row["first_entry_order_id"] == "original-order"
    assert row["peak"] == pytest.approx(101.0)


def test_worker_does_not_update_first_entry_peak_from_pre_entry_bar(tmp_path) -> None:
    paths = _paths(tmp_path)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            total_cash=1000.0,
            trading_budget_usd=1000.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
            trading_enabled=True,
        ),
    )
    paths.state_path.write_text(
        json.dumps({
            "assets": {
                "AAA": {
                    "cash": 0.0,
                    "shares": 0.0,
                    "peak": None,
                    "trough": None,
                    "last_price": 100.0,
                }
            },
            "rebalance_troughs": {"AAA": 98.0},
        }),
        encoding="utf-8",
    )
    schedule_allocation(paths, amount=500.0, currency="USD")

    class FillMetadataBroker(InMemoryBroker):
        def place_market_order(self, symbol: str, side: str, quantity: float):
            result = super().place_market_order(symbol, side, quantity)
            if side == "BUY":
                result.avg_price = 99.5
                result.filled_at = "2026-09-23T13:37:11+00:00"
            return result

    broker = FillMetadataBroker(1000.0, last_prices={"AAA": 100.0})
    run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "2026-09-23T13:00:00+00:00"},
        {"AAA": [98.0] * 20},
    )

    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = state["assets"]["AAA"]
    assert row["first_entry_filled_at"] == "2026-09-23T13:37:11+00:00"
    assert row["peak"] == pytest.approx(99.5)
    assert state["orders_today"] == 1
    assert state["orders_today_by_symbol"] == {"AAA": 1}


def test_worker_allocation_order_cap_is_shared_and_visible(tmp_path) -> None:
    from zoneinfo import ZoneInfo

    paths = _paths(tmp_path)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            total_cash=1000.0,
            trading_budget_usd=1000.0,
            daily_order_cap=1,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
            trading_enabled=True,
        ),
    )
    now = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    day = now.astimezone(ZoneInfo("America/Toronto")).date().isoformat()
    paths.state_path.write_text(
        json.dumps({
            "orders_day": day,
            "orders_today": 1,
            "orders_today_by_symbol": {"AAA": 1},
            "assets": {
                "AAA": {
                    "cash": 0.0,
                    "shares": 0.0,
                    "peak": None,
                    "trough": None,
                    "last_price": 100.0,
                }
            },
        }),
        encoding="utf-8",
    )
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        now,
        {"AAA": 100.0},
        {"AAA": "2026-09-23T13:00:00+00:00"},
        {"AAA": [98.0] * 20},
    )

    assert not broker.orders
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["orders_today"] == 1
    assert state["orders_today_by_symbol"] == {"AAA": 1}
    preview = state["capital_allocation_gate_preview"]
    assert preview["allowed"]["AAA"] is False
    assert preview["reasons"]["AAA"] == "order_cap"
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None and plan.status == PARTIAL
    assert "order_cap" in (plan.note or "")


def test_worker_writes_plain_capital_plan_audit_details(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=500.0, currency="USD")
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None
    plan.status = PARTIAL
    save_capital_plan(paths.capital_plan_path, plan)
    paths.state_path.write_text(
        '{"assets": {"AAA": {"cash": 0, "shares": 0, "peak": null, "trough": null, "last_price": 100}}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "app.live_worker.execute_scheduled_allocation",
        lambda *_args, **_kwargs: {
            "status": PARTIAL,
            "budget_usd": 500.0,
            "symbols": ["AAA", "BBB"],
            "orders": [],
            "skipped": [
                {"symbol": "AAA", "reason": "bounce_gate"},
                {"symbol": "BBB", "reason": "bounce_gate"},
            ],
        },
    )
    broker = InMemoryBroker(0.0, positions={}, last_prices={"AAA": 100.0})

    for minutes in (0, 5):
        run_live_once(
            paths,
            broker,
            RiskController(paths.risk_path),
            AuditLog(paths.audit_log_path),
            datetime(2026, 9, 23, 14, minutes, tzinfo=timezone.utc),
            {"AAA": 100.0},
            {"AAA": "bar"},
        )

    capital_events = [
        row for row in AuditLog(paths.audit_log_path).read_all()
        if row["event_type"] == "capital_plan_result"
    ]
    assert len(capital_events) == 1
    event = capital_events[0]
    payload = event["payload"]
    assert event["actor"] == "worker"
    assert event["cause"] == "capital_plan_update"
    assert event["initiated_by"] == "user"
    assert payload["symbols"] == ["AAA", "BBB"]
    assert payload["waiting_detail"] == "waiting for a top-up price bounce: AAA, BBB"
    assert payload["reason"] == (
        "Capital allocation is still in progress; waiting for a top-up price bounce: AAA, BBB. "
        "Budget: $500.00 USD."
    )


def test_allocation_orders_increment_shared_daily_order_counter(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    config = load_live_config(paths.config_path)
    config.daily_order_cap = 1
    save_live_config(paths.config_path, config)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    now = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=now,
        entry_closes={"AAA": [98.0] * 20},
        allocation_id="plan-1",
    )

    assert result["orders"]
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["orders_today"] == 1
    assert state["orders_today_by_symbol"] == {"AAA": 1}
    assert state["orders_day"] == "2026-09-23"
    risk = json.loads(paths.risk_path.read_text(encoding="utf-8"))
    assert risk["open_incident"]["kind"] == "max_orders"


def test_allocation_respects_existing_shared_daily_order_cap(tmp_path) -> None:
    from zoneinfo import ZoneInfo

    paths = _paths(tmp_path)
    config = load_live_config(paths.config_path)
    config.daily_order_cap = 1
    save_live_config(paths.config_path, config)
    now = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    day = now.astimezone(ZoneInfo("America/Toronto")).date().isoformat()
    paths.state_path.write_text(
        json.dumps({
            "orders_day": day,
            "orders_today": 1,
            "orders_today_by_symbol": {"AAA": 1},
            "assets": {},
        }),
        encoding="utf-8",
    )
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    result = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=now,
        entry_closes={"AAA": [98.0] * 20},
    )

    assert result is not None
    assert result["status"] == PARTIAL
    assert not broker.orders
    assert any(row["reason"] == "order_cap" for row in result["skipped"])

    retry = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=now,
        entry_closes={"AAA": [98.0] * 20},
    )
    assert retry is not None
    assert retry["status"] == PARTIAL
    assert not broker.orders
    assert any(row["reason"] == "order_cap" for row in retry["skipped"])

    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["orders_today"] == 1
    assert state["orders_today_by_symbol"] == {"AAA": 1}


def test_allocation_cost_cap_cancel_retries_instead_of_completing(tmp_path) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=500.0, currency="USD")
    seen_limits: list[float] = []

    class CostCapCancelBroker(InMemoryBroker):
        def place_limit_order(self, symbol: str, side: str, quantity: float, limit_price: float):
            from app.broker.base import OrderResult

            seen_limits.append(float(limit_price))
            return OrderResult("cancelled-cost-cap", "cancelled", 0.0, 0.0, float(quantity))

    broker = CostCapCancelBroker(1000.0, last_prices={"AAA": 100.0})
    result = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [98.0] * 20},
    )

    assert result is not None
    assert result["status"] == PARTIAL
    assert seen_limits and all(limit > 0 for limit in seen_limits)
    assert broker.get_positions() == {}
    assert any(row["reason"] == "cost_cap_unfilled" for row in result["skipped"])
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None and plan.status == PARTIAL


def test_allocation_order_rejection_requires_review_instead_of_completing(tmp_path) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=500.0, currency="USD")

    class RejectingBroker(InMemoryBroker):
        def place_limit_order(self, symbol: str, side: str, quantity: float, limit_price: float):
            from app.broker.base import OrderResult

            return OrderResult("broker-reject", "rejected", 0.0, 0.0, float(quantity))

    result = execute_scheduled_allocation(
        RejectingBroker(1000.0, last_prices={"AAA": 100.0}),
        paths=paths,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [98.0] * 20},
    )

    assert result is not None
    assert result["status"] == DEFERRED
    assert any(row["reason"] == "order_rejected" for row in result["skipped"])
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None and plan.status == DEFERRED


def test_rebalance_dry_run_preview_shows_shared_order_cap(tmp_path) -> None:
    from zoneinfo import ZoneInfo

    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    config = load_live_config(paths.config_path)
    config.daily_order_cap = 1
    save_live_config(paths.config_path, config)
    now = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    day = now.astimezone(ZoneInfo("America/Toronto")).date().isoformat()
    paths.state_path.write_text(
        json.dumps({
            "orders_day": day,
            "orders_today": 1,
            "orders_today_by_symbol": {"AAA": 1},
            "assets": {},
        }),
        encoding="utf-8",
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=True,
        paths=paths,
        pause_worker=False,
        now=now,
        entry_closes={"AAA": [98.0] * 20},
        allocation_id="plan-1",
    )

    assert result["orders"] == []
    assert any(row["reason"] == "order_cap" for row in result["skipped"])
    assert not broker.orders


def test_reduce_orders_increment_shared_daily_order_counter(tmp_path) -> None:
    from app.live.control import execute_reduce_to_budget

    paths = _paths(tmp_path)
    broker = InMemoryBroker(
        0.0,
        positions={"AAA": 5.0},
        last_prices={"AAA": 100.0},
    )
    now = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)

    result = execute_reduce_to_budget(
        broker,
        budget_usd=0.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=now,
    )

    assert result["executed"] is True
    assert len(broker.orders) == 1
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["orders_today"] == 1
    assert state["orders_today_by_symbol"] == {"AAA": 1}


def test_reduce_respects_existing_shared_daily_order_cap(tmp_path) -> None:
    from zoneinfo import ZoneInfo

    from app.live.control import execute_reduce_to_budget

    paths = _paths(tmp_path)
    config = load_live_config(paths.config_path)
    config.daily_order_cap = 1
    save_live_config(paths.config_path, config)
    now = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    day = now.astimezone(ZoneInfo("America/Toronto")).date().isoformat()
    paths.state_path.write_text(
        json.dumps({
            "orders_day": day,
            "orders_today": 1,
            "orders_today_by_symbol": {"AAA": 1},
            "assets": {},
        }),
        encoding="utf-8",
    )
    broker = InMemoryBroker(
        0.0,
        positions={"AAA": 5.0},
        last_prices={"AAA": 100.0},
    )

    preview = execute_reduce_to_budget(
        broker,
        budget_usd=0.0,
        dry_run=True,
        paths=paths,
        pause_worker=False,
        now=now,
    )
    assert preview["sells"] == []
    assert any(row["reason"] == "order_cap" for row in preview["skipped"])

    result = execute_reduce_to_budget(
        broker,
        budget_usd=0.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=now,
    )

    assert not broker.orders
    assert result["sells"] == []
    assert result["notional"] == 0
    assert any(row["reason"] == "order_cap" for row in result["skipped"])
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["orders_today"] == 1
    assert state["orders_today_by_symbol"] == {"AAA": 1}
    risk = json.loads(paths.risk_path.read_text(encoding="utf-8"))
    assert risk["open_incident"]["kind"] == "max_orders"


def test_allocation_completes_without_trade_when_position_already_matches_fixed_target(tmp_path) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=100.0, currency="USD")
    broker = InMemoryBroker(
        1000.0,
        positions={"AAA": 3.0},
        last_prices={"AAA": 30.0},
    )

    result = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
    )

    assert result is not None and result["status"] == COMPLETED
    assert result["skipped"] == []
    assert result["allocation_target_set"]["target_shares"]["AAA"] == 3
    assert not broker.orders
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None and plan.status == COMPLETED


def test_flat_allocation_entry_uses_rolling_twenty_hour_low(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [98.0] * 20},
        allocation_id="plan-1",
    )

    assert broker.get_positions()["AAA"] > 0
    assert result["orders"]
    assert result["gate_details"]["AAA"]["gate"] == "first_entry_20h"
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert "AAA" not in state.get("rebalance_troughs", {})
    assert "AAA" not in state.get("rebalance_trough_meta", {})


def test_flat_allocation_entry_waits_for_enough_hourly_history(tmp_path) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    result = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [98.0] * 19},
    )

    assert result is not None and result["status"] == PARTIAL
    assert not broker.get_positions()
    assert result["skipped"][0]["reason"] == "entry_history_pending"
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None and plan.status == PARTIAL
    assert "entry_history_pending" in (plan.note or "")


def test_flat_allocation_entry_waits_for_bounce_above_rolling_low(tmp_path) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    result = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [99.5] * 20},
    )

    assert result is not None and result["status"] == PARTIAL
    assert not broker.get_positions()
    assert result["skipped"][0]["reason"] == "entry_bounce_waiting"


def test_flat_allocation_entry_ignores_and_removes_stale_topup_trough(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    paths.state_path.write_text(
        json.dumps({
            "assets": {"AAA": {"cash": 0.0, "shares": 0.0, "last_price": 100.0}},
            "rebalance_troughs": {"AAA": 10.0},
            "rebalance_trough_meta": {"AAA": {"plan_id": "old-plan"}},
        }),
        encoding="utf-8",
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [99.5] * 20},
        allocation_id="plan-1",
    )

    assert not broker.get_positions()
    assert result["skipped"][0]["reason"] == "entry_bounce_waiting"
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert "AAA" not in state["rebalance_troughs"]
    assert "AAA" not in state["rebalance_trough_meta"]


def test_held_topup_starts_fresh_even_when_rolling_entry_would_pass(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    broker = InMemoryBroker(1000.0, positions={"AAA": 1.0}, last_prices={"AAA": 100.0})

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [90.0] * 20},
        allocation_id="plan-1",
    )

    assert broker.get_positions()["AAA"] == 1.0
    assert result["skipped"][0]["reason"] == "bounce_gate"
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["rebalance_troughs"]["AAA"] == pytest.approx(100.0)
    meta = state["rebalance_trough_meta"]["AAA"]
    assert meta["plan_id"] == "plan-1"
    assert meta["price_source"] == "broker_price_book"
    assert meta["started_at"] == "2026-09-23T14:00:00+00:00"


def test_held_topup_ratchets_and_triggers_only_after_same_plan_bounce(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    broker = InMemoryBroker(1000.0, positions={"AAA": 1.0}, last_prices={"AAA": 100.0})
    kwargs = dict(
        symbols=["AAA"],
        budget_usd=500.0,
        paths=paths,
        pause_worker=False,
        allocation_id="plan-1",
    )

    first = execute_rebalance_to_equal(
        broker,
        dry_run=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        **kwargs,
    )
    broker.last_prices["AAA"] = 98.0
    second = execute_rebalance_to_equal(
        broker,
        dry_run=False,
        now=datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc),
        **kwargs,
    )
    broker.last_prices["AAA"] = 100.0
    third = execute_rebalance_to_equal(
        broker,
        dry_run=False,
        now=datetime(2026, 9, 23, 16, 0, tzinfo=timezone.utc),
        **kwargs,
    )

    assert first["skipped"][0]["reason"] == "bounce_gate"
    assert second["skipped"][0]["reason"] == "bounce_gate"
    assert third["orders"]
    assert broker.get_positions()["AAA"] > 1.0
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["rebalance_troughs"]["AAA"] == pytest.approx(98.0)
    meta = state["rebalance_trough_meta"]["AAA"]
    assert meta["started_at"] == "2026-09-23T14:00:00+00:00"
    assert meta["updated_at"] == "2026-09-23T16:00:00+00:00"


def test_new_allocation_plan_resets_held_topup_trough(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    paths.state_path.write_text(
        json.dumps({
            "assets": {"AAA": {"cash": 0.0, "shares": 1.0, "last_price": 100.0}},
            "rebalance_troughs": {"AAA": 90.0},
            "rebalance_trough_meta": {
                "AAA": {
                    "plan_id": "old-plan",
                    "started_at": "2026-09-22T14:00:00+00:00",
                    "updated_at": "2026-09-22T15:00:00+00:00",
                }
            },
        }),
        encoding="utf-8",
    )
    broker = InMemoryBroker(1000.0, positions={"AAA": 1.0}, last_prices={"AAA": 100.0})

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [90.0] * 20},
        allocation_id="new-plan",
    )

    assert broker.get_positions()["AAA"] == 1.0
    assert result["skipped"][0]["reason"] == "bounce_gate"
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["rebalance_troughs"]["AAA"] == pytest.approx(100.0)
    assert state["rebalance_trough_meta"]["AAA"]["plan_id"] == "new-plan"


def test_allocation_entry_can_fetch_close_history_from_broker(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    class HistoryBroker(InMemoryBroker):
        def latest_hourly_closes(self, symbols, use_rth=True):
            return (
                {sym: self.last_prices.get(sym, 0.0) for sym in symbols},
                {},
                {sym: [98.0] * 20 for sym in symbols},
            )

    paths = _paths(tmp_path)
    broker = HistoryBroker(1000.0, last_prices={"AAA": 100.0})

    execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        allocation_id="plan-1",
    )

    assert broker.get_positions()["AAA"] > 0


def test_worker_preserves_fresh_topup_trough_written_during_cycle(tmp_path) -> None:
    paths = _paths(tmp_path)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            total_cash=1000.0,
            trading_budget_usd=1000.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
            trading_enabled=True,
        ),
    )
    paths.state_path.write_text(
        json.dumps({
            "assets": {
                "AAA": {
                    "cash": 0.0,
                    "shares": 1.0,
                    "peak": 100.0,
                    "trough": None,
                    "last_price": 100.0,
                }
            }
        }),
        encoding="utf-8",
    )
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, positions={"AAA": 1.0}, last_prices={"AAA": 100.0})

    run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "2026-09-23T13:00:00+00:00"},
        {"AAA": [90.0] * 20},
    )

    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["rebalance_troughs"]["AAA"] == pytest.approx(100.0)
    assert state["assets"]["AAA"]["rebalance_trough"] == pytest.approx(100.0)
    assert state["rebalance_trough_meta"]["AAA"]["plan_id"]


def test_rebalance_preview_uses_hybrid_gate_without_mutating_state(tmp_path) -> None:
    from app.live.control import preview_rebalance_from_broker

    paths = _paths(tmp_path)
    original_state = {
        "assets": {"AAA": {"cash": 0.0, "shares": 1.0, "last_price": 100.0}},
        "rebalance_troughs": {"AAA": 90.0},
        "rebalance_trough_meta": {
            "AAA": {
                "plan_id": "old-plan",
                "started_at": "2026-09-22T14:00:00+00:00",
                "updated_at": "2026-09-22T15:00:00+00:00",
            }
        },
    }
    paths.state_path.write_text(json.dumps(original_state), encoding="utf-8")

    class HistoryBroker(InMemoryBroker):
        def latest_hourly_closes(self, symbols, use_rth=True):
            return (
                {sym: self.last_prices.get(sym, 0.0) for sym in symbols},
                {},
                {sym: [90.0] * 20 for sym in symbols},
            )

    broker = HistoryBroker(1000.0, positions={"AAA": 1.0}, last_prices={"AAA": 100.0})
    result = preview_rebalance_from_broker(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        paths=paths,
    )

    assert result["skipped"][0]["reason"] == "bounce_gate"
    assert json.loads(paths.state_path.read_text(encoding="utf-8")) == original_state


def test_worker_topup_gate_preview_does_not_seed_persistent_trough_after_hours(tmp_path) -> None:
    paths = _paths(tmp_path)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.broker_paper,
            symbols=["AAA"],
            total_cash=1000.0,
            trading_budget_usd=1000.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=2.0)],
            trading_enabled=True,
        ),
    )
    paths.state_path.write_text(
        json.dumps({
            "assets": {
                "AAA": {
                    "cash": 0.0,
                    "shares": 1.0,
                    "peak": 100.0,
                    "trough": None,
                    "last_price": 100.0,
                }
            }
        }),
        encoding="utf-8",
    )
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, positions={"AAA": 1.0}, last_prices={"AAA": 100.0})

    run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 22, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "after-hours-bar"},
        {"AAA": [90.0] * 20},
    )

    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    preview = state["capital_allocation_gate_preview"]
    detail = preview["details"]["AAA"]
    assert detail["gate"] == "held_topup_fresh"
    assert detail["fresh_start"] is True
    assert "AAA" not in state.get("rebalance_troughs", {})
    assert "AAA" not in state.get("rebalance_trough_meta", {})


def test_scheduled_allocation_records_fixed_target_provenance(tmp_path) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=1000.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0}, fractional=False)

    result = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
    )

    assert result is not None
    target_set = result.get("allocation_target_set")
    assert isinstance(target_set, dict)
    assert target_set["amount"] == 1000.0
    assert target_set["currency"] == "USD"
    assert target_set["budget_usd"] == 1000.0
    assert target_set["target_shares"]["AAA"] > 0
    assert target_set["symbols"]["AAA"]["reference_price"] == 100.0
    assert target_set["symbols"]["AAA"]["estimated_cost_usd"] <= 1000.0
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = state["assets"]["AAA"]
    assert row["base_target_shares"] == target_set["target_shares"]["AAA"]
    assert row["target_set_id"] == target_set["target_set_id"]
    assert state["allocation_target_set"]["target_set_id"] == target_set["target_set_id"]


def test_completed_allocation_sell_clears_required_sell_row(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    broker = InMemoryBroker(
        0.0,
        positions={"AAA": 5.0},
        last_prices={"AAA": 30.0},
    )

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=150.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        allocation_id="plan-1",
    )

    assert result["orders"]
    assert broker.get_positions()["AAA"] == 4.0
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = state["assets"]["AAA"]
    assert row["base_target_shares"] == 4
    assert row["required_sell_qty"] == 0.0


def test_partial_first_allocation_fill_sets_fixed_target_topup(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    broker = InMemoryBroker(
        1000.0,
        last_prices={"AAA": 30.0},
        fractional=False,
        partial_fill_ratio=0.5,
    )

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=150.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [29.0] * 20},
        allocation_id="plan-1",
    )

    assert result["orders"]
    assert broker.get_positions()["AAA"] == pytest.approx(2.0)
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = state["assets"]["AAA"]
    assert row["base_target_shares"] == 4
    assert row["topup_pending"] is True
    assert row["topup_trough"] == pytest.approx(30.0)


def test_allocation_dry_run_does_not_mutate_budget_or_target_state(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    config = load_live_config(paths.config_path)
    config.trading_budget_usd = 1000.0
    save_live_config(paths.config_path, config)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=True,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [98.0] * 20},
        allocation_id="preview-plan",
    )

    assert result["allocation_target_set"]["target_shares"]["AAA"] > 0
    assert load_live_config(paths.config_path).trading_budget_usd == 1000.0
    if paths.state_path.exists():
        state = json.loads(paths.state_path.read_text(encoding="utf-8"))
        assert "allocation_target_set" not in state
        assert state.get("trading_budget_usd") != 500.0


def test_capital_allocation_retries_atomically_after_missing_target_price(tmp_path) -> None:
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            symbols=["AAA", "BBB"],
            assets=[SymbolParams("AAA"), SymbolParams("BBB")],
            trading_enabled=True,
        ),
    )
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0}, fractional=False)
    kwargs = dict(
        paths=paths,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [98.0] * 20, "BBB": [48.0] * 20},
    )

    first = execute_scheduled_allocation(broker, **kwargs)
    assert first is not None and first["status"] == PARTIAL
    assert not broker.orders
    assert first["skipped"][0]["reason"] == "target_generation_pending"
    state = json.loads(paths.state_path.read_text(encoding="utf-8")) if paths.state_path.exists() else {}
    assert "allocation_target_set" not in state

    broker.last_prices["BBB"] = 50.0
    second = execute_scheduled_allocation(broker, **kwargs)
    assert second is not None
    assert broker.orders
    target_set = second["allocation_target_set"]
    assert set(target_set["target_shares"]) == {"AAA", "BBB"}
    assert target_set["symbols"]["AAA"]["price_source"] == "broker_price_book"


def test_hard_budget_drift_blocks_then_explicit_approval_allows_allocation(tmp_path) -> None:
    from app.live.control import approve_allocation_target_drift

    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0}, fractional=False)
    at = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)

    first = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=at,
        entry_closes={"AAA": [99.5] * 20},
    )
    assert first is not None and first["status"] == PARTIAL
    assert first["skipped"][0]["reason"] == "entry_bounce_waiting"
    assert not broker.orders

    broker.last_prices["AAA"] = 200.0
    second = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=at,
        entry_closes={"AAA": [100.0] * 20},
    )
    assert second is not None and second["status"] == PARTIAL
    assert second["skipped"][0]["reason"] == "hard_budget_drift"
    assert not broker.orders
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["allocation_target_set"]["drift_status"] == "over_budget_pending_review"

    approval = approve_allocation_target_drift(paths)
    assert approval["budget_drift_approval"]["approved_estimated_cost_usd"] > 500.0
    third = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=at,
        entry_closes={"AAA": [100.0] * 20},
    )
    assert third is not None
    assert broker.orders
    assert third["allocation_target_set"]["drift_status"] == "approved_over_budget"


def test_first_target_execution_uses_generation_snapshot_not_mixed_execution_prices(tmp_path) -> None:
    """A newly created target set must not instantly drift because held and flat
    symbols came from different execution price sources."""

    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0}, fractional=False)

    result = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [98.0] * 20},
    )

    assert result is not None
    assert all(row.get("reason") != "hard_budget_drift" for row in result.get("skipped", []))
    assert broker.orders
    assert result["allocation_target_set"]["symbols"]["AAA"]["reference_price"] == 100.0
    assert result["allocation_target_set"]["drift_status"] == "within_budget"


def test_successful_target_creation_clears_stale_target_error(tmp_path) -> None:
    paths = _paths(tmp_path)
    paths.state_path.write_text(json.dumps({
        "assets": {"AAA": {"shares": 0.0}},
        "allocation_target_error": "waiting for US regular market hours to generate fixed allocation targets",
    }), encoding="utf-8")
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0}, fractional=False)

    result = execute_scheduled_allocation(
        broker,
        paths=paths,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        entry_closes={"AAA": [98.0] * 20},
    )

    assert result is not None
    assert result.get("allocation_target_set", {}).get("target_set_id")
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert "allocation_target_error" not in state


def test_allocation_dry_run_does_not_seed_or_ratchet_topup_trough(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    broker = InMemoryBroker(
        1000.0,
        positions={"AAA": 1.0},
        last_prices={"AAA": 100.0},
        fractional=False,
    )

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=True,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        allocation_id="preview-plan",
    )

    assert result["skipped"][0]["reason"] == "bounce_gate"
    state = json.loads(paths.state_path.read_text(encoding="utf-8")) if paths.state_path.exists() else {}
    assert "AAA" not in (state.get("rebalance_troughs") or {})
    assert "AAA" not in (state.get("rebalance_trough_meta") or {})


def test_worker_can_execute_capital_allocation_without_completed_hourly_prices(tmp_path) -> None:
    """Early-RTH allocation must not depend on a completed current-session hourly bar."""
    paths = _paths(tmp_path)
    config = load_live_config(paths.config_path)
    config.mode = TradingMode.broker_paper
    save_live_config(paths.config_path, config)
    schedule_allocation(paths, amount=500.0, currency="USD")
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0}, fractional=False)

    result = run_live_once(
        paths,
        broker,
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 14, 35, tzinfo=timezone.utc),
        {},
        {},
        {"AAA": [98.0] * 20},
    )

    assert any(str(action).startswith("allocation:") for action in result.get("actions", []))
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert isinstance(state.get("allocation_target_set"), dict)
    assert broker.orders


def test_manual_rebalance_fails_closed_instead_of_state_price_fallback(tmp_path) -> None:
    from app.live.control import execute_rebalance_to_equal

    paths = _paths(tmp_path)
    paths.state_path.write_text(json.dumps({
        "assets": {"AAA": {"shares": 1.0, "last_price": 100.0}},
    }), encoding="utf-8")
    broker = InMemoryBroker(1000.0, positions={"AAA": 1.0}, last_prices={})

    result = execute_rebalance_to_equal(
        broker,
        symbols=["AAA"],
        budget_usd=500.0,
        dry_run=True,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
    )

    assert result["target_generation_pending"] is True
    assert not broker.orders


def test_reduce_fails_closed_instead_of_state_price_fallback(tmp_path) -> None:
    from app.live.control import execute_reduce_to_budget

    paths = _paths(tmp_path)
    paths.state_path.write_text(json.dumps({
        "assets": {"AAA": {"shares": 5.0, "last_price": 100.0}},
    }), encoding="utf-8")
    broker = InMemoryBroker(0.0, positions={"AAA": 5.0}, last_prices={})

    result = execute_reduce_to_budget(
        broker,
        budget_usd=0.0,
        dry_run=True,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
    )

    assert result["target_generation_pending"] is True
    assert result["sells"] == []
    assert not broker.orders


class _OpenOrderBroker:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.calls = 0

    def get_open_orders(self, account_id=None):
        self.calls += 1
        return list(self.rows)


def test_crash_before_order_execution_recovers_as_never_started(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=100.0, currency="USD")

    class CrashingSnapshotBroker:
        def get_account_snapshot(self):
            raise KeyboardInterrupt("injected crash")

    with pytest.raises(KeyboardInterrupt):
        execute_scheduled_allocation(CrashingSnapshotBroker(), paths=paths)

    crashed = load_capital_plan(paths.capital_plan_path)
    assert crashed is not None
    assert crashed.status == RUNNING
    assert crashed.execution_phase == "starting"

    recovered = recover_interrupted_capital_plan(paths.capital_plan_path, paths.audit_log_path)
    assert recovered is not None
    plan = recovered["plan"]
    assert plan.status == DEFERRED
    recovery = recovered["recovery"]
    assert recovery["classification"] == "never_started"
    assert recovery["recorded_order_event_count"] == 0
    assert "operator review" in plan.note


def test_crash_during_order_execution_without_audit_is_unknown_not_retried(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=100.0, currency="USD")

    def crashing_rebalance(*_args, **_kwargs):
        raise KeyboardInterrupt("injected crash")

    monkeypatch.setattr("app.live.control.execute_rebalance_to_equal", crashing_rebalance)
    with pytest.raises(KeyboardInterrupt):
        execute_scheduled_allocation(InMemoryBroker(1000.0), paths=paths)

    crashed = load_capital_plan(paths.capital_plan_path)
    assert crashed is not None
    assert crashed.status == RUNNING
    assert crashed.execution_phase == "execution_in_progress"

    recovered = recover_interrupted_capital_plan(paths.capital_plan_path, paths.audit_log_path)
    assert recovered is not None
    assert recovered["plan"].status == DEFERRED
    assert recovered["recovery"]["classification"] == "unknown_no_recorded_order_evidence"
    # The quarantined deferred plan is not eligible for automatic execution.
    assert execute_scheduled_allocation(InMemoryBroker(1000.0), paths=paths) is None


def test_crash_recovery_detects_recorded_partial_order_evidence(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=100.0, currency="USD")

    def partially_crashing_rebalance(*_args, **_kwargs):
        AuditLog(paths.audit_log_path).append(
            "order_submitted",
            {"order_id": "crash-1", "symbol": "AAA", "side": "BUY", "quantity": 1.0},
            actor="worker",
            cause="capital_plan_execution",
            initiated_by="user",
        )
        raise KeyboardInterrupt("injected crash")

    monkeypatch.setattr("app.live.control.execute_rebalance_to_equal", partially_crashing_rebalance)
    with pytest.raises(KeyboardInterrupt):
        execute_scheduled_allocation(InMemoryBroker(1000.0), paths=paths)

    recovered = recover_interrupted_capital_plan(paths.capital_plan_path, paths.audit_log_path)
    assert recovered is not None
    recovery = recovered["recovery"]
    assert recovery["classification"] == "submitted_order_evidence"
    assert recovery["recorded_order_event_count"] == 1
    assert recovery["recorded_order_ids"] == ["crash-1"]
    assert recovered["plan"].status == DEFERRED


def test_reviewed_retry_requires_affirmation_broker_and_zero_open_orders(tmp_path) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=100.0, currency="USD")
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None
    plan.status = DEFERRED
    plan.result = {"recovery": {"classification": "submitted_order_evidence"}}
    save_capital_plan(paths.capital_plan_path, plan)

    with pytest.raises(ValueError, match="review broker positions"):
        retry_deferred_allocation(paths, broker=_OpenOrderBroker(), operator_reviewed=False)
    with pytest.raises(ValueError, match="broker open-order verification"):
        retry_deferred_allocation(paths, broker=None, operator_reviewed=True)
    with pytest.raises(RuntimeError, match="still open"):
        retry_deferred_allocation(paths, broker=_OpenOrderBroker([{"order_id": "open-1"}]), operator_reviewed=True)
    assert load_capital_plan(paths.capital_plan_path).status == DEFERRED

    empty = _OpenOrderBroker()
    approved = retry_deferred_allocation(paths, broker=empty, operator_reviewed=True)
    assert approved["status"] == PARTIAL
    assert approved["recovery_classification"] == "submitted_order_evidence"
    assert approved["fresh_replan"] is True
    assert empty.calls == 1
    updated = load_capital_plan(paths.capital_plan_path)
    assert updated is not None and updated.status == PARTIAL
    assert updated.execution_phase == "operator_retry_approved"
    rows = AuditLog(paths.audit_log_path).read_all()
    assert rows[-1]["event_type"] == "capital_plan_retry_approved"
    assert rows[-1]["cause"] == "capital_plan_retry_approval"


def test_worker_startup_janitor_quarantines_stale_running_before_trading_gate(tmp_path) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=100.0, currency="USD")
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None
    plan.status = RUNNING
    plan.execution_phase = "execution_in_progress"
    save_capital_plan(paths.capital_plan_path, plan)
    config = load_live_config(paths.config_path)
    config.trading_enabled = False
    save_live_config(paths.config_path, config)

    result = run_live_once(
        paths,
        InMemoryBroker(1000.0),
        RiskController(paths.risk_path),
        AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 14, 35, tzinfo=timezone.utc),
        {},
        {},
    )

    assert result == {"skipped": "trading_disabled"}
    recovered = load_capital_plan(paths.capital_plan_path)
    assert recovered is not None
    assert recovered.status == DEFERRED
    assert recovered.result["recovery"]["classification"] == "unknown_no_recorded_order_evidence"
    rows = AuditLog(paths.audit_log_path).read_all()
    recovery_rows = [row for row in rows if row.get("cause") == "capital_plan_recovery"]
    assert len(recovery_rows) == 1
    assert recovery_rows[0]["payload"]["status"] == DEFERRED


def test_main_startup_janitor_runs_before_budget_or_broker_startup(tmp_path, monkeypatch) -> None:
    import app.paths as paths_module
    from app import live_worker

    monkeypatch.setattr(live_worker, "ROOT", tmp_path)
    monkeypatch.setattr(paths_module, "ROOT", tmp_path)
    monkeypatch.setenv("BOT_DEPLOYMENT", "paper")
    monkeypatch.setenv("BOT_STATE_ROOT", str(tmp_path))
    state_dir = tmp_path / "state_live"
    state_dir.mkdir(parents=True)
    save_live_config(
        state_dir / "config.json",
        LiveConfig(symbols=["AAA"], assets=[SymbolParams("AAA")], trading_enabled=True),
    )
    paths = LivePaths(project_root=tmp_path)
    schedule_allocation(paths, amount=100.0, currency="USD")
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None
    plan.status = RUNNING
    plan.execution_phase = "execution_in_progress"
    save_capital_plan(paths.capital_plan_path, plan)
    monkeypatch.setattr(live_worker, "notify_live_event", lambda *_args, **_kwargs: True)

    assert live_worker.main(["--mode", "broker_paper", "--broker", "memory"]) == 1

    recovered = load_capital_plan(paths.capital_plan_path)
    assert recovered is not None
    assert recovered.status == DEFERRED
    assert recovered.result["recovery"]["classification"] == "unknown_no_recorded_order_evidence"
    rows = AuditLog(paths.audit_log_path).read_all()
    assert any(row.get("cause") == "capital_plan_recovery" for row in rows)
    last_cycle = json.loads((state_dir / "last_cycle.json").read_text(encoding="utf-8"))
    assert last_cycle["error"] == "missing_trading_budget"


def test_cancel_after_recovery_uses_reviewed_cancellation_language(tmp_path) -> None:
    paths = _paths(tmp_path)
    schedule_allocation(paths, amount=100.0, currency="USD")
    plan = load_capital_plan(paths.capital_plan_path)
    assert plan is not None
    plan.status = DEFERRED
    plan.result = {"recovery": {"classification": "unknown_no_recorded_order_evidence"}}
    save_capital_plan(paths.capital_plan_path, plan)

    from app.live.control import cancel_scheduled_allocation

    cancelled = cancel_scheduled_allocation(paths)
    assert cancelled is not None
    assert cancelled["status"] == "cancelled"
    assert "after deferred review" in str(cancelled["note"])
    assert "before execution" not in str(cancelled["note"])
