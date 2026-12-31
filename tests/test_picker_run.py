from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import gzip
import json
from zoneinfo import ZoneInfo

from app.paths import PickerPaths
from app.picker.artifact_retention import detail_path_for
from app.picker.bars import FixtureBarProvider
from app.picker.pending import load_pending
from app.picker.run import run_ranking
from app.picker.rank_symbol import SymbolRankResult

ET = ZoneInfo("America/New_York")


def _dip_rally_series(start: date, days: int, base: float = 100.0):
    rows = []
    px = base
    for i in range(days):
        d = start + timedelta(days=i)
        if d.weekday() >= 5:
            continue
        if i < days // 2:
            px *= 0.985
        else:
            px *= 1.015
        for hour in range(10, 17):
            rows.append((datetime(d.year, d.month, d.day, hour, 30, tzinfo=ET), px))
    return rows


def test_run_ranking_writes_pending(tmp_path: Path, monkeypatch) -> None:
    picker = PickerPaths(project_root=tmp_path)
    start = date(2026, 2, 1)
    series = {
        "GOOD": _dip_rally_series(start, 250, 100.0),
        "MEH": _dip_rally_series(start, 250, 50.0),
    }
    provider = FixtureBarProvider(series=series)
    sent: list[tuple[str, str]] = []

    monkeypatch.setattr(
        "app.picker.run.send_picker_email",
        lambda subject, body: sent.append((subject, body)) or True,
    )

    result = run_ranking(
        as_of=date(2026, 10, 11),
        sp500_loader=lambda: ["GOOD", "MEH"],
        bar_provider=provider,
        picker_paths=picker,
        active_symbols=["OLD"],
        send_email=True,
        dry_run=False,
        market_cap_loader=lambda symbols: {s: 1.0 for s in symbols},
    )
    assert result.ok is True
    assert result.pending_written is True
    pending = load_pending(picker.pending_selection_path)
    assert pending is not None and pending.status == "pending"
    assert len(pending.symbols) >= 1
    assert "GOOD" in result.email_body or pending.symbols[0].symbol in result.email_body
    assert sent and "PICKER" in sent[0][0]
    report = json.loads(Path(result.report_path).read_text(encoding="utf-8"))
    assert report["ranked"]
    assert len(report["months"]) == 6
    assert report["candidate_budget"] == 200.0
    assert report["edge_policy"]["selection_gate"] is False
    assert report["edge_policy"]["role"] == "diagnostic_only"
    assert "monthly_returns" in report["ranked"][0]
    assert "fees_paid" in report["ranked"][0]["monthly_results"][-1]
    assert "slippage_paid" in report["ranked"][0]["monthly_results"][-1]
    assert "parked_profit" in report["ranked"][0]["monthly_results"][-1]
    assert "orders" not in report["ranked"][0]["monthly_results"][-1]
    assert "reasons" not in report["ranked"][0]["monthly_results"][-1]
    detail = json.loads(gzip.decompress(detail_path_for(Path(result.report_path)).read_bytes()).decode("utf-8"))
    assert "orders" in detail["ranked"][0]["monthly_results"][-1]
    assert "reasons" in detail["ranked"][0]["monthly_results"][-1]
    if pending.symbols:
        selected_row = next(row for row in report["ranked"] if row["symbol"] == pending.symbols[0].symbol)
        assert pending.symbols[0].buy_rise == selected_row["buy_rise"]


def test_weekly_rank_result_flows_into_live_active_list(tmp_path: Path) -> None:
    from app.live.config import LiveConfig, load_live_config, save_live_config
    from app.live.modes import TradingMode
    from app.paths import LivePaths
    from app.picker.active import load_active
    from app.picker.apply import apply_pending_selection

    picker = PickerPaths(project_root=tmp_path)
    live = LivePaths(project_root=tmp_path)
    live.state_dir.mkdir(parents=True)
    save_live_config(live.config_path, LiveConfig(
        mode=TradingMode.broker_paper, symbols=["OLD"], total_cash=1000,
        trading_budget_usd=1000,
    ))
    start = date(2026, 2, 1)
    provider = FixtureBarProvider(series={
        "GOOD": _dip_rally_series(start, 250, 100.0),
        "MEH": _dip_rally_series(start, 250, 50.0),
    })
    ranked = run_ranking(
        as_of=date(2026, 10, 11), sp500_loader=lambda: ["GOOD", "MEH"],
        bar_provider=provider, picker_paths=picker, active_symbols=["OLD"],
        market_cap_loader=lambda symbols: {symbol: 1 for symbol in symbols},
    )
    assert ranked.pending_written
    applied = apply_pending_selection(
        picker, live, datetime(2026, 10, 12, 13, 30, tzinfo=timezone.utc)
    )
    assert applied.applied
    active = load_active(picker.active_selection_path)
    config = load_live_config(live.config_path)
    assert active and active.symbols
    assert config.symbols == [row.symbol for row in active.symbols]
    assert config.symbols != ["OLD"]


