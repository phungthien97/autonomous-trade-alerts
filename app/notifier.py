from __future__ import annotations

import json
import os
import re
import smtplib
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from app.atomic import FileLock, write_json_atomic

EASTERN = ZoneInfo("America/Toronto")

# Seconds between repeat emails for noisy kinds (disconnect every 5m cycle).
_ALERT_COOLDOWN_SEC = {
    "disconnect": 6 * 3600,  # one email per outage window
    "weekly_2fa": 6 * 3600,
    "risk_alert": 6 * 3600,  # order-cap / reject-storm must not mail every cycle
    "trading_stopped": 6 * 3600,
}

_COOLDOWN_SCHEMA_VERSION = 2


def format_eastern_now(when: datetime | None = None) -> str:
    """Wall-clock time in Eastern (EST/EDT) for email bodies."""
    moment = when or datetime.now(tz=EASTERN)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo("UTC")).astimezone(EASTERN)
    else:
        moment = moment.astimezone(EASTERN)
    # e.g. 2026-10-07 08:15:02 PM EDT
    return moment.strftime("%Y-%m-%d %I:%M:%S %p %Z")


def _with_eastern_timestamp(body: str) -> str:
    """Append Eastern wall-clock as a footer so the headline stays first."""
    stamp = format_eastern_now()
    text = (body or "").rstrip()
    if not text:
        return f"—\nSent: {stamp}\n"
    last = text.splitlines()[-1]
    if last.startswith("Sent:") or last.startswith("Time:"):
        return text + "\n"
    if text.startswith("Time:"):
        # Legacy bodies that already stamped at the top — leave unchanged.
        return text + "\n"
    return f"{text}\n\n—\nSent: {stamp}\n"


def send_signal_email(subject: str, body: str) -> bool:
    user = os.getenv("GMAIL_USER")
    app_password = os.getenv("GMAIL_APP_PASSWORD")
    recipient = os.getenv("ALERT_TO_EMAIL")
    if not user or not app_password or not recipient:
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = recipient
    msg.set_content(_with_eastern_timestamp(body))

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
            server.starttls()
            server.login(user, app_password)
            server.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        err = getattr(e, "smtp_error", b"") or b""
        if getattr(e, "smtp_code", None) == 534 and b"Application-specific password" in err:
            raise RuntimeError(
                "Gmail SMTP login failed: use a Google App Password in GitHub secret "
                "GMAIL_APP_PASSWORD (16 characters, no spaces), not your normal Gmail password. "
                "Requires 2-Step Verification: https://myaccount.google.com/apppasswords"
            ) from e
        raise
    return True


DEFAULT_ALERT_FLAGS = {
    "fill": True,
    "reject": True,
    "disconnect": True,
    "risk_alert": True,
    "trading_stopped": True,
    "weekly_2fa": True,
    "picker_applied": True,
    "picker_stale": True,
}

_SUBJECTS = {
    "fill": "[LIVE] Trade filled",
    "reject": "[LIVE] Order rejected",
    "disconnect": "[LIVE] Broker disconnected",
    "risk_alert": "[LIVE] Needs attention",
    "trading_stopped": "[LIVE] Trading stopped",
    "weekly_2fa": "[LIVE] Weekly 2FA required",
    "picker_applied": "[PICKER] New sleeves applied",
    "picker_stale": "[PICKER] Pending not applied",
}


def send_live_event_email(subject: str, body: str) -> bool:
    return send_signal_email(subject, body)


def alert_cooldown_path(account_id: str | None = None) -> Path:
    override = os.environ.get("ALERT_COOLDOWN_PATH")
    if override:
        return Path(override)
    if account_id:
        from app.paths import LivePaths

        return LivePaths(account_id=account_id).alert_cooldown_path
    from app.paths import ROOT
    return ROOT / "state_live" / "alert_cooldown.json"


def _slugify(value: str | None) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return (text or "incident")[:96]


def _default_incident_key(kind: str, body: str) -> str:
    """Stable operator-visible incident identity for cooldown suppression.

    Risk alerts are deliberately keyed by their headline so a daily-cap incident
    for one symbol cannot hide a reject storm or a corruption incident. Other
    kinds currently represent one incident class per account/outage window.
    """
    if kind == "risk_alert":
        headline = next((line.strip() for line in str(body or "").splitlines() if line.strip()), "incident")
        return _slugify(headline)
    return "default"


def _deployment_scope() -> str:
    return os.environ.get("BOT_DEPLOYMENT", "").strip() or "unknown"


def _cooldown_key(kind: str, incident_key: str, account_id: str | None) -> str:
    account = str(account_id).strip() if account_id else "unscoped"
    return f"{_deployment_scope()}|{account}|{kind}|{incident_key}"


def _cooldown_store(path: Path | None, account_id: str | None = None) -> Path:
    return Path(path) if path is not None else alert_cooldown_path(account_id)


def _cooldown_lock(store: Path) -> FileLock:
    return FileLock(store.with_name(store.name + ".lock"), timeout_seconds=2.0)


