"""Report or apply IBC incoming-API-connection hardening.

Default usage is a non-mutating report. Use --execute to update the IBC and
Gateway configuration files. This script never restarts IB Gateway.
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

from app.ibc_hardening import apply_configuration, inspect_configuration, probe_api_connection, utc_now_iso


def _write_report(out_dir: Path, report: dict[str, Any]) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = out_dir / f"{stamp}.json"
    latest_path = out_dir / "latest.json"
    report["report_path"] = str(out_path)
    report["latest_report_path"] = str(latest_path)
    payload = json.dumps(report, indent=2)
    out_path.write_text(payload, encoding="utf-8")
    latest_path.write_text(payload, encoding="utf-8")
    return out_path, latest_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report or apply IBC incoming-API hardening")
    parser.add_argument("--ibc-config", type=Path, default=Path("/home/ubuntu/ibc/config.ini"))
    parser.add_argument("--jts-ini", type=Path, default=Path("/home/ubuntu/Jts/jts.ini"))
    parser.add_argument("--execute", action="store_true", help="mutate configuration; default is dry-run")
    parser.add_argument("--require-hardened", action="store_true", help="exit nonzero unless final status is hardened")
    parser.add_argument("--probe-local", action="store_true", help="perform a real localhost IBKR API probe")
    parser.add_argument("--probe-untrusted-host", help="probe this non-local host/IP and require it to be rejected")
    parser.add_argument("--api-port", type=int, default=4002)
    parser.add_argument("--probe-client-id", type=int, default=68)
    parser.add_argument("--probe-timeout", type=int, default=8)
    parser.add_argument("--report-dir", type=Path, help="write timestamped JSON and latest.json reports")
    args = parser.parse_args(argv)

    report: dict[str, Any] = {
        "generated_at": utc_now_iso(),
        "execute": bool(args.execute),
        "ibc_config": str(args.ibc_config),
        "jts_ini": str(args.jts_ini),
    }

    if args.execute:
        mutation = apply_configuration(args.ibc_config, args.jts_ini)
        report["mutation"] = {
            "changed_files": mutation["changed_files"],
            "changed_settings": mutation["changed_settings"],
        }
        report["before"] = mutation["before"]
        final = mutation["after"]
    else:
        final = inspect_configuration(args.ibc_config, args.jts_ini)
    report["final"] = final

    probes: dict[str, Any] = {}
    probe_failed = False
    if args.probe_local:
        local = probe_api_connection("127.0.0.1", args.api_port, args.probe_client_id, args.probe_timeout)
        probes["localhost"] = local
        if not local.get("connected"):
            probe_failed = True
    if args.probe_untrusted_host:
        untrusted = probe_api_connection(
            args.probe_untrusted_host,
            args.api_port,
            args.probe_client_id + 1,
            args.probe_timeout,
        )
        untrusted["rejected"] = not bool(untrusted.get("connected"))
        probes["untrusted"] = untrusted
        if not untrusted["rejected"]:
            probe_failed = True
    if probes:
        report["probes"] = probes

    if args.report_dir:
        _write_report(args.report_dir, report)

    print(json.dumps(report, indent=2))

    if final.get("status") != "hardened" and (args.execute or args.require_hardened):
        return 1
    if probe_failed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
