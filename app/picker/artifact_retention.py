"""Picker ranking artifact compaction and retention helpers.

The compact ``<run_id>.json`` file retains the selection/ranking metrics used
by reports and the dashboard. Verbose per-order simulation detail is preserved
byte-for-byte in ``<run_id>.detail.json.gz``. Older compact summaries can also
be gzip-compressed as ``<run_id>.json.gz`` once they are no longer operational.
"""

from __future__ import annotations

import copy
import gzip
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

COMPACT_FORMAT = "picker-ranking-compact-v1"
DETAIL_SUFFIX = ".detail.json.gz"
COMPACT_GZIP_SUFFIX = ".json.gz"
VERBOSE_DETAIL_KEYS = frozenset({"orders", "reasons"})
DEFAULT_DETAIL_RETENTION_DAYS = 730
DEFAULT_COMPACT_RETENTION_DAYS = 1825
DEFAULT_UNCOMPRESSED_COMPACT_REPORTS = 13
_RUN_STAMP = re.compile(r"^(\d{8}_\d{6})")


def detail_path_for(report_path: Path) -> Path:
    """Return the full-detail archive path for a compact report path."""
    name = report_path.name
    if name.endswith(".json"):
        return report_path.with_name(name[: -len(".json")] + DETAIL_SUFFIX)
    return report_path.with_name(name + DETAIL_SUFFIX)


def compact_gzip_path_for(report_path: Path) -> Path:
    """Return the compressed compact-summary path for a compact report path."""
    name = report_path.name
    if name.endswith(".json"):
        return report_path.with_name(name + ".gz")
    return report_path.with_name(name + COMPACT_GZIP_SUFFIX)


