import json

from app.audit.log import AuditLog
from app.dashboard import (
    dashboard_allowed_operators,
    dashboard_operator_allowed,
    operator_backup_key_display_path,
    tailscale_operator_identity,
)
from app.operator_context import bound_operator_identity, current_operator_identity


def test_operator_backup_key_path_absent() -> None:
    assert operator_backup_key_display_path({}) is None


def test_operator_backup_key_path_normalizes_windows_forward_slashes() -> None:
    value = operator_backup_key_display_path({
        "OPERATOR_BACKUP_SSH_KEY_PATH": "C:/Users/phung/.ssh/vps-backup-key-2027-01-01.key"
    })
    assert value == "C:\\Users\\phung\\.ssh\\vps-backup-key-2027-01-01.key"


def test_operator_backup_key_path_preserves_other_formats() -> None:
    value = operator_backup_key_display_path({
        "OPERATOR_BACKUP_SSH_KEY_PATH": "/home/operator/.ssh/backup-key"
    })
    assert value == "/home/operator/.ssh/backup-key"


def test_tailscale_operator_identity_is_header_case_insensitive() -> None:
    identity = tailscale_operator_identity({
        "TAILSCALE-USER-LOGIN": "Phung@Example.com",
        "tailscale-user-name": "Phung",
    })
    assert identity == {"login": "Phung@Example.com", "name": "Phung"}


def test_tailscale_operator_identity_missing_is_unauthenticated() -> None:
    assert tailscale_operator_identity({}) is None
    assert tailscale_operator_identity({"tailscale-user-login": "  "}) is None


def test_dashboard_allowed_operators_fail_closed_and_match_case_insensitively() -> None:
    assert dashboard_allowed_operators({}) == set()
    assert dashboard_operator_allowed("phung@example.com", {}) is False
    env = {"DASHBOARD_ALLOWED_OPERATORS": "one@example.com, PHUNG@example.com\n"}
    assert dashboard_allowed_operators(env) == {"one@example.com", "phung@example.com"}
    assert dashboard_operator_allowed("phung@example.com", env) is True
    assert dashboard_operator_allowed("other@example.com", env) is False


def test_bound_operator_identity_is_recorded_in_audit_and_reset(tmp_path) -> None:
    log = AuditLog(tmp_path / "events.jsonl")
    with bound_operator_identity("phung@example.com"):
        assert current_operator_identity() == "phung@example.com"
        log.append("setting_change", {"setting": "example"}, actor="user")
    assert current_operator_identity() is None
    log.append("setting_change", {"setting": "outside"}, actor="user")

    rows = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[0]["operator_identity"] == "phung@example.com"
    assert rows[0]["actor"] == "user"
    assert "operator_identity" not in rows[1]
