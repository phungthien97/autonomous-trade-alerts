"""Fail-closed IBKR endpoint and account-identity policy.

IBKR's API exposes the legal account structure through ``AccountType`` but no
reliable boolean saying "this is a paper account". The policy therefore uses a
strict local endpoint contract, explicit expected account identity, managed
account membership, and IBKR's DU-paper-account ID family as a fail-closed
heuristic. A non-DU account is never treated as paper.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Mapping, Sequence

PAPER_API_PORT = 4002
LIVE_API_PORT = 4001
LOCAL_API_HOSTS = {"127.0.0.1", "localhost", "::1"}
PAPER_ACCOUNT_PREFIX = "DU"


class ConnectionPolicyError(RuntimeError):
    """IBKR endpoint/account identity failed the deployment safety policy."""

    def __init__(self, errors: Sequence[str], attestation: dict) -> None:
        self.errors = [str(error) for error in errors]
        self.attestation = dict(attestation)
        super().__init__(";".join(self.errors))


def deployment_from_env(env: Mapping[str, str] | None = None) -> str:
    """Return the required broker deployment label, or fail closed."""
    values = os.environ if env is None else env
    value = str(values.get("BOT_DEPLOYMENT", "")).strip().lower()
    if value not in {"paper", "live"}:
        raise ValueError("BOT_DEPLOYMENT must explicitly be 'paper' or 'live' for broker orders")
    return value


def expected_api_port(deployment: str) -> int:
    value = str(deployment).strip().lower()
    if value == "paper":
        return PAPER_API_PORT
    if value == "live":
        return LIVE_API_PORT
    raise ValueError(f"unknown broker deployment {deployment!r}")


def normalize_api_host(host: str | None) -> str:
    value = str(host or "").strip().lower()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return value


def validate_endpoint_policy(deployment: str, host: str | None, port: int | None) -> list[str]:
    """Validate the configured API endpoint before any socket connection."""
    errors: list[str] = []
    try:
        expected_port = expected_api_port(deployment)
    except ValueError:
        return ["unknown_deployment"]
    if normalize_api_host(host) not in LOCAL_API_HOSTS:
        errors.append("api_host_must_be_localhost")
    if port != expected_port:
        errors.append(f"{str(deployment).strip().lower()}_requires_port_{expected_port}")
    return errors


def uses_paper_account_id_family(account_id: str | None) -> bool:
    """Whether the ID uses IBKR's conventional DU paper-account family."""
    return str(account_id or "").strip().upper().startswith(PAPER_ACCOUNT_PREFIX)


def account_id_family(account_id: str | None) -> str:
    if not str(account_id or "").strip():
        return "missing"
    if uses_paper_account_id_family(account_id):
        return "paper_du_prefix"
    return "non_du_prefix"


def validate_account_policy(
    deployment: str,
    account_id: str | None,
    managed_accounts: Sequence[str],
) -> list[str]:
    """Validate expected account identity after connection, before data/orders."""
    errors: list[str] = []
    try:
        expected_api_port(deployment)
    except ValueError:
        return ["unknown_deployment"]
    kind = str(deployment).strip().lower()
    expected = str(account_id or "").strip()
    managed = [str(row).strip() for row in managed_accounts if str(row).strip()]
    if not expected:
        errors.append("missing_expected_account_id")
    if not managed:
        errors.append("no_managed_accounts_visible")
    elif expected and expected not in managed:
        errors.append("expected_account_not_managed")
    if kind == "paper" and expected and not uses_paper_account_id_family(expected):
        errors.append("paper_requires_du_account_id")
    elif kind == "live" and uses_paper_account_id_family(expected):
        errors.append("live_rejects_paper_du_account_id")
    return errors


def connection_attestation(
    *,
    deployment: str,
    host: str | None,
    port: int | None,
    account_id: str | None,
    managed_accounts: Sequence[str] = (),
    account_type: str | None = None,
    errors: Sequence[str] = (),
) -> dict:
    """Build a non-secret attestation suitable for state/operator inspection."""
    try:
        expected_port: int | None = expected_api_port(deployment)
    except ValueError:
        expected_port = None
    managed = [str(row) for row in managed_accounts if str(row)]
    error_list = [str(error) for error in errors]
    return {
        "ok": not error_list,
        "at_utc": datetime.now(timezone.utc).isoformat(),
        "deployment": str(deployment).strip().lower(),
        "host": str(host or ""),
        "port": port,
        "expected_port": expected_port,
        "account_id": str(account_id or "") or None,
        "account_id_family": account_id_family(account_id),
        "managed_account_count": len(managed),
        "account_type": str(account_type) if account_type else None,
        "paper_flag_source": "unavailable_from_api_fail_closed_du_account_id_family",
        "errors": error_list,
    }
