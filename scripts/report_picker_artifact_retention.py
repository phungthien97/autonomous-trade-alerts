"""Report or execute picker ranking-artifact retention.

Dry-run VPS usage (no artifact mutation):

    /opt/autonomous-trade-alerts-venv/bin/python scripts/report_picker_artifact_retention.py \
      --state-root /var/lib/autonomous-trade-alerts/paper \
      --account-id DUR235447

Weekly automation uses ``--all-accounts --execute``. Execution requires the
explicit ``--execute`` flag. Single-account reports are written under
``<state-root>/picker_artifact_reports/item16/``; all-account aggregate reports
are written under ``<state-root>/picker_artifact_reports/item16/all-accounts/``.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.accounts import AccountRegistry
from app.picker.artifact_retention import enforce_ranking_artifact_retention


def _read_json(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        return {}


def _protected_run_ids(picker_dir: Path) -> list[str]:
    protected: list[str] = []
    for name in ("active_selection.json", "pending_selection.json", "last_rank_status.json"):
        payload = _read_json(picker_dir / name)
        run_id = payload.get("run_id")
        if run_id:
            protected.append(str(run_id))
    return protected


def _write_report(out_dir: Path, report: dict[str, Any], stamp: str) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{stamp}.json"
    latest_path = out_dir / "latest.json"
    payload = json.dumps(report, indent=2)
    out_path.write_text(payload, encoding="utf-8")
    latest_path.write_text(payload, encoding="utf-8")
    return out_path, latest_path


def _print_account_summary(account_id: str, report: dict[str, Any], *, execute: bool) -> None:
    summary = report.get("summary") or {}
    counts = summary.get("actions_by_type") or {}
    print(
        "account={account} execute={execute} files={files} current_bytes={bytes} planned={planned} "
        "migrations={migrations} compressions={compressions} detail_prunes={detail_prunes} "
        "compact_prunes={compact_prunes} errors={errors}".format(
            account=account_id,
            execute=str(execute).lower(),
            files=summary.get("compact_json_files", 0),
            bytes=summary.get("current_bytes", 0),
            planned=summary.get("planned_actions", 0),
            migrations=counts.get("migrate_legacy_report", 0) + counts.get("rewrite_compact_report", 0),
            compressions=counts.get("compress_compact_report", 0) + counts.get("remove_duplicate_compact_json", 0),
            detail_prunes=counts.get("prune_detail_archive", 0),
            compact_prunes=counts.get("prune_compact_archive", 0),
            errors=summary.get("errors", 0) + summary.get("failed_actions", 0),
        )
    )


def _run_account(
    state_root: Path,
    account_id: str,
    *,
    execute: bool,
    detail_retention_days: int,
    compact_retention_days: int,
    uncompressed_compact_reports: int,
) -> dict[str, Any]:
    picker_dir = state_root / "accounts" / account_id / "picker"
    report = enforce_ranking_artifact_retention(
        picker_dir / "ranking_runs",
        execute=execute,
        protected_run_ids=_protected_run_ids(picker_dir),
        detail_retention_days=detail_retention_days,
        compact_retention_days=compact_retention_days,
        uncompressed_compact_reports=uncompressed_compact_reports,
    )
    report["account_id"] = account_id
    return report


def _configured_account_ids(state_root: Path) -> list[str]:
    return sorted(AccountRegistry(state_root / "bot_accounts.json").load())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report or execute picker artifact retention")
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument("--account-id", help="one configured account; required unless --all-accounts is used")
    parser.add_argument("--all-accounts", action="store_true", help="process every account in bot_accounts.json")
    parser.add_argument("--execute", action="store_true", help="mutate artifacts after verification; default is dry-run")
    parser.add_argument("--detail-retention-days", type=int, default=730)
    parser.add_argument("--compact-retention-days", type=int, default=1825)
    parser.add_argument("--uncompressed-compact-reports", type=int, default=13)
    parser.add_argument("--out-dir", type=Path)
    args = parser.parse_args(argv)

    if args.all_accounts and args.account_id:
        parser.error("--account-id and --all-accounts are mutually exclusive")
    if not args.all_accounts and not args.account_id:
        parser.error("--account-id is required unless --all-accounts is used")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if not args.all_accounts:
        report = _run_account(
            args.state_root,
            args.account_id,
            execute=args.execute,
            detail_retention_days=args.detail_retention_days,
            compact_retention_days=args.compact_retention_days,
            uncompressed_compact_reports=args.uncompressed_compact_reports,
        )
        out_dir = args.out_dir or (args.state_root / "picker_artifact_reports" / "item16")
        out_path, latest_path = _write_report(out_dir, report, stamp)
        _print_account_summary(args.account_id, report, execute=args.execute)
        print(f"wrote {out_path}")
        print(f"wrote {latest_path}")
        return 1 if report.get("status") == "error" else 0

    try:
        account_ids = _configured_account_ids(args.state_root)
    except (OSError, ValueError, TypeError) as exc:
        print(f"error: could not load account registry: {exc}", file=sys.stderr)
        return 2
    if not account_ids:
        print("error: account registry has no configured accounts", file=sys.stderr)
        return 2

    reports: dict[str, dict[str, Any]] = {}
    for account_id in account_ids:
        try:
            report = _run_account(
                args.state_root,
                account_id,
                execute=args.execute,
                detail_retention_days=args.detail_retention_days,
                compact_retention_days=args.compact_retention_days,
                uncompressed_compact_reports=args.uncompressed_compact_reports,
            )
        except Exception as exc:  # noqa: BLE001 - one bad account must not block the others
            report = {
                "status": "error",
                "account_id": account_id,
                "summary": {"errors": 1, "planned_actions": 0, "actions_by_type": {}},
                "errors": [{"account_id": account_id, "error": f"{type(exc).__name__}: {exc}"}],
            }
        reports[account_id] = report
        _print_account_summary(account_id, report, execute=args.execute)

    failed_accounts = sorted(account_id for account_id, report in reports.items() if report.get("status") == "error")
    aggregate = {
        "status": "error" if failed_accounts else "ok",
        "execute": bool(args.execute),
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "account_count": len(reports),
        "failed_accounts": failed_accounts,
        "accounts": reports,
    }
    out_dir = args.out_dir or (args.state_root / "picker_artifact_reports" / "item16" / "all-accounts")
    out_path, latest_path = _write_report(out_dir, aggregate, stamp)
    print(f"wrote {out_path}")
    print(f"wrote {latest_path}")
    return 1 if failed_accounts else 0


if __name__ == "__main__":
    raise SystemExit(main())
