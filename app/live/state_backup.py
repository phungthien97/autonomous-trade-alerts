"""Compressed point-in-time backups of the live operational state tree.

The backup is a recovery aid, not a transactional database snapshot. Critical
JSON files are individually atomic, but different files can reflect slightly
different instants if the worker writes while the archive is being created.
"""

from __future__ import annotations

import hashlib
import json
import os
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.atomic import FileLock, replace_with_retry, write_json_atomic

BACKUP_PREFIX = "paper-state-"
BACKUP_SUFFIX = ".tar.gz"
MANIFEST_SUFFIX = ".manifest.json"
LATEST_MANIFEST_NAME = "latest-manifest.json"
LOCK_NAME = ".state-backup.lock"
VOLATILE_ROOT_FILES = {".maintenance.lock", "live-worker.pause"}
DEFAULT_RETENTION_COUNT = 30
DEFAULT_MAX_INPUT_BYTES = 1024 * 1024 * 1024


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _chmod_private(path: Path, mode: int) -> None:
    if os.name == "nt":
        return
    os.chmod(path, mode)


def backup_name_for(moment: datetime) -> str:
    stamp = moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{BACKUP_PREFIX}{stamp}{BACKUP_SUFFIX}"


def manifest_path_for(archive_path: Path) -> Path:
    return archive_path.with_name(archive_path.name + MANIFEST_SUFFIX)


def _excluded(path: Path, root: Path) -> bool:
    rel = path.relative_to(root)
    parts = rel.parts
    if not parts:
        return True
    if parts[0] == "backups":
        return True
    if len(parts) == 1 and parts[0] in VOLATILE_ROOT_FILES:
        return True
    if path.name.endswith(".tmp"):
        return True
    return False


