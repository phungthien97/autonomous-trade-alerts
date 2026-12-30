import json
from datetime import datetime, timezone

from app.audit.log import AuditLog
from app.live.baseline_reset import (
    archive_live_state,
    clear_experiment_files,
    preserve_post_flatten_audit,
    write_clean_baseline_state,
)
from app.live.config import LiveConfig, SymbolParams, load_live_config, save_live_config
from app.paths import LivePaths


def _paths(tmp_path):
    paths = LivePaths(project_root=tmp_path, account_id="U1")
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            symbols=["AAA", "BBB"],
            total_cash=900_000,
            trading_budget_usd=800_000,
            assets=[SymbolParams("AAA", 1.0, 1.5), SymbolParams("BBB", 1.0, 1.0)],
        ),
    )
    return paths


def test_archive_clear_and_write_clean_baseline_state(tmp_path):
    paths = _paths(tmp_path)
    paths.state_path.write_text(json.dumps({"assets": {"AAA": {"shares": 100, "peak": 10}}}), encoding="utf-8")
    paths.audit_dir.mkdir(parents=True, exist_ok=True)
    AuditLog(paths.audit_log_path).append("fill", {"symbol": "AAA", "side": "SELL"})
    for name in ("allocation.json", "capital_plan.json", "idempotency.json", "baseline_value.csv"):
        (paths.state_dir / name).write_text("{}", encoding="utf-8")
    picker = paths.state_dir.parent / "picker"
    picker.mkdir(parents=True)
    (picker / "active_selection.json").write_text('{"symbols": []}', encoding="utf-8")

    archive = archive_live_state(paths, tmp_path / "backups", label="item7-test")
    assert (archive / "live-pre-reset" / "config.json").exists()
    assert (archive / "picker-pre-reset" / "active_selection.json").exists()
    preserved = preserve_post_flatten_audit(paths, archive)
    assert preserved is not None and preserved.exists()
    removed = clear_experiment_files(paths)
    assert "allocation.json" in removed
    assert not (paths.state_dir / "allocation.json").exists()

    started = datetime(2027, 1, 4, 14, 35, tzinfo=timezone.utc)
    out = write_clean_baseline_state(
        paths,
        capital_usd=10_000,
        symbols=["AAA", "BBB"],
        started_at=started,
        archive_dir=archive,
    )
    config = load_live_config(paths.config_path)
    assert config.trading_budget_usd == 10_000
    assert config.assets[0].buy_rise_pct == 1.0
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["assets"]["AAA"]["shares"] == 0
    assert state["assets"]["AAA"]["cash"] == 5000
    assert state["trading_budget_usd"] == 10_000
    metadata = json.loads(paths.baseline_validation_path.read_text(encoding="utf-8"))
    assert metadata["initial_capital_usd"] == 10_000
    assert metadata["symbols"] == ["AAA", "BBB"]
    events = AuditLog(paths.audit_log_path).read_all()
    assert len(events) == 1
    assert events[0]["event_type"] == "baseline_reset"
    assert events[0]["account_id"] == "U1"
    assert out["metadata"]["share_sizing"] == "whole_shares"
