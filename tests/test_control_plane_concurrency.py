import json
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timezone

from app.atomic import FileLock
from app.audit.log import AuditLog
from app.broker import InMemoryBroker
from app.live.config import LiveConfig, SymbolParams, load_live_config, save_live_config, update_live_config
from app.live.control import _publish_state, _record_counted_control_order, disable_trading, set_daily_order_cap, set_trading_budget_usd
from app.live.modes import TradingMode
from app.live.state_merge import MergedStateWriter, merge_state_three_way
from app.live_worker import run_live_once
from app.paths import LivePaths
from app.risk import RiskController


def _paths(tmp_path) -> LivePaths:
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
            trading_enabled=True,
            use_account_cash=True,
            allow_fractional_default=True,
        ),
    )
    return paths


def test_file_lock_is_cross_process(tmp_path):
    lock_path = tmp_path / ".control-plane.lock"
    with FileLock(lock_path, timeout_seconds=0.2):
        code = (
            "from app.atomic import FileLock; "
            f"FileLock(r'{lock_path}', timeout_seconds=0.15).acquire()"
        )
        blocked = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert blocked.returncode != 0
        assert "timed out acquiring lock" in (blocked.stderr + blocked.stdout)
    with FileLock(lock_path, timeout_seconds=0.2):
        pass


def test_midcycle_control_edits_survive_worker_and_disable_blocks_order(tmp_path):
    paths = _paths(tmp_path)
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)

    run_live_once(
        paths,
        broker,
        risk,
        audit,
        t1,
        {"AAA": 100.0},
        {"AAA": "2026-09-23T13:00:00+00:00"},
    )
    assert broker.get_positions().get("AAA", 0.0) == 0.0

    class ControlEditingBroker(InMemoryBroker):
        def __init__(self, inner):
            super().__init__(inner.get_account_snapshot().cash_usd, last_prices={"AAA": 102.0})
            self._inner = inner
            self._edited = False

        def get_positions(self):
            if not self._edited:
                self._edited = True
                disable_trading(paths)
                set_daily_order_cap(paths, 2)
                set_trading_budget_usd(paths, 800.0)

                def add_symbol(cfg):
                    cfg.symbols = [*cfg.symbols, "BBB"]
                    cfg.assets = [*cfg.assets, SymbolParams("BBB", buy_rise_pct=1.5, sell_drop_pct=3.0)]

                update_live_config(paths.config_path, add_symbol)
            return super().get_positions()

    editing_broker = ControlEditingBroker(broker)
    result = run_live_once(
        paths,
        editing_broker,
        risk,
        audit,
        t2,
        {"AAA": 102.0},
        {"AAA": "2026-09-23T14:00:00+00:00"},
    )

    config = load_live_config(paths.config_path)
    assert config.trading_enabled is False
    assert config.daily_order_cap == 2
    assert config.trading_budget_usd == 800.0
    assert config.symbols == ["AAA", "BBB"]
    assert {row.symbol for row in config.assets} == {"AAA", "BBB"}
    assert risk.trading_enabled is False
    assert result["trading_enabled"] is False
    assert editing_broker.get_positions().get("AAA", 0.0) == 0.0
    assert "AAA:trading_disabled" in result["actions"]

    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["trading_budget_usd"] == 800.0
    events = audit.read_all()
    assert any(row["event_type"] == "control_gate_blocked_order" for row in events)
    # The worker did not independently change the budget echo; preserving the
    # operator value is a clean three-way merge rather than a true conflict.


def test_state_three_way_merge_preserves_independent_operator_and_worker_changes():
    base = {
        "assets": {"AAA": {"shares": 1, "peak": 100}},
        "trading_budget_usd": 1000,
        "allocation_change_pending": False,
    }
    operator = json.loads(json.dumps(base))
    operator["trading_budget_usd"] = 800
    operator["allocation_target_set"] = {
        "drift_status": "approved_over_budget",
        "budget_drift_approval": {"approved_estimated_cost_usd": 1200},
    }
    worker = json.loads(json.dumps(base))
    worker["assets"]["AAA"]["peak"] = 105
    worker["cash_usd"] = 900
    worker["trading_budget_usd"] = 900

    merged, conflicts = merge_state_three_way(base, operator, worker)

    assert merged["assets"]["AAA"]["peak"] == 105
    assert merged["cash_usd"] == 900
    assert merged["trading_budget_usd"] == 800
    assert merged["allocation_target_set"]["drift_status"] == "approved_over_budget"
    assert conflicts and conflicts[0]["resolution"] == "operator"



