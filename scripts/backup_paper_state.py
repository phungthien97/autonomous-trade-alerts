"""Create a compressed operational-state recovery backup.

Intended VPS usage:

    /opt/autonomous-trade-alerts-venv/bin/python \
      /opt/autonomous-trade-alerts/scripts/backup_paper_state.py \
      --state-root /var/lib/autonomous-trade-alerts/paper

The archive and manifest are written under
``<state-root>/backups/state-snapshots/`` unless ``--output-dir`` is given.
Production uses ``/home/ubuntu/autonomous-trade-backups/state-snapshots`` so
recovery snapshots are outside the active state tree. This script does not
connect to the broker, submit orders, or alter active live state.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.live.state_backup import (  # noqa: E402
    DEFAULT_MAX_INPUT_BYTES,
    DEFAULT_RETENTION_COUNT,
    create_state_backup,
)
from app.notifier import send_signal_email  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create compressed Paper-state recovery backup")
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--retention-count", type=int, default=DEFAULT_RETENTION_COUNT)
    parser.add_argument("--max-input-bytes", type=int, default=DEFAULT_MAX_INPUT_BYTES)
    parser.add_argument("--dry-run", action="store_true", help="scan and report without writing an archive")
    args = parser.parse_args(argv)

    try:
        manifest = create_state_backup(
            args.state_root,
            output_dir=args.output_dir,
            retention_count=args.retention_count,
            max_input_bytes=args.max_input_bytes,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        error = str(exc)
        alert_email_sent = False
        alert_error = None
        body = (
            "The recurring Paper operational-state backup failed.\n\n"
            f"State root: {args.state_root}\n"
            f"Output directory: {args.output_dir or '(default)'}\n"
            f"Error: {error[:1200]}\n\n"
            "The backup tool does not intentionally modify active live state. "
            "Inspect cron.log and latest-manifest.json in the backup directory."
        )
        try:
            alert_email_sent = bool(send_signal_email("[PAPER] State backup failed", body))
        except Exception as alert_exc:  # alert failure must not hide the backup failure
            alert_error = str(alert_exc)
        payload = {"ok": False, "error": error, "alert_email_sent": alert_email_sent}
        if alert_error:
            payload["alert_error"] = alert_error
        print(json.dumps(payload, sort_keys=True))
        return 1
    print(json.dumps({"ok": True, "manifest": manifest}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
