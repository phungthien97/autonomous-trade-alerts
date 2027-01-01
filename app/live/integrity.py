"""Validation for safety-critical JSON control-plane files."""

from __future__ import annotations

import json
from pathlib import Path


class StateIntegrityError(RuntimeError):
    """A safety-critical state file exists but is not one valid JSON object."""

    def __init__(self, kind: str, path: Path, reason: str):
        self.kind = str(kind)
        self.path = Path(path)
        self.reason = str(reason)
        super().__init__(
            f"corrupt safety-critical {self.kind} file at {self.path}: {self.reason}"
        )


def validate_critical_json_files(paths) -> None:
    """Fail fast when config/state/risk/capital-plan data is corrupt.

    This intentionally validates only presence-as-valid-JSON-object semantics.
    It does not overwrite, quarantine, or silently restore stale backups: a
    corrupt control-plane file requires visible operator review.
    """
    for kind, path in (
        ("config", paths.config_path),
        ("state", paths.state_path),
        ("risk", paths.risk_path),
        ("capital_plan", paths.capital_plan_path),
    ):
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StateIntegrityError(kind, path, f"{type(exc).__name__}: {exc}") from exc
        if not isinstance(raw, dict):
            raise StateIntegrityError(kind, path, "top-level JSON value is not an object")
