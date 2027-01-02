#!/usr/bin/env python3
"""Analyze timestamped regular-session verification artifacts read-only."""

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
from app.live.session_evidence import analyze_regular_session_evidence, evidence_analysis_exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, help="optional analysis JSON output path")
    parser.add_argument("--json", action="store_true", help="print the complete JSON analysis")
    args = parser.parse_args(argv)

    report = analyze_regular_session_evidence(args.artifact_dir)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(args.out, report)

    assessment = report.get("assessment") or {}
    freshness = report.get("hourly_freshness") or {}
    queue = report.get("queue") or {}
    regular = report.get("regular_data") or {}
    first_regular = (regular.get("first_regular_data_cycle") or {}).get("last_cycle_at_utc")
    first_fresh = (freshness.get("first_fresh_evidence") or {}).get("last_cycle_at_utc")
    first_expiry = (queue.get("first_expiry_evidence") or {}).get("generated_at_utc")
    print(
        "status={status} artifacts={artifacts} queue_evidence={queue_evidence} "
        "hourly_evidence={hourly_evidence} first_regular={first_regular} "
        "first_expiry={first_expiry} first_fresh={first_fresh} "
        "stale_rejections={stale_rejections} queue_fill_detected={queue_fill}".format(
            status=report.get("status"),
            artifacts=report.get("artifact_count"),
            queue_evidence=assessment.get("queue_evidence_status"),
            hourly_evidence=assessment.get("hourly_freshness_status"),
            first_regular=first_regular,
            first_expiry=first_expiry,
            first_fresh=first_fresh,
            stale_rejections=freshness.get("stale_rejection_artifact_count"),
            queue_fill=str(bool(assessment.get("queue_fill_detected"))).lower(),
        )
    )
    for reason in assessment.get("reasons") or []:
        print(f"assessment: {reason}")
    if args.out:
        print(f"wrote {args.out}")
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    return evidence_analysis_exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
