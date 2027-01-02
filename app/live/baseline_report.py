"""Consolidated item-7 measured-baseline status report.

This report combines the immutable audit, virtual-wallet valuation snapshots,
fixed whole-share target metadata, stage calendar, and optional ZSP benchmark.
It is measurement-only and does not affect trading behavior.
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from app.atomic import write_text_atomic
from app.picker.artifact_retention import compact_gzip_path_for, detail_path_for, read_json_or_gzip
from app.live.baseline_validation import (
    baseline_stage_schedule,
    load_baseline_metadata,
    load_baseline_values,
    regular_session_close_utc,
)
from app.live.benchmark_report import build_benchmark_report
from app.live.roundtrip_report import build_report as build_roundtrip_report
from app.live.roundtrip_report import load_audit_events, parse_ts
from app.live.session import NY

MINIMUM_CLOSED_ORDINARY_SIGNAL_CYCLES = 5


def _parse_date(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _event_rows_after(
    events: Iterable[Mapping[str, Any]],
    *,
    start: datetime,
    event_type: str,
) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    for row in events:
        if str(row.get("event_type")) != event_type:
            continue
        stamp = parse_ts(row.get("ts"))
        if stamp is not None and stamp >= start:
            rows.append(row)
    return rows


def signal_decision_summary(
    events: Iterable[Mapping[str, Any]],
    *,
    start: datetime,
    end: datetime | None = None,
) -> dict[str, Any]:
    """Actionable-signal audit quality and whole-share zero-quantity counts."""
    rows = [
        row
        for row in _event_rows_after(events, start=start, event_type="signal_decision")
        if end is None or (parse_ts(row.get("ts")) is not None and parse_ts(row.get("ts")) <= end)
    ]
    unconfirmed: list[dict[str, Any]] = []
    missing_provenance: list[dict[str, Any]] = []
    zero_quantity_buys: list[dict[str, Any]] = []
    required = (
        "decision_price",
        "order_reference_price",
        "order_reference_source",
        "order_reference_bar_ts",
        "order_reference_bar_end",
        "price_bar_ts",
        "price_bar_end",
        "price_captured_at",
        "price_confirmation",
    )
    for row in rows:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        compact = {
            "ts": row.get("ts"),
            "symbol": payload.get("symbol"),
            "side": payload.get("side"),
            "plan": payload.get("plan"),
        }
        if payload.get("bar_complete") is not True:
            unconfirmed.append(compact)
        missing = [key for key in required if payload.get(key) in (None, "")]
        if missing:
            item = dict(compact)
            item["missing_fields"] = missing
            missing_provenance.append(item)
        plan = str(payload.get("plan") or "").lower()
        if payload.get("side") == "BUY" and (
            payload.get("quantity") in (None, 0, 0.0)
            or "can't afford 1 share" in plan
            or "zero quantity" in plan
        ):
            zero_quantity_buys.append(compact)
    return {
        "actionable_signal_count": len(rows),
        "unconfirmed_or_forming_bar_decision_count": len(unconfirmed),
        "unconfirmed_or_forming_bar_decisions": unconfirmed[:25],
        "missing_signal_provenance_count": len(missing_provenance),
        "missing_signal_provenance_examples": missing_provenance[:25],
        "zero_quantity_buy_signal_count": len(zero_quantity_buys),
        "zero_quantity_buy_signals": zero_quantity_buys[:50],
    }


def allocation_target_efficiency(state: Mapping[str, Any]) -> dict[str, Any]:
    """Measure whole-share capital-use efficiency in the active fixed target set."""
    target_set = state.get("allocation_target_set") if isinstance(state, Mapping) else None
    if not isinstance(target_set, Mapping):
        return {"status": "missing_allocation_target_set"}
    budget = float(target_set.get("budget_usd") or 0.0)
    raw_symbols = target_set.get("symbols")
    if isinstance(raw_symbols, Mapping):
        rows = []
        for symbol, row in raw_symbols.items():
            if isinstance(row, Mapping):
                merged = dict(row)
                merged.setdefault("symbol", symbol)
                rows.append(merged)
    elif isinstance(raw_symbols, list):
        rows = raw_symbols
    else:
        rows = []
    target_notional = 0.0
    per_symbol: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        try:
            shares = int(raw.get("target_shares") or 0)
            reference = float(raw.get("reference_price") or 0.0)
        except (TypeError, ValueError):
            continue
        notional = shares * reference
        target_notional += notional
        per_symbol.append({
            "symbol": raw.get("symbol"),
            "target_shares": shares,
            "reference_price": reference,
            "target_notional_usd": notional,
            "estimated_cost_usd": raw.get("estimated_cost_usd"),
        })
    estimated_cost = float(target_set.get("estimated_cost_usd") or 0.0)
    estimated_unallocated = float(target_set.get("estimated_unallocated_usd") or 0.0)
    return {
        "status": "ok",
        "target_id": target_set.get("target_set_id"),
        "created_at_utc": target_set.get("created_at_utc"),
        "budget_usd": budget,
        "target_share_notional_usd": target_notional,
        "target_share_cash_use_pct": target_notional / budget if budget > 0 else None,
        "estimated_cost_usd": estimated_cost,
        "estimated_unallocated_usd": estimated_unallocated,
        "estimated_cost_cash_use_pct": estimated_cost / budget if budget > 0 else None,
        "symbols": per_symbol,
    }


def picker_edge_map(state_dir: Path) -> dict[str, Any]:
    """Load latest-edge diagnostics for the active picker selection, when present."""
    picker_dir = Path(state_dir).parent / "picker"
    active = _load_json_object(picker_dir / "active_selection.json")
    run_id = active.get("run_id")
    if not run_id:
        return {"status": "missing_active_selection_run_id"}
    report_path = picker_dir / "ranking_runs" / f"{run_id}.json"
    ranking: dict[str, Any] = {}
    for candidate in (report_path, compact_gzip_path_for(report_path), detail_path_for(report_path)):
        if not candidate.is_file():
            continue
        try:
            ranking = read_json_or_gzip(candidate)
        except (OSError, EOFError):
            ranking = {}
        if ranking:
            break
    rows = ranking.get("selected") if isinstance(ranking.get("selected"), list) else []
    edges: dict[str, float] = {}
    details: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping) or not row.get("symbol"):
            continue
        symbol = str(row.get("symbol")).upper()
        try:
            edge = float(row.get("edge"))
        except (TypeError, ValueError):
            continue
        edges[symbol] = edge
        details[symbol] = {
            "edge": edge,
            "strategy_return": row.get("strategy_return"),
            "buyhold_return": row.get("bh_return"),
            "buy_rise": row.get("buy_rise"),
            "sell_drop": row.get("sell_drop"),
        }
    if not edges:
        return {"status": "missing_ranking_edges", "run_id": run_id}
    return {
        "status": "ok",
        "run_id": run_id,
        "edges": edges,
        "details": details,
        "negative_edge_symbols": sorted(symbol for symbol, edge in edges.items() if edge < 0),
    }


def negative_edge_roundtrip_diagnostics(
    *,
    state_dir: Path,
    cycles: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Closed signal-cycle performance including/excluding negative-edge names.

    This is a diagnostic of whether active trading is adding value. It is not
    the final ZSP investor-outcome comparison and does not rewrite the baseline.
    """
    edge_info = picker_edge_map(state_dir)
    if edge_info.get("status") != "ok":
        return edge_info
    negative = set(edge_info.get("negative_edge_symbols") or [])
    ordinary = [row for row in cycles if row.get("classification") == "ordinary_signal"]
    included = [row for row in ordinary if str(row.get("symbol")).upper() not in negative]
    excluded = [row for row in ordinary if str(row.get("symbol")).upper() in negative]
    return {
        **edge_info,
        "measurement_scope": "closed ordinary signal cycles only; open positions and cash timing remain in the main valuation report",
        "all_signal_cycle_count": len(ordinary),
        "all_signal_net_pnl": sum(float(row.get("net_pnl") or 0.0) for row in ordinary),
        "excluding_negative_edge_cycle_count": len(included),
        "excluding_negative_edge_net_pnl": sum(float(row.get("net_pnl") or 0.0) for row in included),
        "negative_edge_cycle_count": len(excluded),
        "negative_edge_net_pnl": sum(float(row.get("net_pnl") or 0.0) for row in excluded),
    }


