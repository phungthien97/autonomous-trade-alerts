"""Versioned registry and safe migration for bot-managed IBKR accounts."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.atomic import replace_with_retry
REGISTRY_VERSION = 1
_ACCOUNT_ID = re.compile(r"^[A-Za-z0-9]+$")


@dataclass(frozen=True)
class BotAccount:
    account_id: str
    alias: str = ""
    budget_usd: float = 0.0
    stock_source: str = "automatic"
    setup_status: str = "inactive"


def validate_account_id(account_id: str) -> str:
    value = str(account_id).strip()
    if not value or not _ACCOUNT_ID.fullmatch(value):
        raise ValueError("IBKR account ID must contain only letters and numbers")
    return value


def display_account_name(alias: str | None, account_id: str) -> str:
    """Return the alias and ID once, or just the ID when no alias is set."""
    account_id = validate_account_id(account_id)
    clean_alias = str(alias or "").strip()
    if not clean_alias or clean_alias == account_id:
        return account_id
    return f"{clean_alias} ({account_id})"


def atomic_json_write(path: Path, payload: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        Path(temp_name).replace(path)
    except Exception:
        Path(temp_name).unlink(missing_ok=True)
        raise


class AccountRegistry:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict[str, BotAccount]:
        if not self.path.exists():
            return {}
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if raw.get("version") != REGISTRY_VERSION or not isinstance(raw.get("accounts"), dict):
            raise ValueError("Unsupported or invalid account registry")
        records = {}
        for key, value in raw["accounts"].items():
            account_id = validate_account_id(key)
            if value.get("account_id", account_id) != account_id:
                raise ValueError("Registry key must match account_id")
            records[account_id] = BotAccount(**{**value, "account_id": account_id})
        return records

    def save(self, accounts: dict[str, BotAccount]) -> None:
        normalized = {}
        for key, record in accounts.items():
            account_id = validate_account_id(key)
            if record.account_id != account_id:
                raise ValueError("Registry key must match account_id")
            if record.budget_usd < 0 or record.stock_source not in {"automatic", "manual"}:
                raise ValueError("Invalid account configuration")
            normalized[account_id] = asdict(record)
        atomic_json_write(self.path, {"version": REGISTRY_VERSION, "accounts": normalized})


def migrate_legacy_account(project_root: Path, account_id: str, *, alias: str = "", budget_usd: float = 0.0) -> BotAccount:
    """Copy current single-account state into account scope; require explicit ID.

    Original state is left in place. Registry is written only after both state
    trees have been copied successfully, so retrying a successful migration is safe.
    """
    account_id = validate_account_id(account_id)
    root = Path(project_root)
    registry = AccountRegistry(root / "bot_accounts.json")
    accounts = registry.load()
    if account_id in accounts:
        return accounts[account_id]
    if accounts:
        raise ValueError("Legacy migration is only allowed into an empty registry")
    if budget_usd < 0:
        raise ValueError("budget_usd cannot be negative")
    destination = root / "accounts" / account_id
    if destination.exists():
        raise FileExistsError("Account state destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{account_id}-", dir=destination.parent))
    try:
        for source_name, target_name in (("state_live", "live"), ("state_picker", "picker")):
            source = root / source_name
            if source.is_dir():
                shutil.copytree(source, stage / target_name)
        replace_with_retry(stage, destination)
        # A legacy account is already bot-managed and has live config, picker
        # state, positions, and order history. Migration must preserve its
        # ability to continue; newly added accounts still start inactive.
        account = BotAccount(account_id, alias, float(budget_usd), "automatic", "ready")
        registry.save({account_id: account})
        return account
    except Exception:
        if stage.exists():
            shutil.rmtree(stage)
        if destination.exists() and account_id not in registry.load():
            shutil.rmtree(destination)
        raise
