from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from math import isfinite
from typing import Mapping

from app.broker.base import BrokerClient


@dataclass
class LocalSleeveState:
    cash: float
    shares: dict[str, float] = field(default_factory=dict)


@dataclass
class Drift:
    symbol: str
    local_shares: float
    broker_shares: float


@dataclass
class ReconcileReport:
    broker_cash: float
    broker_positions: dict[str, float]
    drifts: list[Drift]
    corrected: LocalSleeveState


def reconcile(local_state: LocalSleeveState, broker: BrokerClient) -> ReconcileReport:
    snapshot = broker.get_account_snapshot()
    positions = broker.get_positions()
    symbols = set(local_state.shares) | set(positions)
    drifts: list[Drift] = []
    for symbol in sorted(symbols):
        local_qty = float(local_state.shares.get(symbol, 0.0))
        broker_qty = float(positions.get(symbol, 0.0))
        if abs(local_qty - broker_qty) > 1e-9:
            drifts.append(Drift(symbol, local_qty, broker_qty))
    corrected = LocalSleeveState(cash=snapshot.cash_usd, shares=dict(positions))
    return ReconcileReport(
        broker_cash=snapshot.cash_usd,
        broker_positions=dict(positions),
        drifts=drifts,
        corrected=corrected,
    )


def audited_fill_deltas(events: list[dict], *, after: datetime) -> dict[str, float]:
    """Return net bot-recorded share changes after a saved position snapshot."""
    checkpoint = after
    if checkpoint.tzinfo is None:
        checkpoint = checkpoint.replace(tzinfo=timezone.utc)
    checkpoint = checkpoint.astimezone(timezone.utc)
    deltas: dict[str, float] = {}

    for event in events:
        if event.get("event_type") not in {"fill", "partial"}:
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        symbol = str(payload.get("symbol") or "").strip().upper()
        side = str(payload.get("side") or "").strip().upper()
        if not symbol or side not in {"BUY", "SELL"}:
            continue
        try:
            stamp = datetime.fromisoformat(str(event.get("ts", "")).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            stamp = stamp.astimezone(timezone.utc)
            quantity = float(payload.get("filled_qty", payload.get("quantity", 0.0)) or 0.0)
        except (TypeError, ValueError):
            continue
        if stamp <= checkpoint or quantity <= 0 or not isfinite(quantity):
            continue
        signed_quantity = quantity if side == "BUY" else -quantity
        deltas[symbol] = deltas.get(symbol, 0.0) + signed_quantity

    return deltas


def unexplained_position_changes(
    saved_shares: Mapping[str, float],
    broker_shares: Mapping[str, float],
    audited_deltas: Mapping[str, float],
    *,
    tolerance: float = 1e-6,
) -> list[dict[str, float | str]]:
    """Find broker share changes that recent bot fill records do not explain.

    IBKR omits flat symbols from ``positions()``; an omitted symbol is zero.
    """
    saved = {str(key).upper(): float(value or 0.0) for key, value in saved_shares.items()}
    broker = {str(key).upper(): float(value or 0.0) for key, value in broker_shares.items()}
    fills = {str(key).upper(): float(value or 0.0) for key, value in audited_deltas.items()}
    rows: list[dict[str, float | str]] = []

    for symbol in sorted(set(saved) | set(broker) | set(fills)):
        previous = saved.get(symbol, 0.0)
        actual = broker.get(symbol, 0.0)
        recorded_change = fills.get(symbol, 0.0)
        expected = previous + recorded_change
        if abs(actual - expected) > tolerance:
            rows.append({
                "symbol": symbol,
                "saved_shares": previous,
                "broker_shares": actual,
                "recorded_fill_change": recorded_change,
                "expected_shares": expected,
                "unexplained_change": actual - expected,
            })
    return rows
