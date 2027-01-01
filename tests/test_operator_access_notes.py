from app.dashboard import operator_backup_key_display_path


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
