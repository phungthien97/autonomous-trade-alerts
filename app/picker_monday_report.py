"""Send the account-aware Monday picker summary without waiting on research."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.paths import ROOT
from app.picker.notify import send_picker_email
from app.picker.weekly_report import send_monday_summary_if_due

ET = ZoneInfo("America/New_York")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send the Monday multi-account picker summary")
    parser.add_argument("--project-root", default=None)
    args = parser.parse_args(argv)
    root = Path(args.project_root) if args.project_root else ROOT
    status = send_monday_summary_if_due(
        root, now=datetime.now(ET), sender=send_picker_email,
    )
    print(f"monday_summary={status}")
    return 1 if status == "send_failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
