"""Measured $10k baseline metadata and virtual-wallet valuation snapshots."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from app.atomic import write_json_atomic
from app.live.roundtrip_report import fill_from_event, load_audit_events, parse_ts
from app.live.session import is_nyse_holiday, regular_session_close_et

NY = ZoneInfo("America/New_York")

VALUE_FIELDS = (
    "at_utc",
    "baseline_value_usd",
    "cash_basis_usd",
    "position_value_usd",
    "invested_marked_usd",
    "net_quantity_value_usd",
    "usd_cad_rate",
    "baseline_value_cad",
    "missing_mark_count",
    "fill_count",
)


def write_baseline_metadata(
    path: Path,
    *,
    start_at_utc: datetime,
    initial_capital_usd: float,
    symbols: list[str],
    stage1_sessions: int = 10,
    stage2_sessions: int = 30,
) -> dict[str, Any]:
    if start_at_utc.tzinfo is None:
        start_at_utc = start_at_utc.replace(tzinfo=timezone.utc)
    payload = {
        "version": 1,
        "status": "active",
        "start_at_utc": start_at_utc.astimezone(timezone.utc).isoformat(),
        "initial_capital_usd": float(initial_capital_usd),
        "sleeve_count": len(symbols),
        "symbols": list(symbols),
        "share_sizing": "whole_shares",
        "stage1_sessions": int(stage1_sessions),
        "stage2_sessions": int(stage2_sessions),
        "benchmark": "ZSP CAD total return including distributions",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json_atomic(path, payload, backup=True)
    return payload


def load_baseline_metadata(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return raw if isinstance(raw, dict) and raw.get("start_at_utc") else None


def regular_session_close_utc(day: date) -> datetime:
    """Regular-session close for a NYSE trading date, as UTC."""
    close_et = regular_session_close_et(day)
    if close_et is None:
        raise ValueError(f"{day.isoformat()} is not a NYSE regular-session date")
    return datetime.combine(day, close_et, tzinfo=NY).astimezone(timezone.utc)


def regular_session_dates_from(start_at_utc: datetime, count: int) -> list[date]:
    """First ``count`` NYSE regular-session dates relevant to a baseline start.

    The start date itself counts when the baseline begins before that session's
    close. A post-close/weekend/holiday start therefore begins with the next
    trading session. Early closes are still regular trading sessions for this
    validation count.
    """
    if count < 1:
        return []
    start = parse_ts(start_at_utc)
    if start is None:
        raise ValueError("baseline start timestamp invalid")
    local_start = start.astimezone(NY)
    day = local_start.date()
    sessions: list[date] = []
    for _ in range(120):
        if len(sessions) >= count:
            break
        close_et = regular_session_close_et(day)
        if close_et is not None:
            close_local = datetime.combine(day, close_et, tzinfo=NY)
            if close_local > local_start:
                sessions.append(day)
        day += timedelta(days=1)
    if len(sessions) < count:
        raise RuntimeError(f"could not find {count} NYSE sessions within 120 calendar days")
    return sessions


def baseline_stage_schedule(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Exact NYSE session dates and UTC end times for the two-stage validation."""
    start = parse_ts(metadata.get("start_at_utc"))
    if start is None:
        raise ValueError("baseline start timestamp invalid")
    stage1_count = int(metadata.get("stage1_sessions") or 10)
    stage2_count = int(metadata.get("stage2_sessions") or 30)
    sessions = regular_session_dates_from(start, stage1_count + stage2_count)

    def payload(rows: list[date]) -> dict[str, Any]:
        if not rows:
            return {"session_count": 0, "dates": [], "start_date": None, "end_date": None, "end_at_utc": None}
        return {
            "session_count": len(rows),
            "dates": [row.isoformat() for row in rows],
            "start_date": rows[0].isoformat(),
            "end_date": rows[-1].isoformat(),
            "end_at_utc": regular_session_close_utc(rows[-1]).isoformat(),
        }

    return {
        "session_calendar": "NYSE regular sessions; early-close days count as sessions",
        "stage1": payload(sessions[:stage1_count]),
        "stage2": payload(sessions[stage1_count:stage1_count + stage2_count]),
    }


