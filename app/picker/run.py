"""Weekend ranking orchestration."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from app.paths import PickerPaths
from app.picker.bars import HourlyBarProvider, fetch_universe_monthly_bars
from app.picker.notify import (
    build_failure_email_body,
    build_success_email_body,
    build_success_email_subject,
    send_picker_email,
)
from app.picker.pending import PendingSelection, PendingSymbol, save_pending
from app.picker.rank import SelectedSymbol
from app.picker.rank_symbol import rank_one_symbol
from app.picker.six_month import SixMonthCandidate, rank_six_month_candidate, select_six_month
from app.picker.sp500 import Sp500Constituent
from app.picker.windows import six_month_ranking_windows

ET = ZoneInfo("America/New_York")


def _edge_policy_metadata() -> dict[str, str | bool]:
    return {
        "selection_gate": False,
        "role": "diagnostic_only",
        "interpretation": "latest-month after-fee strategy return minus same-symbol buy-and-hold return",
        "note": "Negative edge warns that active trading lagged passive exposure; it does not qualify or disqualify a candidate.",
    }


@dataclass(frozen=True)
class RankingRunResult:
    ok: bool
    aborted: bool
    dry_run: bool
    run_id: str
    selected: list[SelectedSymbol]
    report_path: str | None
    email_subject: str
    email_body: str
    pending_written: bool


def _as_of_date(as_of: date | datetime) -> date:
    if isinstance(as_of, datetime):
        if as_of.tzinfo is None:
            raise ValueError("as_of datetime must be timezone-aware")
        return as_of.astimezone(ET).date()
    return as_of


def next_monday_rth_open_utc(as_of: date | datetime) -> datetime:
    """First Monday 09:30 America/New_York at or after as_of's calendar week."""
    d = _as_of_date(as_of)
    # weekday: Mon=0 ... Sun=6
    days_ahead = (0 - d.weekday()) % 7
    monday = d + timedelta(days=days_ahead)
    if days_ahead == 0 and isinstance(as_of, datetime):
        # If already Monday after open, still use this Monday (apply_after gate uses >=).
        pass
    local = datetime(monday.year, monday.month, monday.day, 9, 30, tzinfo=ET)
    return local.astimezone(timezone.utc)


def _write_report(picker_paths: PickerPaths, run_id: str, payload: dict) -> str:
    runs = picker_paths.ranking_runs_dir
    runs.mkdir(parents=True, exist_ok=True)
    path = runs / f"{run_id}.json"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)
    return str(path)


def _load_market_caps(symbols: Sequence[str]) -> Mapping[str, float]:
    """Load caps only for tied candidates; missing quotes use alphabetical fallback."""
    import yfinance as yf

    caps: dict[str, float] = {}
    for symbol in symbols:
        try:
            value = yf.Ticker(symbol).fast_info.get("market_cap")
            if value is not None and float(value) > 0:
                caps[symbol] = float(value)
        except Exception:
            continue
    return caps


def _enrich_selected(
    selected: Sequence[SelectedSymbol],
    profiles: Mapping[str, Sp500Constituent] | None,
) -> list[dict]:
    rows: list[dict] = []
    for s in selected:
        row = asdict(s)
        info = profiles.get(s.symbol) if profiles else None
        if info is not None:
            row["name"] = info.name
            row["sector"] = info.sector
        else:
            row["name"] = ""
            row["sector"] = ""
        rows.append(row)
    return rows