def _load_cooldown_entries(store: Path) -> dict[str, dict]:
    try:
        data = json.loads(store.read_text(encoding="utf-8")) if store.is_file() else {}
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict) or data.get("version") != _COOLDOWN_SCHEMA_VERSION:
        # Legacy flat kind->timestamp state does not contain account/incident
        # identity. Deliberately ignore it rather than letting it suppress a new
        # critical alert after an earlier send failure or cross-account write.
        return {}
    entries = data.get("entries")
    if not isinstance(entries, dict):
        return {}
    return {
        str(key): dict(row)
        for key, row in entries.items()
        if isinstance(row, dict)
    }


def _write_cooldown_entries(store: Path, entries: dict[str, dict]) -> None:
    payload = {"version": _COOLDOWN_SCHEMA_VERSION, "entries": entries}
    store.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(store, payload)


def clear_alert_cooldown(
    kind: str,
    path: Path | None = None,
    *,
    account_id: str | None = None,
    incident_key: str | None = None,
) -> None:
    """Clear cooldown after recovery so the next outage can alert again."""
    store = _cooldown_store(path, account_id)
    if not store.is_file():
        return
    incident = _slugify(incident_key) if incident_key else None
    try:
        with _cooldown_lock(store):
            entries = _load_cooldown_entries(store)
            remove = []
            for key, row in entries.items():
                if row.get("kind") != kind:
                    continue
                if account_id is not None and row.get("account_id") != account_id:
                    continue
                if incident is not None and row.get("incident_key") != incident:
                    continue
                remove.append(key)
            if not remove:
                return
            for key in remove:
                entries.pop(key, None)
            _write_cooldown_entries(store, entries)
    except (OSError, TimeoutError):
        return


def _cooldown_blocks(
    kind: str,
    path: Path | None = None,
    *,
    account_id: str | None = None,
    incident_key: str | None = None,
) -> bool:
    sec = _ALERT_COOLDOWN_SEC.get(kind)
    if not sec:
        return False
    store = _cooldown_store(path, account_id)
    incident = _slugify(incident_key or "default")
    entries = _load_cooldown_entries(store)
    row = entries.get(_cooldown_key(kind, incident, account_id)) or {}
    try:
        last = float(row.get("last_sent_at") or 0)
    except (TypeError, ValueError):
        last = 0.0
    return bool(last and (time.time() - last) < sec)


def _record_cooldown_success(
    kind: str,
    path: Path | None,
    *,
    account_id: str | None,
    incident_key: str,
) -> None:
    if kind not in _ALERT_COOLDOWN_SEC:
        return
    store = _cooldown_store(path, account_id)
    now = time.time()
    key = _cooldown_key(kind, incident_key, account_id)
    with _cooldown_lock(store):
        entries = _load_cooldown_entries(store)
        entries[key] = {
            "kind": kind,
            "incident_key": incident_key,
            "account_id": account_id,
            "deployment": _deployment_scope(),
            "last_sent_at": now,
            "last_sent_utc": datetime.now(timezone.utc).isoformat(),
        }
        _write_cooldown_entries(store, entries)


def notify_live_event(
    kind: str,
    body: str,
    flags: dict | None = None,
    *,
    cooldown_path: Path | None = None,
    account_id: str | None = None,
    incident_key: str | None = None,
) -> bool:
    enabled = DEFAULT_ALERT_FLAGS if flags is None else {**DEFAULT_ALERT_FLAGS, **flags}
    if not enabled.get(kind, False):
        return False
    incident = _slugify(incident_key) if incident_key else _default_incident_key(kind, body)
    if _cooldown_blocks(
        kind,
        cooldown_path,
        account_id=account_id,
        incident_key=incident,
    ):
        print(f"alert_cooldown kind={kind} incident={incident} skipped_repeat_email")
        return False
    subject = _SUBJECTS.get(kind, f"Live {kind}")
    sent = send_live_event_email(subject, body)
    # Only a successful send earns the six-hour suppression window. Missing
    # credentials, SMTP failures, or network exceptions must not hide retries.
    if sent:
        _record_cooldown_success(
            kind,
            cooldown_path,
            account_id=account_id,
            incident_key=incident,
        )
    return bool(sent)


def notify_fill(body: str, flags: dict | None = None) -> bool:
    return notify_live_event("fill", body, flags)


def notify_reject(body: str, flags: dict | None = None) -> bool:
    return notify_live_event("reject", body, flags)


def notify_disconnect(body: str, flags: dict | None = None) -> bool:
    return notify_live_event("disconnect", body, flags)


def notify_risk_alert(body: str, flags: dict | None = None) -> bool:
    return notify_live_event("risk_alert", body, flags)


def notify_trading_stopped(body: str, flags: dict | None = None) -> bool:
    return notify_live_event("trading_stopped", body, flags)


def notify_weekly_2fa_required(body: str, flags: dict | None = None) -> bool:
    return notify_live_event("weekly_2fa", body, flags)
