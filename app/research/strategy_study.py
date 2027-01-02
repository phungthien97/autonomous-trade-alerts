"""Reproducible multi-window strategy-matrix studies for item-7 research.

This is offline research tooling only. It downloads/loads each window once,
runs the shared per-window matrix, and writes machine-readable aggregate rows
so cost/risk/loss-constraint comparisons do not depend on temporary ad hoc
scripts.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from functools import partial
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from app.atomic import write_text_atomic
from app.research.strategy_matrix import (
    StrategyVariant,
    SymbolBars,
    fee_schedule_from_overrides,
    load_symbol_settings,
    load_yahoo_symbol_bars,
    resolve_strategy_variants,
    run_strategy_matrix,
    write_matrix_report,
)
from app.fees import FeeSchedule


@dataclass(frozen=True)
class StudyWindow:
    label: str
    start: date
    end: date

    def as_dict(self) -> dict[str, str]:
        return {"label": self.label, "start": self.start.isoformat(), "end": self.end.isoformat()}


def parse_study_window(spec: str) -> StudyWindow:
    """Parse ``label:YYYY-MM-DD:YYYY-MM-DD`` into a study window."""
    parts = str(spec).split(":")
    if len(parts) != 3 or not all(parts):
        raise ValueError("window must use label:YYYY-MM-DD:YYYY-MM-DD")
    label, start_raw, end_raw = parts
    if re.fullmatch(r"[A-Za-z0-9_.-]+", label) is None:
        raise ValueError("window label may contain only letters, numbers, dot, underscore, and dash")
    try:
        start = date.fromisoformat(start_raw)
        end = date.fromisoformat(end_raw)
    except ValueError as exc:
        raise ValueError(f"invalid window dates in {spec!r}") from exc
    if end < start:
        raise ValueError(f"window end precedes start in {spec!r}")
    return StudyWindow(label=label, start=start, end=end)


def symbol_bars_snapshot(symbol: str, bars: SymbolBars, *, window: StudyWindow) -> dict[str, Any]:
    """Return the complete serializable model input for one symbol-window.

    This intentionally snapshots the effective inputs consumed by the matrix,
    including inferred bar-end decision timestamps and split-adjusted dividend
    units, rather than pretending that untransformed Yahoo rows are what the
    simulator consumed.
    """
    return {
        "schema": "strategy-study-symbol-bars/v1",
        "symbol": str(symbol).upper(),
        "window": window.as_dict(),
        "decision_timestamps": [ts.isoformat() for ts in bars.timestamps],
        "closes": list(bars.closes),
        "seed_closes": list(bars.seed_closes),
        "opens": list(bars.opens) if bars.opens is not None else None,
        "highs": list(bars.highs) if bars.highs is not None else None,
        "lows": list(bars.lows) if bars.lows is not None else None,
        "open_timestamps": (
            [ts.isoformat() for ts in bars.open_timestamps]
            if bars.open_timestamps is not None else None
        ),
        "dividends_by_date": {
            day.isoformat(): float(amount)
            for day, amount in sorted(bars.dividends_by_date.items())
        },
        "splits_by_date": {
            day.isoformat(): float(ratio)
            for day, ratio in sorted(bars.splits_by_date.items())
        },
        "corporate_actions_enabled": bool(bars.corporate_actions_enabled),
        "bar_alignment": bars.bar_alignment,
        "live_alignment_incomplete_bar_count": bars.live_alignment_incomplete_bar_count,
        "live_alignment_missing_component_count": bars.live_alignment_missing_component_count,
        "live_alignment_unexpected_component_count": bars.live_alignment_unexpected_component_count,
        "estimated_shortened_session_dates": [
            day.isoformat() for day in bars.estimated_shortened_session_dates
        ],
        "skipped_shortened_session_dates": [
            day.isoformat() for day in bars.skipped_shortened_session_dates
        ],
        "evaluation_bar_count": len(bars.closes),
        "seed_close_count": len(bars.seed_closes),
    }


def _input_snapshot_filename(window_label: str, symbol: str) -> str:
    safe_window = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(window_label))
    safe_symbol = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(symbol).upper())
    return f"{safe_window}_{safe_symbol}.json"


def load_symbol_bars_snapshot(path: Path) -> tuple[tuple[str, str], SymbolBars]:
    """Load one ``strategy-study-symbol-bars/v1`` input snapshot."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != "strategy-study-symbol-bars/v1":
        raise ValueError(f"unsupported input snapshot schema in {path}")
    window = data.get("window") or {}
    label = str(window.get("label") or "")
    symbol = str(data.get("symbol") or "").upper()
    if not label or not symbol:
        raise ValueError(f"input snapshot missing window label or symbol: {path}")
    opens = data.get("opens")
    highs = data.get("highs")
    lows = data.get("lows")
    open_timestamps = data.get("open_timestamps")
    decision_timestamps = [datetime.fromisoformat(str(ts)) for ts in data.get("decision_timestamps") or []]
    closes = [float(value) for value in data.get("closes") or []]
    seed_closes = [float(value) for value in data.get("seed_closes") or []]
    if len(decision_timestamps) != len(closes):
        raise ValueError(f"input snapshot timestamp/close length mismatch: {path}")
    if opens is not None and len(opens) != len(closes):
        raise ValueError(f"input snapshot open/close length mismatch: {path}")
    if highs is not None and len(highs) != len(closes):
        raise ValueError(f"input snapshot high/close length mismatch: {path}")
    if lows is not None and len(lows) != len(closes):
        raise ValueError(f"input snapshot low/close length mismatch: {path}")
    if open_timestamps is not None and len(open_timestamps) != len(closes):
        raise ValueError(f"input snapshot open-timestamp/close length mismatch: {path}")
    if data.get("evaluation_bar_count") is not None and int(data["evaluation_bar_count"]) != len(closes):
        raise ValueError(f"input snapshot evaluation count mismatch: {path}")
    if data.get("seed_close_count") is not None and int(data["seed_close_count"]) != len(seed_closes):
        raise ValueError(f"input snapshot seed count mismatch: {path}")
    bar_alignment = str(data.get("bar_alignment") or "yahoo_hourly")
    if bar_alignment not in {"yahoo_hourly", "ibkr_aligned"}:
        raise ValueError(f"unsupported bar alignment in input snapshot: {path}")
    bars = SymbolBars(
        decision_timestamps,
        closes,
        seed_closes,
        dividends_by_date={
            date.fromisoformat(str(day)): float(amount)
            for day, amount in (data.get("dividends_by_date") or {}).items()
        },
        splits_by_date={
            date.fromisoformat(str(day)): float(ratio)
            for day, ratio in (data.get("splits_by_date") or {}).items()
        },
        corporate_actions_enabled=bool(data.get("corporate_actions_enabled")),
        estimated_shortened_session_dates=[
            date.fromisoformat(str(day))
            for day in data.get("estimated_shortened_session_dates") or []
        ],
        skipped_shortened_session_dates=[
            date.fromisoformat(str(day))
            for day in data.get("skipped_shortened_session_dates") or []
        ],
        opens=[float(value) for value in opens] if opens is not None else None,
        highs=[float(value) for value in highs] if highs is not None else None,
        lows=[float(value) for value in lows] if lows is not None else None,
        open_timestamps=(
            [datetime.fromisoformat(str(ts)) for ts in open_timestamps]
            if open_timestamps is not None else None
        ),
        bar_alignment=bar_alignment,
        live_alignment_incomplete_bar_count=int(data.get("live_alignment_incomplete_bar_count") or 0),
        live_alignment_missing_component_count=int(data.get("live_alignment_missing_component_count") or 0),
        live_alignment_unexpected_component_count=int(data.get("live_alignment_unexpected_component_count") or 0),
    )
    return (label, symbol), bars


