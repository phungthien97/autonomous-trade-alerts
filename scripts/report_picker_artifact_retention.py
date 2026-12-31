"""Report or execute picker ranking-artifact retention.

Dry-run VPS usage (no artifact mutation):

    /opt/autonomous-trade-alerts-venv/bin/python scripts/report_picker_artifact_retention.py \
      --state-root /var/lib/autonomous-trade-alerts/paper \
      --account-id DUR235447

Execution requires the explicit ``--execute`` flag. The timestamped report and
``latest.json`` are written under ``<state-root>/picker_artifact_reports/item16/``.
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report or execute picker artifact retention")
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--execute", action="store_true", help="mutate artifacts after verification; default is dry-run")
    parser.add_argument("--detail-retention-days", type=int, default=730)
    parser.add_argument("--compact-retention-days", type=int, default=1825)
    parser.add_argument("--uncompressed-compact-reports", type=int, default=13)
    parser.add_argument("--out-dir", type=Path)
    args = parser.parse_args(argv)

    picker_dir = args.state_root / "accounts" / args.account_id / "picker"
    report = enforce_ranking_artifact_retention(
        picker_dir / "ranking_runs",
        execute=args.execute,
        protected_run_ids=_protected_run_ids(picker_dir),
        detail_retention_days=args.detail_retention_days,
        compact_retention_days=args.compact_retention_days,
        uncompressed_compact_reports=args.uncompressed_compact_reports,
    )

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = args.out_dir or (args.state_root / "picker_artifact_reports" / "item16")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{stamp}.json"
    latest_path = out_dir / "latest.json"
    payload = json.dumps(report, indent=2)
    out_path.write_text(payload, encoding="utf-8")
    latest_path.write_text(payload, encoding="utf-8")

    summary = report.get("summary") or {}
    counts = summary.get("actions_by_type") or {}
    print(
        "execute={execute} files={files} current_bytes={bytes} planned={planned} "
        "migrations={migrations} compressions={compressions} detail_prunes={detail_prunes} "
        "compact_prunes={compact_prunes} errors={errors}".format(
            execute=str(args.execute).lower(),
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
    print(f"wrote {out_path}")
    print(f"wrote {latest_path}")
    return 1 if report.get("status") == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