def run_id_from_artifact_path(path: Path) -> str:
    name = path.name
    for suffix in (DETAIL_SUFFIX, COMPACT_GZIP_SUFFIX, ".json"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return path.stem


def artifact_timestamp(path: Path) -> datetime:
    """Return the run-id timestamp when available, otherwise file mtime."""
    match = _RUN_STAMP.match(run_id_from_artifact_path(path))
    if match:
        try:
            return datetime.strptime(match.group(1), "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    return (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")


def _write_bytes_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(payload)
    tmp.replace(path)


def _gzip_bytes(payload: bytes) -> bytes:
    # mtime=0 keeps archives deterministic for identical input bytes.
    return gzip.compress(payload, compresslevel=9, mtime=0)


def write_gzip_verified(path: Path, payload: bytes) -> None:
    """Atomically write gzip data and verify it round-trips exactly."""
    _write_bytes_atomic(path, _gzip_bytes(payload))
    try:
        actual = gzip.decompress(path.read_bytes())
    except (OSError, EOFError) as exc:
        raise ValueError(f"compressed archive failed verification: {path}") from exc
    if actual != payload:
        raise ValueError(f"compressed archive payload mismatch: {path}")


def read_gzip_bytes(path: Path) -> bytes:
    return gzip.decompress(Path(path).read_bytes())


def gzip_matches(path: Path, payload: bytes) -> bool:
    try:
        return read_gzip_bytes(path) == payload
    except (OSError, EOFError):
        return False


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _strip_verbose_detail(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: _strip_verbose_detail(item)
            for key, item in value.items()
            if not (key in VERBOSE_DETAIL_KEYS and isinstance(item, list))
        }
    if isinstance(value, list):
        return [_strip_verbose_detail(item) for item in value]
    return copy.deepcopy(value)


def compact_report_payload(payload: Mapping[str, Any], *, detail_name: str) -> dict[str, Any]:
    """Return the compact operator summary while preserving decision metrics.

    Only verbose list-valued ``orders`` and ``reasons`` fields are removed.
    Gate outcomes, monthly returns, fees/slippage, round-trip counts, settings,
    skipped reasons (singular ``reason``), selected rows, and ranking metadata
    remain available in the compact artifact.
    """
    compact = _strip_verbose_detail(dict(payload))
    compact["artifact_format"] = COMPACT_FORMAT
    compact["detail_artifact"] = detail_name
    compact["detail_artifact_semantics"] = (
        "gzip-compressed byte-exact full ranking report, including verbose "
        "simulated order and reason detail omitted from this compact summary"
    )
    compact["compact_omitted_fields"] = sorted(VERBOSE_DETAIL_KEYS)
    return compact


def write_ranking_report_pair(ranking_runs_dir: Path, run_id: str, payload: Mapping[str, Any]) -> str:
    """Write compact report plus byte-exact compressed detail; return compact path."""
    runs = Path(ranking_runs_dir)
    runs.mkdir(parents=True, exist_ok=True)
    compact_path = runs / f"{run_id}.json"
    detail_path = detail_path_for(compact_path)
    full_bytes = _json_bytes(payload)
    write_gzip_verified(detail_path, full_bytes)
    compact = compact_report_payload(payload, detail_name=detail_path.name)
    _write_bytes_atomic(compact_path, _json_bytes(compact))
    return str(compact_path)


def read_json_or_gzip(path: Path) -> dict[str, Any]:
    """Read either an uncompressed JSON object or a gzipped JSON object."""
    raw = Path(path).read_bytes()
    if path.name.endswith(".gz"):
        raw = gzip.decompress(raw)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def ranking_report_paths(ranking_runs_dir: Path) -> list[Path]:
    """Return compact ranking reports, including compressed compact summaries.

    Full-detail archives are deliberately excluded; they are evidence artifacts,
    not the compact operational reports consumed by dashboards and emails.
    """
    runs = Path(ranking_runs_dir)
    if not runs.is_dir():
        return []
    paths = list(runs.glob("*.json"))
    paths.extend(
        path for path in runs.glob(f"*{COMPACT_GZIP_SUFFIX}")
        if not path.name.endswith(DETAIL_SUFFIX)
    )
    return sorted(paths)


def _load_json_bytes(raw: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _is_compact_report(payload: Mapping[str, Any]) -> bool:
    return payload.get("artifact_format") == COMPACT_FORMAT


def _age_days(path: Path, now: datetime) -> float:
    return max(0.0, (now.astimezone(timezone.utc) - artifact_timestamp(path)).total_seconds() / 86400.0)


def _add_action(actions: list[dict[str, Any]], action: str, path: Path, reason: str, **extra: Any) -> None:
    row = {
        "action": action,
        "path": str(path),
        "file": path.name,
        "reason": reason,
        "status": "planned",
    }
    row.update(extra)
    actions.append(row)


def plan_ranking_artifact_retention(
    ranking_runs_dir: Path,
    *,
    now: datetime | None = None,
    protected_run_ids: Iterable[str] = (),
    detail_retention_days: int = DEFAULT_DETAIL_RETENTION_DAYS,
    compact_retention_days: int = DEFAULT_COMPACT_RETENTION_DAYS,
    uncompressed_compact_reports: int = DEFAULT_UNCOMPRESSED_COMPACT_REPORTS,
) -> dict[str, Any]:
    """Build a dry-run retention plan without mutating any artifact."""
    runs = Path(ranking_runs_dir)
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    protected = {str(x) for x in protected_run_ids if x}
    actions: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    compact_reports = sorted(runs.glob("*.json")) if runs.is_dir() else []
    detail_archives = sorted(runs.glob(f"*{DETAIL_SUFFIX}")) if runs.is_dir() else []
    compact_archives = sorted(
        path for path in (runs.glob(f"*{COMPACT_GZIP_SUFFIX}") if runs.is_dir() else [])
        if not path.name.endswith(DETAIL_SUFFIX)
    )
    if compact_reports:
        newest = {
            run_id_from_artifact_path(path)
            for path in sorted(compact_reports, key=artifact_timestamp, reverse=True)[
                : max(0, int(uncompressed_compact_reports))
            ]
        }
    else:
        newest = set()
    all_compact_reports = compact_reports + compact_archives
    if all_compact_reports:
        latest_any_format = sorted(all_compact_reports, key=artifact_timestamp, reverse=True)[0]
        protected.add(run_id_from_artifact_path(latest_any_format))

    total_bytes = 0
    for path in compact_reports:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        total_bytes += size
        run_id = run_id_from_artifact_path(path)
        detail_path = detail_path_for(path)
        compact_gzip = compact_gzip_path_for(path)
        try:
            raw = path.read_bytes()
            payload = _load_json_bytes(raw)
        except OSError as exc:
            errors.append({"file": path.name, "error": f"read_failed:{type(exc).__name__}"})
            continue
        if not payload:
            errors.append({"file": path.name, "error": "invalid_json"})
            continue
        compact = _is_compact_report(payload)
        if not compact and not detail_path.is_file():
            compressed_len = len(_gzip_bytes(raw))
            _add_action(
                actions,
                "migrate_legacy_report",
                path,
                "write byte-exact compressed detail, then replace the operational JSON with a compact summary",
                run_id=run_id,
                size_bytes=size,
                detail_path=str(detail_path),
                estimated_detail_bytes=compressed_len,
                estimated_reclaimed_bytes=max(0, size - compressed_len),
            )
        elif not compact and detail_path.is_file():
            _add_action(
                actions,
                "rewrite_compact_report",
                path,
                "detail archive already exists; rewrite operational JSON as compact only if the archive verifies",
                run_id=run_id,
                size_bytes=size,
                detail_path=str(detail_path),
            )
        elif compact and not detail_path.is_file():
            errors.append({
                "file": path.name,
                "run_id": run_id,
                "error": "compact_report_missing_detail_archive",
            })

        if run_id not in newest and run_id not in protected:
            if compact_gzip.is_file():
                _add_action(
                    actions,
                    "remove_duplicate_compact_json",
                    path,
                    "compressed compact summary already exists; uncompressed duplicate can be removed after verification",
                    run_id=run_id,
                    size_bytes=size,
                    compact_gzip_path=str(compact_gzip),
                )
            else:
                _add_action(
                    actions,
                    "compress_compact_report",
                    path,
                    f"compact summary is outside the newest {uncompressed_compact_reports} operational reports",
                    run_id=run_id,
                    size_bytes=size,
                    compact_gzip_path=str(compact_gzip),
                )

    for path in detail_archives:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        total_bytes += size
        run_id = run_id_from_artifact_path(path)
        age = _age_days(path, current)
        if age > detail_retention_days and run_id not in protected:
            _add_action(
                actions,
                "prune_detail_archive",
                path,
                f"detail archive is older than {detail_retention_days} days",
                run_id=run_id,
                size_bytes=size,
                age_days=round(age, 2),
            )

    for path in compact_archives:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        total_bytes += size
        run_id = run_id_from_artifact_path(path)
        age = _age_days(path, current)
        if age > compact_retention_days and run_id not in protected:
            _add_action(
                actions,
                "prune_compact_archive",
                path,
                f"compact archive is older than {compact_retention_days} days",
                run_id=run_id,
                size_bytes=size,
                age_days=round(age, 2),
            )

    counts: dict[str, int] = {}
    for row in actions:
        counts[row["action"]] = counts.get(row["action"], 0) + 1
    return {
        "status": "error" if errors else "ok",
        "ranking_runs_dir": str(runs),
        "generated_at_utc": current.isoformat(),
        "policy": {
            "compact_format": COMPACT_FORMAT,
            "detail_retention_days": detail_retention_days,
            "compact_retention_days": compact_retention_days,
            "uncompressed_compact_reports": uncompressed_compact_reports,
            "compact_omitted_fields": sorted(VERBOSE_DETAIL_KEYS),
        },
        "protected_run_ids": sorted(protected),
        "summary": {
            "compact_json_files": len(compact_reports),
            "detail_archives": len(detail_archives),
            "compact_archives": len(compact_archives),
            "current_bytes": total_bytes,
            "planned_actions": len(actions),
            "errors": len(errors),
            "actions_by_type": counts,
            "estimated_reclaimed_bytes": sum(
                int(row.get("estimated_reclaimed_bytes") or 0) for row in actions
            ),
        },
        "actions": actions,
        "errors": errors,
    }


def _migrate_legacy_report(path: Path, detail_path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    payload = _load_json_bytes(raw)
    if not payload:
        raise ValueError(f"invalid JSON report: {path}")
    if detail_path.is_file():
        if not gzip_matches(detail_path, raw):
            raise ValueError(f"existing detail archive does not match source report: {detail_path}")
    else:
        write_gzip_verified(detail_path, raw)
    compact = compact_report_payload(payload, detail_name=detail_path.name)
    _write_bytes_atomic(path, _json_bytes(compact))
    return {
        "source_sha256": sha256_bytes(raw),
        "detail_sha256_uncompressed": sha256_bytes(read_gzip_bytes(detail_path)),
        "original_bytes": len(raw),
        "compact_bytes": path.stat().st_size,
        "detail_bytes": detail_path.stat().st_size,
    }


def _rewrite_compact_report(path: Path, detail_path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    if not gzip_matches(detail_path, raw):
        raise ValueError(f"detail archive does not verify against source report: {detail_path}")
    return _migrate_legacy_report(path, detail_path)


def _compress_compact_report(path: Path, compressed_path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    if compressed_path.is_file():
        if not gzip_matches(compressed_path, raw):
            raise ValueError(f"existing compact archive does not match source report: {compressed_path}")
    else:
        write_gzip_verified(compressed_path, raw)
    path.unlink()
    return {
        "compact_sha256": sha256_bytes(raw),
        "original_bytes": len(raw),
        "compressed_bytes": compressed_path.stat().st_size,
    }


def enforce_ranking_artifact_retention(
    ranking_runs_dir: Path,
    *,
    execute: bool = False,
    now: datetime | None = None,
    protected_run_ids: Iterable[str] = (),
    detail_retention_days: int = DEFAULT_DETAIL_RETENTION_DAYS,
    compact_retention_days: int = DEFAULT_COMPACT_RETENTION_DAYS,
    uncompressed_compact_reports: int = DEFAULT_UNCOMPRESSED_COMPACT_REPORTS,
) -> dict[str, Any]:
    """Plan or execute artifact retention. Dry-run is the default."""
    plan = plan_ranking_artifact_retention(
        ranking_runs_dir,
        now=now,
        protected_run_ids=protected_run_ids,
        detail_retention_days=detail_retention_days,
        compact_retention_days=compact_retention_days,
        uncompressed_compact_reports=uncompressed_compact_reports,
    )
    plan["execute"] = bool(execute)
    if not execute:
        return plan

    for row in plan["actions"]:
        path = Path(str(row["path"]))
        try:
            if row["action"] == "migrate_legacy_report":
                row["result"] = _migrate_legacy_report(path, detail_path_for(path))
            elif row["action"] == "rewrite_compact_report":
                row["result"] = _rewrite_compact_report(path, detail_path_for(path))
            elif row["action"] in {"compress_compact_report", "remove_duplicate_compact_json"}:
                row["result"] = _compress_compact_report(path, Path(str(row["compact_gzip_path"])))
            elif row["action"] in {"prune_detail_archive", "prune_compact_archive"}:
                size = path.stat().st_size if path.is_file() else 0
                path.unlink(missing_ok=True)
                row["result"] = {"removed_bytes": size}
            else:
                raise ValueError(f"unsupported action: {row['action']}")
            row["status"] = "completed"
        except Exception as exc:  # noqa: BLE001 - report all artifact-level failures
            row["status"] = "failed"
            row["error"] = f"{type(exc).__name__}: {exc}"
    failed = sum(1 for row in plan["actions"] if row.get("status") == "failed")
    completed = sum(1 for row in plan["actions"] if row.get("status") == "completed")
    plan["summary"]["completed_actions"] = completed
    plan["summary"]["failed_actions"] = failed
    if failed:
        plan["status"] = "error"
    return plan
