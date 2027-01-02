"""Write the consolidated item-#7 baseline review report.

Intended VPS usage:

    /opt/autonomous-trade-alerts-venv/bin/python /opt/autonomous-trade-alerts/scripts/report_item7_baseline.py \
      --state-root /var/lib/autonomous-trade-alerts/paper \
      --account-id DUR235447

The timestamped report and a convenient ``latest.json`` copy are written under
``<state-root>/baseline_reports/item7/``.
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

from app.live.baseline_report import build_baseline_status_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write consolidated item-7 baseline review report")
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--no-fetch", action="store_true", help="do not download benchmark market data")
    args = parser.parse_args(argv)

    state_dir = args.state_root / "accounts" / args.account_id / "live"
    report = build_baseline_status_report(state_dir, fetch_benchmark=not args.no_fetch)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = args.out_dir or (args.state_root / "baseline_reports" / "item7")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{stamp}.json"
    latest_path = out_dir / "latest.json"
    payload = json.dumps(report, indent=2)
    out_path.write_text(payload, encoding="utf-8")
    latest_path.write_text(payload, encoding="utf-8")

    stage1 = report.get("stage1", {})
    stage2 = report.get("stage2", {})
    roundtrips = (report.get("roundtrips") or {}).get("all_summary") or {}
    benchmark = report.get("benchmark") or {}
    excess_label = (
        "zsp_excess_preliminary" if benchmark.get("comparison_preliminary") else "zsp_excess"
    )
    excess_value = benchmark.get("excess_vs_zsp_cad")
    if excess_value is None:
        excess_value = benchmark.get("excess_vs_zsp_cad_preliminary")
    print(
        "stage1={s1}({s1d}/{s1t}) stage2={s2}({s2d}/{s2t}) "
        "ordinary_cycles={cycles} ordinary_net={net:.2f} {excess_label}={excess}".format(
            s1=stage1.get("status"),
            s1d=stage1.get("completed_sessions"),
            s1t=stage1.get("total_sessions"),
            s2=stage2.get("status"),
            s2d=stage2.get("completed_sessions"),
            s2t=stage2.get("total_sessions"),
            cycles=roundtrips.get("ordinary_signal_cycle_count", 0),
            net=float(roundtrips.get("net_pnl_ordinary_signal_cycles") or 0.0),
            excess_label=excess_label,
            excess=excess_value,
        )
    )
    print(f"wrote {out_path}")
    print(f"wrote {latest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