def baseline_cash_flows(events: list[dict[str, Any]], *, start_at_utc: datetime) -> dict[str, float]:
    """Cash-flow-only reconstruction from post-start fills.

    Positive cash means unused virtual-wallet cash. Buy cost includes actual
    commissions when present; missing commissions are treated as zero here and
    remain visible in the round-trip provenance report.
    """
    cash = 0.0
    buy_notional = 0.0
    sell_notional = 0.0
    commissions = 0.0
    fill_count = 0
    net_qty_value_cost = 0.0
    for row in events:
        fill = fill_from_event(row)
        if fill is None or fill.ts < start_at_utc:
            continue
        fill_count += 1
        commission = fill.commission or 0.0
        commissions += commission
        if fill.side == "BUY":
            notional = fill.quantity * fill.price
            buy_notional += notional
            cash -= notional + commission
            net_qty_value_cost += notional
        else:
            notional = fill.quantity * fill.price
            sell_notional += notional
            cash += notional - commission
            net_qty_value_cost -= notional
    return {
        "cash_flow_usd": cash,
        "buy_notional_usd": buy_notional,
        "sell_notional_usd": sell_notional,
        "actual_commissions_usd": commissions,
        "fill_count": float(fill_count),
        "net_cost_basis_usd": net_qty_value_cost,
    }


def baseline_value_snapshot(
    *,
    events_path: Path,
    metadata: Mapping[str, Any],
    positions: Mapping[str, float],
    marks: Mapping[str, float],
    at_utc: datetime,
    usd_cad_rate: float | None = None,
) -> dict[str, Any] | None:
    start = parse_ts(metadata.get("start_at_utc"))
    initial = float(metadata.get("initial_capital_usd") or 0.0)
    if start is None or initial <= 0:
        return None
    if at_utc.tzinfo is None:
        at_utc = at_utc.replace(tzinfo=timezone.utc)
    at_utc = at_utc.astimezone(timezone.utc)
    events = load_audit_events(events_path)
    flows = baseline_cash_flows(events, start_at_utc=start)
    position_value = 0.0
    missing = 0
    for symbol, qty_raw in positions.items():
        qty = float(qty_raw or 0.0)
        if qty <= 1e-9:
            continue
        try:
            price = float(marks.get(str(symbol).upper(), 0.0) or 0.0)
        except (TypeError, ValueError):
            price = 0.0
        if price <= 0:
            missing += 1
            continue
        position_value += qty * price
    cash_basis = initial + float(flows["cash_flow_usd"])
    value_usd = cash_basis + position_value
    rate = float(usd_cad_rate) if usd_cad_rate is not None and float(usd_cad_rate) > 0 else None
    return {
        "at_utc": at_utc.isoformat(),
        "baseline_value_usd": value_usd,
        "cash_basis_usd": cash_basis,
        "position_value_usd": position_value,
        "invested_marked_usd": position_value,
        "net_quantity_value_usd": position_value,
        "usd_cad_rate": rate,
        "baseline_value_cad": value_usd * rate if rate is not None else None,
        "missing_mark_count": missing,
        "fill_count": int(flows["fill_count"]),
    }


def append_baseline_value(path: Path, snapshot: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(VALUE_FIELDS))
        if not exists:
            writer.writeheader()
        writer.writerow({key: snapshot.get(key) for key in VALUE_FIELDS})


def load_baseline_values(path: Path) -> list[dict[str, Any]]:
    if not Path(path).exists():
        return []
    rows: list[dict[str, Any]] = []
    with Path(path).open(encoding="utf-8", newline="") as handle:
        for raw in csv.DictReader(handle):
            row: dict[str, Any] = dict(raw)
            for key in VALUE_FIELDS:
                if key == "at_utc":
                    continue
                try:
                    row[key] = float(raw[key]) if raw.get(key) not in (None, "") else None
                except (TypeError, ValueError):
                    row[key] = None
            rows.append(row)
    rows.sort(key=lambda row: str(row.get("at_utc") or ""))
    return rows
