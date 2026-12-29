"""Small helpers for durable file updates on Windows and POSIX."""

from __future__ import annotations

import time
from pathlib import Path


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
