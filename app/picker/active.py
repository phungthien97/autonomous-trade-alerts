"""Active selection store with hard-rotate phase + sleeve flags."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping


@dataclass(init=False)
class ActiveSymbol:
    symbol: str
    buy_rise: float
    sell_drop: float
    exit_only: bool = False
    entry_pending: bool = False
    joined_at: str | None = None

    def __init__(self, symbol: str, buy_rise: float, sell_drop: float, exit_only: bool = False,
                 entry_pending: bool = False, joined_at: str | None = None, *,
                 awaiting_first_buy: bool | None = None):
        self.symbol = symbol
        self.buy_rise = buy_rise
        self.sell_drop = sell_drop
        self.exit_only = exit_only
        self.entry_pending = bool(entry_pending if awaiting_first_buy is None else awaiting_first_buy)
        self.joined_at = joined_at

    @property
    def awaiting_first_buy(self) -> bool:
        """Read compatibility for old callers; persisted state uses entry_pending."""
        return self.entry_pending

    @awaiting_first_buy.setter
    def awaiting_first_buy(self, value: bool) -> None:
        self.entry_pending = bool(value)


# idle = normal trading; flattening = hard-rotate sell-all before new buys.
ROTATION_IDLE = "idle"
ROTATION_FLATTENING = "flattening"


@dataclass
class ActiveSelection:
    applied_at: str
    run_id: str
    symbols: list[ActiveSymbol] = field(default_factory=list)
    rotation_phase: str = ROTATION_IDLE

    def to_dict(self) -> dict[str, Any]:
        return {
            "applied_at": self.applied_at,
            "run_id": self.run_id,
            "rotation_phase": self.rotation_phase,
            "symbols": [asdict(s) for s in self.symbols],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ActiveSelection:
        symbols = [
            ActiveSymbol(
                symbol=str(row["symbol"]),
                buy_rise=float(row["buy_rise"]),
                sell_drop=float(row["sell_drop"]),
                exit_only=bool(row.get("exit_only", False)),
                entry_pending=bool(row.get("entry_pending", row.get("awaiting_first_buy", False))),
                joined_at=row.get("joined_at"),
            )
            for row in raw.get("symbols", [])
        ]
        phase = str(raw.get("rotation_phase") or ROTATION_IDLE).strip().lower()
        if phase not in {ROTATION_IDLE, ROTATION_FLATTENING}:
            phase = ROTATION_IDLE
        return cls(
            applied_at=str(raw.get("applied_at", "")),
            run_id=str(raw.get("run_id", "")),
            symbols=symbols,
            rotation_phase=phase,
        )

    @property
    def is_flattening(self) -> bool:
        return self.rotation_phase == ROTATION_FLATTENING

    def get(self, symbol: str) -> ActiveSymbol | None:
        for row in self.symbols:
            if row.symbol == symbol:
                return row
        return None


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)


def save_active(path: Path, data: ActiveSelection) -> None:
    _atomic_write(path, data.to_dict())


def load_active(path: Path) -> ActiveSelection | None:
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return None
    return ActiveSelection.from_dict(raw)


def prune_exit_only_if_flat(active: ActiveSelection, symbol: str, shares: float) -> bool:
    """Remove an exit-only symbol once flat (investigation §12.13).

    Returns True if the active list was mutated. Prefer this over merely
    clearing the flag — a cleared-but-still-listed name can BUY again.
    """
    row = active.get(symbol)
    if row is None or not row.exit_only:
        return False
    if float(shares) > 0:
        return False
    active.symbols = [s for s in active.symbols if s.symbol != symbol]
    return True


def prune_flat_exit_only(
    active: ActiveSelection,
    shares_by_symbol: Mapping[str, float] | None = None,
) -> list[str]:
    """Remove every exit-only name that is flat.

    Missing symbols in ``shares_by_symbol`` count as **0** (IBKR omits flats).
    Without this, already-flat drops (or sells that left the position map)
    linger forever in active/config and keep showing trough "Waiting…" noise.
    Returns the symbols removed (uppercased as stored).
    """
    positions = {
        str(k).upper(): float(v or 0.0)
        for k, v in (shares_by_symbol or {}).items()
    }
    removed: list[str] = []
    for row in list(active.symbols):
        if not row.exit_only:
            continue
        sh = float(positions.get(str(row.symbol).upper(), 0.0) or 0.0)
        if prune_exit_only_if_flat(active, row.symbol, sh):
            removed.append(row.symbol)
    return removed


def clear_exit_only_if_flat(active: ActiveSelection, symbol: str, shares: float) -> bool:
    """Backward-compatible alias for :func:`prune_exit_only_if_flat`."""
    return prune_exit_only_if_flat(active, symbol, shares)


def clear_awaiting_first_buy(active: ActiveSelection, symbol: str) -> bool:
    """Compatibility alias for :func:`clear_entry_pending`."""
    return clear_entry_pending(active, symbol)


def clear_entry_pending(active: ActiveSelection, symbol: str) -> bool:
    """Clear the seeded-bounce marker after the first buy fill."""
    row = active.get(symbol)
    if row is None or not row.entry_pending:
        return False
    row.entry_pending = False
    return True


def reconcile_awaiting_first_buy(
    active: ActiveSelection,
    shares_by_symbol: dict[str, float],
) -> bool:
    """Clear a stale seeded-entry marker when shares already exist."""
    """Compatibility alias for :func:`reconcile_entry_pending`."""
    return reconcile_entry_pending(active, shares_by_symbol)


def reconcile_entry_pending(active: ActiveSelection, shares_by_symbol: dict[str, float]) -> bool:
    """Clear a stale seeded-entry marker when shares already exist."""
    dirty = False
    for row in active.symbols:
        if row.entry_pending and float(shares_by_symbol.get(row.symbol, 0.0) or 0.0) > 1e-9:
            row.entry_pending = False
            dirty = True
    return dirty
