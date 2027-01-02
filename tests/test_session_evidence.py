import json
import subprocess
import sys
from pathlib import Path

from app.live.session_evidence import analyze_regular_session_evidence, evidence_analysis_exit_code


def _write_artifact(directory: Path, name: str, payload: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(json.dumps(payload), encoding="utf-8")


def _artifact(
    label: str,
    generated: str,
    *,
    queue_rows: int = 0,
    regular: bool = False,
    expiry: bool = False,
    queue_fill: bool = False,
    stale_fill: bool = False,
    fresh: bool = False,
    stale_hourly: bool = False,
    missing_freshness: bool = False,
    cycle_at: str | None = None,
) -> dict:
    return {
        "generated_at_utc": generated,
        "artifact_label": label,
        "status": "test",
        "assessment": {
            "regular_data_cycle_observed": regular,
            "expiry_evidence_present": expiry,
            "queue_fill_detected": queue_fill,
            "stale_decision_fill_detected": stale_fill,
            "fresh_regular_hourly_cycle_observed": fresh,
            "stale_hourly_rejection_observed": stale_hourly,
            "regular_cycle_missing_hourly_freshness": missing_freshness,
        },
        "file_errors": {},
        "queue": {"row_count": queue_rows, "rows": []},
        "last_cycle": {"at_utc": cycle_at or generated, "price_source": "ibkr_rth_hourly" if regular else "ibkr_unavailable"},
        "audit": {"stale_outside_rth_expiry_count": 1 if expiry else 0, "stale_decision_fill_count": 1 if stale_fill else 0},
        "hourly_freshness": {
            "present": fresh or stale_hourly,
            "policy": "paper_delayed_accepted" if fresh or stale_hourly else None,
            "expected_bar_end_at": "2027-01-04T15:00:00+00:00" if fresh or stale_hourly else None,
            "stale_symbols": ["AAA"] if stale_hourly else [],
            "fresh_regular_cycle_observed": fresh,
            "stale_rejection_observed": stale_hourly,
            "regular_cycle_missing_metadata": missing_freshness,
        },
    }


def test_positive_queue_and_freshness_evidence_is_summarized(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    _write_artifact(
        artifact_dir,
        "20270104T142000Z-preopen.json",
        _artifact("preopen", "2027-01-04T14:20:00+00:00", queue_rows=1),
    )
    _write_artifact(
        artifact_dir,
        "20270104T152500Z-postopen-1525.json",
        _artifact(
            "postopen-1525",
            "2027-01-04T15:25:00+00:00",
            regular=True,
            expiry=True,
            fresh=True,
            cycle_at="2027-01-04T15:20:00+00:00",
        ),
    )

    report = analyze_regular_session_evidence(artifact_dir)

    assert report["status"] == "positive_queue_and_freshness_evidence"
    assert report["artifact_count"] == 2
    assert report["assessment"]["queue_evidence_status"] == "expiry_evidence_present"
    assert report["assessment"]["hourly_freshness_status"] == "fresh_regular_cycle_observed"
    assert report["queue"]["first_expiry_evidence"]["label"] == "postopen-1525"
    assert report["hourly_freshness"]["first_fresh_evidence"]["last_cycle_at_utc"] == "2027-01-04T15:20:00+00:00"
    assert report["hourly_freshness"]["policies_observed"] == ["paper_delayed_accepted"]
    assert evidence_analysis_exit_code(report) == 0


def test_stale_hourly_rejection_is_evidence_not_an_incident(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    _write_artifact(
        artifact_dir,
        "20270104T152500Z-postopen-1525.json",
        _artifact(
            "postopen-1525",
            "2027-01-04T15:25:00+00:00",
            regular=True,
            stale_hourly=True,
        ),
    )

    report = analyze_regular_session_evidence(artifact_dir)

    assert report["status"] == "regular_cycle_observed_waiting_for_evidence"
    assert report["assessment"]["hourly_freshness_status"] == "stale_rejection_evidence_only"
    assert report["hourly_freshness"]["stale_symbols_observed"] == ["AAA"]
    assert evidence_analysis_exit_code(report) == 0


def test_queue_fill_evidence_is_an_incident(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    _write_artifact(
        artifact_dir,
        "20270104T152500Z-postopen-1525.json",
        _artifact("postopen-1525", "2027-01-04T15:25:00+00:00", regular=True, queue_fill=True),
    )

    report = analyze_regular_session_evidence(artifact_dir)

    assert report["status"] == "incident_queue_fill_detected"
    assert report["queue"]["first_queue_fill_incident"]["label"] == "postopen-1525"
    assert evidence_analysis_exit_code(report) == 2


def test_malformed_artifacts_require_review_and_latest_files_are_ignored(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    (artifact_dir / "broken.json").write_text("{not json", encoding="utf-8")
    _write_artifact(
        artifact_dir,
        "latest-postopen.json",
        _artifact("postopen", "2027-01-04T15:25:00+00:00", regular=True, queue_fill=True),
    )

    report = analyze_regular_session_evidence(artifact_dir)

    assert report["status"] == "review_required_evidence"
    assert report["artifact_count"] == 0
    assert "broken.json" in report["load_errors"]
    assert report["assessment"]["queue_fill_detected"] is False
    assert evidence_analysis_exit_code(report) == 1


def test_cli_writes_analysis_and_prints_component_statuses(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    out_path = tmp_path / "analysis" / "session-open-analysis-test.json"
    _write_artifact(
        artifact_dir,
        "20270104T152500Z-postopen-1525.json",
        _artifact("postopen-1525", "2027-01-04T15:25:00+00:00", regular=True, expiry=True, fresh=True),
    )
    script = Path(__file__).resolve().parents[1] / "scripts" / "analyze_regular_session_open_evidence.py"

    result = subprocess.run(
        [sys.executable, str(script), "--artifact-dir", str(artifact_dir), "--out", str(out_path)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "status=positive_queue_and_freshness_evidence" in result.stdout
    assert "queue_evidence=expiry_evidence_present" in result.stdout
    assert "hourly_evidence=fresh_regular_cycle_observed" in result.stdout
    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert written["artifact_count"] == 1
