import json
from datetime import datetime, timezone

import pytest

import app.atomic as atomic
from app.atomic import backup_path_for, write_json_atomic
from app.audit.log import AuditLog


def test_interrupted_json_write_leaves_previous_active_file_intact(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    write_json_atomic(target, {"version": 1, "assets": {}})
    before = target.read_bytes()

    def fail_replace(_source, _target, *, attempts=6):
        raise RuntimeError("simulated crash before rename")

    monkeypatch.setattr(atomic, "replace_with_retry", fail_replace)
    with pytest.raises(RuntimeError, match="simulated crash"):
        write_json_atomic(target, {"version": 2, "corrupted": True})

    assert target.read_bytes() == before
    assert json.loads(target.read_text(encoding="utf-8"))["version"] == 1
    assert not list(tmp_path.glob("*.tmp"))


def test_atomic_json_write_retains_single_generation_backup(tmp_path):
    target = tmp_path / "config.json"
    write_json_atomic(target, {"value": 1})
    write_json_atomic(target, {"value": 2}, backup=True)

    assert json.loads(target.read_text(encoding="utf-8")) == {"value": 2}
    assert json.loads(backup_path_for(target).read_text(encoding="utf-8")) == {"value": 1}


def test_audit_prune_failure_never_exposes_partial_jsonl(tmp_path, monkeypatch):
    path = tmp_path / "events.jsonl"
    old_row = {"ts": "2024-01-01T00:00:00+00:00", "event_type": "old", "payload": {}}
    new_row = {"ts": "2026-01-01T00:00:00+00:00", "event_type": "new", "payload": {}}
    original_text = "".join(json.dumps(row) + "\n" for row in (old_row, new_row))
    path.write_text(original_text, encoding="utf-8")
    original_replace = atomic.replace_with_retry

    def fail_only_active_replace(source, target, *, attempts=6):
        if target == path:
            raise RuntimeError("simulated prune interruption")
        return original_replace(source, target, attempts=attempts)

    monkeypatch.setattr(atomic, "replace_with_retry", fail_only_active_replace)
    log = AuditLog(path)
    with pytest.raises(RuntimeError, match="simulated prune interruption"):
        log.prune(now=datetime(2026, 1, 2, tzinfo=timezone.utc), years=1)

    assert path.read_text(encoding="utf-8") == original_text
    assert not list(tmp_path.glob("*.tmp"))

    monkeypatch.setattr(atomic, "replace_with_retry", original_replace)
    assert log.prune(now=datetime(2026, 1, 2, tzinfo=timezone.utc), years=1) == 1
    rows = log.read_all()
    assert [row["event_type"] for row in rows] == ["new"]
    assert backup_path_for(path).read_text(encoding="utf-8") == original_text


@pytest.mark.parametrize("kind", ["config", "state", "risk", "capital_plan"])
def test_corrupt_control_plane_file_fails_closed_with_visible_incident(tmp_path, monkeypatch, kind):
    import app.paths as paths_module
    from app import live_worker
    from app.live.config import LiveConfig, save_live_config

    monkeypatch.setattr(live_worker, "ROOT", tmp_path)
    monkeypatch.setattr(paths_module, "ROOT", tmp_path)
    monkeypatch.setenv("BOT_DEPLOYMENT", "paper")
    monkeypatch.setenv("BOT_STATE_ROOT", str(tmp_path))

    state_dir = tmp_path / "state_live"
    state_dir.mkdir()
    save_live_config(state_dir / "config.json", LiveConfig(trading_budget_usd=1000.0))
    (state_dir / "state.json").write_text('{"assets": {}}', encoding="utf-8")
    (state_dir / "risk.json").write_text('{"trading_enabled": true, "open_incident": null}', encoding="utf-8")
    (state_dir / f"{kind}.json").write_text('{"truncated": ', encoding="utf-8")

    alerts = []
    monkeypatch.setattr(
        live_worker,
        "notify_live_event",
        lambda alert_kind, body, flags=None, **_kwargs: alerts.append((alert_kind, body)) or True,
    )

    assert live_worker.main(["--mode", "broker_paper", "--broker", "memory"]) == 1

    incident = json.loads((state_dir / "integrity_incident.json").read_text(encoding="utf-8"))
    assert incident["kind"] == kind
    assert incident["path"].endswith(f"{kind}.json")
    assert "fail-closed" in incident["decision"]

    last_cycle = json.loads((state_dir / "last_cycle.json").read_text(encoding="utf-8"))
    assert last_cycle["ok"] is False
    assert last_cycle["error"] == "state_integrity_failure"
    assert (state_dir / "outage.json").is_file()
    assert alerts and alerts[0][0] == "risk_alert"

    audit_rows = [
        json.loads(line)
        for line in (state_dir / "audit" / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(row["event_type"] == "state_integrity_failure" for row in audit_rows)
