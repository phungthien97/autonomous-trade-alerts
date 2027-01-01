"""Small helpers for durable file updates on Windows and POSIX."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any


def replace_with_retry(source: Path, target: Path, *, attempts: int = 6) -> None:
    """Atomically replace target, retrying brief Windows sharing/AV locks."""
    source = Path(source)
    target = Path(target)
    for attempt in range(max(1, int(attempts))):
        try:
            source.replace(target)
            return
        except PermissionError:
            if attempt + 1 >= max(1, int(attempts)):
                raise
            time.sleep(0.02 * (attempt + 1))


def _fsync_directory(path: Path) -> None:
    """Best-effort directory fsync so the atomic rename itself is durable."""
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


def _write_bytes_atomic(path: Path, payload: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        replace_with_retry(temp, path)
        _fsync_directory(path.parent)
    except Exception:
        temp.unlink(missing_ok=True)
        raise


class FileLock:
    """Small cross-process advisory lock used for control-plane transactions.

    The lock file is never deleted; it is coordination metadata rather than
    state. POSIX uses ``flock`` and Windows uses byte-range locking so the
    same implementation can be exercised locally and on the Linux VPS.
    """

    def __init__(self, path: Path, *, timeout_seconds: float = 10.0) -> None:
        self.path = Path(path)
        self.timeout_seconds = float(timeout_seconds)
        self._handle = None

    def acquire(self) -> "FileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        deadline = time.monotonic() + max(0.0, self.timeout_seconds)
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                while True:
                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"timed out acquiring lock: {self.path}")
                        time.sleep(0.02)
            else:
                import fcntl

                while True:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except (BlockingIOError, OSError):
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"timed out acquiring lock: {self.path}")
                        time.sleep(0.02)
        except Exception:
            handle.close()
            raise
        self._handle = handle
        return self

    def release(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.release()


def write_bytes_atomic(path: Path, payload: bytes) -> None:
    """Durably replace a binary file without exposing partial contents."""
    _write_bytes_atomic(path, bytes(payload))


def backup_path_for(path: Path) -> Path:
    """Return the single-generation last-known-good backup path for a file."""
    path = Path(path)
    return path.with_name(path.name + ".bak")


def write_text_atomic(path: Path, text: str, *, backup: bool = False) -> None:
    """Durably replace a text file without exposing partial contents.

    When ``backup`` is true, the pre-write active file is first copied to a
    single-generation ``<name>.bak`` sibling using the same atomic protocol.
    Backups are recovery evidence only; callers must not silently treat them as
    authoritative current state.
    """
    path = Path(path)
    if backup and path.exists():
        _write_bytes_atomic(backup_path_for(path), path.read_bytes())
    _write_bytes_atomic(path, str(text).encode("utf-8"))


def write_json_atomic(path: Path, payload: Any, *, backup: bool = False) -> None:
    """Durably write one complete JSON document."""
    write_text_atomic(path, json.dumps(payload, indent=2) + "\n", backup=backup)
