"""ZSP CAD total-return benchmark comparison for the measured baseline."""

from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

import pandas as pd

from app.atomic import write_text_atomic
from app.fees import default_ibkr_us_stock_schedule
from app.live.baseline_validation import (
    load_baseline_metadata,
    load_baseline_values,
    regular_session_close_utc,
)
from app.live.roundtrip_report import fill_from_event, parse_ts
from app.live.session import is_nyse_holiday, regular_session_close_et

NY = ZoneInfo("America/New_York")

ZSP_TICKER = "ZSP.TO"
USDCAD_TICKER = "USDCAD=X"


def _day(value: object) -> date | None:
    stamp = parse_ts(value)
    return stamp.date() if stamp is not None else None


def _regular_session_day_for_snapshot(stamp: datetime) -> date | None:
    """NYSE session date for a valuation snapshot inside regular hours.

    Snapshot timestamps are stored in UTC. Using the UTC calendar date can move
    post-close/evening rows onto the next day, sometimes a weekend or holiday.
    The benchmark interpretation therefore uses only rows inside the regular
    session (close inclusive) and keys them by their America/New_York date.
    """
    local = stamp.astimezone(NY)
    if local.weekday() >= 5 or is_nyse_holiday(local.date()):
        return None
    close_et = regular_session_close_et(local.date())
    if close_et is None:
        return None
    open_at = local.replace(hour=9, minute=30, second=0, microsecond=0)
    close_at = local.replace(hour=close_et.hour, minute=close_et.minute, second=0, microsecond=0)
    if open_at <= local <= close_at:
        return local.date()
    return None


