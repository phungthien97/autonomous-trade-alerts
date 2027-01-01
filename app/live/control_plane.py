"""Shared serialization primitives for live control-plane state."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable, TypeVar

from app.atomic import FileLock, write_json_atomic


def control_plane_lock(path: Path, *, timeout_seconds: float = 10.0) -> FileLock:
    """Return the per-account lock shared by config/state/risk writers."""
    path = Path(path)
    return FileLock(path.parent / ".control-plane.lock", timeout_seconds=timeout_seconds)


T = TypeVar("T")


def update_json_object(
    path: Path,
    update: Callable[[dict[str, Any]], T],
    *,
    default: dict[str, Any] | None = None,
    backup: bool = True,
) -> dict[str, Any] | T:
    """Load/mutate/write one JSON object inside the control-plane lock."""
    path = Path(path)
    with control_plane_lock(path):
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError(f"control-plane JSON is not an object: {path}")
        else:
            raw = copy.deepcopy(default or {})
        result = update(raw)
        write_json_atomic(path, raw, backup=backup)
    return raw if result is None else result
