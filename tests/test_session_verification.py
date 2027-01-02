import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.live.session_verification import build_regular_session_verification, verification_exit_code

ACCOUNT = "DUR235447"


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _live_dir(root: Path) -> Path:
    return root / "accounts" / ACCOUNT / "live"


def _write_base(root: Path, *, queue_rows=None, last_cycle=None) -> Path:
    live = _live_dir(root)
    live.mkdir(parents=True)
    _write_json(live / "queue.json", {"intents": queue_rows or []})
    _write_json(live / "last_cycle.json", last_cycle or {})
    _write_json(live / "state.json", {
        "assets": {"AAA": {"shares": 0.0}},
        "orders_today": 0,
        "orders_today_by_symbol": {},
        "invested_usd": 0.0,
    })
    _write_json(live / "risk.json", {"trading_enabled": True, "open_incident": None})
    _write_json(live / "baseline_validation.json", {
        "status": "active",
        "start_at_utc": "2026-12-31T14:30:00+00:00",
        "initial_capital_usd": 10000.0,
    })
    (live / "audit").mkdir(exist_ok=True)
    (live / "audit" / "events.jsonl").write_text("", encoding="utf-8")
    return live


def _append_audit(live: Path, rows: list[dict]) -> None:
    with (live / "audit" / "events.jsonl").open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def _rth_cycle(actions=None) -> dict:
    return {
        "at_utc": "2027-01-05T15:10:00+00:00",
        "ok": True,
        "error": None,
        "price_source": "ibkr_rth_hourly",
        "actions": actions or [],
    }


def test_parked_queue_before_regular_data_cycle_waits(tmp_path):
    row = {"symbol": "AAA", "side": "BUY", "quantity": 2.0, "bar_ts": "bar", "created_at": "created"}
    _write_base(
        tmp_path,
        queue_rows=[row],
        last_cycle={
            "at_utc": "2027-01-05T13:00:00+00:00",
            "ok": True,
            "price_source": "ibkr_unavailable",
            "skipped": "expected_non_rth_data_unavailable",
        },
    )

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 13, 5, tzinfo=timezone.utc),
    )

    assert report["status"] == "waiting_for_regular_data_cycle"
    assert report["queue"]["row_count"] == 1
    assert report["queue"]["rows"][0]["symbol"] == "AAA"
    assert report["assessment"]["regular_data_cycle_observed"] is False
    assert verification_exit_code(report) == 0


def test_stale_queue_expiry_evidence_is_positive_closure_evidence(tmp_path):
    live = _write_base(tmp_path, last_cycle=_rth_cycle(["queue:AAA:expired", "AAA:filled"]))
    _append_audit(live, [
        {
            "ts": "2027-01-05T15:05:00+00:00",
            "event_type": "queue_dropped",
            "payload": {
                "symbol": "AAA",
                "side": "BUY",
                "quantity": 999.0,
                "reason": "stale_outside_rth_intent",
                "bar_ts": "stale-bar",
            },
        },
        {
            "ts": "2027-01-05T15:06:00+00:00",
            "event_type": "fill",
            "payload": {"symbol": "AAA", "side": "BUY", "quantity": 2.0, "order_id": "1"},
        },
    ])

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 15, 12, tzinfo=timezone.utc),
    )

    assert report["status"] == "expiry_evidence_ok"
    assert report["assessment"]["expiry_evidence_present"] is True
    assert report["assessment"]["queue_fill_detected"] is False
    assert report["audit"]["stale_outside_rth_expiry_count"] == 1
    assert report["audit"]["stale_outside_rth_expiries"][0]["symbol"] == "AAA"
    assert report["audit"]["fill_count"] == 1
    assert verification_exit_code(report) == 0


def test_queue_originated_fill_action_is_an_incident(tmp_path):
    _write_base(tmp_path, last_cycle=_rth_cycle(["queue:AAA:filled"]))

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 15, 12, tzinfo=timezone.utc),
    )

    assert report["status"] == "incident_queue_fill_detected"
    assert report["last_cycle"]["queue_filled_actions"] == ["queue:AAA:filled"]
    assert verification_exit_code(report) == 2


def test_queue_still_present_after_regular_data_cycle_requires_review(tmp_path):
    row = {"symbol": "AAA", "side": "BUY", "quantity": 2.0}
    _write_base(tmp_path, queue_rows=[row], last_cycle=_rth_cycle())

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 15, 12, tzinfo=timezone.utc),
    )

    assert report["status"] == "review_required_queue_still_present"
    assert verification_exit_code(report) == 1


def test_empty_queue_without_expiry_is_not_positive_expiry_evidence(tmp_path):
    _write_base(tmp_path, last_cycle=_rth_cycle())

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 15, 12, tzinfo=timezone.utc),
    )

    assert report["status"] == "no_parked_queue_evidence"
    assert report["assessment"]["expiry_evidence_present"] is False
    assert verification_exit_code(report) == 0


def test_corrupt_evidence_file_requires_review(tmp_path):
    live = _write_base(tmp_path, last_cycle=_rth_cycle())
    (live / "queue.json").write_text("{not json", encoding="utf-8")

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 15, 12, tzinfo=timezone.utc),
    )

    assert report["status"] == "review_required_file_errors"
    assert "queue.json" in report["file_errors"]
    assert verification_exit_code(report) == 1


