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
    limit_price: float | None = None
    sizing_budget_usd: float | None = None
    sizing_context: dict | None = None
    price_source: str | None = None
    price_bar_start: str | None = None
    price_bar_end: str | None = None
    price_captured_at: str | None = None
    price_age_after_end_seconds: float | None = None
    price_confirmation: str | None = None
    price_data_delay_class: str | None = None
    decision_price: float | None = None
    decision_price_source: str | None = None
    decision_price_bar_ts: str | None = None
    decision_price_bar_end: str | None = None
    decision_price_captured_at: str | None = None
    decision_price_age_after_end_seconds: float | None = None
    decision_price_confirmation: str | None = None
    decision_price_data_delay_class: str | None = None
    signal_reason: str | None = None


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
                    limit_price=float(row["limit_price"]) if row.get("limit_price") is not None else None,
                    sizing_budget_usd=float(row["sizing_budget_usd"]) if row.get("sizing_budget_usd") is not None else None,
                    sizing_context=row.get("sizing_context") if isinstance(row.get("sizing_context"), dict) else None,
                    price_source=row.get("price_source"),
                    price_bar_start=row.get("price_bar_start"),
                    price_bar_end=row.get("price_bar_end"),
                    price_captured_at=row.get("price_captured_at"),
                    price_age_after_end_seconds=(
                        float(row["price_age_after_end_seconds"])
                        if row.get("price_age_after_end_seconds") is not None else None
                    ),
                    price_confirmation=row.get("price_confirmation"),
                    price_data_delay_class=row.get("price_data_delay_class"),
                    decision_price=float(row["decision_price"]) if row.get("decision_price") is not None else None,
                    decision_price_source=row.get("decision_price_source"),
                    decision_price_bar_ts=row.get("decision_price_bar_ts"),
                    decision_price_bar_end=row.get("decision_price_bar_end"),
                    decision_price_captured_at=row.get("decision_price_captured_at"),
                    decision_price_age_after_end_seconds=(
                        float(row["decision_price_age_after_end_seconds"])
                        if row.get("decision_price_age_after_end_seconds") is not None else None
                    ),
                    decision_price_confirmation=row.get("decision_price_confirmation"),
                    decision_price_data_delay_class=row.get("decision_price_data_delay_class"),
                    signal_reason=row.get("signal_reason"),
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
