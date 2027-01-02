import hashlib
import json
import tarfile
from datetime import datetime, timezone
from pathlib import Path

from app.live.state_backup import (
    backup_name_for,
    create_state_backup,
    load_latest_manifest,
    manifest_path_for,
    prune_state_backups,
)
import scripts.backup_paper_state as backup_script
from scripts.backup_paper_state import main as backup_main


def _state_root(tmp_path: Path) -> Path:
    root = tmp_path / "state"
    (root / "accounts" / "DUR235447" / "live").mkdir(parents=True)
    (root / "accounts" / "DUR235447" / "live" / "config.json").write_bytes(b'{"mode":"broker_paper"}\n')
    (root / "accounts" / "DUR235447" / "live" / "audit.jsonl").write_bytes(b'{"event":"x"}\n')
    (root / "bot_accounts.json").write_bytes(b'{"accounts":[]}\n')
    (root / "live-worker.pause").write_text("{}\n")
    (root / ".maintenance.lock").write_text("lock\n")
    (root / "scratch.tmp").write_text("temporary\n")
    (root / "backups" / "item7-reset").mkdir(parents=True)
    (root / "backups" / "item7-reset" / "old.json").write_text("old\n")
    return root


def test_state_backup_archives_operational_state_and_manifest(tmp_path) -> None:
    root = _state_root(tmp_path)
    moment = datetime(2027, 1, 2, 18, 0, tzinfo=timezone.utc)

    manifest = create_state_backup(root, now=moment, retention_count=30)

    archive = Path(manifest["archive_path"])
    assert archive.name == "paper-state-20270102T180000Z.tar.gz"
    assert archive.is_file()
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == manifest["archive"]["sha256"]
    assert manifest["archive"]["verified"] is True
    assert manifest["input"]["file_count"] == 3
    assert manifest["input"]["vanished_files"] == []
    assert "not transactional across files" in manifest["snapshot_consistency"]

    with tarfile.open(archive, "r:gz") as tar:
        names = set(tar.getnames())
        assert "state/accounts/DUR235447/live/config.json" in names
        assert "state/accounts/DUR235447/live/audit.jsonl" in names
        assert "state/bot_accounts.json" in names
        assert "state/live-worker.pause" not in names
        assert "state/.maintenance.lock" not in names
        assert "state/scratch.tmp" not in names
        assert not any(name.startswith("state/backups/") for name in names)
        member = tar.extractfile("state/accounts/DUR235447/live/config.json")
        assert member is not None
        assert member.read() == b'{"mode":"broker_paper"}\n'

    sidecar = manifest_path_for(archive)
    assert json.loads(sidecar.read_text())["archive"]["sha256"] == manifest["archive"]["sha256"]
    assert load_latest_manifest(archive.parent)["archive_name"] == archive.name


def test_state_backup_dry_run_does_not_write(tmp_path) -> None:
    root = _state_root(tmp_path)
    out_dir = tmp_path / "backup-output"

    manifest = create_state_backup(root, output_dir=out_dir, dry_run=True)

    assert manifest["dry_run"] is True
    assert manifest["input"]["file_count"] == 3
    assert not out_dir.exists()


def test_state_backup_rejects_input_over_safety_limit(tmp_path) -> None:
    root = _state_root(tmp_path)

    try:
        create_state_backup(root, max_input_bytes=10)
    except ValueError as exc:
        assert "safety limit" in str(exc)
    else:
        raise AssertionError("expected backup input safety-limit failure")


def test_prune_state_backups_removes_only_oldest_tool_archives(tmp_path) -> None:
    out_dir = tmp_path / "state-snapshots"
    out_dir.mkdir()
    names = [
        "paper-state-20270101T000000Z.tar.gz",
        "paper-state-20270102T000000Z.tar.gz",
        "paper-state-20270103T000000Z.tar.gz",
    ]
    for name in names:
        (out_dir / name).write_text("archive")
        (out_dir / (name + ".manifest.json")).write_text("{}")
    unrelated = out_dir / "item7-pre-reset-20270101.tar.gz"
    unrelated.write_text("keep")

    removed = prune_state_backups(out_dir, retention_count=2)

    assert removed == [names[0]]
    assert not (out_dir / names[0]).exists()
    assert not (out_dir / (names[0] + ".manifest.json")).exists()
    assert (out_dir / names[1]).exists()
    assert (out_dir / names[2]).exists()
    assert unrelated.exists()


def test_backup_paper_state_cli_writes_archive(tmp_path) -> None:
    root = _state_root(tmp_path)
    out_dir = tmp_path / "backups-out"

    assert backup_main(["--state-root", str(root), "--output-dir", str(out_dir)]) == 0
    assert list(out_dir.glob("paper-state-*.tar.gz"))
    assert (out_dir / "latest-manifest.json").exists()


def test_backup_paper_state_failure_attempts_operator_email(monkeypatch, capsys, tmp_path) -> None:
    calls = []

    def send(subject, body):
        calls.append((subject, body))
        return True

    monkeypatch.setattr(backup_script, "send_signal_email", send)
    missing = tmp_path / "missing-state-root"

    assert backup_main(["--state-root", str(missing)]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["alert_email_sent"] is True
    assert calls and calls[0][0] == "[PAPER] State backup failed"
    assert "operational-state backup failed" in calls[0][1]
    assert str(missing) in calls[0][1]
