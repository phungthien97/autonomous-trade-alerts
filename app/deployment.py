"""Paper/Live deployment separation safeguards."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


def deployment_for_mode(mode: str) -> str:
    value = str(getattr(mode, "value", mode)).lower()
    if value == "broker_paper":
        return "paper"
    if value in {"live", "live_dry_run"}:
        return "live"
    raise ValueError(f"mode {value!r} is not a broker deployment")


def prepare_deployment_root(root: Path, mode: str, *, env: dict[str, str] | None = None) -> str:
    """Stamp a state root once and refuse to reuse it across Paper and Live."""
    env = os.environ if env is None else env
    target = deployment_for_mode(mode)
    declared = str(env.get("BOT_DEPLOYMENT", "")).strip().lower()
    if declared and declared not in {"paper", "live"}:
        raise ValueError("BOT_DEPLOYMENT must be 'paper' or 'live'")
    if declared and declared != target:
        raise RuntimeError(f"This service is marked {declared}, but worker mode is {target}.")
    path = Path(root).expanduser().resolve()
    marker = path / ".bot-deployment.json"
    if marker.exists():
        try:
            existing = json.loads(marker.read_text(encoding="utf-8"))
            existing_kind = str(existing["deployment"]).lower()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError("Deployment marker is unreadable; refusing to use this state root.") from exc
        if existing_kind != target:
            raise RuntimeError(
                f"State root belongs to the {existing_kind.title()} deployment; refusing {target.title()} mode."
            )
        return target

    if target == "live":
        if not env.get("BOT_STATE_ROOT"):
            raise RuntimeError("Live mode requires a dedicated BOT_STATE_ROOT outside the Paper checkout.")
        paper_state = [path / name for name in ("bot_accounts.json", "accounts", "state_live", "state_picker")]
        if any(candidate.exists() for candidate in paper_state):
            raise RuntimeError("Live state root is not empty; use a clean root and add the live IBKR account there.")

    path.mkdir(parents=True, exist_ok=True)
    temp = marker.with_suffix(".tmp")
    temp.write_text(json.dumps({
        "deployment": target,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }, indent=2) + "\n", encoding="utf-8")
    temp.replace(marker)
    return target


def configured_deployment(root: Path) -> str | None:
    """Read the display-only environment label; never changes deployment mode."""
    env_label = os.environ.get("BOT_DEPLOYMENT")
    if env_label in {"paper", "live"}:
        return env_label
    try:
        raw = json.loads((Path(root) / ".bot-deployment.json").read_text(encoding="utf-8"))
        value = str(raw.get("deployment", "")).lower()
        return value if value in {"paper", "live"} else None
    except (OSError, ValueError, TypeError):
        return None
