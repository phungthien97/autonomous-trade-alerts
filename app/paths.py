from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

_CODE_ROOT = Path(__file__).resolve().parents[1]
_STATE_ROOT = os.environ.get("BOT_STATE_ROOT", "").strip()
ROOT = Path(_STATE_ROOT).expanduser().resolve() if _STATE_ROOT else _CODE_ROOT

@dataclass(frozen=True)
class LivePaths:
    """Paths for the live variant under state_live/ (or a custom project root)."""

    project_root: Path | None = None
    account_id: str | None = None

    @property
    def state_dir(self) -> Path:
        base = self.project_root if self.project_root is not None else ROOT
        if self.account_id is not None:
            from app.accounts import validate_account_id

            return base / "accounts" / validate_account_id(self.account_id) / "live"
        return base / "state_live"

    @property
    def registry_path(self) -> Path:
        base = self.project_root if self.project_root is not None else ROOT
        return base / "bot_accounts.json"

    @property
    def config_path(self) -> Path:
        return self.state_dir / "config.json"

    @property
    def state_path(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def trades_path(self) -> Path:
        return self.state_dir / "trades.csv"

    @property
    def equity_path(self) -> Path:
        return self.state_dir / "equity.csv"

    @property
    def account_nav_path(self) -> Path:
        """Daily account equity (NetLiquidation) for performance charts."""
        return self.state_dir / "account_nav.csv"

    @property
    def baseline_validation_path(self) -> Path:
        """Metadata for the measured item-#7 baseline experiment."""
        return self.state_dir / "baseline_validation.json"

    @property
    def baseline_value_path(self) -> Path:
        """Virtual-wallet valuation snapshots for the measured baseline."""
        return self.state_dir / "baseline_value.csv"

    @property
    def audit_dir(self) -> Path:
        return self.state_dir / "audit"

    @property
    def audit_log_path(self) -> Path:
        return self.audit_dir / "events.jsonl"

    @property
    def queue_path(self) -> Path:
        return self.state_dir / "queue.json"

    @property
    def idempotency_path(self) -> Path:
        return self.state_dir / "idempotency.json"

    @property
    def risk_path(self) -> Path:
        return self.state_dir / "risk.json"

    @property
    def integrity_incident_path(self) -> Path:
        return self.state_dir / "integrity_incident.json"

    @property
    def alert_cooldown_path(self) -> Path:
        return self.state_dir / "alert_cooldown.json"

    @property
    def last_cycle_path(self) -> Path:
        return self.state_dir / "last_cycle.json"

    @property
    def ibkr_connection_attestation_path(self) -> Path:
        return self.state_dir / "ibkr_connection_attestation.json"

    @property
    def outage_path(self) -> Path:
        return self.state_dir / "outage.json"

    @property
    def capital_plan_path(self) -> Path:
        """User-requested allocation change, optionally waiting for next RTH."""
        return self.state_dir / "capital_plan.json"

    @property
    def allocation_path(self) -> Path:
        """Base-sleeve and shared extra-pool bookkeeping for this account."""
        return self.state_dir / "allocation.json"

@dataclass(frozen=True)
class PickerPaths:
    """Paths for S&P picker artifacts under state_picker/ (or a custom project root)."""

    project_root: Path | None = None
    account_id: str | None = None

    @property
    def state_dir(self) -> Path:
        base = self.project_root if self.project_root is not None else ROOT
        if self.account_id is not None:
            from app.accounts import validate_account_id

            return base / "accounts" / validate_account_id(self.account_id) / "picker"
        return base / "state_picker"

    @property
    def sp500_cache_path(self) -> Path:
        return self.state_dir / "sp500_cache.json"

    @property
    def pending_selection_path(self) -> Path:
        return self.state_dir / "pending_selection.json"

    @property
    def active_selection_path(self) -> Path:
        return self.state_dir / "active_selection.json"

    @property
    def ranking_runs_dir(self) -> Path:
        return self.state_dir / "ranking_runs"

    @property
    def last_rank_status_path(self) -> Path:
        """Last timer outcome (ran / skipped) for dashboard + ops."""
        return self.state_dir / "last_rank_status.json"