def scan_state_tree(state_root: Path) -> dict[str, Any]:
    """Return the deterministic backup input plan without reading file data."""
    root = Path(state_root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"state root does not exist or is not a directory: {root}")
    entries: list[dict[str, Any]] = []
    input_bytes = 0
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        directory = Path(dirpath)
        dirnames[:] = sorted(
            name for name in dirnames if not _excluded(directory / name, root)
        )
        if directory != root:
            stat = directory.lstat()
            entries.append(
                {
                    "path": directory,
                    "relative_path": directory.relative_to(root).as_posix(),
                    "kind": "directory",
                    "size": 0,
                    "mtime_ns": stat.st_mtime_ns,
                }
            )
        for name in sorted(filenames):
            path = directory / name
            if _excluded(path, root):
                continue
            stat = path.lstat()
            kind = "symlink" if path.is_symlink() else "file" if path.is_file() else "other"
            size = int(stat.st_size) if kind == "file" else 0
            input_bytes += size
            entries.append(
                {
                    "path": path,
                    "relative_path": path.relative_to(root).as_posix(),
                    "kind": kind,
                    "size": size,
                    "mtime_ns": stat.st_mtime_ns,
                }
            )
    return {
        "state_root": str(root),
        "entries": entries,
        "input_bytes": input_bytes,
        "file_count": sum(1 for row in entries if row["kind"] == "file"),
        "directory_count": sum(1 for row in entries if row["kind"] == "directory"),
        "symlink_count": sum(1 for row in entries if row["kind"] == "symlink"),
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prune_state_backups(output_dir: Path, *, retention_count: int) -> list[str]:
    """Delete only oldest archives created by this tool from ``output_dir``."""
    keep = max(0, int(retention_count))
    archives = sorted(
        (
            path
            for path in Path(output_dir).glob(f"{BACKUP_PREFIX}*{BACKUP_SUFFIX}")
            if path.is_file()
        ),
        key=lambda path: path.name,
    )
    excess = max(0, len(archives) - keep)
    removed: list[str] = []
    for archive in archives[:excess]:
        manifest = manifest_path_for(archive)
        archive.unlink()
        manifest.unlink(missing_ok=True)
        removed.append(archive.name)
    return removed


def create_state_backup(
    state_root: Path,
    *,
    output_dir: Path | None = None,
    now: datetime | None = None,
    retention_count: int = DEFAULT_RETENTION_COUNT,
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create a compressed recovery archive and return its manifest."""
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    plan = scan_state_tree(state_root)
    if int(plan["input_bytes"]) > int(max_input_bytes):
        raise ValueError(
            "state tree input exceeds backup safety limit: "
            f"{plan['input_bytes']} > {int(max_input_bytes)} bytes"
        )
    out_dir = Path(output_dir) if output_dir is not None else Path(state_root) / "backups" / "state-snapshots"
    archive_name = backup_name_for(moment)
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "tool": "app.live.state_backup",
        "created_at_utc": moment.isoformat(),
        "state_root": plan["state_root"],
        "output_dir": str(out_dir),
        "archive_name": archive_name,
        "archive_path": str(out_dir / archive_name),
        "manifest_path": str(out_dir / (archive_name + MANIFEST_SUFFIX)),
        "format": "tar.gz",
        "archive_root_prefix": "state/",
        "snapshot_consistency": (
            "point-in-time per file, not transactional across files; "
            "critical JSON files are individually atomic"
        ),
        "input": {
            "file_count": plan["file_count"],
            "directory_count": plan["directory_count"],
            "symlink_count": plan["symlink_count"],
            "input_bytes": plan["input_bytes"],
        },
        "exclusions": [
            "backups/",
            ".maintenance.lock",
            "live-worker.pause",
            "*.tmp",
        ],
        "dry_run": bool(dry_run),
    }
    if dry_run:
        return manifest

    out_dir.mkdir(parents=True, exist_ok=True)
    _chmod_private(out_dir, 0o700)
    lock_path = out_dir / LOCK_NAME
    with FileLock(lock_path, timeout_seconds=30.0):
        final_archive = out_dir / archive_name
        if final_archive.exists():
            raise FileExistsError(f"backup archive already exists: {final_archive}")
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{archive_name}.", suffix=".tmp", dir=out_dir
        )
        temp_archive = Path(temp_name)
        vanished: list[str] = []
        written_entries = 0
        try:
            with os.fdopen(fd, "wb") as raw:
                with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                    for row in plan["entries"]:
                        path = row["path"]
                        arcname = "state/" + row["relative_path"]
                        try:
                            archive.add(path, arcname=arcname, recursive=False)
                        except FileNotFoundError:
                            vanished.append(row["relative_path"])
                            continue
                        written_entries += 1
                raw.flush()
                os.fsync(raw.fileno())
            replace_with_retry(temp_archive, final_archive)
            _chmod_private(final_archive, 0o600)
            _fsync_directory(out_dir)
        except Exception:
            temp_archive.unlink(missing_ok=True)
            raise

        with tarfile.open(final_archive, mode="r:gz") as archive:
            members = archive.getmembers()
            verified_entries = len(members)
            for member in members:
                if not member.isfile():
                    continue
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise RuntimeError(f"backup verification could not read member: {member.name}")
                while extracted.read(1024 * 1024):
                    pass
        if verified_entries != written_entries:
            raise RuntimeError(
                "backup verification entry mismatch: "
                f"wrote {written_entries}, verified {verified_entries}"
            )
        stat = final_archive.stat()
        manifest["input"]["vanished_files"] = sorted(vanished)
        manifest["archive"] = {
            "bytes": int(stat.st_size),
            "sha256": _sha256_file(final_archive),
            "entry_count": int(verified_entries),
            "verified": True,
        }
        manifest_path = manifest_path_for(final_archive)
        write_json_atomic(manifest_path, manifest)
        write_json_atomic(out_dir / LATEST_MANIFEST_NAME, manifest)
        manifest["retention"] = {
            "retention_count": int(retention_count),
            "removed_archives": prune_state_backups(out_dir, retention_count=retention_count),
        }
        write_json_atomic(manifest_path, manifest)
        write_json_atomic(out_dir / LATEST_MANIFEST_NAME, manifest)
        _chmod_private(manifest_path, 0o600)
        _chmod_private(out_dir / LATEST_MANIFEST_NAME, 0o600)
    return manifest


def load_latest_manifest(output_dir: Path) -> dict[str, Any] | None:
    path = Path(output_dir) / LATEST_MANIFEST_NAME
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