def test_merged_state_writer_preserves_edits_deletes_keys_and_reports_conflicts(tmp_path):
    paths = _paths(tmp_path)
    initial = {
        "assets": {"AAA": {"shares": 1.0, "peak": 100.0}},
        "allocation_target_error": "stale",
        "trading_budget_usd": 1000.0,
    }
    paths.state_path.write_text(json.dumps(initial), encoding="utf-8")
    memory = json.loads(json.dumps(initial))
    writer = MergedStateWriter(paths, memory)

    memory.pop("allocation_target_error")
    assert writer.write() == []
    disk = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert "allocation_target_error" not in disk

    # Independent operator/runtime edits merge without either side being lost.
    disk["allocation_target_set"] = {"drift_status": "approved_over_budget"}
    paths.state_path.write_text(json.dumps(disk), encoding="utf-8")
    memory["orders_today"] = 1
    assert writer.write() == []
    disk = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert disk["orders_today"] == 1
    assert disk["allocation_target_set"]["drift_status"] == "approved_over_budget"

    # A true same-leaf non-operator conflict resolves to runtime state and is
    # visibly returned/audited rather than silently overwriting either input.
    disk["assets"]["AAA"]["peak"] = 101.0
    paths.state_path.write_text(json.dumps(disk), encoding="utf-8")
    memory["assets"]["AAA"]["peak"] = 105.0
    _publish_state(paths, memory, writer, actor="user", cause="test_conflict")
    disk = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert disk["assets"]["AAA"]["peak"] == 105.0
    events = AuditLog(paths.audit_log_path).read_all()
    conflict = next(row for row in events if row["event_type"] == "control_plane_write_conflict")
    assert conflict["payload"]["conflicts"] == [
        {"path": "assets.AAA.peak", "resolution": "worker"}
    ]


def test_merged_state_writer_uses_worker_base_for_preexisting_operator_edits(tmp_path):
    paths = _paths(tmp_path)
    base = {"assets": {"AAA": {"shares": 1.0}}}
    worker_memory = json.loads(json.dumps(base))
    current = json.loads(json.dumps(base))
    current["allocation_target_set"] = {"drift_status": "approved_over_budget"}
    paths.state_path.write_text(json.dumps(current), encoding="utf-8")

    writer = MergedStateWriter(paths, worker_memory, base=base)
    worker_memory["orders_today"] = 1
    assert writer.write() == []

    disk = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert disk["orders_today"] == 1
    assert disk["allocation_target_set"]["drift_status"] == "approved_over_budget"


def test_counted_manual_order_is_durable_before_action_completion(tmp_path):
    paths = _paths(tmp_path)
    memory = {"assets": {}}
    writer = MergedStateWriter(paths, memory)
    now = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)

    count = _record_counted_control_order(
        paths,
        memory,
        symbol="AAA",
        status="filled",
        order_cap=10,
        now=now,
        state_writer=writer,
        actor="user",
        cause="test_manual_order",
    )

    assert count == 1
    disk = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert disk["orders_today"] == 1
    assert disk["orders_today_by_symbol"] == {"AAA": 1}
    assert disk["orders_day"] == "2026-09-23"


def test_config_risk_divergence_fails_closed_and_is_audited(tmp_path):
    paths = _paths(tmp_path)
    risk = RiskController(paths.risk_path)
    # Simulate legacy/crashed divergent controls: config enabled, risk disabled.
    paths.risk_path.write_text(
        json.dumps({"trading_enabled": False, "open_incident": None}),
        encoding="utf-8",
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    audit = AuditLog(paths.audit_log_path)

    result = run_live_once(
        paths,
        broker,
        risk,
        audit,
        datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc),
        {"AAA": 100.0},
        {"AAA": "2026-09-23T13:00:00+00:00"},
    )

    assert result["skipped"] == "trading_disabled"
    assert load_live_config(paths.config_path).trading_enabled is False
    assert risk.trading_enabled is False
    assert any(row["event_type"] == "control_plane_divergence" for row in audit.read_all())


def test_risk_auto_disable_keeps_config_consistent(tmp_path):
    paths = _paths(tmp_path)
    risk = RiskController(paths.risk_path)
    start = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    risk.trigger("broker_position_drift", start)

    assert risk.tick(start.replace(hour=16, minute=1)) is True
    assert risk.trading_enabled is False
    assert load_live_config(paths.config_path).trading_enabled is False
