"""Append-only JSONL audit log for live events."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from app.atomic import write_text_atomic


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def append(
        self,
        event_type: str,
        payload: dict,
        *,
        actor: str | None = None,
        cause: str | None = None,
        initiated_by: str | None = None,
    ) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "event_type": event_type,
            "account_id": self._account_id(),
            "payload": payload,
        }
        if actor is not None:
            row["actor"] = str(actor)
        try:
            from app.operator_context import current_operator_identity

            operator_identity = current_operator_identity()
        except Exception:  # noqa: BLE001 - audit must remain writable outside request contexts
            operator_identity = None
        if operator_identity:
            row["operator_identity"] = operator_identity
        if cause is not None:
            row["cause"] = str(cause)
        if initiated_by is not None:
            row["initiated_by"] = str(initiated_by)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def read_all(self) -> list[dict]:
        if not self.path.exists():
            return []
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                row.setdefault("account_id", self._account_id())
                rows.append(row)
        return rows

    def _account_id(self) -> str | None:
        # .../accounts/<IBKR account id>/live/audit/events.jsonl
        parts = self.path.parts
        try:
            index = parts.index("accounts")
            return parts[index + 1]
        except (ValueError, IndexError):
            return None

    def prune(self, *, now: datetime | None = None, years: int = 2) -> int:
        """Keep the rolling history window; return the number of removed rows."""
        if not self.path.exists():
            return 0
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        try:
            cutoff = now.replace(year=now.year - years)
        except ValueError:  # Feb 29 in a leap year -> last valid Feb day
            cutoff = now.replace(year=now.year - years, day=28)
        kept = []
        removed = 0
        for row in self.read_all():
            try:
                stamp = datetime.fromisoformat(str(row.get("ts", "")).replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
            except ValueError:
                kept.append(row)
                continue
            if stamp < cutoff:
                removed += 1
            else:
                kept.append(row)
        if removed:
            write_text_atomic(
                self.path,
                "".join(json.dumps(row) + "\n" for row in kept),
                backup=True,
            )
        return removed