def test_run_ranking_abort_keeps_pending(tmp_path: Path) -> None:
    picker = PickerPaths(project_root=tmp_path)
    start = date(2026, 2, 1)
    symbols = [f"S{i}" for i in range(10)]
    series = {s: _dip_rally_series(start, 250, 100 + i) for i, s in enumerate(symbols)}
    provider = FixtureBarProvider(series=series, fail_symbols=set(symbols[:4]))

    # Seed an existing pending that must remain.
    from app.picker.pending import PendingSelection, PendingSymbol, save_pending

    save_pending(
        picker.pending_selection_path,
        PendingSelection(
            run_id="keep",
            computed_at="t",
            apply_after="t2",
            symbols=[PendingSymbol("KEEP", 0.02, 0.03, 0.1, 0.2, 0.1)],
            status="pending",
        ),
    )

    result = run_ranking(
        as_of=date(2026, 10, 11),
        sp500_loader=lambda: symbols,
        bar_provider=provider,
        picker_paths=picker,
        active_symbols=["KEEP"],
        send_email=False,
        dry_run=False,
    )
    assert result.aborted is True
    assert result.pending_written is False
    pending = load_pending(picker.pending_selection_path)
    assert pending is not None and pending.symbols[0].symbol == "KEEP"
    assert "ABORT" in result.email_subject


def test_run_ranking_dry_run_skips_pending(tmp_path: Path) -> None:
    picker = PickerPaths(project_root=tmp_path)
    start = date(2026, 2, 1)
    provider = FixtureBarProvider(series={"AAPL": _dip_rally_series(start, 250)})
    result = run_ranking(
        as_of=date(2026, 10, 11),
        sp500_loader=lambda: ["AAPL"],
        bar_provider=provider,
        picker_paths=picker,
        dry_run=True,
        market_cap_loader=lambda symbols: {s: 1.0 for s in symbols},
    )
    assert result.ok is True
    assert result.pending_written is False
    assert load_pending(picker.pending_selection_path) is None
    assert "DRY RUN" in result.email_subject


def test_voo_fallback_uses_latest_month_settings_when_no_candidate_passes(tmp_path, monkeypatch):
    picker = PickerPaths(project_root=tmp_path)
    start = date(2026, 2, 1)
    provider = FixtureBarProvider(series={
        "AAPL": _dip_rally_series(start, 250),
        "VOO": _dip_rally_series(start, 250, 300),
    })
    monkeypatch.setattr(
        "app.picker.run.rank_six_month_candidate",
        lambda symbol, *a, **k: __import__("app.picker.six_month", fromlist=["SixMonthCandidate"]).SixMonthCandidate(
            symbol, True, "no_passing_months"
        ),
    )
    monkeypatch.setattr(
        "app.picker.run.rank_one_symbol",
        lambda *a, **k: SymbolRankResult(
            skipped=False, buy_rise=.02, sell_drop=.04, strategy_return=.05,
            bh_return=.03, orders=[], fees_paid=1, slippage_paid=2,
            reasons=[],
        ),
    )
    result = run_ranking(
        as_of=date(2026, 10, 11), sp500_loader=lambda: ["AAPL"],
        bar_provider=provider, picker_paths=picker, market_cap_loader=lambda _: {},
    )
    assert result.ok and result.pending_written
    assert [row.symbol for row in result.selected] == ["VOO"]
    assert result.selected[0].fallback
    report = json.loads(Path(result.report_path).read_text(encoding="utf-8"))
    assert report["fallback"]["settings_method"] == "latest_month_one_week_optimization"


def test_voo_fallback_failure_keeps_existing_pending(tmp_path, monkeypatch):
    picker = PickerPaths(project_root=tmp_path)
    start = date(2026, 2, 1)
    provider = FixtureBarProvider(series={"AAPL": _dip_rally_series(start, 250)})
    monkeypatch.setattr(
        "app.picker.run.rank_six_month_candidate",
        lambda symbol, *a, **k: __import__("app.picker.six_month", fromlist=["SixMonthCandidate"]).SixMonthCandidate(
            symbol, True, "no_passing_months"
        ),
    )
    from app.picker.pending import PendingSelection, PendingSymbol, save_pending
    save_pending(picker.pending_selection_path, PendingSelection(
        "keep", "then", "later", [PendingSymbol("KEEP", .02, .04, .1, .2)]
    ))
    result = run_ranking(
        as_of=date(2026, 10, 11), sp500_loader=lambda: ["AAPL"],
        bar_provider=provider, picker_paths=picker, market_cap_loader=lambda _: {},
    )
    assert not result.ok and not result.pending_written
    assert load_pending(picker.pending_selection_path).symbols[0].symbol == "KEEP"
