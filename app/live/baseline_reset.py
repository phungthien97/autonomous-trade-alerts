"""Operational helpers for the item-#7 clean measured Paper baseline reset."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from app.atomic import write_text_atomic
from app.audit.log import AuditLog
from app.live.baseline_validation import write_baseline_metadata
from app.live.config import update_live_config
from app.live.control_plane import update_json_object
from app.live.paper_reset import build_flat_assets
from app.live.queue import PendingIntentStore
from app.paths import LivePaths

RESET_REMOVED_FILES = (
    "allocation.json",
    "capital_plan.json",
    "idempotency.json",
    "last_cycle.json",
    "baseline_value.csv",
    "baseline_validation.json",
    "outage.json",
    "trades.csv",
    "equity.csv",
)


def archive_live_state(paths: LivePaths, backup_root: Path, *, label: str) -> Path:
    """Copy the complete account live state directory into a timestamped archive."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = Path(backup_root) / f"{label}-{stamp}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if paths.state_dir.exists():
        shutil.copytree(paths.state_dir, dest / "live-pre-reset")
    else:
        (dest / "live-pre-reset").mkdir(parents=True, exist_ok=True)
    # Active picker rows control the same experiment (symbols, thresholds, and
    # entry/exit-only flags), so preserve them with the live-state archive.
    picker_dir = paths.state_dir.parent / "picker"
    if picker_dir.exists():
        shutil.copytree(picker_dir, dest / "picker-pre-reset")
    return dest


def preserve_post_flatten_audit(paths: LivePaths, archive_dir: Path) -> Path | None:
    """Preserve reset/flatten audit events before starting a clean audit log."""
    source = paths.audit_log_path
    if not source.exists():
        return None
    dest = Path(archive_dir) / "events-through-flatten.jsonl"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, dest)
    return dest


def clear_experiment_files(paths: LivePaths) -> list[str]:
    """Remove mutable experiment files after they have been archived.

    This is deliberately explicit and narrow. It does not remove config.json,
    state.json, queue.json, risk.json, account_nav.csv, or the audit directory;
    those are rewritten or preserved by the reset flow.
    """
    removed: list[str] = []
    for name in RESET_REMOVED_FILES:
        path = paths.state_dir / name
        if path.exists():
            path.unlink()
            removed.append(name)
    return removed


def write_clean_baseline_state(
    paths: LivePaths,
    *,
    capital_usd: float,
    symbols: Sequence[str],
    started_at: datetime,
    archive_dir: Path,
) -> dict[str, Any]:
    """Write a clean flat config/state/audit baseline while preserving symbols/settings."""
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    started_at = started_at.astimezone(timezone.utc)
    ordered = [str(symbol).upper() for symbol in symbols]
    if not ordered:
        raise ValueError("baseline reset requires at least one configured symbol")
    capital = float(capital_usd)
    if capital <= 0:
        raise ValueError("baseline capital must be positive")

    def mutate_config(config):
        config.total_cash = capital
        config.trading_budget_usd = capital
        config.use_account_cash = True

    config = update_live_config(paths.config_path, mutate_config)

    each = capital / len(ordered)
    assets = build_flat_assets(ordered, {symbol: each for symbol in ordered}, existing={})
    state = {
        "assets": assets,
        "cash_usd": capital,
        "trading_budget_usd": capital,
        "baseline_reset": {
            "started_at_utc": started_at.isoformat(),
            "capital_usd": capital,
            "share_sizing": "whole_shares",
            "archive_dir": str(archive_dir),
        },
    }
    def replace_state(raw: dict[str, Any]) -> None:
        raw.clear()
        raw.update(state)

    update_json_object(paths.state_path, replace_state, default={})
    PendingIntentStore(paths.queue_path).clear()

    paths.audit_dir.mkdir(parents=True, exist_ok=True)
    write_text_atomic(paths.audit_log_path, "", backup=True)
    metadata = write_baseline_metadata(
        paths.baseline_validation_path,
        start_at_utc=started_at,
        initial_capital_usd=capital,
        symbols=ordered,
    )
    AuditLog(paths.audit_log_path).append(
        "baseline_reset",
        {
            "started_at_utc": started_at.isoformat(),
            "capital_usd": capital,
            "symbols": ordered,
            "share_sizing": "whole_shares",
            "archive_dir": str(archive_dir),
            "reason": "Item 7 clean measured baseline reset",
        },
        actor="system",
        cause="baseline_reset",
    )
    return {"config": config, "state": state, "metadata": metadata}
