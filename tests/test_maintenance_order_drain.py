from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.broker import InMemoryBroker
from app.live.config import LiveConfig, SymbolParams, load_live_config, save_live_config
from app.live.control import _pause_live_worker, _resume_live_worker, approve_allocation_target_drift, execute_reduce_to_budget
from app.live.maintenance import (
    cancel_scoped_open_orders_and_verify,
    maintenance_lock,
    stop_worker_timer_and_wait_idle,
    verify_broker_ordering_quiescent,
)
from app.paths import LivePaths


def _paths(tmp_path) -> LivePaths:
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            symbols=["AAA"],
            assets=[SymbolParams("AAA")],
            trading_enabled=True,
            trading_budget_usd=1000.0,
        ),
    )
    return paths


def test_root_maintenance_lock_serializes_order_capable_actions(tmp_path) -> None:
    first = maintenance_lock(tmp_path, timeout_seconds=0.2).acquire()
    try:
        with pytest.raises(TimeoutError):
            maintenance_lock(tmp_path, timeout_seconds=0.2).acquire()
    finally:
        first.release()

    second = maintenance_lock(tmp_path, timeout_seconds=0.2).acquire()
    second.release()


def test_worker_pause_stops_only_timer_and_waits_for_natural_idle(monkeypatch) -> None:
    calls: list[list[str]] = []
    states = iter(["active", "inactive"])
    sleeps: list[float] = []

    monkeypatch.setattr(
        "app.live.maintenance.systemctl",
        lambda args, *, dry_run=False: calls.append(list(args)),
    )
    monkeypatch.setattr(
        "app.live.maintenance.systemd_active_state",
        lambda unit: next(states, "inactive"),
    )

    state = stop_worker_timer_and_wait_idle(
        timeout_seconds=10,
        poll_seconds=0.25,
        sleep_fn=sleeps.append,
    )

    assert state == "inactive"
    assert calls == [["stop", "live-worker.timer"]]
    assert ["stop", "live-worker.service"] not in calls
    assert sleeps == [0.25]


def test_worker_pause_times_out_without_termination(monkeypatch) -> None:
    calls: list[list[str]] = []
    ticks = iter([0.0, 0.0, 2.0])

    monkeypatch.setattr(
        "app.live.maintenance.systemctl",
        lambda args, *, dry_run=False: calls.append(list(args)),
    )
    monkeypatch.setattr("app.live.maintenance.systemd_active_state", lambda unit: "active")
    monkeypatch.setattr("app.live.maintenance.time.monotonic", lambda: next(ticks, 99.0))

    with pytest.raises(RuntimeError, match="did not become idle"):
        stop_worker_timer_and_wait_idle(
            timeout_seconds=1,
            poll_seconds=0.1,
            sleep_fn=lambda seconds: None,
        )

    assert calls == [["stop", "live-worker.timer"]]
    assert ["stop", "live-worker.service"] not in calls