def test_cli_writes_labelled_evidence_artifacts(tmp_path):
    _write_base(tmp_path, last_cycle=_rth_cycle())
    out_dir = tmp_path / "evidence"
    script = Path(__file__).resolve().parents[1] / "scripts" / "verify_regular_session_open.py"

    result = subprocess.run(
        [
            sys.executable,
            str(script),
            "--state-root",
            str(tmp_path),
            "--account-id",
            ACCOUNT,
            "--label",
            "postopen",
            "--out-dir",
            str(out_dir),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "status=no_parked_queue_evidence" in result.stdout
    assert "hourly_freshness=missing" in result.stdout
    timestamped = [path for path in out_dir.iterdir() if path.name.endswith("-postopen.json") and not path.name.startswith("latest-")]
    assert len(timestamped) == 1
    assert json.loads(timestamped[0].read_text(encoding="utf-8"))["artifact_label"] == "postopen"
    assert (out_dir / "latest-postopen.json").exists()


def test_current_fill_with_prior_session_decision_bar_is_an_incident(tmp_path):
    live = _write_base(tmp_path, last_cycle=_rth_cycle())
    _append_audit(live, [
        {
            "ts": "2027-01-05T15:06:00+00:00",
            "event_type": "fill",
            "payload": {
                "symbol": "AAA",
                "side": "BUY",
                "quantity": 2.0,
                "order_id": "stale",
                "decision_price_bar_ts": "2027-01-02T20:00:00+00:00",
            },
        }
    ])

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 15, 12, tzinfo=timezone.utc),
    )

    assert report["status"] == "incident_stale_decision_fill_detected"
    assert report["assessment"]["stale_decision_fill_detected"] is True
    assert report["audit"]["stale_decision_fill_count"] == 1
    assert report["audit"]["most_recent_regular_open_utc"] == "2027-01-05T14:30:00+00:00"
    assert verification_exit_code(report) == 2


def test_current_session_decision_bar_is_not_stale_queue_evidence(tmp_path):
    live = _write_base(tmp_path, last_cycle=_rth_cycle())
    _append_audit(live, [
        {
            "ts": "2027-01-05T15:06:00+00:00",
            "event_type": "fill",
            "payload": {
                "symbol": "AAA",
                "side": "BUY",
                "quantity": 2.0,
                "order_id": "fresh",
                "decision_price_bar_ts": "2027-01-05T14:30:00+00:00",
            },
        }
    ])

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 15, 12, tzinfo=timezone.utc),
    )

    assert report["assessment"]["stale_decision_fill_detected"] is False
    assert report["audit"]["stale_decision_fill_count"] == 0
    assert verification_exit_code(report) == 0


def _freshness_summary(*, stale: bool = False) -> dict:
    status = "stale_rejected" if stale else "fresh"
    problems = ["bar_end_behind_expected_feed_lag"] if stale else []
    return {
        "policy": "paper_delayed_accepted",
        "evaluated_at_utc": "2027-01-05T15:10:00+00:00",
        "reference_feed_time_utc": "2027-01-05T14:40:00+00:00",
        "expected_bar_end_at": "2027-01-05T15:00:00+00:00",
        "checked_symbol_count": 1,
        "stale_symbol_count": 1 if stale else 0,
        "stale_symbols": ["AAA"] if stale else [],
        "symbols": {
            "AAA": {
                "bar_end_at": "2027-01-05T14:00:00+00:00" if stale else "2027-01-05T15:00:00+00:00",
                "status": status,
                "problems": problems,
                "age_after_bar_end_seconds": 600.0,
                "expected_bar_end_lag_seconds": 3600.0 if stale else 0.0,
            }
        },
    }


def test_fresh_regular_hourly_metadata_is_preserved_and_assessed(tmp_path):
    cycle = _rth_cycle()
    cycle["hourly_price_freshness"] = _freshness_summary()
    _write_base(tmp_path, last_cycle=cycle)

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 15, 12, tzinfo=timezone.utc),
    )

    assert report["hourly_freshness"]["present"] is True
    assert report["hourly_freshness"]["policy"] == "paper_delayed_accepted"
    assert report["hourly_freshness"]["fresh_regular_cycle_observed"] is True
    assert report["hourly_freshness"]["stale_rejection_observed"] is False
    assert report["hourly_freshness"]["symbols"]["AAA"]["status"] == "fresh"
    assert report["last_cycle"]["hourly_price_freshness"]["expected_bar_end_at"] == "2027-01-05T15:00:00+00:00"
    assert report["assessment"]["fresh_regular_hourly_cycle_observed"] is True


def test_stale_hourly_rejection_metadata_is_preserved_and_assessed(tmp_path):
    cycle = _rth_cycle()
    cycle["price_source"] = "ibkr_stale_hourly"
    cycle["hourly_price_freshness"] = _freshness_summary(stale=True)
    _write_base(tmp_path, last_cycle=cycle)

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 15, 12, tzinfo=timezone.utc),
    )

    assert report["hourly_freshness"]["stale_rejection_observed"] is True
    assert report["hourly_freshness"]["fresh_regular_cycle_observed"] is False
    assert report["hourly_freshness"]["stale_symbols"] == ["AAA"]
    assert report["hourly_freshness"]["symbols"]["AAA"]["problems"] == ["bar_end_behind_expected_feed_lag"]
    assert report["assessment"]["stale_hourly_rejection_observed"] is True


def test_regular_cycle_without_hourly_metadata_is_explicitly_visible(tmp_path):
    _write_base(tmp_path, last_cycle=_rth_cycle())

    report = build_regular_session_verification(
        tmp_path,
        ACCOUNT,
        now=datetime(2027, 1, 5, 15, 12, tzinfo=timezone.utc),
    )

    assert report["hourly_freshness"]["present"] is False
    assert report["hourly_freshness"]["regular_cycle_missing_metadata"] is True
    assert report["assessment"]["regular_cycle_missing_hourly_freshness"] is True
    assert any("lacks hourly freshness metadata" in row for row in report["assessment"]["reasons"])
