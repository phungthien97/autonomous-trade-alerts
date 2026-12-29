from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.picker.bars import FixtureBarProvider
from app.picker.manual_simulation import (
    CombinedPortfolioResult,
    ManualSimulationReport,
    ManualSymbolBars,
    persist_manual_simulation,
    run_manual_simulation,
    simulate_manual_portfolio,
)
from app.picker.rank_symbol import SymbolRankResult
from app.paths import PickerPaths

ET = ZoneInfo("America/New_York")


def _bars(symbol, prices, *, start_day=1):
    stamps = tuple(datetime(2026, 10, start_day + i, 10, 30, tzinfo=ET) for i in range(len(prices)))
    return ManualSymbolBars(
        symbol=symbol,
        optimize_closes=(100.0, 101.0),
        score_timestamps=stamps,
        score_closes=tuple(prices),
        optimize_seed=(100.0,) * 20,
        score_seed=(100.0,) * 20,
    )


def test_combined_simulator_resolves_same_hour_extra_share_by_priority():
    bars = {"FIRST": _bars("FIRST", [102]), "SECOND": _bars("SECOND", [102])}
    result = simulate_manual_portfolio(
        symbols=["FIRST", "SECOND"], bars=bars,
        settings={"FIRST": (.01, .10), "SECOND": (.01, .10)}, budget_usd=1000,
    )
    buys = [order for order in result.orders if order["side"] == "BUY"]
    extras = [order["symbol"] for order in buys if order["bucket"] == "extra"]
    assert extras == ["FIRST"]
    assert result.base_shares == {"FIRST": 4, "SECOND": 4}
    assert result.extra_shares == {"FIRST": 1, "SECOND": 0}
    assert result.final_cash_usd <= result.budget_usd


def test_combined_simulator_attributes_sell_proceeds_and_caps_gains():
    bars = {
        "FIRST": _bars("FIRST", [102, 200, 180]),
        "SECOND": _bars("SECOND", [102, 102, 102]),
    }
    result = simulate_manual_portfolio(
        symbols=["FIRST", "SECOND"], bars=bars,
        settings={"FIRST": (.01, .10), "SECOND": (.01, .10)}, budget_usd=1000,
    )
    sells = [order for order in result.orders if order["side"] == "SELL"]
    assert sells[0]["symbol"] == "FIRST"
    assert sells[0]["quantity"] == 5
    assert sells[0]["base_cost_basis_removed"] > sells[0]["extra_cost_basis_removed"]
    assert result.parked_profit_usd > 0
    assert result.final_cash_usd <= result.budget_usd
    assert result.base_shares["FIRST"] == 0
    assert result.base_shares["SECOND"] == 4


def test_losses_reduce_combined_portfolio_cash_without_borrowing():
    bars = {
        "FIRST": _bars("FIRST", [102, 90, 90]),
        "SECOND": _bars("SECOND", [102, 102, 102]),
    }
    result = simulate_manual_portfolio(
        symbols=["FIRST", "SECOND"], bars=bars,
        settings={"FIRST": (.01, .10), "SECOND": (.01, .10)}, budget_usd=1000,
    )
    assert result.final_cash_usd + sum(result.base_shares.values()) * 102 < 1000
    assert result.base_cash_usd["FIRST"] > 0
    assert result.return_pct < 0


def test_manual_symbols_optimize_separately_on_equal_base_budget(monkeypatch):
    import app.picker.manual_simulation as module

    start = date(2026, 7, 1)
    rows = {}
    for symbol, base in (("LOW", 30.0), ("HIGH", 100.0)):
        series = []
        px = base
        for i in range(105):
            day = start + timedelta(days=i)
            if day.weekday() >= 5:
                continue
            px *= 1.0005
            for hour in range(10, 17):
                series.append((datetime(day.year, day.month, day.day, hour, 30, tzinfo=ET), px))
        rows[symbol] = series
    provider = FixtureBarProvider(rows)
    budgets = []

    def fake_rank(opt, score, initial_cash, **kwargs):
        budgets.append(initial_cash)
        rise = .02 if opt[0] < 50 else .03
        return SymbolRankResult(
            skipped=False, buy_rise=rise, sell_drop=.04, strategy_return=.01,
            bh_return=.01, orders=[], fees_paid=0, slippage_paid=0,
        )

    monkeypatch.setattr(module, "rank_one_symbol", fake_rank)
    report = run_manual_simulation(
        ["LOW", "HIGH"], provider=provider, budget_usd=1000,
        as_of=date(2026, 10, 11),
    )
    assert report.ready
    assert budgets == [500, 500]
    assert [row["buy_rise"] for row in report.per_symbol] == [.02, .03]
    assert report.combined is not None