def latest_valuation_summary(values: list[Mapping[str, Any]], *, initial_capital_usd: float) -> dict[str, Any]:
    if not values:
        return {"status": "no_valuation_snapshots"}
    latest = values[-1]
    cash = latest.get("cash_basis_usd")
    invested = latest.get("invested_marked_usd")
    value = latest.get("baseline_value_usd")
    initial = float(initial_capital_usd)
    return {
        "status": "ok",
        "snapshot_count": len(values),
        "first_snapshot_at_utc": values[0].get("at_utc"),
        "latest_snapshot_at_utc": latest.get("at_utc"),
        "latest_value_usd": value,
        "cash_basis_usd": cash,
        "invested_marked_usd": invested,
        "cash_pct_of_initial": float(cash) / initial if cash is not None and initial > 0 else None,
        "invested_pct_of_initial": float(invested) / initial if invested is not None and initial > 0 else None,
        "missing_mark_count": latest.get("missing_mark_count"),
    }


def session_progress(stage: Mapping[str, Any], *, now: datetime) -> dict[str, Any]:
    dates = [_parse_date(value) for value in stage.get("dates") or []]
    dates = [value for value in dates if value is not None]
    total = len(dates)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    completed = sum(1 for day in dates if regular_session_close_utc(day) <= now)
    current_date = now.astimezone(NY).date().isoformat()
    current_session_in_progress = current_date in {day.isoformat() for day in dates} and completed < total
    if completed >= total:
        status = "complete"
    elif completed > 0 or current_session_in_progress:
        status = "in_progress"
    else:
        status = "not_started"
    return {
        "status": status,
        "completed_sessions": completed,
        "total_sessions": total,
        "current_session_in_progress": current_session_in_progress,
        "start_date": stage.get("start_date"),
        "end_date": stage.get("end_date"),
        "end_at_utc": stage.get("end_at_utc"),
        "dates": [day.isoformat() for day in dates],
    }


