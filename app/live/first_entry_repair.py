"""Conservative repair of missing first-entry metadata from audit fills."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.atomic import write_json_atomic
from typing import Any, Mapping, Sequence

from app.live.control_plane import control_plane_lock
from app.paths import LivePaths


@dataclass(frozen=True)
class ReconstructedEntry:
    symbol: str
    quantity: float
    filled_at: str
    order_id: str
    avg_price: float


def _audit_fill_rows(audit_path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not audit_path.exists():
        return rows
    for line in audit_path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("event_type") in {"fill", "partial"} and isinstance(row.get("payload"), dict):
            rows.append(row)
    return rows


def reconstruct_first_entries(
    audit_path: Path,
    symbols: Sequence[str],
    *,
    quantity_tolerance: float = 1e-6,
) -> dict[str, ReconstructedEntry]:
    wanted = {str(symbol).upper() for symbol in symbols if str(symbol).strip()}
    running = {symbol: 0.0 for symbol in wanted}
    first: dict[str, ReconstructedEntry] = {}
    unreliable: set[str] = set()

    for row in _audit_fill_rows(audit_path):
        payload = row.get("payload") or {}
        symbol = str(payload.get("symbol") or "").upper()
        if symbol not in wanted or symbol in unreliable:
            continue
        try:
            qty = float(payload.get("filled_qty") or 0.0)
        except (TypeError, ValueError):
            continue
        if qty <= quantity_tolerance:
            continue
        side = str(payload.get("side") or "").upper()
        if side == "BUY":
            if running[symbol] <= quantity_tolerance:
                first[symbol] = ReconstructedEntry(
                    symbol=symbol,
                    quantity=0.0,
                    filled_at=str(payload.get("filled_at") or row.get("ts") or ""),
                    order_id=str(payload.get("order_id") or ""),
                    avg_price=float(payload.get("avg_price") or 0.0),
                )
            elif symbol not in first:
                unreliable.add(symbol)
                continue
            running[symbol] += qty
        elif side == "SELL":
            if qty > running[symbol] + quantity_tolerance:
                unreliable.add(symbol)
                continue
            running[symbol] -= qty
            if running[symbol] <= quantity_tolerance:
                running[symbol] = 0.0
                first.pop(symbol, None)

    out: dict[str, ReconstructedEntry] = {}
    for symbol, entry in first.items():
        if symbol in unreliable or running.get(symbol, 0.0) <= quantity_tolerance:
            continue
        out[symbol] = ReconstructedEntry(
            symbol=entry.symbol,
            quantity=running[symbol],
            filled_at=entry.filled_at,
            order_id=entry.order_id,
            avg_price=entry.avg_price,
        )
    return out


def _write_state_atomic(paths: LivePaths, state: Mapping[str, Any]) -> None:
    write_json_atomic(paths.state_path, dict(state), backup=True)


def _repair_first_entry_state_unlocked(
    paths: LivePaths,
    *,
    symbols: Sequence[str],
    positions: Mapping[str, float] | None = None,
    dry_run: bool = True,
    quantity_tolerance: float = 1e-6,
) -> dict[str, Any]:
    raw = json.loads(paths.state_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"state is not an object: {paths.state_path}")
    assets = raw.setdefault("assets", {})
    if not isinstance(assets, dict):
        raise ValueError(f"state assets are not an object: {paths.state_path}")

    wanted = [str(symbol).upper() for symbol in symbols if str(symbol).strip()]
    reconstructed = reconstruct_first_entries(
        paths.audit_log_path,
        wanted,
        quantity_tolerance=quantity_tolerance,
    )
    changed: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    for symbol in wanted:
        row = assets.get(symbol)
        if not isinstance(row, dict):
            skipped.append({"symbol": symbol, "reason": "missing_state_row"})
            continue
        current_shares = float(
            (positions or {}).get(symbol, row.get("shares", 0.0)) or 0.0
        )
        if current_shares <= quantity_tolerance:
            skipped.append({"symbol": symbol, "reason": "not_long"})
            continue
        if row.get("first_entry_filled_at") and row.get("first_entry_order_id"):
            skipped.append({"symbol": symbol, "reason": "already_present"})
            continue
        entry = reconstructed.get(symbol)
        if entry is None:
            skipped.append({"symbol": symbol, "reason": "no_reliable_audit_reconstruction"})
            continue
        if abs(entry.quantity - current_shares) > quantity_tolerance:
            skipped.append({"symbol": symbol, "reason": "reconstructed_quantity_mismatch"})
            continue

        row["first_entry_filled_at"] = entry.filled_at
        row["first_entry_order_id"] = entry.order_id
        if entry.avg_price > 0:
            try:
                existing_peak = float(row.get("peak") or 0.0)
            except (TypeError, ValueError):
                existing_peak = 0.0
            row["peak"] = max(existing_peak, entry.avg_price)
        changed.append({
            "symbol": symbol,
            "filled_at": entry.filled_at,
            "order_id": entry.order_id,
            "avg_price": entry.avg_price,
            "quantity": entry.quantity,
        })

    if changed and not dry_run:
        _write_state_atomic(paths, raw)
    return {"dry_run": dry_run, "changed": changed, "skipped": skipped}

def repair_first_entry_state(
    paths: LivePaths,
    *,
    symbols: Sequence[str],
    positions: Mapping[str, float] | None = None,
    dry_run: bool = True,
    quantity_tolerance: float = 1e-6,
) -> dict[str, Any]:
    """Repair first-entry metadata inside the shared control-plane lock."""
    with control_plane_lock(paths.state_path):
        return _repair_first_entry_state_unlocked(
            paths,
            symbols=symbols,
            positions=positions,
            dry_run=dry_run,
            quantity_tolerance=quantity_tolerance,
        )