def run_ranking(
    as_of: date | datetime,
    sp500_loader: Callable[[], list[str]],
    bar_provider: HourlyBarProvider,
    picker_paths: PickerPaths,
    active_symbols: Sequence[str] | None = None,
    *,
    send_email: bool = False,
    dry_run: bool = False,
    initial_cash: float = 1000.0,
    book_cash: float | None = None,
    profiles: Mapping[str, Sp500Constituent] | None = None,
    market_cap_loader: Callable[[Sequence[str]], Mapping[str, float]] | None = _load_market_caps,
    queue_pending: bool = True,
) -> RankingRunResult:
    """Score S&P names and write pending selection (unless dry_run / abort).

    Candidate tests always use one fifth of the effective USD deployment budget.
    ``book_cash`` defaults to ``initial_cash`` and controls that effective budget.
    """
    as_of_d = _as_of_date(as_of)
    from app.fees.calibration import calibrate_weekly_slippage
    from app.paths import ROOT
    slippage_calibration = (
        calibrate_weekly_slippage(picker_paths.project_root or ROOT, now=datetime.now(timezone.utc))
        if not dry_run else None
    )
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    active = list(active_symbols or [])
    windows = six_month_ranking_windows(as_of_d)
    apply_after = next_monday_rth_open_utc(as_of_d)
    window_labels = [
        {
            "month": w.month,
            "optimize": f"{w.optimize.start.isoformat()}..{w.optimize.end.isoformat()}",
            "score": f"{w.score.start.isoformat()}..{w.score.end.isoformat()}",
        }
        for w in windows
    ]

    symbols = list(sp500_loader())
    fetched = fetch_universe_monthly_bars(symbols, bar_provider, windows)

    if fetched.abort:
        body = build_failure_email_body(
            run_id=run_id,
            as_of=as_of_d.isoformat(),
            skipped=fetched.skipped,
            failure_pct=fetched.failure_pct,
            total_symbols=len(symbols),
        )
        subject = "[PICKER] ABORT — IBKR fetch >30% failed (kept previous list)"
        report = {
            "run_id": run_id,
            "as_of": as_of_d.isoformat(),
            "aborted": True,
            "dry_run": dry_run,
            "failure_pct": fetched.failure_pct,
            "edge_policy": _edge_policy_metadata(),
            "skipped": [{"symbol": s, "reason": r} for s, r in fetched.skipped],
            "selected": [],
        }
        report_path = _write_report(picker_paths, run_id, report)
        if send_email:
            send_picker_email(subject, body)
        return RankingRunResult(
            ok=False,
            aborted=True,
            dry_run=dry_run,
            run_id=run_id,
            selected=[],
            report_path=report_path,
            email_subject=subject,
            email_body=body,
            pending_written=False,
        )

    effective_budget = float(book_cash) if book_cash is not None else float(initial_cash)
    candidate_budget = effective_budget / 5.0
    ranked_rows: list[dict] = []
    last_prices: dict[str, float] = {}
    candidates: list[SixMonthCandidate] = []
    for symbol, monthly in fetched.ok.items():
        result = rank_six_month_candidate(
            symbol,
            monthly,
            candidate_budget=candidate_budget,
            latest_price=monthly[-1].score_closes[-1],
        )
        candidates.append(result)
        ranked_rows.append(result.as_dict())
        score = list(monthly[-1].score_closes or [])
        if score:
            try:
                last_prices[symbol] = float(score[-1])
            except (TypeError, ValueError):
                pass

    market_caps: Mapping[str, float] = {}
    eligible = [c for c in candidates if not c.skipped]
    # Market cap is only relevant for exact return/count ties. Fetch it lazily
    # and allow alphabetical fallback if the source is unavailable.
    if market_cap_loader is not None:
        cap_ties: dict[tuple[float | None, int], list[str]] = {}
        for c in eligible:
            cap_ties.setdefault((c.compounded_return, c.profitable_months), []).append(c.symbol)
        tied = [name for names in cap_ties.values() if len(names) > 1 for name in names]
        if tied:
            try:
                market_caps = market_cap_loader(tied)
            except Exception:
                market_caps = {}
    selected_allocations = select_six_month(
        candidates,
        market_caps=market_caps,
        prices=last_prices,
        total_cash=effective_budget,
        max_n=5,
    )
    fallback_result: dict | None = None
    fallback_failed = False
    if not selected_allocations:
        voo_data = fetch_universe_monthly_bars(["VOO"], bar_provider, windows)
        if not voo_data.abort and "VOO" in voo_data.ok:
            latest = voo_data.ok["VOO"][-1]
            voo_rank = rank_one_symbol(
                latest.opt_closes,
                latest.score_closes,
                initial_cash=effective_budget,
                opt_seed_closes=latest.opt_seed_closes,
                score_seed_closes=latest.score_seed_closes,
            )
            from app.picker.six_month import can_buy_one_share_after_costs

            if (
                not voo_rank.skipped
                and can_buy_one_share_after_costs(latest.score_closes[-1], effective_budget)
            ):
                allocation = select_six_month(
                    [SixMonthCandidate(
                        symbol="VOO", skipped=False,
                        compounded_return=float(voo_rank.strategy_return or 0.0),
                        latest_return=float(voo_rank.strategy_return or 0.0),
                        latest_bh_return=float(voo_rank.bh_return or 0.0),
                        buy_rise=float(voo_rank.buy_rise or 0.0),
                        sell_drop=float(voo_rank.sell_drop or 0.0),
                        profitable_months=int(float(voo_rank.strategy_return or 0.0) > 0),
                        monthly_results=(voo_rank.as_dict(),),
                    )],
                    prices={"VOO": float(latest.score_closes[-1])},
                    total_cash=effective_budget,
                    max_n=1,
                )
                selected_allocations = allocation
                fallback_result = {
                    "symbol": "VOO",
                    "reason": "no_ordinary_candidate_qualified",
                    "settings_method": "latest_month_one_week_optimization",
                    "buy_rise": voo_rank.buy_rise,
                    "sell_drop": voo_rank.sell_drop,
                    "strategy_return": voo_rank.strategy_return,
                    "bh_return": voo_rank.bh_return,
                    "orders": voo_rank.orders,
                    "fees_paid": voo_rank.fees_paid,
                    "slippage_paid": voo_rank.slippage_paid,
                    "reasons": voo_rank.reasons,
                }
            else:
                fallback_failed = True
                fallback_result = {"symbol": "VOO", "skipped": True,
                                   "reason": voo_rank.reason or "unusable_settings_or_budget"}
        else:
            fallback_failed = True
            fallback_result = {
                "symbol": "VOO", "skipped": True,
                "reason": (voo_data.skipped[0][1] if voo_data.skipped else "unusable_data"),
            }
    selected = [
        SelectedSymbol(
            symbol=c.symbol,
            edge=(c.latest_return or 0.0) - (c.latest_bh_return or 0.0),
            strategy_return=float(c.latest_return or 0.0),
            buy_rise=float(c.buy_rise or 0.0),
            sell_drop=float(c.sell_drop or 0.0),
            bh_return=c.latest_bh_return,
            allocated_cash=allocated,
            last_price=price,
            shares_budget=shares,
            compounded_return=c.compounded_return,
            profitable_months=c.profitable_months,
            fallback=c.symbol == "VOO" and fallback_result is not None,
        )
        for c, allocated, price, shares in selected_allocations
    ]
    selected_rows = _enrich_selected(selected, profiles)
    for row in ranked_rows:
        row["market_cap"] = market_caps.get(row["symbol"])
    selected_rank_rows = []
    for index, row in enumerate(selected_rows, start=1):
        row["priority"] = index
        selected_rank_rows.append(row)
    if fallback_result is not None:
        ranked_rows.append({"symbol": "VOO", **fallback_result})

    if fallback_failed:
        subject = "[PICKER] VOO fallback unavailable — previous list kept"
        body = (
            f"No S&P 500 candidates passed this week's rules. VOO fallback was unavailable: "
            f"{fallback_result.get('reason') if fallback_result else 'unknown'}.\n"
            "The existing automatic configuration and pending changes were left untouched.\n"
        )
        report = {
            "run_id": run_id, "as_of": as_of_d.isoformat(), "aborted": False,
            "fallback_failed": True, "fallback": fallback_result,
            "months": window_labels, "candidate_budget": candidate_budget,
            "failure_pct": fetched.failure_pct,
            "edge_policy": _edge_policy_metadata(),
            "skipped": [{"symbol": s, "reason": r} for s, r in fetched.skipped],
            "ranked": ranked_rows, "selected": [],
        }
        report_path = _write_report(picker_paths, run_id, report)
        if send_email:
            send_picker_email(subject, body)
        return RankingRunResult(
            ok=False, aborted=False, dry_run=dry_run, run_id=run_id, selected=[],
            report_path=report_path, email_subject=subject, email_body=body,
            pending_written=False,
        )
    body = build_success_email_body(
        run_id=run_id,
        as_of=as_of_d.isoformat(),
        opt_window=window_labels[0]["optimize"],
        score_window=f"{window_labels[0]['score']} ... {window_labels[-1]['score']}",
        selected=selected,
        active_symbols=active,
        skipped=fetched.skipped,
        failure_pct=fetched.failure_pct,
        apply_after=apply_after.isoformat(),
        dry_run=dry_run,
        review_only=not queue_pending,
        profiles=profiles,
    )
    subject = build_success_email_subject(
        selected, dry_run=dry_run, review_only=not queue_pending
    )
    report = {
        "run_id": run_id,
        "as_of": as_of_d.isoformat(),
        "aborted": False,
        "dry_run": dry_run,
        "months": window_labels,
        "candidate_budget": candidate_budget,
        "score_rule": "six monthly after-fee returns; selected settings from newest month",
        "edge_policy": _edge_policy_metadata(),
        "slippage_calibration": slippage_calibration,
        "fallback": fallback_result,
        "review_only": not queue_pending,
        "apply_after": apply_after.isoformat(),
        "failure_pct": fetched.failure_pct,
        "skipped": [{"symbol": s, "reason": r} for s, r in fetched.skipped],
        "ranked": ranked_rows,
        "selected": selected_rank_rows,
    }
    report_path = _write_report(picker_paths, run_id, report)

    pending_written = False
    if not dry_run and queue_pending:
        pending = PendingSelection(
            run_id=run_id,
            computed_at=datetime.now(timezone.utc).isoformat(),
            apply_after=apply_after.isoformat(),
            symbols=[
                PendingSymbol(
                    symbol=s.symbol,
                    buy_rise=s.buy_rise,
                    sell_drop=s.sell_drop,
                    edge=s.edge,
                    strategy_return=s.strategy_return,
                    bh_return=s.bh_return,
                    name=str(row.get("name") or ""),
                    sector=str(row.get("sector") or ""),
                    allocated_cash=s.allocated_cash,
                    last_price=s.last_price,
                    shares_budget=s.shares_budget,
                )
                for s, row in zip(selected, selected_rows, strict=True)
            ],
            status="pending",
            notes="weekend ranking",
        )
        save_pending(picker_paths.pending_selection_path, pending)
        pending_written = True

    if send_email:
        send_picker_email(subject, body)

    return RankingRunResult(
        ok=True,
        aborted=False,
        dry_run=dry_run,
        run_id=run_id,
        selected=selected,
        report_path=report_path,
        email_subject=subject,
        email_body=body,
        pending_written=pending_written,
    )
