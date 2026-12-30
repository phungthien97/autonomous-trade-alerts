"""Shared daily broker-order counters for the live worker and allocation controls."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/Toronto")
COUNTED_ORDER_STATUSES = {"filled", "partial", "submitted", "cancelled"}


def reset_order_counters_if_new_day(state: dict[str, Any], now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    day = moment.astimezone(EASTERN).date().isoformat()
    if state.get("orders_day") != day:
        state["orders_today"] = 0
        state["orders_today_by_symbol"] = {}
        state["orders_day"] = day
    if not isinstance(state.get("orders_today_by_symbol"), dict):
        state["orders_today_by_symbol"] = {}
    state["orders_today"] = int(state.get("orders_today") or 0)
    return day


def orders_today_for_symbol(state: dict[str, Any], symbol: str) -> int:
    by_symbol = state.get("orders_today_by_symbol")
    if not isinstance(by_symbol, dict):
        return 0
    return int(by_symbol.get(str(symbol).upper()) or 0)


def record_order_submission(state: dict[str, Any], symbol: str, status: str, now: datetime | None = None) -> int:
    """Record a broker order that reached the wire and return the symbol's count."""
    reset_order_counters_if_new_day(state, now)
    key = str(symbol).upper()
    if str(status) in COUNTED_ORDER_STATUSES:
        state["orders_today"] = int(state.get("orders_today") or 0) + 1
        by_symbol = state.setdefault("orders_today_by_symbol", {})
        by_symbol[key] = int(by_symbol.get(key) or 0) + 1
    return orders_today_for_symbol(state, key)
