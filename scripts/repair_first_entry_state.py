from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.live.first_entry_repair import repair_first_entry_state
from app.paths import LivePaths


def main() -> int:
    parser = argparse.ArgumentParser(description="Repair missing first-entry live-state fields from audit fills.")
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--symbol", action="append", required=True)
    parser.add_argument("--apply", action="store_true", help="Write state; default is dry-run")
    args = parser.parse_args()

    paths = LivePaths(project_root=args.project_root, account_id=args.account_id)
    result = repair_first_entry_state(paths, symbols=args.symbol, dry_run=not args.apply)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["changed"] or not result["skipped"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