def _stage1_verdict(roundtrip_summary: Mapping[str, Any], progress: Mapping[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    if int(roundtrip_summary.get("rapid_whipsaw_loss_count") or 0) > 0:
        reasons.append("rapid_whipsaw_loss")
    if int(roundtrip_summary.get("large_cycle_loss_count") or 0) > 0:
        reasons.append("large_cycle_loss")
    if int(roundtrip_summary.get("all_provenance_missing_fill_count") or 0) > 0:
        reasons.append("fill_provenance_missing")
    if roundtrip_summary.get("aggregate_loss_threshold_exceeded"):
        reasons.append("aggregate_signal_loss_threshold")
    failed = bool(reasons)
    if failed:
        status = "failed"
    elif progress.get("status") == "complete":
        status = "passed_safety_gate"
    else:
        status = str(progress.get("status") or "in_progress")
    return {"status": status, "hard_fail": failed, "hard_fail_reasons": reasons}


def _load_json_object(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def build_baseline_status_report(
    state_dir: Path,
    *,
    now: datetime | None = None,
    fetch_benchmark: bool = True,
) -> dict[str, Any]:
    state_dir = Path(state_dir)
    metadata = load_baseline_metadata(state_dir / "baseline_validation.json")
    if metadata is None:
        return {"status": "missing_baseline_metadata", "state_dir": str(state_dir)}
    start = parse_ts(metadata.get("start_at_utc"))
    if start is None:
        return {"status": "invalid_baseline_start", "state_dir": str(state_dir)}
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)

    initial = float(metadata.get("initial_capital_usd") or 10_000.0)
    sleeve_count = int(metadata.get("sleeve_count") or len(metadata.get("symbols") or []) or 5)
    schedule = baseline_stage_schedule(metadata)
    events_path = state_dir / "audit" / "events.jsonl"
    events = load_audit_events(events_path)

    stage1_end = parse_ts(schedule["stage1"].get("end_at_utc"))
    roundtrips_all = build_roundtrip_report(
        events_path,
        start=start,
        baseline_capital_usd=initial,
        sleeve_count=sleeve_count,
    )
    roundtrips_stage1 = build_roundtrip_report(
        events_path,
        start=start,
        end=stage1_end,
        baseline_capital_usd=initial,
        sleeve_count=sleeve_count,
    )
    signals = signal_decision_summary(events, start=start)
    signals_stage1 = signal_decision_summary(events, start=start, end=stage1_end)
    target_error_rows = _event_rows_after(events, start=start, event_type="allocation_target_error")
    target_errors = [
        {
            "ts": row.get("ts"),
            "error": (row.get("payload") or {}).get("error"),
            "symbols": (row.get("payload") or {}).get("symbols"),
        }
        for row in target_error_rows
        if isinstance(row.get("payload"), dict)
    ]
    values = load_baseline_values(state_dir / "baseline_value.csv")
    valuation = latest_valuation_summary(values, initial_capital_usd=initial)
    state = _load_json_object(state_dir / "state.json")
    target_efficiency = allocation_target_efficiency(state)
    negative_edge = negative_edge_roundtrip_diagnostics(
        state_dir=state_dir,
        cycles=roundtrips_all.get("cycles") or [],
    )

    stage1_progress = session_progress(schedule["stage1"], now=now)
    stage2_progress = session_progress(schedule["stage2"], now=now)
    stage1 = _stage1_verdict(roundtrips_stage1["summary"], stage1_progress)
    # Unconfirmed/forming-bar decisions are an explicit Stage 1 hard fail even
    # when they do not produce a fill.
    if signals_stage1["unconfirmed_or_forming_bar_decision_count"]:
        stage1["hard_fail"] = True
        if "unconfirmed_or_forming_bar_decision" not in stage1["hard_fail_reasons"]:
            stage1["hard_fail_reasons"].append("unconfirmed_or_forming_bar_decision")
    stage1.update(stage1_progress)
    if stage1["hard_fail"]:
        stage1["status"] = "failed"

    benchmark = (
        build_benchmark_report(state_dir, fetch=fetch_benchmark)
        if fetch_benchmark
        else {"status": "not_requested"}
    )
    stage2 = dict(stage2_progress)
    cycle_count_raw = roundtrips_all["summary"].get("ordinary_signal_cycle_count")
    try:
        cycle_count = int(cycle_count_raw) if cycle_count_raw is not None else 0
    except (TypeError, ValueError):
        cycle_count = 0
    stage2["closed_ordinary_signal_cycles"] = cycle_count
    stage2["minimum_closed_ordinary_signal_cycles"] = MINIMUM_CLOSED_ORDINARY_SIGNAL_CYCLES
    stage2["sufficient_closed_ordinary_signal_cycles"] = cycle_count >= MINIMUM_CLOSED_ORDINARY_SIGNAL_CYCLES
    if stage1["status"] == "failed":
        stage2["status"] = "blocked_by_stage1_failure"
    elif stage2_progress["status"] != "complete":
        stage2["status"] = stage2_progress["status"]
        stage2["economic_verdict"] = "not_due"
    elif not stage2["sufficient_closed_ordinary_signal_cycles"]:
        stage2["economic_verdict"] = "inconclusive_too_few_closed_cycles"
        stage2["inconclusive_reason"] = (
            f"fewer_than_{MINIMUM_CLOSED_ORDINARY_SIGNAL_CYCLES}_closed_ordinary_signal_cycles"
        )
    elif benchmark.get("status") == "ok":
        beats = benchmark.get("beats_zsp_cad")
        if beats is None:
            stage2["economic_verdict"] = "benchmark_incomplete_or_preliminary"
            stage2["benchmark_preliminary_reasons"] = benchmark.get("preliminary_reasons") or []
        else:
            stage2["beats_zsp_cad_after_estimated_conversion"] = beats
            stage2["excess_vs_zsp_cad"] = benchmark.get("excess_vs_zsp_cad")
            stage2["economic_verdict"] = "pass" if beats else "fail"
    else:
        stage2["economic_verdict"] = "benchmark_unavailable"

    return {
        "status": "ok",
        "generated_at_utc": now.isoformat(),
        "state_dir": str(state_dir),
        "baseline": metadata,
        "schedule": schedule,
        "stage1": stage1,
        "stage2": stage2,
        "roundtrips": {
            "stage1_summary": roundtrips_stage1["summary"],
            "all_summary": roundtrips_all["summary"],
            "open_positions": roundtrips_all.get("open_positions") or [],
        },
        "signal_quality": signals,
        "stage1_signal_quality": signals_stage1,
        "whole_share_efficiency": {
            "allocation_targets": target_efficiency,
            "zero_quantity_buy_signal_count": signals["zero_quantity_buy_signal_count"],
            "allocation_target_error_count": len(target_errors),
            "allocation_target_errors": target_errors[:25],
        },
        "valuation": valuation,
        "valuation_measurement_methodology": {
            "raw_rows": "append_only_not_rewritten",
            "current_snapshot_method": "end-of-cycle timestamp; confirmed minute-oracle marks preferred with hourly/saved-mark fallback",
            "benchmark_endpoint_method": "when exact independent Yahoo raw closes are complete, the benchmark comparison revalues audit-reconstructed positions at session close and uses worker snapshots only as fallback/path evidence",
            "pre_97bb73a_rows": "may be backdated to worker-cycle start and may use hourly decision-price marks",
            "delay_limitation": "Paper minute-oracle marks can still be delayed; they are validated measurement marks, not exact real-time closing prices",
        },
        "negative_edge_diagnostics": negative_edge,
        "benchmark": benchmark,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build consolidated item-7 baseline validation status report")
    parser.add_argument("state_dir", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--no-fetch", action="store_true", help="Do not download benchmark market data")
    args = parser.parse_args(argv)
    report = build_baseline_status_report(args.state_dir, fetch_benchmark=not args.no_fetch)
    payload = json.dumps(report, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(args.out, payload)
    stage1 = report.get("stage1", {})
    stage2 = report.get("stage2", {})
    print(
        "stage1={s1} ({s1done}/{s1total}) stage2={s2} ({s2done}/{s2total})".format(
            s1=stage1.get("status"),
            s1done=stage1.get("completed_sessions"),
            s1total=stage1.get("total_sessions"),
            s2=stage2.get("status"),
            s2done=stage2.get("completed_sessions"),
            s2total=stage2.get("total_sessions"),
        )
    )
    if args.out:
        print(f"wrote {args.out}")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
