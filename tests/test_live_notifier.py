import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.notifier import (
    clear_alert_cooldown,
    format_eastern_now,
    notify_fill,
    notify_live_event,
    send_live_event_email,
    send_signal_email,
)


def test_fill_subject(monkeypatch) -> None:
    seen = {}

    def fake_send(subject, body):
        seen["subject"] = subject
        seen["body"] = body
        return True

    monkeypatch.setattr("app.notifier.send_signal_email", fake_send)
    assert notify_fill("AAPL 1 share") is True
    assert "filled" in seen["subject"].lower()


def test_flag_can_disable_fill(monkeypatch) -> None:
    called = {"n": 0}
    monkeypatch.setattr("app.notifier.send_signal_email", lambda subject, body: called.__setitem__("n", called["n"] + 1) or True)
    assert notify_live_event("fill", "body", {"fill": False}) is False
    assert called["n"] == 0


def test_send_live_event_reuses_gmail(monkeypatch) -> None:
    monkeypatch.setattr("app.notifier.send_signal_email", lambda subject, body: subject == "Hello" and body == "There")
    assert send_live_event_email("Hello", "There") is True


def test_format_eastern_now_uses_toronto() -> None:
    winter = datetime(2026, 1, 15, 17, 0, 0, tzinfo=ZoneInfo("UTC"))
    summer = datetime(2026, 7, 15, 16, 0, 0, tzinfo=ZoneInfo("UTC"))
    assert format_eastern_now(winter).endswith("EST")
    assert "12:00:00 PM" in format_eastern_now(winter)
    assert format_eastern_now(summer).endswith("EDT")


def test_disconnect_cooldown_suppresses_repeats(monkeypatch, tmp_path) -> None:
    cool = tmp_path / "cooldown.json"
    monkeypatch.setenv("ALERT_COOLDOWN_PATH", str(cool))
    sent = {"n": 0}

    def fake_send(subject, body):
        sent["n"] += 1
        return True

    monkeypatch.setattr("app.notifier.send_signal_email", fake_send)
    assert notify_live_event("disconnect", "down1") is True
    assert notify_live_event("disconnect", "down2") is False
    assert sent["n"] == 1
    clear_alert_cooldown("disconnect")
    assert notify_live_event("disconnect", "down3") is True
    assert sent["n"] == 2


def test_risk_alert_cooldown_suppresses_same_incident_not_distinct_incidents(monkeypatch, tmp_path) -> None:
    cool = tmp_path / "cooldown.json"
    monkeypatch.setenv("ALERT_COOLDOWN_PATH", str(cool))
    sent = {"n": 0}

    def fake_send(subject, body):
        sent["n"] += 1
        return True

    monkeypatch.setattr("app.notifier.send_signal_email", fake_send)
    first = "Daily order cap hit — CRWD\n\nCRWD orders today: 5"
    repeat = "Daily order cap hit — CRWD\n\nCRWD orders today: 6"
    distinct = "Repeated order rejects\n\nThree rejects in a row"
    assert notify_live_event("risk_alert", first) is True
    assert notify_live_event("risk_alert", repeat) is False
    assert notify_live_event("risk_alert", distinct) is True
    assert sent["n"] == 2


def test_unsuccessful_email_send_does_not_start_cooldown(monkeypatch, tmp_path) -> None:
    cool = tmp_path / "cooldown.json"
    monkeypatch.setenv("ALERT_COOLDOWN_PATH", str(cool))
    sent = {"n": 0}

    def fake_send(subject, body):
        sent["n"] += 1
        return False

    monkeypatch.setattr("app.notifier.send_signal_email", fake_send)
    assert notify_live_event("disconnect", "down") is False
    assert notify_live_event("disconnect", "down") is False
    assert sent["n"] == 2
    assert not cool.exists()


def test_email_exception_does_not_start_cooldown(monkeypatch, tmp_path) -> None:
    cool = tmp_path / "cooldown.json"
    monkeypatch.setenv("ALERT_COOLDOWN_PATH", str(cool))

    def broken_send(subject, body):
        raise RuntimeError("smtp unavailable")

    monkeypatch.setattr("app.notifier.send_signal_email", broken_send)
    with pytest.raises(RuntimeError, match="smtp unavailable"):
        notify_live_event("disconnect", "down")
    assert not cool.exists()

    monkeypatch.setattr("app.notifier.send_signal_email", lambda subject, body: True)
    assert notify_live_event("disconnect", "down") is True


def test_cooldown_scope_separates_accounts(monkeypatch, tmp_path) -> None:
    cool = tmp_path / "cooldown.json"
    monkeypatch.setenv("ALERT_COOLDOWN_PATH", str(cool))
    monkeypatch.setattr("app.notifier.send_signal_email", lambda subject, body: True)

    assert notify_live_event("risk_alert", "same incident", account_id="DU111") is True
    assert notify_live_event("risk_alert", "same incident", account_id="DU222") is True
    assert notify_live_event("risk_alert", "same incident", account_id="DU111") is False

    data = json.loads(cool.read_text(encoding="utf-8"))
    accounts = {row["account_id"] for row in data["entries"].values()}
    assert accounts == {"DU111", "DU222"}


def test_legacy_flat_cooldown_state_is_ignored(monkeypatch, tmp_path) -> None:
    cool = tmp_path / "cooldown.json"
    cool.write_text(json.dumps({"disconnect": 999999999999.0}), encoding="utf-8")
    monkeypatch.setenv("ALERT_COOLDOWN_PATH", str(cool))
    monkeypatch.setattr("app.notifier.send_signal_email", lambda subject, body: True)

    assert notify_live_event("disconnect", "new outage") is True
    data = json.loads(cool.read_text(encoding="utf-8"))
    assert data["version"] == 2
    assert len(data["entries"]) == 1


def test_worker_safe_notify_uses_account_scoped_cooldown(monkeypatch, tmp_path) -> None:
    from app import live_worker
    from app.paths import LivePaths

    paths = LivePaths(project_root=tmp_path, account_id="DU111")
    monkeypatch.setattr(live_worker, "_ALERT_PATHS", paths)
    captured = {}

    def fake_notify(kind, body, flags=None, **kwargs):
        captured.update({"kind": kind, "kwargs": kwargs})
        return True

    monkeypatch.setattr(live_worker, "notify_live_event", fake_notify)
    live_worker._safe_notify("risk_alert", "body", None, incident_key="daily-order-cap-CRWD")

    assert captured["kind"] == "risk_alert"
    assert captured["kwargs"]["account_id"] == "DU111"
    assert captured["kwargs"]["cooldown_path"] == paths.alert_cooldown_path
    assert captured["kwargs"]["incident_key"] == "daily-order-cap-CRWD"


def test_send_signal_email_body_gets_eastern_stamp(monkeypatch) -> None:
    monkeypatch.setenv("GMAIL_USER", "a@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcdefghijklmnop")
    monkeypatch.setenv("ALERT_TO_EMAIL", "b@example.com")
    captured = {}

    class _FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            return None

        def login(self, user, password):
            return None

        def send_message(self, msg):
            captured["body"] = msg.get_content()

    monkeypatch.setattr("app.notifier.smtplib.SMTP", _FakeSMTP)
    assert send_signal_email("Hello", "There") is True
    assert captured["body"].startswith("There")
    assert "Sent:" in captured["body"]
    assert "EST" in captured["body"] or "EDT" in captured["body"]
    assert "Z" not in captured["body"].split("Sent:", 1)[-1]
