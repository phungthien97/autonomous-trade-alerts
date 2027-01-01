"""ZSP CAD total-return benchmark comparison for the measured baseline."""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

import pandas as pd

from app.atomic import write_text_atomic
from app.fees import default_ibkr_us_stock_schedule
from app.live.baseline_validation import load_baseline_metadata, load_baseline_values
from app.live.roundtrip_report import parse_ts

ZSP_TICKER = "ZSP.TO"
USDCAD_TICKER = "USDCAD=X"


def _day(value: object) -> date | None:
    stamp = parse_ts(value)
    return stamp.date() if stamp is not None else None


def _last_snapshot_per_day(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    by_day: dict[date, dict[str, Any]] = {}
    for raw in rows:
        stamp = parse_ts(raw.get("at_utc"))
        if stamp is None:
            continue
        row = dict(raw)
        row["_ts"] = stamp
        day = stamp.date()
        if day not in by_day or stamp >= by_day[day]["_ts"]:
            by_day[day] = row
    return sorted(by_day.values(), key=lambda row: row["_ts"])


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
        if price <= 0:
            continue
        row: dict[str, Any] = {"date": pd.Timestamp(index).date(), "adj_close": price}
        try:
            unadjusted_close = float(raw_close.loc[index]) if raw_close is not None else price
            unadjusted_open = float(raw_open.loc[index]) if raw_open is not None else 0.0
        except (KeyError, TypeError, ValueError):
            unadjusted_close = price
            unadjusted_open = 0.0
        if unadjusted_close > 0 and unadjusted_open > 0:
            row["adj_open"] = unadjusted_open * (price / unadjusted_close)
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
        (row for row in rows if row.get("date") is not None and row.get("adj_close") is not None),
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
    start_price = start_row.get(start_price_field)
    used_start_field = start_price_field
    if start_price is None:
        start_price = start_row.get("adj_close")
        used_start_field = "adj_close"
    start_price = float(start_price)
    if start_price <= 0:
        return None
    return {
        "start_date": start_row["date"].isoformat(),
        "start_price": start_price,
        "start_price_field": used_start_field,
        "start_adj_close": float(start_row["adj_close"]),
        "end_date": end_row["date"].isoformat(),
        "end_adj_close": float(end_row["adj_close"]),
        "total_return": float(end_row["adj_close"]) / start_price - 1.0,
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


def compare_baseline_to_zsp(
    *,
    metadata: Mapping[str, Any],
    value_rows: list[Mapping[str, Any]],
    zsp_rows: list[Mapping[str, Any]],
    fx_rows: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    start = parse_ts(metadata.get("start_at_utc"))
    initial = float(metadata.get("initial_capital_usd") or 0.0)
    if start is None or initial <= 0:
        return {"status": "invalid", "error": "missing baseline start or initial capital"}
    daily = _last_snapshot_per_day(value_rows)
    if not daily:
        return {"status": "insufficient_data", "error": "no baseline valuation snapshots"}
    first = daily[0]
    latest = daily[-1]
    end_usd = latest.get("baseline_value_usd")
    if end_usd is None or float(end_usd) <= 0:
        return {"status": "insufficient_data", "error": "latest baseline USD value missing"}

    start_fx = first.get("usd_cad_rate")
    end_fx = latest.get("usd_cad_rate")
    if (start_fx is None or end_fx is None) and fx_rows:
        fx_start = bracketed_prices(fx_rows, start_day=start.date(), end_day=start.date())
        fx_end = bracketed_prices(fx_rows, start_day=start.date(), end_day=parse_ts(latest.get("at_utc")).date())
        if start_fx is None and fx_start:
            start_fx = fx_start["start_adj_close"]
        if end_fx is None and fx_end:
            end_fx = fx_end["end_adj_close"]

    usd_return = float(end_usd) / initial - 1.0
    cad_return = None
    cad_return_after_estimated_conversion = None
    if start_fx is not None and end_fx is not None and float(start_fx) > 0 and float(end_fx) > 0:
        cad_ratio = (float(end_usd) * float(end_fx)) / (initial * float(start_fx))
        cad_return = cad_ratio - 1.0
        # If real funding starts in CAD, there is an entry and eventual exit
        # conversion. Model both at the configured auto-conversion bps. This is
        # a cost overlay, not a claim that the Paper account actually converted.
        schedule = default_ibkr_us_stock_schedule()
        cost_rate = max(0.0, float(schedule.fx_auto_bps) / 10_000.0)
        cad_return_after_estimated_conversion = cad_ratio * (1.0 - cost_rate) * (1.0 - cost_rate) - 1.0

    latest_day = parse_ts(latest.get("at_utc")).date()
    zsp = bracketed_prices(
        zsp_rows,
        start_day=start.date(),
        end_day=latest_day,
        start_price_field="adj_open",
    )
    result: dict[str, Any] = {
        "status": "ok" if zsp is not None else "insufficient_benchmark_data",
        "baseline_start_at_utc": start.isoformat(),
        "first_snapshot_at_utc": first.get("at_utc"),
        "latest_snapshot_at_utc": latest.get("at_utc"),
        "initial_capital_usd": initial,
        "latest_value_usd": float(end_usd),
        "start_usd_cad_rate": start_fx,
        "end_usd_cad_rate": end_fx,
        "bot_usd_return": usd_return,
        "bot_cad_return": cad_return,
        "bot_cad_return_after_estimated_conversion": cad_return_after_estimated_conversion,
        "zsp_ticker": ZSP_TICKER,
        "zsp_total_return_method": "Yahoo adjusted prices; first available adjusted open to last adjusted close, with distributions reinvested in adjusted-price total-return accounting",
        "zsp_timing_note": "The benchmark starts at the first trading day's adjusted open. If the bot baseline starts materially after that open, intraday timing is approximated rather than exact.",
        "zsp": zsp,
    }
    if zsp is not None and cad_return_after_estimated_conversion is not None:
        result["excess_vs_zsp_cad"] = cad_return_after_estimated_conversion - float(zsp["total_return"])
        result["beats_zsp_cad"] = bool(result["excess_vs_zsp_cad"] > 0)
    return result


def build_benchmark_report(
    state_dir: Path,
    *,
    fetch: bool = True,
    zsp_rows: list[Mapping[str, Any]] | None = None,
    fx_rows: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    state_dir = Path(state_dir)
    metadata = load_baseline_metadata(state_dir / "baseline_validation.json")
    if metadata is None:
        return {"status": "missing_baseline_metadata"}
    values = load_baseline_values(state_dir / "baseline_value.csv")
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
    report = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=list(zsp_rows or []),
        fx_rows=list(fx_rows or []),
    )
    report["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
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
