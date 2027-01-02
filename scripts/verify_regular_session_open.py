#!/usr/bin/env python3
"""Collect read-only evidence for regular-session queue-expiry verification.

This script does not inspect or mutate broker orders and does not change
trading state. It reads the account's state/audit files and, when ``--out-dir``
is supplied, writes a timestamped evidence artifact for later review.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.atomic import write_json_atomic
from app.live.session_verification import build_regular_session_verification, verification_exit_code


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _safe_label(value: str) -> str:
    label = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip("-.")
    return label or "manual"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--since-utc", help="include audit rows at/after this ISO timestamp; default is --since-hours before now")
    parser.add_argument("--since-hours", type=float, default=72.0)
    parser.add_argument("--label", default="manual", help="artifact label such as preopen or postopen")
    parser.add_argument("--out-dir", type=Path, help="write timestamped evidence JSON here; omitted means print-only")
    parser.add_argument("--json", action="store_true", help="print the complete JSON report")
    args = parser.parse_args(argv)

    report = build_regular_session_verification(
        args.state_root,
        args.account_id,
        since_utc=_parse_datetime(args.since_utc),
        since_hours=args.since_hours,
    )
    report["artifact_label"] = _safe_label(args.label)

    written = []
    if args.out_dir:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        label = _safe_label(args.label)
        args.out_dir.mkdir(parents=True, exist_ok=True)
        out_path = args.out_dir / f"{stamp}-{label}.json"
        latest_path = args.out_dir / f"latest-{label}.json"
        write_json_atomic(out_path, report)
        write_json_atomic(latest_path, report)
        written.extend([out_path, latest_path])

    queue = report.get("queue") or {}
    audit = report.get("audit") or {}
    cycle = report.get("last_cycle") or {}
    assessment = report.get("assessment") or {}
    freshness = report.get("hourly_freshness") or {}
    stale_symbols = freshness.get("stale_symbols")
    if not freshness.get("present"):
        freshness_state = "missing"
    elif freshness.get("stale_rejection_observed") or (isinstance(stale_symbols, list) and stale_symbols):
        freshness_state = "stale_rejected"
    else:
        freshness_state = "fresh"
    print(
        "status={status} queue_rows={queue_rows} stale_expiry_evidence={expiry} "
        "stale_decision_fills={stale_fills} queue_fill_detected={fill} "
        "regular_data_cycle={regular} hourly_freshness={freshness} last_cycle={at}".format(
            status=report.get("status"),
            queue_rows=queue.get("row_count"),
            expiry=audit.get("stale_outside_rth_expiry_count"),
            stale_fills=audit.get("stale_decision_fill_count"),
            fill=str(bool(assessment.get("queue_fill_detected"))).lower(),
            regular=str(bool(assessment.get("regular_data_cycle_observed"))).lower(),
            freshness=freshness_state,
            at=cycle.get("at_utc"),
        )
    )
    for reason in assessment.get("reasons") or []:
        print(f"assessment: {reason}")
    for path in written:
        print(f"wrote {path}")
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    return verification_exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
