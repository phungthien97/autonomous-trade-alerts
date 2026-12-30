"""Write a small deployment audit record without requiring application dependencies."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def write_deployment_record(state_root: Path, previous_commit: str, commit: str, *, now: datetime | None = None) -> Path:
    now = now or datetime.now(timezone.utc)
    deployments = Path(state_root) / "deployments"
    deployments.mkdir(parents=True, exist_ok=True)
    payload = {
        "deployed_at_utc": now.isoformat(),
        "previous_commit": previous_commit,
        "commit": commit,
        "deployment": "paper",
        "state_root": str(state_root),
    }
    text = json.dumps(payload, indent=2) + "\n"
    path = deployments / (now.strftime("%Y%m%dT%H%M%SZ") + ".json")
    path.write_text(text, encoding="utf-8")
    (deployments / "last-successful.json").write_text(text, encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3:
        print("usage: write_deployment_record.py STATE_ROOT PREVIOUS_COMMIT COMMIT", file=sys.stderr)
        return 2
    write_deployment_record(Path(args[0]), args[1], args[2])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
