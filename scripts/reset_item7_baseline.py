"""Flatten/reset the Paper account for the item-#7 measured $10k baseline.

Intended VPS usage after deployment:

    /opt/autonomous-trade-alerts-venv/bin/python scripts/reset_item7_baseline.py \
      --state-root /var/lib/autonomous-trade-alerts/paper \
      --account-id DUR235447 \
      --capital-usd 10000 \
      --wait-for-rth \
      --execute

Default is a dry-run. On failure after the worker timer is stopped, the timer is
intentionally left stopped so the old experiment cannot resume with mixed state.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.atomic import write_json_atomic
from app.audit.log import AuditLog
from app.broker.connection_policy import deployment_from_env
from app.broker.ibkr import IbkrBroker
from app.live.baseline_reset import (
    archive_live_state,
    clear_experiment_files,
    preserve_post_flatten_audit,
    write_clean_baseline_state,
)
from app.live.config import load_live_config
from app.live.control import bot_book_symbols, scoped_bot_positions
from app.live.maintenance import (
    cancel_scoped_open_orders_and_verify,
    maintenance_lock,
    stop_worker_timer_and_wait_idle,
)
from app.live.paper_reset import flatten_longs, systemctl, wait_until_rth
from app.live.session import is_us_equity_rth, next_rth_open
from app.paths import LivePaths


def _json(payload):
    print(json.dumps(payload, indent=2, sort_keys=True))


def cancel_account_open_orders(
    broker: IbkrBroker,
    account_id: str,
    symbols: list[str],
    *,
    dry_run: bool,
) -> int:
    """Cancel scoped bot-book orders only after terminal drain verification."""
    allowed = {str(symbol).upper() for symbol in symbols}
    rows = []
    for trade in broker.get_open_orders(account_id):
        contract = getattr(trade, "contract", None)
        symbol = str(getattr(contract, "symbol", "") or "").upper()
        if symbol in allowed:
            rows.append(trade)
    if dry_run:
        return len(rows)
    result = cancel_scoped_open_orders_and_verify(
        broker,
        account_id=account_id,
        symbols=allowed,
    )
    return len(result.get("cancelled_order_ids") or [])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reset Paper state for the item-7 measured baseline")
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--capital-usd", type=float, default=10_000.0)
    parser.add_argument("--backup-root", type=Path)
    parser.add_argument("--wait-for-rth", action="store_true")
    parser.add_argument("--execute", action="store_true", help="place flatten sells and rewrite state")
    parser.add_argument("--no-worker-control", action="store_true", help="do not stop/start live-worker systemd timer")
    args = parser.parse_args(argv)

    dry_run = not args.execute
    paths = LivePaths(project_root=args.state_root, account_id=args.account_id)
    backup_root = args.backup_root or (args.state_root / "backups")
    config = load_live_config(paths.config_path)
    book = bot_book_symbols(paths)
    if not book:
        raise SystemExit("bot book is empty; refusing reset")

    now = datetime.now(timezone.utc)
    if dry_run:
        _json({
            "dry_run": True,
            "state_dir": str(paths.state_dir),
            "backup_root": str(backup_root),
            "account_id": args.account_id,
            "capital_usd": args.capital_usd,
            "symbols": config.symbols,
            "bot_book": book,
            "rth_now": is_us_equity_rth(now),
            "next_rth_open": next_rth_open(now).isoformat(),
        })
        return 0

    maintenance_file_lock = maintenance_lock(args.state_root)
    maintenance_file_lock.acquire()
    try:
        worker_stopped = False
        worker_pause_path = args.state_root / "live-worker.pause"
        if not args.no_worker_control:
            args.state_root.mkdir(parents=True, exist_ok=True)
            write_json_atomic(worker_pause_path, {
                "reason": "item7 baseline reset in progress",
                "account_id": args.account_id,
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
            })
            stop_worker_timer_and_wait_idle(dry_run=False)
            worker_stopped = True

        try:
            if args.wait_for_rth:
                wait_until_rth()
            elif not is_us_equity_rth(datetime.now(timezone.utc)):
                raise RuntimeError(f"not regular hours; next open {next_rth_open(datetime.now(timezone.utc)).isoformat()}")

            archive = archive_live_state(paths, backup_root, label="item7-baseline-reset")
            broker = IbkrBroker(
                account_id=args.account_id,
                required_deployment=deployment_from_env(),
            )
            cancelled = cancel_account_open_orders(broker, args.account_id, book, dry_run=False)
            positions = scoped_bot_positions(paths, broker.get_positions(args.account_id) or {})
            flatten_longs(
                broker,
                positions,
                dry_run=False,
                timeout_sec=240,
                audit=AuditLog(paths.audit_log_path),
                audit_actor="system",
                audit_cause="baseline_reset",
                audit_reason="Item 7 baseline reset flatten",
            )
            remaining = scoped_bot_positions(paths, broker.get_positions(args.account_id) or {})
            if remaining:
                raise RuntimeError(f"baseline reset refused: bot positions remain after flatten: {remaining}")

            preserve_post_flatten_audit(paths, archive)
            removed = clear_experiment_files(paths)
            started_at = datetime.now(timezone.utc)
            written = write_clean_baseline_state(
                paths,
                capital_usd=args.capital_usd,
                symbols=list(config.symbols),
                started_at=started_at,
                archive_dir=archive,
            )
            summary = {
                "status": "reset_complete",
                "archive_dir": str(archive),
                "cancelled_open_orders": cancelled,
                "flattened_positions": positions,
                "removed_files": removed,
                "started_at_utc": started_at.isoformat(),
                "capital_usd": args.capital_usd,
                "symbols": list(config.symbols),
                "target_generation": "worker will regenerate whole-share allocation targets from the $10k budget",
                "baseline_metadata": written["metadata"],
            }
            _json(summary)
        except Exception as exc:
            _json({
                "status": "reset_failed",
                "error": str(exc),
                "worker_timer": "left stopped; inspect and fix before restarting" if worker_stopped else "unchanged",
            })
            return 2

        if worker_stopped:
            worker_pause_path.unlink(missing_ok=True)
            systemctl(["start", "live-worker.timer"], dry_run=False)
        return 0
    finally:
        maintenance_file_lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