def load_symbol_bars_snapshot_dir(path: Path) -> dict[tuple[str, str], SymbolBars]:
    """Load a directory of input snapshots keyed by ``(window label, symbol)``."""
    directory = Path(path)
    if not directory.is_dir():
        raise ValueError(f"input snapshot directory does not exist: {directory}")
    snapshots: dict[tuple[str, str], SymbolBars] = {}
    for file_path in sorted(directory.glob("*.json")):
        key, bars = load_symbol_bars_snapshot(file_path)
        if key in snapshots:
            raise ValueError(f"duplicate input snapshot for {key[0]}/{key[1]}")
        snapshots[key] = bars
    if not snapshots:
        raise ValueError(f"no input snapshots found in {directory}")
    return snapshots


def summarize_window_reports(reports: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Flatten portfolio-level variant rows across windows."""
    summary: list[dict[str, Any]] = []
    for report in reports:
        window = report.get("window") or {}
        label = str(window.get("label") or "")
        for row in report.get("variants") or []:
            summary.append({
                "window": label,
                "window_start": window.get("start"),
                "window_end": window.get("end"),
                "variant": row.get("variant"),
                "portfolio_return": row.get("portfolio_return"),
                "buyhold_return": row.get("buyhold_return"),
                "mean_edge_vs_own_buyhold": row.get("mean_edge_vs_own_buyhold"),
                "mean_estimated_next_open_return": row.get("mean_estimated_next_open_return"),
                "mean_estimated_next_open_edge": row.get("mean_estimated_next_open_edge"),
                "recursive_next_open_portfolio_return": row.get("recursive_next_open_portfolio_return"),
                "mean_recursive_next_open_return": row.get("mean_recursive_next_open_return"),
                "mean_recursive_next_open_edge": row.get("mean_recursive_next_open_edge"),
                "mean_recursive_next_open_return_delta": row.get("mean_recursive_next_open_return_delta"),
                "mean_recursive_next_open_edge_delta": row.get("mean_recursive_next_open_edge_delta"),
                "recursive_next_open_round_trips": row.get("recursive_next_open_round_trips"),
                "recursive_next_open_orders": row.get("recursive_next_open_orders"),
                "recursive_next_open_unfilled_order_count": row.get("recursive_next_open_unfilled_order_count"),
                "recursive_next_open_zero_quantity_signals": row.get("recursive_next_open_zero_quantity_signals"),
                "recursive_next_open_rapid_whipsaw_loss_count": row.get("recursive_next_open_rapid_whipsaw_loss_count"),
                "recursive_next_open_large_cycle_loss_count": row.get("recursive_next_open_large_cycle_loss_count"),
                "recursive_next_open_intrabar_hard_stop_exit_count": row.get("recursive_next_open_intrabar_hard_stop_exit_count"),
                "recursive_next_open_intrabar_hard_stop_close_confirmed_exit_count": row.get("recursive_next_open_intrabar_hard_stop_close_confirmed_exit_count"),
                "recursive_next_open_intrabar_hard_stop_intraday_recovery_exit_count": row.get("recursive_next_open_intrabar_hard_stop_intraday_recovery_exit_count"),
                "recursive_next_open_intrabar_hard_stop_gap_through_exit_count": row.get("recursive_next_open_intrabar_hard_stop_gap_through_exit_count"),
                "recursive_next_open_fees_paid": row.get("recursive_next_open_fees_paid"),
                "recursive_next_open_slippage_paid": row.get("recursive_next_open_slippage_paid"),
                "mean_recursive_next_open_time_in_market_pct": row.get("mean_recursive_next_open_time_in_market_pct"),
                "mean_recursive_next_open_max_drawdown": row.get("mean_recursive_next_open_max_drawdown"),
                "recursive_next_open_portfolio_max_drawdown": row.get("recursive_next_open_portfolio_max_drawdown"),
                "opening_exclusion_binding_symbol_count": row.get("opening_exclusion_binding_symbol_count"),
                "opening_exclusion_nonbinding_symbol_count": row.get("opening_exclusion_nonbinding_symbol_count"),
                "next_open_net_market_cost": row.get("next_open_net_market_cost"),
                "next_open_adverse_market_cost": row.get("next_open_adverse_market_cost"),
                "next_open_favorable_market_offset": row.get("next_open_favorable_market_offset"),
                "next_open_order_count": row.get("next_open_order_count"),
                "next_open_missing_count": row.get("next_open_missing_count"),
                "round_trips": row.get("round_trips"),
                "orders": row.get("orders"),
                "rapid_whipsaw_loss_count": row.get("rapid_whipsaw_loss_count"),
                "large_cycle_loss_count": row.get("large_cycle_loss_count"),
                "mean_time_in_market_pct": row.get("mean_time_in_market_pct"),
                "mean_max_drawdown": row.get("mean_max_drawdown"),
                "mean_bh_max_drawdown": row.get("mean_bh_max_drawdown"),
                "worst_symbol_max_drawdown": row.get("worst_symbol_max_drawdown"),
                "worst_symbol_bh_max_drawdown": row.get("worst_symbol_bh_max_drawdown"),
                "portfolio_max_drawdown": row.get("portfolio_max_drawdown"),
                "portfolio_bh_max_drawdown": row.get("portfolio_bh_max_drawdown"),
                "fees_paid": row.get("fees_paid"),
                "slippage_paid": row.get("slippage_paid"),
                "dividends_received": row.get("dividends_received"),
                "bh_dividends_received": row.get("bh_dividends_received"),
            })
    return summary


def summarize_variant_performance(summary: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate flattened window rows into per-variant robustness metrics."""
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for row in summary:
        variant = str(row.get("variant") or "")
        if variant:
            grouped.setdefault(variant, []).append(row)

    def numbers(rows: Sequence[Mapping[str, Any]], key: str) -> list[float]:
        return [float(row[key]) for row in rows if row.get(key) is not None]

    def mean(rows: Sequence[Mapping[str, Any]], key: str) -> float | None:
        values = numbers(rows, key)
        return sum(values) / len(values) if values else None

    def total(rows: Sequence[Mapping[str, Any]], key: str) -> float:
        return sum(float(row.get(key) or 0.0) for row in rows)

    aggregate: list[dict[str, Any]] = []
    for variant, rows in grouped.items():
        returns = numbers(rows, "portfolio_return")
        portfolio_drawdowns = numbers(rows, "portfolio_max_drawdown")
        portfolio_bh_drawdowns = numbers(rows, "portfolio_bh_max_drawdown")
        aggregate.append({
            "variant": variant,
            "window_count": len(rows),
            "positive_window_count": sum(value > 0 for value in returns),
            "mean_portfolio_return": mean(rows, "portfolio_return"),
            "worst_portfolio_return": min(returns) if returns else None,
            "best_portfolio_return": max(returns) if returns else None,
            "mean_edge_vs_own_buyhold": mean(rows, "mean_edge_vs_own_buyhold"),
            "mean_estimated_next_open_return": mean(rows, "mean_estimated_next_open_return"),
            "mean_estimated_next_open_edge": mean(rows, "mean_estimated_next_open_edge"),
            "mean_recursive_next_open_portfolio_return": mean(rows, "recursive_next_open_portfolio_return"),
            "mean_recursive_next_open_return": mean(rows, "mean_recursive_next_open_return"),
            "mean_recursive_next_open_edge": mean(rows, "mean_recursive_next_open_edge"),
            "mean_recursive_next_open_return_delta": mean(rows, "mean_recursive_next_open_return_delta"),
            "mean_recursive_next_open_edge_delta": mean(rows, "mean_recursive_next_open_edge_delta"),
            "total_recursive_next_open_round_trips": total(rows, "recursive_next_open_round_trips"),
            "total_recursive_next_open_orders": total(rows, "recursive_next_open_orders"),
            "total_recursive_next_open_unfilled_orders": total(rows, "recursive_next_open_unfilled_order_count"),
            "total_recursive_next_open_zero_quantity_signals": total(rows, "recursive_next_open_zero_quantity_signals"),
            "total_recursive_next_open_rapid_whipsaw_losses": total(rows, "recursive_next_open_rapid_whipsaw_loss_count"),
            "total_recursive_next_open_large_cycle_losses": total(rows, "recursive_next_open_large_cycle_loss_count"),
            "total_recursive_next_open_intrabar_hard_stop_exits": total(rows, "recursive_next_open_intrabar_hard_stop_exit_count"),
            "total_recursive_next_open_intrabar_hard_stop_close_confirmed_exits": total(rows, "recursive_next_open_intrabar_hard_stop_close_confirmed_exit_count"),
            "total_recursive_next_open_intrabar_hard_stop_intraday_recovery_exits": total(rows, "recursive_next_open_intrabar_hard_stop_intraday_recovery_exit_count"),
            "total_recursive_next_open_intrabar_hard_stop_gap_through_exits": total(rows, "recursive_next_open_intrabar_hard_stop_gap_through_exit_count"),
            "total_recursive_next_open_fees_paid": total(rows, "recursive_next_open_fees_paid"),
            "total_recursive_next_open_slippage_paid": total(rows, "recursive_next_open_slippage_paid"),
            "mean_recursive_next_open_time_in_market_pct": mean(rows, "mean_recursive_next_open_time_in_market_pct"),
            "mean_recursive_next_open_symbol_max_drawdown": mean(rows, "mean_recursive_next_open_max_drawdown"),
            "mean_recursive_next_open_portfolio_max_drawdown": mean(rows, "recursive_next_open_portfolio_max_drawdown"),
            "mean_opening_exclusion_binding_symbol_count": mean(rows, "opening_exclusion_binding_symbol_count"),
            "mean_opening_exclusion_nonbinding_symbol_count": mean(rows, "opening_exclusion_nonbinding_symbol_count"),
            "total_next_open_net_market_cost": total(rows, "next_open_net_market_cost"),
            "total_next_open_adverse_market_cost": total(rows, "next_open_adverse_market_cost"),
            "total_next_open_favorable_market_offset": total(rows, "next_open_favorable_market_offset"),
            "total_next_open_order_count": total(rows, "next_open_order_count"),
            "total_next_open_missing_count": total(rows, "next_open_missing_count"),
            "total_round_trips": total(rows, "round_trips"),
            "total_orders": total(rows, "orders"),
            "total_rapid_whipsaw_losses": total(rows, "rapid_whipsaw_loss_count"),
            "total_large_cycle_losses": total(rows, "large_cycle_loss_count"),
            "total_dividends_received": total(rows, "dividends_received"),
            "total_bh_dividends_received": total(rows, "bh_dividends_received"),
            "mean_time_in_market_pct": mean(rows, "mean_time_in_market_pct"),
            "mean_max_drawdown": mean(rows, "mean_max_drawdown"),
            "mean_portfolio_max_drawdown": mean(rows, "portfolio_max_drawdown"),
            "worst_portfolio_max_drawdown": max(portfolio_drawdowns) if portfolio_drawdowns else None,
            "mean_buyhold_return": mean(rows, "buyhold_return"),
            "mean_portfolio_bh_max_drawdown": mean(rows, "portfolio_bh_max_drawdown"),
            "worst_portfolio_bh_max_drawdown": max(portfolio_bh_drawdowns) if portfolio_bh_drawdowns else None,
        })
    return aggregate


def run_strategy_matrix_study(
    *,
    windows: Sequence[StudyWindow],
    symbols: Sequence[str],
    variants: Sequence[StrategyVariant],
    symbol_settings: Mapping[str, Mapping[str, float]],
    budget_usd: float = 10_000.0,
    sleeve_count: int | None = None,
    include_orders: bool = False,
    fee_schedule: FeeSchedule | None = None,
    intrabar_hard_stops: bool = False,
    bars_loader: Callable[..., SymbolBars] = load_yahoo_symbol_bars,
    input_snapshots_by_key: Mapping[tuple[str, str], SymbolBars] | None = None,
) -> dict[str, Any]:
    """Run the matrix independently for each window and return reports plus summary."""
    if not windows:
        raise ValueError("at least one study window is required")
    ordered_symbols = [str(symbol).upper() for symbol in symbols if str(symbol).strip()]
    if not ordered_symbols:
        raise ValueError("at least one symbol is required")
    reports: list[dict[str, Any]] = []
    input_snapshots: list[dict[str, Any]] = []
    for window in windows:
        if input_snapshots_by_key is not None:
            missing = [
                f"{window.label}/{symbol}"
                for symbol in ordered_symbols
                if (window.label, symbol) not in input_snapshots_by_key
            ]
            if missing:
                raise ValueError(f"missing input snapshots for: {', '.join(missing)}")
            bars = {
                symbol: input_snapshots_by_key[(window.label, symbol)]
                for symbol in ordered_symbols
            }
        else:
            bars = {
                symbol: bars_loader(symbol, start=window.start, end=window.end)
                for symbol in ordered_symbols
            }
        input_snapshots.extend(
            {
                "window": window.label,
                "symbol": symbol,
                "snapshot": symbol_bars_snapshot(symbol, bars[symbol], window=window),
            }
            for symbol in ordered_symbols
        )
        report = run_strategy_matrix(
            bars_by_symbol=bars,
            variants=variants,
            symbol_settings=symbol_settings,
            budget_usd=budget_usd,
            sleeve_count=sleeve_count,
            include_orders=include_orders,
            fee_schedule=fee_schedule,
            intrabar_hard_stops=intrabar_hard_stops,
        )
        report["window"] = window.as_dict()
        reports.append(report)
    summary = summarize_window_reports(reports)
    return {
        "status": "ok",
        "windows": [window.as_dict() for window in windows],
        "symbols": ordered_symbols,
        "summary": summary,
        "variant_summary": summarize_variant_performance(summary),
        "reports": reports,
        "input_snapshots": input_snapshots,
    }


def write_strategy_study_outputs(study: Mapping[str, Any], *, outdir: Path) -> None:
    """Write per-window matrix JSON/CSV plus aggregate summary JSON/CSV."""
    outdir.mkdir(parents=True, exist_ok=True)
    for report in study.get("reports") or []:
        label = str((report.get("window") or {}).get("label") or "window")
        write_matrix_report(report, json_path=outdir / f"{label}.json", csv_path=outdir / f"{label}.csv")
    summary = list(study.get("summary") or [])
    write_text_atomic(outdir / "summary.json", json.dumps(summary, indent=2))
    fields = list(summary[0]) if summary else ["window", "variant"]
    with (outdir / "summary.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(summary)
    variant_summary = list(study.get("variant_summary") or [])
    write_text_atomic(outdir / "variant_summary.json", json.dumps(variant_summary, indent=2))
    variant_fields = list(variant_summary[0]) if variant_summary else ["variant"]
    with (outdir / "variant_summary.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=variant_fields)
        writer.writeheader()
        writer.writerows(variant_summary)
    input_manifest: list[dict[str, Any]] = []
    input_rows = list(study.get("input_snapshots") or [])
    if input_rows:
        inputs_dir = outdir / "inputs"
        inputs_dir.mkdir(parents=True, exist_ok=True)
        seen_names: set[str] = set()
        for row in input_rows:
            window_label = str(row.get("window") or "window")
            symbol = str(row.get("symbol") or "")
            filename = _input_snapshot_filename(window_label, symbol)
            if filename in seen_names:
                raise ValueError(f"duplicate input snapshot filename: {filename}")
            seen_names.add(filename)
            snapshot = row.get("snapshot") or {}
            payload = json.dumps(snapshot, indent=2) + "\n"
            path = inputs_dir / filename
            write_text_atomic(path, payload)
            input_manifest.append({
                "window": window_label,
                "symbol": symbol,
                "path": f"inputs/{filename}",
                "sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                "evaluation_bar_count": snapshot.get("evaluation_bar_count"),
                "seed_close_count": snapshot.get("seed_close_count"),
            })
    manifest = {
        "generated_at_utc": study.get("generated_at_utc"),
        "windows": study.get("windows"),
        "symbols": study.get("symbols"),
        "summary_rows": len(summary),
        "variant_summary_rows": len(variant_summary),
        "reports": [
            {
                "label": (report.get("window") or {}).get("label"),
                "json": f"{(report.get('window') or {}).get('label')}.json",
                "csv": f"{(report.get('window') or {}).get('label')}.csv",
            }
            for report in study.get("reports") or []
        ],
        "input_snapshots": input_manifest,
    }
    write_text_atomic(outdir / "manifest.json", json.dumps(manifest, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a reproducible multi-window offline strategy-matrix study")
    parser.add_argument("--symbols", required=True, help="Comma-separated symbols")
    parser.add_argument("--window", action="append", required=True, help="label:YYYY-MM-DD:YYYY-MM-DD; repeatable")
    parser.add_argument("--config", type=Path, help="Live config used for current_symbol_settings")
    parser.add_argument("--variant-spec", type=Path, help="Optional JSON list of StrategyVariant objects")
    parser.add_argument("--variants", help="Comma-separated default variant names; default all plus custom spec")
    parser.add_argument("--budget-usd", type=float, default=10_000.0)
    parser.add_argument("--sleeve-count", type=int)
    parser.add_argument("--commission-plan", choices=("fixed", "tiered"))
    parser.add_argument("--buy-slippage-bps", type=float)
    parser.add_argument("--sell-slippage-bps", type=float)
    parser.add_argument("--include-orders", action="store_true")
    parser.add_argument("--corporate-actions", action="store_true", help="Model ex-date cash dividends in request-matched split units")
    parser.add_argument("--complete-shortened-sessions", action="store_true", help="Estimate omitted final 12:30-13:00 early-close bars from daily closes")
    parser.add_argument("--bar-alignment", choices=("yahoo_hourly", "ibkr_aligned"), default="yahoo_hourly", help="Use direct Yahoo hourly bars or aggregate recent Yahoo 30-minute bars to production IBKR boundaries")
    parser.add_argument("--intrabar-hard-stops", action="store_true", help="Use hourly lows for recursive hard-stop sensitivity")
    parser.add_argument("--use-input-snapshots", type=Path, help="Replay inputs from a prior study inputs/ directory instead of downloading Yahoo data")
    parser.add_argument("--outdir", type=Path, required=True)
    args = parser.parse_args(argv)

    symbols = [part.strip().upper() for part in args.symbols.split(",") if part.strip()]
    try:
        windows = [parse_study_window(spec) for spec in args.window]
        variants = resolve_strategy_variants(variant_spec=args.variant_spec, variant_names=args.variants)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    needs_settings = any(variant.use_symbol_settings for variant in variants)
    settings = load_symbol_settings(args.config, symbols) if needs_settings else {}
    fee_schedule = fee_schedule_from_overrides(
        commission_plan=args.commission_plan,
        buy_slippage_bps=args.buy_slippage_bps,
        sell_slippage_bps=args.sell_slippage_bps,
    )
    bars_loader = partial(
        load_yahoo_symbol_bars,
        include_corporate_actions=args.corporate_actions,
        complete_shortened_sessions=args.complete_shortened_sessions,
        bar_alignment=args.bar_alignment,
    )
    input_snapshots = None
    if args.use_input_snapshots is not None:
        try:
            input_snapshots = load_symbol_bars_snapshot_dir(args.use_input_snapshots)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
    study = run_strategy_matrix_study(
        windows=windows,
        symbols=symbols,
        variants=variants,
        symbol_settings=settings,
        budget_usd=args.budget_usd,
        sleeve_count=args.sleeve_count,
        include_orders=args.include_orders,
        fee_schedule=fee_schedule,
        intrabar_hard_stops=args.intrabar_hard_stops,
        bars_loader=bars_loader,
        input_snapshots_by_key=input_snapshots,
    )
    study["generated_at_utc"] = datetime.now(ZoneInfo("UTC")).isoformat()
    write_strategy_study_outputs(study, outdir=args.outdir)
    print(f"wrote {args.outdir / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