def test_persist_manual_simulation_only_writes_complete_settings(tmp_path):
    import json

    paths = PickerPaths(tmp_path, "A1")
    paths.state_dir.mkdir(parents=True)
    manual = paths.state_dir / "manual_list.json"
    manual.write_text('{"symbols":[{"symbol":"A","buy_rise":0.02}],"simulation_status":"pending"}', encoding="utf-8")
    failed = ManualSimulationReport(False, "data_incomplete", ("A",), "o", "s", 1000)
    persist_manual_simulation(paths, failed)
    assert json.loads(manual.read_text(encoding="utf-8"))["symbols"][0]["buy_rise"] == .02
    assert json.loads(manual.read_text(encoding="utf-8"))["simulation_status"] == "data_incomplete"


def test_persist_complete_manual_simulation_saves_settings_with_account_list(tmp_path):
    import json

    paths = PickerPaths(tmp_path, "A1")
    paths.state_dir.mkdir(parents=True)
    manual = paths.state_dir / "manual_list.json"
    manual.write_text(
        '{"symbols":[{"symbol":"A","priority":1}],"simulation_status":"pending"}',
        encoding="utf-8",
    )
    combined = CombinedPortfolioResult(
        1000, 1010, .01, 1000, 1000, {"A": 0}, {"A": 0}, {"A": 0},
        0, 0, 0, (), (),
    )
    report = ManualSimulationReport(
        True, "ready", (), "opt", "score", 1000,
        per_symbol=({"symbol": "A", "buy_rise": .025, "sell_drop": .04},),
        combined=combined,
    )
    persist_manual_simulation(paths, report)
    saved = json.loads(manual.read_text(encoding="utf-8"))
    assert saved["symbols"][0]["buy_rise"] == .025
    assert saved["symbols"][0]["sell_drop"] == .04
    assert saved["simulation_status"] == "ready"
    assert (paths.state_dir / "manual_simulation.json").exists()


def test_successful_simulation_replaces_temporary_settings(tmp_path):
    import json

    paths = PickerPaths(tmp_path, "A1")
    paths.state_dir.mkdir(parents=True)
    manual = paths.state_dir / "manual_list.json"
    manual.write_text(
        '{"symbols":[{"symbol":"A","buy_rise":0.02,"sell_drop":0.04,'
        '"settings_source":"temporary"}],"simulation_status":"temporary_ready"}',
        encoding="utf-8",
    )
    report = ManualSimulationReport(
        True, "ready", (), "opt", "score", 1000,
        per_symbol=({"symbol": "A", "buy_rise": .035, "sell_drop": .055},),
    )

    persist_manual_simulation(paths, report)

    row = json.loads(manual.read_text(encoding="utf-8"))["symbols"][0]
    assert row["buy_rise"] == .035
    assert row["sell_drop"] == .055
    assert row["settings_source"] == "simulation"
    saved_report = json.loads((paths.state_dir / "manual_simulation.json").read_text(encoding="utf-8"))
    assert saved_report["previous_settings"]["A"] == {"buy_rise": .02, "sell_drop": .04}


def test_confirmed_manual_simulation_can_queue_for_next_rth(tmp_path):
    import json
    from datetime import timezone
    from app.picker.pending import load_pending

    paths = PickerPaths(tmp_path, "A1")
    paths.state_dir.mkdir(parents=True)
    (paths.state_dir / "manual_list.json").write_text(
        '{"effective_budget_usd":1000,"symbols":[{"symbol":"A","priority":1}]}'
    )
    combined = CombinedPortfolioResult(
        1000, 1000, 0, 1000, 1000, {"A": 0}, {"A": 0}, {"A": 0}, 0, 0, 0, (), (),
    )
    report = ManualSimulationReport(
        True, "ready", (), "opt", "score", 1000,
        per_symbol=({"symbol": "A", "buy_rise": .02, "sell_drop": .04},),
        combined=combined, as_of="2026-12-07T10:00:00-05:00",
    )
    apply_after = datetime(2026, 12, 7, 10, 0, tzinfo=ET)

    persist_manual_simulation(paths, report, queue_pending=True, apply_after=apply_after)

    pending = load_pending(paths.pending_selection_path)
    assert pending is not None
    assert pending.apply_after == apply_after.astimezone(timezone.utc).isoformat()
