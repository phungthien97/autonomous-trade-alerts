"""Safe account discovery and explicit Add Bot Account service."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.accounts import AccountRegistry, BotAccount, validate_account_id
from app.live.config import LiveConfig, save_live_config
from app.paths import LivePaths, PickerPaths


@dataclass(frozen=True)
class DiscoveredAccount:
    account_id: str
    alias: str = ""

    @property
    def label(self) -> str:
        return f"{self.alias} ({self.account_id})" if self.alias else self.account_id


@dataclass(frozen=True)
class SetupResult:
    ok: bool
    reason: str
    account: BotAccount | None = None
    blocking_positions: tuple[str, ...] = ()
    blocking_orders: tuple[str, ...] = ()
    additional_usd_required: float = 0.0


def discover_accounts(broker) -> list[DiscoveredAccount]:
    """Read managed account IDs and optional aliases without changing state."""
    ib = getattr(broker, "ib", broker)
    managed = getattr(ib, "managedAccounts", None)
    if not callable(managed):
        raise RuntimeError("Connected broker does not expose managed account IDs")
    aliases_fn = getattr(ib, "accountAliases", None)
    aliases = aliases_fn() if callable(aliases_fn) else {}
    if not isinstance(aliases, dict):
        aliases = {}
    return [DiscoveredAccount(validate_account_id(account_id), str(aliases.get(account_id) or ""))
            for account_id in managed()]


def add_bot_account(
    project_root: Path,
    broker,
    *,
    account_id: str,
    alias: str = "",
    dedicated_confirmed: bool,
    budget_usd: float,
    stock_source: str,
) -> SetupResult:
    """Validate a clean dedicated account before creating account state."""
    account_id = validate_account_id(account_id)
    if not dedicated_confirmed:
        return SetupResult(False, "dedicated_account_confirmation_required")
    if stock_source not in {"automatic", "manual"}:
        return SetupResult(False, "invalid_stock_source")
    if budget_usd <= 0:
        return SetupResult(False, "budget_must_be_positive")
    registry = AccountRegistry(Path(project_root) / "bot_accounts.json")
    existing = registry.load()
    if account_id in existing:
        return SetupResult(False, "account_already_configured")
    positions = broker.get_positions(account_id=account_id)
    open_orders = broker.get_open_orders(account_id=account_id)
    blocking_positions = tuple(sorted(symbol for symbol, qty in positions.items() if float(qty) != 0))
    blocking_orders = tuple(sorted(
        str(getattr(getattr(row, "order", row), "orderId", "unknown")) for row in open_orders
    ))
    if blocking_positions or blocking_orders:
        return SetupResult(False, "account_must_be_empty", blocking_positions=blocking_positions,
                           blocking_orders=blocking_orders)
    snapshot = broker.get_account_snapshot(account_id=account_id)
    available_usd = max(0.0, float(snapshot.spendable_usd or 0.0))
    if budget_usd > available_usd:
        return SetupResult(False, "budget_exceeds_available_usd",
                           additional_usd_required=round(budget_usd - available_usd, 2))
    record = BotAccount(account_id, alias, float(budget_usd), stock_source, "inactive")
    live_paths = LivePaths(project_root, account_id)
    live_dir = live_paths.state_dir
    picker_dir = PickerPaths(project_root, account_id).state_dir
    live_dir.mkdir(parents=True, exist_ok=True)
    try:
        picker_dir.mkdir(parents=True, exist_ok=True)
        # Bind the operator-approved hard budget before the account can become
        # ready. The worker must never infer this control from whole-account
        # cash after activation.
        save_live_config(
            live_paths.config_path,
            LiveConfig(trading_budget_usd=float(budget_usd)),
        )
        registry.save({**existing, account_id: record})
    except Exception:
        # Do not leave a half-added account visible or usable.
        import shutil

        shutil.rmtree(live_dir.parent, ignore_errors=True)
        raise
    return SetupResult(True, "added_inactive", account=record)
