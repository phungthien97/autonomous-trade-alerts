"""Three-way merge for worker-owned runtime state and operator control edits."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Mapping

from app.atomic import write_json_atomic
from app.live.control_plane import control_plane_lock
from app.live.integrity import StateIntegrityError

_MISSING = object()

# Operator-facing control fields win when both sides changed the same leaf.
# Other conflicts keep the worker's safety/runtime value but are audited so the
# operator-facing write is visibly rejected rather than silently lost.
_EXTERNAL_PRIORITY_ROOT_KEYS = {
    "trading_budget_usd",
    "allocation_change_pending",
}
_EXTERNAL_PRIORITY_TARGET_KEYS = {
    "budget_drift_approval",
    "drift_status",
}


def _path_text(path: tuple[str, ...]) -> str:
    return ".".join(path) or "<root>"


def _external_priority(path: tuple[str, ...]) -> bool:
    if len(path) == 1 and path[0] in _EXTERNAL_PRIORITY_ROOT_KEYS:
        return True
    return (
        len(path) >= 2
        and path[0] == "allocation_target_set"
        and path[1] in _EXTERNAL_PRIORITY_TARGET_KEYS
    )


def _merge_value(
    base: Any,
    current: Any,
    worker: Any,
    path: tuple[str, ...],
    conflicts: list[dict[str, str]],
) -> Any:
    if worker == base:
        return copy.deepcopy(current)
    if current == base:
        return copy.deepcopy(worker)
    if worker == current:
        return copy.deepcopy(worker)
    if isinstance(base, dict) and isinstance(current, dict) and isinstance(worker, dict):
        merged: dict[str, Any] = {}
        for key in sorted(set(base) | set(current) | set(worker)):
            child = _merge_value(
                base.get(key, _MISSING),
                current.get(key, _MISSING),
                worker.get(key, _MISSING),
                path + (str(key),),
                conflicts,
            )
            if child is not _MISSING:
                merged[key] = child
        return merged

    winner = "operator" if _external_priority(path) else "worker"
    conflicts.append({
        "path": _path_text(path),
        "resolution": winner,
    })
    return copy.deepcopy(current if winner == "operator" else worker)


def merge_state_three_way(
    base: Mapping[str, Any],
    current: Mapping[str, Any],
    worker: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Merge independent disk/worker changes and report true leaf conflicts."""
    conflicts: list[dict[str, str]] = []
    merged = _merge_value(
        copy.deepcopy(dict(base)),
        copy.deepcopy(dict(current)),
        copy.deepcopy(dict(worker)),
        (),
        conflicts,
    )
    if merged is _MISSING or not isinstance(merged, dict):
        merged = {}
    return merged, conflicts


def load_state_for_merge(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return {"assets": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StateIntegrityError("state", path, f"{type(exc).__name__}: {exc}") from exc
    if not isinstance(raw, dict):
        raise StateIntegrityError("state", path, "top-level JSON value is not an object")
    return raw


def merge_and_write_worker_state(
    paths,
    *,
    base: Mapping[str, Any],
    worker: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Serialize the worker's final state write against concurrent operators."""
    with control_plane_lock(paths.state_path):
        current = load_state_for_merge(paths.state_path)
        merged, conflicts = merge_state_three_way(base, current, worker)
        write_json_atomic(paths.state_path, merged, backup=True)
    return merged, conflicts