def _last_regular_session_snapshot_per_day(
    rows: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Return end-of-regular-session snapshots plus selection diagnostics."""
    by_day: dict[date, dict[str, Any]] = {}
    input_count = 0
    invalid_count = 0
    excluded_count = 0
    for raw in rows:
        input_count += 1
        stamp = parse_ts(raw.get("at_utc"))
        if stamp is None:
            invalid_count += 1
            continue
        day = _regular_session_day_for_snapshot(stamp)
        if day is None:
            excluded_count += 1
            continue
        row = dict(raw)
        row["_ts"] = stamp
        row["_session_date"] = day
        if day not in by_day or stamp >= by_day[day]["_ts"]:
            by_day[day] = row
    diagnostics = {
        "input_row_count": input_count,
        "invalid_timestamp_row_count": invalid_count,
        "excluded_non_regular_session_row_count": excluded_count,
        "regular_session_row_count": input_count - invalid_count - excluded_count,
    }
    return sorted(by_day.values(), key=lambda row: row["_ts"]), diagnostics


def _frame_series(frame: pd.DataFrame, field: str, ticker: str) -> pd.Series | None:
    if isinstance(frame.columns, pd.MultiIndex):
        for key in ((field, ticker), (field,)):
            try:
                series = frame.loc[:, key]
                break
            except (KeyError, TypeError):
                continue
        else:
            try:
                series = frame.xs(field, axis=1, level=0).iloc[:, 0]
            except (KeyError, IndexError, TypeError):
                return None
    else:
        if field not in frame.columns:
            return None
        series = frame[field]
    if isinstance(series, pd.DataFrame):
        series = series.iloc[:, 0]
    return series


def adjusted_close_rows(frame: pd.DataFrame, ticker: str = ZSP_TICKER) -> list[dict[str, Any]]:
    """Normalize a yfinance single-ticker frame to adjusted open/close rows.

    Yahoo supplies an adjusted close but not an adjusted open. Scaling the raw
    open by that day's ``Adj Close / Close`` factor is the standard OHLC
    adjustment approximation and keeps distribution handling consistent.
    """
    if frame is None or frame.empty:
        return []
    close = _frame_series(frame, "Adj Close", ticker)
    if close is None:
        close = _frame_series(frame, "Close", ticker)
    if close is None:
        return []
    raw_close = _frame_series(frame, "Close", ticker)
    raw_open = _frame_series(frame, "Open", ticker)
    rows: list[dict[str, Any]] = []
    for index, value in close.items():
        try:
            price = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(price) or price <= 0:
            continue
        row: dict[str, Any] = {"date": pd.Timestamp(index).date(), "adj_close": price}
        try:
            unadjusted_close = float(raw_close.loc[index]) if raw_close is not None else None
            unadjusted_open = float(raw_open.loc[index]) if raw_open is not None else 0.0
        except (KeyError, TypeError, ValueError):
            unadjusted_close = None
            unadjusted_open = 0.0
        close_factor = unadjusted_close if unadjusted_close and unadjusted_close > 0 else price
        if unadjusted_close is not None and unadjusted_close > 0:
            row["close"] = unadjusted_close
        if unadjusted_open > 0:
            row["open"] = unadjusted_open
        if close_factor > 0 and unadjusted_open > 0:
            row["adj_open"] = unadjusted_open * (price / close_factor)
        rows.append(row)
    rows.sort(key=lambda row: row["date"])
    return rows


def bracketed_prices(
    rows: Iterable[Mapping[str, Any]],
    *,
    start_day: date,
    end_day: date,
    start_price_field: str = "adj_close",
) -> dict[str, Any] | None:
    """First price on/after start and last adjusted close on/before end.

    ``start_price_field`` allows the benchmark to use the first adjusted open,
    while FX and legacy callers keep the prior adjusted-close behavior.
    """
    ordered = sorted(
        (
            row for row in rows
            if row.get("date") is not None and _positive_number(row.get("adj_close")) is not None
        ),
        key=lambda row: row["date"],
    )
    start_rows = [row for row in ordered if row["date"] >= start_day]
    end_rows = [row for row in ordered if row["date"] <= end_day]
    if not start_rows or not end_rows:
        return None
    start_row = start_rows[0]
    end_row = end_rows[-1]
    if end_row["date"] < start_row["date"]:
        return None
    start_price = _positive_number(start_row.get(start_price_field))
    used_start_field = start_price_field
    if start_price is None:
        start_price = _positive_number(start_row.get("adj_close"))
        used_start_field = "adj_close"
    end_price = _positive_number(end_row.get("adj_close"))
    if start_price is None or end_price is None:
        return None
    return {
        "start_date": start_row["date"].isoformat(),
        "start_price": start_price,
        "start_price_field": used_start_field,
        "start_adj_close": float(start_row["adj_close"]),
        "end_date": end_row["date"].isoformat(),
        "end_adj_close": end_price,
        "total_return": end_price / start_price - 1.0,
    }


def fetch_yfinance_adjusted_close(symbol: str, *, start_day: date, end_day: date) -> list[dict[str, Any]]:
    import yfinance as yf

    frame = yf.download(
        symbol,
        start=start_day.isoformat(),
        end=(end_day + timedelta(days=1)).isoformat(),
        auto_adjust=False,
        progress=False,
    )
    return adjusted_close_rows(frame, ticker=symbol)


def _positive_number(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def audit_position_cash_snapshot(
    events: Iterable[Mapping[str, Any]],
    *,
    start_at_utc: datetime,
    end_at_utc: datetime,
) -> dict[str, Any]:
    """Reconstruct signed positions and fill-only cash flow through a cutoff."""
    cash_flow = 0.0
    commissions = 0.0
    commission_missing = 0
    fill_count = 0
    positions: dict[str, float] = {}
    for row in events:
        fill = fill_from_event(dict(row))
        if fill is None or fill.ts < start_at_utc or fill.ts > end_at_utc:
            continue
        fill_count += 1
        commission = float(fill.commission or 0.0)
        if fill.commission is None:
            commission_missing += 1
        commissions += commission
        sign = 1.0 if fill.side == "BUY" else -1.0
        positions[fill.symbol] = positions.get(fill.symbol, 0.0) + sign * fill.quantity
        if fill.side == "BUY":
            cash_flow -= fill.quantity * fill.price + commission
        else:
            cash_flow += fill.quantity * fill.price - commission
    return {
        "positions": {symbol: qty for symbol, qty in sorted(positions.items()) if abs(qty) > 1e-9},
        "fill_cash_flow_usd": cash_flow,
        "actual_commissions_usd": commissions,
        "commission_missing_fill_count": commission_missing,
        "fill_count": fill_count,
    }


def independent_session_close_valuation(
    *,
    events: Iterable[Mapping[str, Any]],
    metadata: Mapping[str, Any],
    end_day: date,
    symbol_close_rows: Mapping[str, list[Mapping[str, Any]]] | None,
    as_of_utc: datetime,
) -> dict[str, Any]:
    """Revalue the virtual wallet at independent raw session closes.

    Raw worker valuation rows remain append-only. Non-fill cash events such as
    dividends/interest are not present in the fill audit and therefore remain
    outside this valuation.
    """
    start = parse_ts(metadata.get("start_at_utc"))
    initial = float(metadata.get("initial_capital_usd") or 0.0)
    if start is None or initial <= 0:
        return {"status": "invalid", "error": "missing baseline start or initial capital"}
    if as_of_utc.tzinfo is None:
        as_of_utc = as_of_utc.replace(tzinfo=timezone.utc)
    as_of_utc = as_of_utc.astimezone(timezone.utc)
    end_close = regular_session_close_utc(end_day)
    snapshot = audit_position_cash_snapshot(events, start_at_utc=start, end_at_utc=end_close)
    positions = dict(snapshot["positions"])
    rows_by_symbol = symbol_close_rows or {}
    details: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    marked_value = 0.0
    for symbol, qty in sorted(positions.items()):
        exact_rows = [
            row for row in rows_by_symbol.get(symbol, [])
            if row.get("date") == end_day and _positive_number(row.get("close")) is not None
        ]
        close = _positive_number(exact_rows[-1].get("close")) if exact_rows else None
        if close is None:
            missing.append(symbol)
            details[symbol] = {"quantity": qty, "status": "missing_exact_session_close"}
            continue
        value = qty * close
        marked_value += value
        details[symbol] = {
            "quantity": qty,
            "close": close,
            "marked_value_usd": value,
            "price_date": end_day.isoformat(),
            "price_field": "yahoo_raw_close",
        }
    cash_basis = initial + float(snapshot["fill_cash_flow_usd"])
    commission_missing = int(snapshot["commission_missing_fill_count"])
    complete = as_of_utc >= end_close and not missing and commission_missing == 0
    return {
        "status": "ok" if not missing else "incomplete",
        "method": "independent_yfinance_raw_session_close_revaluation",
        "end_date": end_day.isoformat(),
        "end_close_at_utc": end_close.isoformat(),
        "end_data_complete": complete,
        "cash_basis_usd": cash_basis,
        "marked_position_value_usd": marked_value,
        "value_usd": cash_basis + marked_value,
        "positions": details,
        "missing_close_symbols": missing,
        "fill_count": snapshot["fill_count"],
        "actual_commissions_usd": snapshot["actual_commissions_usd"],
        "commission_missing_fill_count": snapshot["commission_missing_fill_count"],
        "commission_data_complete": commission_missing == 0,
        "non_fill_cash_flow_limitation": "dividends, interest, corporate-action cash/quantity changes, and other non-fill events are not reconstructed from the order audit",
    }


def _independent_fx_pair(
    fx_rows: list[Mapping[str, Any]] | None,
    *,
    start_day: date,
    end_day: date,
) -> dict[str, Any]:
    if not fx_rows:
        return {"available": False, "reason": "independent_fx_rows_unavailable"}
    start = bracketed_prices(fx_rows, start_day=start_day, end_day=start_day)
    end = bracketed_prices(fx_rows, start_day=start_day, end_day=end_day)
    start_rate = _positive_number(start.get("start_adj_close")) if start else None
    end_rate = _positive_number(end.get("end_adj_close")) if end else None
    if start_rate is None or end_rate is None:
        return {
            "available": False,
            "reason": "independent_fx_pair_incomplete",
            "start": start,
            "end": end,
        }
    return {
        "available": True,
        "start_rate": start_rate,
        "end_rate": end_rate,
        "start_as_of_date": start.get("start_date"),
        "end_as_of_date": end.get("end_date"),
    }


def compare_baseline_to_zsp(
    *,
    metadata: Mapping[str, Any],
    value_rows: list[Mapping[str, Any]],
    zsp_rows: list[Mapping[str, Any]],
    fx_rows: list[Mapping[str, Any]] | None = None,
    audit_events: list[Mapping[str, Any]] | None = None,
    symbol_close_rows: Mapping[str, list[Mapping[str, Any]]] | None = None,
    as_of_utc: datetime | None = None,
) -> dict[str, Any]:
    start = parse_ts(metadata.get("start_at_utc"))
    initial = float(metadata.get("initial_capital_usd") or 0.0)
    if start is None or initial <= 0:
        return {"status": "invalid", "error": "missing baseline start or initial capital"}
    daily, snapshot_selection = _last_regular_session_snapshot_per_day(value_rows)
    if not daily:
        return {"status": "insufficient_data", "error": "no regular-session baseline valuation snapshots"}
    first = daily[0]
    latest = daily[-1]
    worker_end_usd = latest.get("baseline_value_usd")
    if worker_end_usd is None or float(worker_end_usd) <= 0:
        return {"status": "insufficient_data", "error": "latest baseline USD value missing"}

    latest_stamp = parse_ts(latest.get("at_utc"))
    if latest_stamp is None:
        return {"status": "insufficient_data", "error": "latest baseline timestamp invalid"}
    latest_day = latest.get("_session_date") or _regular_session_day_for_snapshot(latest_stamp)
    if latest_day is None:
        return {"status": "insufficient_data", "error": "latest baseline snapshot is outside regular sessions"}
    as_of = as_of_utc or datetime.now(timezone.utc)
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)

    broker_start_fx = _positive_number(first.get("usd_cad_rate"))
    broker_end_fx = _positive_number(latest.get("usd_cad_rate"))
    independent = _independent_fx_pair(
        fx_rows,
        start_day=start.date(),
        end_day=latest_day,
    )
    fx_fallback_reason = None
    if independent.get("available"):
        start_fx = independent["start_rate"]
        end_fx = independent["end_rate"]
        fx_source = "independent_yfinance_usdcad"
    elif broker_start_fx is not None and broker_end_fx is not None:
        start_fx = broker_start_fx
        end_fx = broker_end_fx
        fx_source = "broker_ledger_snapshot_fallback"
        fx_fallback_reason = independent.get("reason") or "independent_fx_unavailable"
    else:
        start_fx = None
        end_fx = None
        fx_source = "unavailable"
        fx_fallback_reason = independent.get("reason") or "independent_fx_unavailable"

    endpoint_valuation = None
    endpoint_method = "worker_snapshot_fallback"
    end_usd = float(worker_end_usd)
    endpoint_fallback_reason = "independent audit/close inputs not supplied"
    if audit_events is not None:
        endpoint_valuation = independent_session_close_valuation(
            events=audit_events,
            metadata=metadata,
            end_day=latest_day,
            symbol_close_rows=symbol_close_rows,
            as_of_utc=as_of,
        )
        if endpoint_valuation.get("status") == "ok" and endpoint_valuation.get("end_data_complete") is True:
            end_usd = float(endpoint_valuation["value_usd"])
            endpoint_method = "independent_yfinance_raw_session_close_revaluation"
            endpoint_fallback_reason = None
        else:
            endpoint_fallback_reason = "independent endpoint valuation incomplete; worker delayed-mark fallback"

    usd_return = float(end_usd) / initial - 1.0
    cad_return = None
    cad_return_after_estimated_conversion = None
    if start_fx is not None and end_fx is not None:
        cad_ratio = (float(end_usd) * float(end_fx)) / (initial * float(start_fx))
        cad_return = cad_ratio - 1.0
        # If real funding starts in CAD, there is an entry and eventual exit
        # conversion. Model both at the configured auto-conversion bps. This is
        # a cost overlay, not a claim that the Paper account actually converted.
        schedule = default_ibkr_us_stock_schedule()
        cost_rate = max(0.0, float(schedule.fx_auto_bps) / 10_000.0)
        cad_return_after_estimated_conversion = cad_ratio * (1.0 - cost_rate) * (1.0 - cost_rate) - 1.0

    zsp = bracketed_prices(
        zsp_rows,
        start_day=start.date(),
        end_day=latest_day,
        start_price_field="adj_open",
    )

    benchmark_end_complete = None
    benchmark_end_date = None
    if zsp is not None:
        try:
            benchmark_end_date = date.fromisoformat(str(zsp.get("end_date")))
            benchmark_end_complete = regular_session_close_utc(benchmark_end_date) <= as_of
        except (TypeError, ValueError):
            benchmark_end_complete = False

    fx_end_complete = None
    fx_end_date = None
    preliminary_reasons: list[str] = []
    if fx_source == "independent_yfinance_usdcad":
        try:
            fx_end_date = date.fromisoformat(str(independent.get("end_as_of_date")))
            # The investor-outcome comparison is anchored to the equity
            # session. Before that close, a same-day FX row is still forming;
            # after the close it is complete enough for the session comparison.
            fx_end_complete = regular_session_close_utc(fx_end_date) <= as_of
        except (TypeError, ValueError):
            fx_end_complete = False
    elif fx_source == "broker_ledger_snapshot_fallback":
        fx_end_complete = False
        preliminary_reasons.append("independent FX unavailable; broker ledger fallback may be stale")

    if zsp is not None and benchmark_end_complete is not True:
        preliminary_reasons.append("benchmark end session is incomplete or unproven")
    if fx_end_complete is not True:
        preliminary_reasons.append("FX end data is incomplete, stale-suspect, or unavailable")
    if audit_events is not None and endpoint_fallback_reason:
        preliminary_reasons.append(endpoint_fallback_reason)
    comparison_preliminary = bool(preliminary_reasons) if zsp is not None else False

    result: dict[str, Any] = {
        "status": "ok" if zsp is not None else "insufficient_benchmark_data",
        "baseline_start_at_utc": start.isoformat(),
        "first_snapshot_at_utc": first.get("at_utc"),
        "latest_snapshot_at_utc": latest.get("at_utc"),
        "initial_capital_usd": initial,
        "latest_value_usd": float(end_usd),
        "latest_worker_snapshot_value_usd": float(worker_end_usd),
        "bot_valuation": {
            "endpoint_method": endpoint_method,
            "endpoint_fallback_reason": endpoint_fallback_reason,
            "worker_snapshot_value_usd": float(worker_end_usd),
            "worker_minus_endpoint_usd": (
                float(worker_end_usd) - float(endpoint_valuation["value_usd"])
                if endpoint_valuation and endpoint_valuation.get("value_usd") is not None
                else None
            ),
            "independent_endpoint": endpoint_valuation,
        },
        "valuation_snapshot_selection": {
            "method": "latest valuation snapshot inside each NYSE regular session, keyed by America/New_York session date; pre/post-close rows excluded",
            **snapshot_selection,
            "end_of_session_snapshot_count": len(daily),
        },
        "start_usd_cad_rate": start_fx,
        "end_usd_cad_rate": end_fx,
        "fx": {
            "source": fx_source,
            "start_rate": start_fx,
            "end_rate": end_fx,
            "start_as_of_date": independent.get("start_as_of_date") if fx_source == "independent_yfinance_usdcad" else first.get("at_utc"),
            "end_as_of_date": independent.get("end_as_of_date") if fx_source == "independent_yfinance_usdcad" else latest.get("at_utc"),
            "broker_start_rate": broker_start_fx,
            "broker_end_rate": broker_end_fx,
            "broker_start_snapshot_at_utc": first.get("at_utc"),
            "broker_end_snapshot_at_utc": latest.get("at_utc"),
            "independent_start_rate": independent.get("start_rate"),
            "independent_end_rate": independent.get("end_rate"),
            "independent_start_as_of_date": independent.get("start_as_of_date"),
            "independent_end_as_of_date": independent.get("end_as_of_date"),
            "fallback_reason": fx_fallback_reason,
            "end_data_complete": fx_end_complete,
        },
        "bot_usd_return": usd_return,
        "bot_cad_return": cad_return,
        "bot_cad_return_after_estimated_conversion": cad_return_after_estimated_conversion,
        "zsp_ticker": ZSP_TICKER,
        "zsp_total_return_method": "Yahoo adjusted prices; first available adjusted open to last adjusted close, with distributions reinvested in adjusted-price total-return accounting",
        "zsp_timing_note": "The benchmark starts at the first trading day's adjusted open. If the bot baseline starts materially after that open, intraday timing is approximated rather than exact.",
        "zsp": zsp,
        "benchmark_end_session_complete": benchmark_end_complete,
        "comparison_preliminary": comparison_preliminary,
        "preliminary_reasons": preliminary_reasons,
        "comparison_interpretation_note": (
            "Raw benchmark comparisons are preliminary until the benchmark end "
            "session and FX data are complete. The Stage 2 economic_verdict "
            "field is the authoritative forward-test decision."
        ),
    }
    if zsp is not None and cad_return_after_estimated_conversion is not None:
        excess = cad_return_after_estimated_conversion - float(zsp["total_return"])
        beats = bool(excess > 0)
        if comparison_preliminary:
            result["excess_vs_zsp_cad_preliminary"] = excess
            result["beats_zsp_cad_preliminary"] = beats
        else:
            result["excess_vs_zsp_cad"] = excess
            result["beats_zsp_cad"] = beats
    return result


def build_benchmark_report(
    state_dir: Path,
    *,
    fetch: bool = True,
    zsp_rows: list[Mapping[str, Any]] | None = None,
    fx_rows: list[Mapping[str, Any]] | None = None,
    symbol_close_rows: Mapping[str, list[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    state_dir = Path(state_dir)
    metadata = load_baseline_metadata(state_dir / "baseline_validation.json")
    if metadata is None:
        return {"status": "missing_baseline_metadata"}
    values = load_baseline_values(state_dir / "baseline_value.csv")
    events_path = state_dir / "audit" / "events.jsonl"
    audit_events: list[Mapping[str, Any]] | None = None
    if events_path.exists():
        from app.live.roundtrip_report import load_audit_events

        audit_events = load_audit_events(events_path)
    start = parse_ts(metadata.get("start_at_utc"))
    if start is None:
        return {"status": "invalid", "error": "baseline start timestamp invalid"}
    end_day = datetime.now(timezone.utc).date()
    if values:
        stamps = [parse_ts(row.get("at_utc")) for row in values]
        stamps = [stamp for stamp in stamps if stamp is not None]
        if stamps:
            end_day = max(stamps).date()
    if zsp_rows is None and fetch:
        zsp_rows = fetch_yfinance_adjusted_close(ZSP_TICKER, start_day=start.date(), end_day=end_day)
    if fx_rows is None and fetch:
        try:
            fx_rows = fetch_yfinance_adjusted_close(USDCAD_TICKER, start_day=start.date(), end_day=end_day)
        except Exception:
            fx_rows = []
    if symbol_close_rows is None and fetch:
        symbol_close_rows = {}
        for symbol in metadata.get("symbols") or []:
            symbol = str(symbol).upper()
            try:
                symbol_close_rows[symbol] = fetch_yfinance_adjusted_close(symbol, start_day=start.date(), end_day=end_day)
            except Exception:
                symbol_close_rows[symbol] = []
    generated_at = datetime.now(timezone.utc)
    report = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=list(zsp_rows or []),
        fx_rows=list(fx_rows or []),
        audit_events=audit_events,
        symbol_close_rows=symbol_close_rows,
        as_of_utc=generated_at,
    )
    report["generated_at_utc"] = generated_at.isoformat()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare measured baseline value with ZSP CAD total return")
    parser.add_argument("state_dir", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--no-fetch", action="store_true", help="Do not download ZSP/FX data; useful for tests/offline checks")
    args = parser.parse_args(argv)
    report = build_benchmark_report(args.state_dir, fetch=not args.no_fetch)
    payload = json.dumps(report, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(args.out, payload)
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
