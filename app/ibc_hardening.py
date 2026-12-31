"""Inspect and apply IBC incoming-API-connection hardening."""

from __future__ import annotations

import asyncio
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.atomic import replace_with_retry

LOCAL_TRUSTED_IP = "127.0.0.1"
REJECT_ACTION = "reject"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def get_ini_value(text: str, key: str) -> str | None:
    prefix = key + "="
    for line in text.splitlines():
        if line.startswith(prefix):
            return line[len(prefix):].strip()
    return None


def set_ini_value(text: str, key: str, value: str) -> tuple[str, bool]:
    prefix = key + "="
    replacement = key + "=" + value
    lines = text.splitlines()
    found = False
    changed = False
    out: list[str] = []
    for line in lines:
        if line.startswith(prefix):
            found = True
            if line != replacement:
                changed = True
            out.append(replacement)
        else:
            out.append(line)
    if not found:
        out.append(replacement)
        changed = True
    new_text = "\n".join(out) + "\n"
    return new_text, changed or new_text != text


def get_ini_value_in_section(text: str, section: str, key: str) -> str | None:
    prefix = key + "="
    header = f"[{section}]"
    in_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_section = stripped == header
            continue
        if in_section and line.startswith(prefix):
            return line[len(prefix):].strip()
    return None


def set_ini_value_in_section(text: str, section: str, key: str, value: str) -> tuple[str, bool]:
    prefix = key + "="
    replacement = key + "=" + value
    header = f"[{section}]"
    lines = text.splitlines()
    try:
        section_start = next(i for i, line in enumerate(lines) if line.strip() == header)
    except StopIteration:
        out = lines + [header, replacement]
        new_text = "\n".join(out) + "\n"
        return new_text, True

    section_end = len(lines)
    for i in range(section_start + 1, len(lines)):
        stripped = lines[i].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section_end = i
            break

    found = False
    changed = False
    out: list[str] = []
    for i, line in enumerate(lines):
        if section_start < i < section_end and line.startswith(prefix):
            found = True
            if line != replacement:
                changed = True
            out.append(replacement)
        else:
            out.append(line)
    if not found:
        insert_at = section_end
        while insert_at > section_start + 1 and lines[insert_at - 1].strip() == "":
            insert_at -= 1
        out.insert(insert_at, replacement)
        changed = True
    new_text = "\n".join(out) + "\n"
    return new_text, changed or new_text != text


def parse_trusted_ips(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part for part in re.split(r"[,;\s]+", raw.strip()) if part]


def trusted_ip_text(ips: list[str]) -> str:
    return ",".join(ips)


def atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        replace_with_retry(temp_path, path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def inspect_configuration(ibc_config_path: Path, jts_ini_path: Path) -> dict[str, Any]:
    ibc_config_path = Path(ibc_config_path)
    jts_ini_path = Path(jts_ini_path)
    ibc_exists = ibc_config_path.is_file()
    jts_exists = jts_ini_path.is_file()
    ibc_text = ibc_config_path.read_text(encoding="utf-8") if ibc_exists else ""
    jts_text = jts_ini_path.read_text(encoding="utf-8") if jts_exists else ""

    action = get_ini_value(ibc_text, "AcceptIncomingConnectionAction")
    trusted_ips = parse_trusted_ips(get_ini_value_in_section(jts_text, "IBGateway", "TrustedIPs"))
    localhost_trusted = LOCAL_TRUSTED_IP in trusted_ips
    additional = [ip for ip in trusted_ips if ip != LOCAL_TRUSTED_IP]

    required_changes: list[str] = []
    if not ibc_exists:
        required_changes.append("missing IBC config.ini")
    elif (action or "").lower() != REJECT_ACTION:
        required_changes.append("set AcceptIncomingConnectionAction=reject")
    if not jts_exists:
        required_changes.append("missing Gateway jts.ini")
    elif not localhost_trusted:
        required_changes.append(f"add {LOCAL_TRUSTED_IP} to TrustedIPs")

    if not ibc_exists or not jts_exists:
        status = "missing_files"
    elif required_changes:
        status = "needs_hardening"
    else:
        status = "hardened"

    return {
        "status": status,
        "required_changes": required_changes,
        "files": {
            "ibc_config": {"path": str(ibc_config_path), "exists": ibc_exists},
            "jts_ini": {"path": str(jts_ini_path), "exists": jts_exists},
        },
        "settings": {
            "accept_incoming_connection_action": action,
            "override_tws_api_port": get_ini_value(ibc_text, "OverrideTwsApiPort"),
            "read_only_api": get_ini_value(ibc_text, "ReadOnlyApi"),
            "trading_mode": get_ini_value(ibc_text, "TradingMode"),
            "trusted_ips": trusted_ips,
        },
        "localhost_trusted": localhost_trusted,
        "additional_trusted_ips": additional,
        "additional_trusted_ips_note": (
            "No additional trusted API IPs are configured."
            if not additional
            else "Additional trusted API IPs are preserved; document each intentional client or remove it manually."
        ),
    }


def apply_configuration(ibc_config_path: Path, jts_ini_path: Path) -> dict[str, Any]:
    ibc_config_path = Path(ibc_config_path)
    jts_ini_path = Path(jts_ini_path)
    before = inspect_configuration(ibc_config_path, jts_ini_path)
    missing = [
        str(path)
        for path in (ibc_config_path, jts_ini_path)
        if not path.is_file()
    ]
    if missing:
        raise FileNotFoundError("required IBC/Gateway config file missing: " + ", ".join(missing))

    changed_files: list[str] = []
    changed_settings: list[str] = []

    ibc_text = ibc_config_path.read_text(encoding="utf-8")
    new_ibc_text, ibc_changed = set_ini_value(ibc_text, "AcceptIncomingConnectionAction", REJECT_ACTION)
    if ibc_changed:
        atomic_write_text(ibc_config_path, new_ibc_text)
        changed_files.append(str(ibc_config_path))
        changed_settings.append("AcceptIncomingConnectionAction=reject")

    jts_text = jts_ini_path.read_text(encoding="utf-8")
    trusted_ips = parse_trusted_ips(get_ini_value_in_section(jts_text, "IBGateway", "TrustedIPs"))
    if LOCAL_TRUSTED_IP not in trusted_ips:
        trusted_ips.append(LOCAL_TRUSTED_IP)
        new_jts_text, jts_changed = set_ini_value_in_section(
            jts_text,
            "IBGateway",
            "TrustedIPs",
            trusted_ip_text(trusted_ips),
        )
        if jts_changed:
            atomic_write_text(jts_ini_path, new_jts_text)
            changed_files.append(str(jts_ini_path))
            changed_settings.append(f"TrustedIPs includes {LOCAL_TRUSTED_IP}")

    return {
        "before": before,
        "after": inspect_configuration(ibc_config_path, jts_ini_path),
        "changed_files": changed_files,
        "changed_settings": changed_settings,
    }


def probe_api_connection(host: str, port: int, client_id: int, timeout: int) -> dict[str, Any]:
    result: dict[str, Any] = {
        "host": host,
        "port": int(port),
        "client_id": int(client_id),
        "connected": False,
    }
    try:
        asyncio.set_event_loop(asyncio.new_event_loop())
        from ib_insync import IB
    except Exception as exc:
        result["error_type"] = type(exc).__name__
        result["error_stage"] = "import_or_event_loop"
        return result

    ib = IB()
    try:
        ib.connect(host, int(port), clientId=int(client_id), timeout=int(timeout))
        accounts = list(ib.managedAccounts() or [])
        result["managed_account_count"] = len(accounts)
        result["connected"] = bool(ib.isConnected() and accounts)
    except Exception as exc:
        result["error_type"] = type(exc).__name__
        result["error_stage"] = "connect"
    finally:
        try:
            ib.disconnect()
        except Exception:
            pass
    return result
