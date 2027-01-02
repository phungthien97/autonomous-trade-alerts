"""Reproducible multi-window strategy-matrix studies for item-7 research.

This is offline research tooling only. It downloads/loads each window once,
runs the shared per-window matrix, and writes machine-readable aggregate rows
so cost/risk/loss-constraint comparisons do not depend on temporary ad hoc
scripts.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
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
            })
    return summary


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
    bars_loader: Callable[..., SymbolBars] = load_yahoo_symbol_bars,
) -> dict[str, Any]:
    """Run the matrix independently for each window and return reports plus summary."""
    if not windows:
        raise ValueError("at least one study window is required")
    ordered_symbols = [str(symbol).upper() for symbol in symbols if str(symbol).strip()]
    if not ordered_symbols:
        raise ValueError("at least one symbol is required")
    reports: list[dict[str, Any]] = []
    for window in windows:
        bars = {
            symbol: bars_loader(symbol, start=window.start, end=window.end)
            for symbol in ordered_symbols
        }
        report = run_strategy_matrix(
            bars_by_symbol=bars,
            variants=variants,
            symbol_settings=symbol_settings,
            budget_usd=budget_usd,
            sleeve_count=sleeve_count,
            include_orders=include_orders,
            fee_schedule=fee_schedule,
        )
        report["window"] = window.as_dict()
        reports.append(report)
    return {
        "status": "ok",
        "windows": [window.as_dict() for window in windows],
        "symbols": ordered_symbols,
        "summary": summarize_window_reports(reports),
        "reports": reports,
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
    manifest = {
        "generated_at_utc": study.get("generated_at_utc"),
        "windows": study.get("windows"),
        "symbols": study.get("symbols"),
        "summary_rows": len(summary),
        "reports": [
            {
                "label": (report.get("window") or {}).get("label"),
                "json": f"{(report.get('window') or {}).get('label')}.json",
                "csv": f"{(report.get('window') or {}).get('label')}.csv",
            }
            for report in study.get("reports") or []
        ],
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
    study = run_strategy_matrix_study(
        windows=windows,
        symbols=symbols,
        variants=variants,
        symbol_settings=settings,
        budget_usd=args.budget_usd,
        sleeve_count=args.sleeve_count,
        include_orders=args.include_orders,
        fee_schedule=fee_schedule,
    )
    study["generated_at_utc"] = datetime.now(ZoneInfo("UTC")).isoformat()
    write_strategy_study_outputs(study, outdir=args.outdir)
    print(f"wrote {args.outdir / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
