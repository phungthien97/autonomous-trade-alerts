from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from scripts.report_service_timeout import report_service_timeout

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "ibgateway"


def test_timeout_report_writes_ops_log_and_sends_distinct_email(tmp_path) -> None:
    sent: list[tuple[str, str]] = []

    result = report_service_timeout(
        "live-worker.service",
        state_root=tmp_path,
        properties={
            "Result": "timeout",
            "ExecMainStatus": "SIGTERM",
            "ActiveState": "failed",
            "SubState": "failed",
            "InvocationID": "abc123",
        },
        send_email=lambda subject, body: sent.append((subject, body)) or True,
        now=datetime(2027, 1, 1, 4, 0, tzinfo=timezone.utc),
    )

    assert result["reported"] is True
    assert result["email_sent"] is True
    assert len(sent) == 1
    subject, body = sent[0]
    assert subject == "[OPS] live-worker.service killed by systemd timeout"
    assert "exceeded its finite service timeout" in body
    assert "did not necessarily get a chance" in body
    rows = [json.loads(line) for line in (tmp_path / "service_timeouts.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows == [{
        "ts_utc": "2027-01-01T04:00:00+00:00",
        "unit": "live-worker.service",
        "result": "timeout",
        "exec_main_status": "SIGTERM",
        "exit_code": None,
        "active_state": "failed",
        "sub_state": "failed",
        "invocation_id": "abc123",
        "email_sent": True,
        "email_error": None,
        "reported": True,
    }]


def test_timeout_reporter_ignores_ordinary_failure(tmp_path) -> None:
    sent: list[tuple[str, str]] = []

    result = report_service_timeout(
        "picker-rank.service",
        state_root=tmp_path,
        properties={"Result": "exit-code"},
        send_email=lambda subject, body: sent.append((subject, body)) or True,
    )

    assert result["reported"] is False
    assert result["reason"] == "not_a_systemd_timeout"
    assert sent == []
    assert not (tmp_path / "service_timeouts.jsonl").exists()


def test_timeout_report_survives_email_failure(tmp_path) -> None:
    def fail_send(subject: str, body: str) -> bool:
        raise RuntimeError("smtp unavailable")

    result = report_service_timeout(
        "picker-rank.service",
        state_root=tmp_path,
        properties={"Result": "timeout"},
        send_email=fail_send,
    )

    assert result["reported"] is True
    assert result["email_sent"] is False
    assert "smtp unavailable" in result["email_error"]
    assert (tmp_path / "service_timeouts.jsonl").is_file()


def test_oneshot_services_have_finite_timeouts_and_failure_hooks() -> None:
    expectations = {
        "live-worker.service": ("15min", "15min"),
        "picker-rank.service": ("6h", "6h"),
        "picker-summary.service": ("15min", "15min"),
        "picker-artifact-retention.service": ("15min", "15min"),
        "gateway-health.service": ("5min", "5min"),
    }
    for name, (start_timeout, _runtime_timeout) in expectations.items():
        text = (DEPLOY / name).read_text(encoding="utf-8")
        assert "ExecStopPost=/opt/autonomous-trade-alerts-venv/bin/python /opt/autonomous-trade-alerts/scripts/report_service_timeout.py --unit %n" in text
        assert f"TimeoutStartSec={start_timeout}" in text
        # RuntimeMaxSec is ignored by systemd for Type=oneshot; TimeoutStartSec
        # is the effective finite lifetime bound for these units.
        assert "RuntimeMaxSec=" not in text



def test_execstoppost_environment_timeout_result_is_used(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SERVICE_RESULT", "timeout")
    monkeypatch.setenv("EXIT_STATUS", "TERM")
    monkeypatch.setenv("EXIT_CODE", "killed")

    result = report_service_timeout(
        "live-worker.service",
        state_root=tmp_path,
        properties={"Result": "success"},
        send_email=lambda subject, body: True,
    )

    assert result["reported"] is True
    assert result["exec_main_status"] == "TERM"
    assert result["exit_code"] == "killed"
