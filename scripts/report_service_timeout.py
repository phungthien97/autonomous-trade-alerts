"""Report a systemd service timeout through the deployment ops channel.

This runs from ``service-timeout-alert@.service``. It deliberately checks the
systemd ``Result`` field because OnFailure units can also fire for ordinary
non-zero application exits on newer systemd versions.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.notifier import send_live_event_email


def systemd_properties(unit: str) -> dict[str, str]:
    out = subprocess.check_output(
        ["systemctl", "show", unit, "-p", "Result", "-p", "ExecMainStatus", "-p", "ActiveState", "-p", "SubState", "-p", "InvocationID"],
        text=True,
        stderr=subprocess.STDOUT,
    )
    props: dict[str, str] = {}
    for line in out.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            props[key] = value
    return props


def _safe_unit_name(unit: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(unit))


def report_service_timeout(
    unit: str,
    *,
    state_root: Path,
    properties: Mapping[str, str] | None = None,
    service_result: str | None = None,
    send_email: Callable[[str, str], bool] = send_live_event_email,
    now: datetime | None = None,
) -> dict:
    """Record and email one timeout; no-op unless the service result is timeout."""
    unit = str(unit).strip()
    if not unit:
        raise ValueError("unit is required")
    if properties is not None:
        props = dict(properties)
    else:
        try:
            props = systemd_properties(unit)
        except Exception:
            props = {}
    explicit_result = str(service_result).strip() if service_result is not None else ""
    resolved_result = (
        explicit_result
        or os.environ.get("SERVICE_RESULT", "").strip()
        or props.get("Result", "")
    )
    if resolved_result != "timeout":
        return {"unit": unit, "reported": False, "reason": "not_a_systemd_timeout", "result": resolved_result}

    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    payload = {
        "ts_utc": moment.astimezone(timezone.utc).isoformat(),
        "unit": unit,
        "result": props.get("Result"),
        "exec_main_status": os.environ.get("EXIT_STATUS") or props.get("ExecMainStatus"),
        "exit_code": os.environ.get("EXIT_CODE") or None,
        "active_state": props.get("ActiveState"),
        "sub_state": props.get("SubState"),
        "invocation_id": props.get("InvocationID"),
    }
    state_root = Path(state_root)
    state_root.mkdir(parents=True, exist_ok=True)
    log_path = state_root / "service_timeouts.jsonl"
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True) + "\n")

    subject = f"[OPS] {unit} killed by systemd timeout"
    body = (
        f"Systemd killed {unit} because it exceeded its finite service timeout.\n\n"
        f"Result: {props.get('Result')}\n"
        f"Exit status: {props.get('ExecMainStatus') or 'unknown'}\n"
        f"Active/SubState: {props.get('ActiveState') or 'unknown'}/{props.get('SubState') or 'unknown'}\n"
        f"Invocation: {props.get('InvocationID') or 'unknown'}\n\n"
        "The application did not necessarily get a chance to run its normal failure handler. "
        "Inspect the unit journal before assuming broker or picker state. Later timer activations "
        "should resume automatically after the timeout kill.\n\n"
        f"Evidence log: {log_path}\n"
        f"Suggested check: sudo journalctl -u {unit} -n 160 --no-pager"
    )
    email_error = None
    try:
        email_sent = bool(send_email(subject, body))
    except Exception as exc:  # noqa: BLE001 — ops reporter must still record the timeout
        email_sent = False
        email_error = f"{type(exc).__name__}: {exc}"
    payload["email_sent"] = email_sent
    payload["email_error"] = email_error
    payload["reported"] = True
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report systemd service timeout alerts")
    parser.add_argument("--unit", required=True)
    parser.add_argument("--state-root", type=Path, default=Path(os.environ.get("BOT_STATE_ROOT", ".")))
    parser.add_argument("--result", help="service result override; defaults to SERVICE_RESULT/systemctl")
    parser.add_argument("--no-email", action="store_true", help="record evidence without sending email")
    args = parser.parse_args(argv)
    sender = (lambda subject, body: False) if args.no_email else send_live_event_email
    result = report_service_timeout(
        args.unit,
        state_root=args.state_root,
        service_result=args.result,
        send_email=sender,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
