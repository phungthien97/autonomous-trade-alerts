"""JSON-backed queue of orders waiting for the next regular session."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class PendingIntent:
    symbol: str
    side: str
    bar_ts: str
    created_at: str
    reason: str
    quantity: float = 0.0
    estimated_fees: float = 0.0
    expected_price: float | None = None
    source: str | None = None
    sleeve: str | None = None
    buy_setting: float | None = None
    sell_setting: float | None = None


class PendingIntentStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _load(self) -> list[PendingIntent]:
        if not self.path.exists():
            return []
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        out: list[PendingIntent] = []
        for row in raw.get("intents", []):
            if not isinstance(row, dict):
                continue
            out.append(
                PendingIntent(
                    symbol=str(row["symbol"]),
                    side=str(row["side"]),
                    bar_ts=str(row["bar_ts"]),
                    created_at=str(row.get("created_at") or row["bar_ts"]),
                    reason=str(row.get("reason") or ""),
                    quantity=float(row.get("quantity") or 0.0),
                    estimated_fees=float(row.get("estimated_fees") or 0.0),
                    expected_price=float(row["expected_price"]) if row.get("expected_price") is not None else None,
                    source=row.get("source"), sleeve=row.get("sleeve"),
                    buy_setting=float(row["buy_setting"]) if row.get("buy_setting") is not None else None,
                    sell_setting=float(row["sell_setting"]) if row.get("sell_setting") is not None else None,
                )
            )
        return out

    def _save(self, intents: list[PendingIntent]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"intents": [asdict(item) for item in intents]}
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def enqueue(self, intent: PendingIntent) -> bool:
        intents = self._load()
        key = (intent.symbol, intent.bar_ts, intent.side)
        if any((row.symbol, row.bar_ts, row.side) == key for row in intents):
            return False
        intents.append(intent)
        self._save(intents)
        return True

    def list_pending(self) -> list[PendingIntent]:
        return self._load()

    def pop_symbol(self, symbol: str) -> list[PendingIntent]:
        intents = self._load()
        kept = [row for row in intents if row.symbol != symbol]
        popped = [row for row in intents if row.symbol == symbol]
        self._save(kept)
        return popped

    def clear(self) -> None:
        self._save([])

    def drop_side(self, side: str) -> list[PendingIntent]:
        """Remove queued intents for one side and return what was removed."""
        wanted = str(side).upper()
        intents = self._load()
        kept = [row for row in intents if row.side.upper() != wanted]
        dropped = [row for row in intents if row.side.upper() == wanted]
        self._save(kept)
        return dropped
