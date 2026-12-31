import gzip
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.accounts import AccountRegistry, BotAccount
from app.picker.artifact_retention import (
    COMPACT_FORMAT,
    compact_gzip_path_for,
    detail_path_for,
    enforce_ranking_artifact_retention,
    write_gzip_verified,
    write_ranking_report_pair,
)


def _payload(run_id: str) -> dict:
    return {
        "run_id": run_id,
        "ranked": [
            {
                "symbol": "AAPL",
                "reason": "",
                "monthly_results": [
                    {
                        "month": "2026-01",
                        "strategy_return": 0.01,
                        "fees_paid": 1.25,
                        "slippage_paid": 2.5,
                        "round_trips": 1,
                        "orders": [{"side": "BUY", "shares": 1}],
                        "reasons": [{"bar": 1, "reason": "seed"}],
                    }
                ],
            }
        ],
        "selected": [{"symbol": "AAPL", "edge": -0.01}],
    }


def test_write_ranking_report_pair_splits_compact_summary_and_exact_detail(tmp_path: Path) -> None:
    payload = _payload("20261226_054501")
    report_path = Path(write_ranking_report_pair(tmp_path, payload["run_id"], payload))

    compact = json.loads(report_path.read_text(encoding="utf-8"))
    month = compact["ranked"][0]["monthly_results"][0]
    assert compact["artifact_format"] == COMPACT_FORMAT
    assert compact["detail_artifact"] == "20261226_054501.detail.json.gz"
    assert compact["compact_omitted_fields"] == ["orders", "reasons"]
    assert "orders" not in month
    assert "reasons" not in month
    assert month["fees_paid"] == 1.25
    assert month["round_trips"] == 1

    detail_path = detail_path_for(report_path)
    detail = json.loads(gzip.decompress(detail_path.read_bytes()).decode("utf-8"))
    detail_month = detail["ranked"][0]["monthly_results"][0]
    assert detail == payload
    assert detail_month["orders"] == [{"side": "BUY", "shares": 1}]
    assert detail_month["reasons"] == [{"bar": 1, "reason": "seed"}]


def test_legacy_migration_is_dry_run_by_default_and_execute_preserves_exact_detail(tmp_path: Path) -> None:
    payload = _payload("20261226_054501")
    path = tmp_path / "20261226_054501.json"
    original = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    path.write_bytes(original)
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)

    dry_run = enforce_ranking_artifact_retention(tmp_path, now=now, uncompressed_compact_reports=13)
    assert dry_run["execute"] is False
    assert dry_run["summary"]["actions_by_type"]["migrate_legacy_report"] == 1
    assert path.read_bytes() == original
    assert not detail_path_for(path).is_file()

    executed = enforce_ranking_artifact_retention(tmp_path, execute=True, now=now, uncompressed_compact_reports=13)
    row = next(row for row in executed["actions"] if row["action"] == "migrate_legacy_report")
    assert row["status"] == "completed"
    assert row["result"]["source_sha256"] == row["result"]["detail_sha256_uncompressed"]
    assert gzip.decompress(detail_path_for(path).read_bytes()) == original

    compact = json.loads(path.read_text(encoding="utf-8"))
    month = compact["ranked"][0]["monthly_results"][0]
    assert compact["artifact_format"] == COMPACT_FORMAT
    assert "orders" not in month
    assert "reasons" not in month
    assert month["slippage_paid"] == 2.5


def test_older_compact_reports_are_compressed_after_operational_window(tmp_path: Path) -> None:
    for run_id in ("20261205_051531", "20261226_054501"):
        write_ranking_report_pair(tmp_path, run_id, _payload(run_id))
    old_path = tmp_path / "20261205_051531.json"
    old_bytes = old_path.read_bytes()
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)

    result = enforce_ranking_artifact_retention(
        tmp_path,
        execute=True,
        now=now,
        uncompressed_compact_reports=1,
    )
    row = next(row for row in result["actions"] if row["action"] == "compress_compact_report")
    assert row["status"] == "completed"
    compressed = compact_gzip_path_for(old_path)
    assert not old_path.exists()
    assert compressed.is_file()
    assert gzip.decompress(compressed.read_bytes()) == old_bytes
    assert (tmp_path / "20261226_054501.json").is_file()
    assert not (tmp_path / "20261226_054501.json.gz").exists()