def test_manual_reduce_active_worker_refuses_before_order_submission(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    broker = InMemoryBroker(0.0, positions={"AAA": 5.0}, last_prices={"AAA": 100.0})

    def active_worker(**kwargs):
        raise RuntimeError("live-worker.service did not become idle; worker timer remains stopped")

    monkeypatch.setattr("app.live.control.stop_worker_timer_and_wait_idle", active_worker)

    with pytest.raises(RuntimeError, match="did not become idle"):
        execute_reduce_to_budget(
            broker,
            budget_usd=0.0,
            dry_run=False,
            paths=paths,
            pause_worker=True,
            now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        )

    assert broker.orders == []


class OpenOrderMemoryBroker(InMemoryBroker):
    def __init__(self, *args, open_orders=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.open_order_rows = list(open_orders or [])

    def get_open_orders(self, account_id=None):
        return list(self.open_order_rows)


def test_manual_reduce_open_broker_order_refuses_and_audits(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    trade = SimpleNamespace(
        order=SimpleNamespace(orderId=123, action="BUY", totalQuantity=5, account="DUR123"),
        contract=SimpleNamespace(symbol="AAA"),
    )
    broker = OpenOrderMemoryBroker(
        0.0,
        positions={"AAA": 5.0},
        last_prices={"AAA": 100.0},
        open_orders=[trade],
    )
    monkeypatch.setattr("app.live.control.stop_worker_timer_and_wait_idle", lambda **kwargs: "inactive")

    with pytest.raises(RuntimeError, match="order drain verification failed"):
        execute_reduce_to_budget(
            broker,
            budget_usd=0.0,
            dry_run=False,
            paths=paths,
            pause_worker=True,
            now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        )

    assert broker.orders == []
    rows = [json.loads(line) for line in paths.audit_log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    blocked = [row for row in rows if row.get("event_type") == "manual_maintenance_blocked"]
    assert len(blocked) == 1
    assert blocked[0]["cause"] == "manual_order_drain_blocked"
    assert blocked[0]["payload"]["worker_timer"] == "left_stopped"
    assert (tmp_path / "live-worker.pause").exists()


def test_manual_worker_pause_writes_pause_file_and_resume_restores(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    monkeypatch.setattr("app.live.control.stop_worker_timer_and_wait_idle", lambda **kwargs: "inactive")
    monkeypatch.setattr("app.live.control.systemd_active_state", lambda unit: "active")
    starts: list[list[str]] = []
    monkeypatch.setattr(
        "app.live.paper_reset.systemctl",
        lambda args, *, dry_run=False: starts.append(list(args)),
    )

    pause = _pause_live_worker(paths, dry_run=False)

    assert pause["created_pause"] is True
    assert pause["timer_was_active"] is True
    assert (tmp_path / "live-worker.pause").exists()

    _resume_live_worker(pause, dry_run=False)

    assert not (tmp_path / "live-worker.pause").exists()
    assert starts == [["start", "live-worker.timer"]]


def test_manual_worker_pause_preserves_preexisting_operator_pause(tmp_path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    pause_path = tmp_path / "live-worker.pause"
    pause_path.write_text('{"reason":"operator"}' + chr(10), encoding="utf-8")
    monkeypatch.setattr("app.live.control.stop_worker_timer_and_wait_idle", lambda **kwargs: "inactive")
    monkeypatch.setattr("app.live.control.systemd_active_state", lambda unit: "active")
    starts: list[list[str]] = []
    monkeypatch.setattr(
        "app.live.paper_reset.systemctl",
        lambda args, *, dry_run=False: starts.append(list(args)),
    )

    pause = _pause_live_worker(paths, dry_run=False)
    _resume_live_worker(pause, dry_run=False)

    assert pause["created_pause"] is False
    assert pause_path.exists()
    assert starts == []


def test_manual_reduce_rechecks_trading_gate_before_each_order(tmp_path) -> None:
    paths = _paths(tmp_path)
    config = load_live_config(paths.config_path)
    config.symbols = ["AAA", "BBB"]
    config.assets = [SymbolParams("AAA"), SymbolParams("BBB")]
    save_live_config(paths.config_path, config)

    class DisableAfterFirstOrderBroker(InMemoryBroker):
        def place_market_order(self, symbol: str, side: str, quantity: float):
            result = super().place_market_order(symbol, side, quantity)
            updated = load_live_config(paths.config_path)
            updated.trading_enabled = False
            save_live_config(paths.config_path, updated)
            return result

    broker = DisableAfterFirstOrderBroker(
        0.0,
        positions={"AAA": 2.0, "BBB": 3.0},
        last_prices={"AAA": 100.0, "BBB": 50.0},
    )

    with pytest.raises(RuntimeError, match="Trading is disabled"):
        execute_reduce_to_budget(
            broker,
            budget_usd=0.0,
            dry_run=False,
            paths=paths,
            pause_worker=False,
            now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        )

    assert len(broker.orders) == 1
    rows = [json.loads(line) for line in paths.audit_log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    blocked = [row for row in rows if row.get("event_type") == "control_gate_blocked_order"]
    assert blocked
    assert blocked[-1]["payload"]["decision"] == "Order blocked because trading was disabled during manual maintenance"


def test_manual_reduce_preserves_concurrent_allocation_approval(tmp_path) -> None:
    paths = _paths(tmp_path)
    config = load_live_config(paths.config_path)
    config.symbols = ["AAA", "BBB"]
    config.assets = [SymbolParams("AAA"), SymbolParams("BBB")]
    save_live_config(paths.config_path, config)
    paths.state_path.write_text(
        json.dumps({
            "assets": {},
            "allocation_target_set": {
                "target_set_id": "targets-1",
                "budget_usd": 1000.0,
                "latest_budget_drift": {
                    "over_budget": True,
                    "estimated_cost_usd": 1100.0,
                    "difference_usd": 100.0,
                },
            },
        }),
        encoding="utf-8",
    )

    class ApproveAfterFirstOrderBroker(InMemoryBroker):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.observed_after_first_order = None

        def place_market_order(self, symbol: str, side: str, quantity: float):
            result = super().place_market_order(symbol, side, quantity)
            if str(symbol).upper() == "AAA":
                approve_allocation_target_drift(paths)
            elif str(symbol).upper() == "BBB":
                self.observed_after_first_order = json.loads(paths.state_path.read_text(encoding="utf-8"))
            return result

    broker = ApproveAfterFirstOrderBroker(
        0.0,
        positions={"AAA": 2.0, "BBB": 3.0},
        last_prices={"AAA": 100.0, "BBB": 50.0},
    )

    result = execute_reduce_to_budget(
        broker,
        budget_usd=0.0,
        dry_run=False,
        paths=paths,
        pause_worker=False,
        now=datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
    )

    assert result["executed"] is True
    observed = broker.observed_after_first_order
    assert observed["orders_today"] == 1
    assert observed["orders_today_by_symbol"] == {"AAA": 1}
    assert observed["allocation_target_set"]["drift_status"] == "approved_over_budget"
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    target = state["allocation_target_set"]
    assert target["drift_status"] == "approved_over_budget"
    assert target["budget_drift_approval"]["approved_estimated_cost_usd"] == 1100.0


def test_quiescence_rejects_position_change() -> None:
    class ChangingBroker:
        def __init__(self):
            self.reads = 0

        def get_open_orders(self, account_id=None):
            return []

        def get_positions(self, account_id=None):
            self.reads += 1
            return {"AAA": 5.0 if self.reads == 1 else 4.0}

    with pytest.raises(RuntimeError, match="positions are not stable"):
        verify_broker_ordering_quiescent(
            ChangingBroker(),
            account_id="DUR123",
            settle_seconds=0.0,
            sleep_fn=lambda seconds: None,
        )


def test_quiescence_rechecks_orders_after_settle_window() -> None:
    class AppearingOrderBroker:
        def __init__(self):
            self.open_reads = 0

        def get_open_orders(self, account_id=None):
            self.open_reads += 1
            if self.open_reads == 1:
                return []
            return [SimpleNamespace(order=SimpleNamespace(orderId=9), contract=SimpleNamespace(symbol="AAA"))]

        def get_positions(self, account_id=None):
            return {"AAA": 5.0}

    with pytest.raises(RuntimeError, match="appeared during stability verification"):
        verify_broker_ordering_quiescent(
            AppearingOrderBroker(),
            account_id="DUR123",
            settle_seconds=0.0,
            sleep_fn=lambda seconds: None,
        )


def test_quiescent_broker_returns_stable_summary() -> None:
    broker = OpenOrderMemoryBroker(0.0, positions={"AAA": 5.0}, last_prices={"AAA": 100.0})

    result = verify_broker_ordering_quiescent(
        broker,
        account_id="DUR123",
        settle_seconds=0.0,
        sleep_fn=lambda seconds: None,
    )

    assert result["open_order_count"] == 0
    assert result["position_symbols"] == 1


def test_scoped_cancellation_waits_until_order_disappears() -> None:
    class DrainBroker:
        def __init__(self):
            self.rows = [
                SimpleNamespace(
                    order=SimpleNamespace(orderId=11, action="SELL", totalQuantity=5),
                    contract=SimpleNamespace(symbol="AAA"),
                )
            ]
            self.cancelled: list[str] = []

        def get_open_orders(self, account_id=None):
            return list(self.rows)

        def cancel_order(self, order_id, account_id=None):
            self.cancelled.append(str(order_id))
            self.rows = []

        def get_positions(self, account_id=None):
            return {"AAA": 5.0}

    broker = DrainBroker()

    result = cancel_scoped_open_orders_and_verify(
        broker,
        account_id="DUR123",
        symbols={"AAA"},
        timeout_seconds=5,
        poll_seconds=0.1,
        settle_seconds=0.0,
        sleep_fn=lambda seconds: None,
    )

    assert broker.cancelled == ["11"]
    assert result["cancelled_order_ids"] == ["11"]
    assert result["open_order_count"] == 0


def test_scoped_cancellation_leaves_unrelated_manual_orders_alone() -> None:
    class MixedBroker:
        def __init__(self):
            self.rows = [
                SimpleNamespace(
                    order=SimpleNamespace(orderId=11),
                    contract=SimpleNamespace(symbol="AAA"),
                ),
                SimpleNamespace(
                    order=SimpleNamespace(orderId=22),
                    contract=SimpleNamespace(symbol="BBB"),
                ),
            ]
            self.cancelled: list[str] = []

        def get_open_orders(self, account_id=None):
            return list(self.rows)

        def cancel_order(self, order_id, account_id=None):
            self.cancelled.append(str(order_id))
            self.rows = [row for row in self.rows if row.order.orderId != int(order_id)]

        def get_positions(self, account_id=None):
            return {"AAA": 5.0, "BBB": 1.0}

    broker = MixedBroker()

    result = cancel_scoped_open_orders_and_verify(
        broker,
        account_id="DUR123",
        symbols={"AAA"},
        timeout_seconds=5,
        poll_seconds=0.1,
        settle_seconds=0.0,
        sleep_fn=lambda seconds: None,
    )

    assert broker.cancelled == ["11"]
    assert result["cancelled_order_ids"] == ["11"]
    assert [row.order.orderId for row in broker.rows] == [22]