def test_detail_prune_respects_protected_active_run(tmp_path: Path) -> None:
    detail = tmp_path / "20240101_000000.detail.json.gz"
    write_gzip_verified(detail, b'{"run_id":"20240101_000000"}\n')
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)

    protected = enforce_ranking_artifact_retention(
        tmp_path,
        execute=True,
        now=now,
        protected_run_ids=["20240101_000000"],
        detail_retention_days=730,
    )
    assert not protected["actions"]
    assert detail.is_file()

    unprotected = enforce_ranking_artifact_retention(
        tmp_path,
        execute=True,
        now=now,
        detail_retention_days=730,
    )
    assert unprotected["summary"]["actions_by_type"]["prune_detail_archive"] == 1
    assert not detail.exists()


def test_latest_compressed_report_is_protected_even_when_no_uncompressed_json(tmp_path: Path) -> None:
    run_id = "20240101_000000"
    write_gzip_verified(tmp_path / f"{run_id}.json.gz", b'{"run_id":"20240101_000000"}\n')
    detail = tmp_path / f"{run_id}.detail.json.gz"
    write_gzip_verified(detail, b'{"run_id":"20240101_000000","detail":true}\n')

    result = enforce_ranking_artifact_retention(
        tmp_path,
        execute=True,
        now=datetime(2026, 1, 2, tzinfo=timezone.utc),
        detail_retention_days=730,
    )
    assert not result["actions"]
    assert detail.is_file()
    assert run_id in result["protected_run_ids"]


def test_compact_report_without_detail_is_reported_as_error(tmp_path: Path) -> None:
    payload = _payload("20261226_054501")
    report_path = Path(write_ranking_report_pair(tmp_path, payload["run_id"], payload))
    detail_path_for(report_path).unlink()

    result = enforce_ranking_artifact_retention(
        tmp_path,
        now=datetime(2026, 12, 27, tzinfo=timezone.utc),
    )
    assert result["status"] == "error"
    assert result["errors"][0]["error"] == "compact_report_missing_detail_archive"


def test_cli_all_accounts_execute_writes_aggregate_report(tmp_path: Path) -> None:
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        "A1": BotAccount("A1", "Paper", 1000, "automatic", "ready"),
    })
    picker = tmp_path / "accounts" / "A1" / "picker"
    runs = picker / "ranking_runs"
    runs.mkdir(parents=True)
    run_id = "20261226_054501"
    (picker / "active_selection.json").write_text(json.dumps({"run_id": run_id}), encoding="utf-8")
    original = (json.dumps(_payload(run_id), indent=2) + "\n").encode("utf-8")
    report_path = runs / f"{run_id}.json"
    report_path.write_bytes(original)

    script = Path(__file__).resolve().parents[1] / "scripts" / "report_picker_artifact_retention.py"
    completed = subprocess.run(
        [
            sys.executable,
            str(script),
            "--state-root",
            str(tmp_path),
            "--all-accounts",
            "--execute",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr + completed.stdout
    assert "account=A1" in completed.stdout
    aggregate_path = tmp_path / "picker_artifact_reports" / "item16" / "all-accounts" / "latest.json"
    aggregate = json.loads(aggregate_path.read_text(encoding="utf-8"))
    assert aggregate["status"] == "ok"
    assert aggregate["execute"] is True
    assert aggregate["account_count"] == 1
    account_report = aggregate["accounts"]["A1"]
    assert account_report["summary"]["actions_by_type"]["migrate_legacy_report"] == 1
    assert gzip.decompress((runs / f"{run_id}.detail.json.gz").read_bytes()) == original
    assert json.loads(report_path.read_text(encoding="utf-8"))["artifact_format"] == COMPACT_FORMAT
