import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.research.strategy_matrix import StrategyVariant, SymbolBars, load_symbol_settings, resolve_strategy_variants
from app.research.strategy_study import (
    StudyWindow,
    load_symbol_bars_snapshot_dir,
    parse_study_window,
    run_strategy_matrix_study,
    summarize_variant_performance,
    write_strategy_study_outputs,
)

ET = ZoneInfo("America/New_York")


def _bars_fixture() -> SymbolBars:
    # Flat decision bars keep the fixture trade-free; the aggregation contract,
    # not order behavior, is what this module-level test is exercising.
    times = [datetime(2027, 1, 4, hour, 30, tzinfo=ET) for hour in range(9, 14)]
    return SymbolBars(
        times,
        [100.0] * len(times),
        [100.0] * 20,
        highs=[101.0] * len(times),
        lows=[99.0] * len(times),
    )


def test_parse_study_window_validates_label_dates_and_order():
    window = parse_study_window("q1:2027-01-01:2027-03-31")
    assert window == StudyWindow("q1", date(2027, 1, 1), date(2027, 3, 31))
    with pytest.raises(ValueError, match="label:YYYY-MM-DD"):
        parse_study_window("2027-01-01:2027-03-31")
    with pytest.raises(ValueError, match="invalid window dates"):
        parse_study_window("bad:not-a-date:2027-03-31")
    with pytest.raises(ValueError, match="end precedes start"):
        parse_study_window("bad:2027-04-01:2027-03-31")
    with pytest.raises(ValueError, match="window label"):
        parse_study_window("../escape:2027-01-01:2027-03-31")


def test_resolve_strategy_variants_supports_default_selection():
    variants = resolve_strategy_variants(variant_names="uniform_1_2,uniform_3_5_confirm2")
    assert [variant.name for variant in variants] == ["uniform_1_2", "uniform_3_5_confirm2"]
    with pytest.raises(ValueError, match="no variants selected"):
        resolve_strategy_variants(variant_names="not_a_variant")


def test_multi_window_study_runs_loader_per_window_and_summarizes():
    calls = []

    def loader(symbol, *, start, end):
        calls.append((symbol, start, end))
        return _bars_fixture()

    windows = [
        StudyWindow("first", date(2027, 1, 4), date(2027, 1, 8)),
        StudyWindow("second", date(2027, 1, 11), date(2027, 1, 15)),
    ]
    study = run_strategy_matrix_study(
        windows=windows,
        symbols=["AAA"],
        variants=[StrategyVariant("hold", 0.03, 0.05, entry_confirmations=2)],
        symbol_settings={},
        budget_usd=1_000,
        bars_loader=loader,
    )
    assert calls == [
        ("AAA", windows[0].start, windows[0].end),
        ("AAA", windows[1].start, windows[1].end),
    ]
    assert len(study["reports"]) == 2
    assert all("corporate_action_model" in report for report in study["reports"])
    assert [report["window"]["label"] for report in study["reports"]] == ["first", "second"]
    assert len(study["summary"]) == 2
    assert len(study["variant_summary"]) == 1
    assert study["variant_summary"][0]["window_count"] == 2
    row = study["summary"][0]
    assert row["window"] == "first"
    assert row["variant"] == "hold"
    for key in (
        "portfolio_return", "mean_edge_vs_own_buyhold", "rapid_whipsaw_loss_count",
        "large_cycle_loss_count", "mean_max_drawdown", "portfolio_max_drawdown",
        "portfolio_bh_max_drawdown", "recursive_next_open_portfolio_return",
        "mean_recursive_next_open_return", "mean_recursive_next_open_edge",
        "recursive_next_open_round_trips", "recursive_next_open_unfilled_order_count",
    ):
        assert key in row
    assert row["recursive_next_open_portfolio_return"] is None
    assert row["mean_recursive_next_open_return"] is None


def test_variant_summary_aggregates_robustness_across_windows():
    rows = [
        {
            "variant": "x", "portfolio_return": 0.10, "mean_edge_vs_own_buyhold": -0.01,
            "round_trips": 2, "orders": 4, "rapid_whipsaw_loss_count": 0,
            "recursive_next_open_portfolio_return": 0.08,
            "mean_recursive_next_open_return": 0.07,
            "mean_recursive_next_open_edge": -0.02,
            "mean_recursive_next_open_return_delta": -0.01,
            "mean_recursive_next_open_edge_delta": -0.01,
            "recursive_next_open_round_trips": 3,
            "recursive_next_open_orders": 6,
            "recursive_next_open_unfilled_order_count": 1,
            "large_cycle_loss_count": 1, "mean_time_in_market_pct": 50,
            "mean_max_drawdown": 0.10, "portfolio_max_drawdown": 0.12,
            "buyhold_return": 0.12, "portfolio_bh_max_drawdown": 0.15,
        },
        {
            "variant": "x", "portfolio_return": -0.04, "mean_edge_vs_own_buyhold": -0.03,
            "round_trips": 3, "orders": 6, "rapid_whipsaw_loss_count": 1,
            "recursive_next_open_portfolio_return": -0.05,
            "mean_recursive_next_open_return": -0.06,
            "mean_recursive_next_open_edge": -0.04,
            "mean_recursive_next_open_return_delta": -0.02,
            "mean_recursive_next_open_edge_delta": -0.01,
            "recursive_next_open_round_trips": 4,
            "recursive_next_open_orders": 8,
            "recursive_next_open_unfilled_order_count": 2,
            "large_cycle_loss_count": 2, "mean_time_in_market_pct": 60,
            "mean_max_drawdown": 0.12, "portfolio_max_drawdown": 0.20,
            "buyhold_return": 0.02, "portfolio_bh_max_drawdown": 0.18,
        },
    ]
    aggregate = summarize_variant_performance(rows)
    row = aggregate[0]
    assert row["variant"] == "x"
    assert row["window_count"] == 2
    assert row["positive_window_count"] == 1
    assert row["mean_portfolio_return"] == pytest.approx(0.03)
    assert row["worst_portfolio_return"] == -0.04
    assert row["best_portfolio_return"] == 0.10
    assert row["mean_edge_vs_own_buyhold"] == pytest.approx(-0.02)
    assert row["total_round_trips"] == 5.0
    assert row["total_orders"] == 10.0
    assert row["total_rapid_whipsaw_losses"] == 1.0
    assert row["total_large_cycle_losses"] == 3.0
    assert row["total_dividends_received"] == 0.0
    assert row["total_bh_dividends_received"] == 0.0
    assert row["total_next_open_net_market_cost"] == 0.0
    assert row["mean_recursive_next_open_portfolio_return"] == pytest.approx(0.015)
    assert row["mean_recursive_next_open_return"] == pytest.approx(0.005)
    assert row["mean_recursive_next_open_edge"] == pytest.approx(-0.03)
    assert row["mean_recursive_next_open_return_delta"] == pytest.approx(-0.015)
    assert row["mean_recursive_next_open_edge_delta"] == pytest.approx(-0.01)
    assert row["total_recursive_next_open_round_trips"] == 7.0
    assert row["total_recursive_next_open_orders"] == 14.0
    assert row["total_recursive_next_open_unfilled_orders"] == 3.0
    assert row["mean_time_in_market_pct"] == 55.0
    assert row["mean_max_drawdown"] == pytest.approx(0.11)
    assert row["mean_portfolio_max_drawdown"] == pytest.approx(0.16)
    assert row["worst_portfolio_max_drawdown"] == 0.20
    assert row["mean_buyhold_return"] == pytest.approx(0.07)
    assert row["mean_portfolio_bh_max_drawdown"] == pytest.approx(0.165)
    assert row["worst_portfolio_bh_max_drawdown"] == 0.18


def test_write_strategy_study_outputs_writes_window_and_summary_files(tmp_path):
    study = run_strategy_matrix_study(
        windows=[StudyWindow("sample", date(2027, 1, 4), date(2027, 1, 8))],
        symbols=["AAA"],
        variants=[StrategyVariant("hold", 0.03, 0.05, entry_confirmations=2)],
        symbol_settings={},
        budget_usd=1_000,
        bars_loader=lambda symbol, *, start, end: _bars_fixture(),
    )
    write_strategy_study_outputs(study, outdir=tmp_path)
    assert json.loads((tmp_path / "sample.json").read_text())["window"]["label"] == "sample"
    assert (tmp_path / "sample.csv").exists()
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert len(summary) == 1
    assert summary[0]["window"] == "sample"
    assert "window,window_start" in (tmp_path / "summary.csv").read_text().splitlines()[0]
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["summary_rows"] == 1
    assert manifest["variant_summary_rows"] == 1
    assert manifest["reports"] == [{"label": "sample", "json": "sample.json", "csv": "sample.csv"}]
    assert json.loads((tmp_path / "variant_summary.json").read_text())[0]["variant"] == "hold"
    assert "variant,window_count" in (tmp_path / "variant_summary.csv").read_text().splitlines()[0]
    input_path = tmp_path / "inputs" / "sample_AAA.json"
    input_payload = input_path.read_text()
    snapshot = json.loads(input_payload)
    assert snapshot["schema"] == "strategy-study-symbol-bars/v1"
    assert snapshot["symbol"] == "AAA"
    assert snapshot["window"]["label"] == "sample"
    assert snapshot["evaluation_bar_count"] == 5
    assert snapshot["seed_close_count"] == 20
    assert len(snapshot["decision_timestamps"]) == 5
    assert snapshot["closes"] == [100.0] * 5
    assert snapshot["opens"] is None
    assert snapshot["highs"] == [101.0] * 5
    assert snapshot["lows"] == [99.0] * 5
    assert snapshot["bar_alignment"] == "yahoo_hourly"
    assert snapshot["live_alignment_incomplete_bar_count"] == 0
    assert snapshot["live_alignment_missing_component_count"] == 0
    assert snapshot["live_alignment_unexpected_component_count"] == 0
    assert snapshot["estimated_shortened_session_dates"] == []
    assert snapshot["skipped_shortened_session_dates"] == []
    assert manifest["input_snapshots"] == [{
        "window": "sample",
        "symbol": "AAA",
        "path": "inputs/sample_AAA.json",
        "sha256": hashlib.sha256(input_payload.encode("utf-8")).hexdigest(),
        "evaluation_bar_count": 5,
        "seed_close_count": 20,
    }]


def test_input_snapshots_roundtrip_and_replay_without_loader(tmp_path):
    window = StudyWindow("sample", date(2027, 1, 4), date(2027, 1, 8))

    def loader(symbol, *, start, end):
        return _bars_fixture()

    original = run_strategy_matrix_study(
        windows=[window],
        symbols=["AAA"],
        variants=[StrategyVariant("hold", 0.03, 0.05, entry_confirmations=2)],
        symbol_settings={},
        budget_usd=1_000,
        bars_loader=loader,
    )
    write_strategy_study_outputs(original, outdir=tmp_path)
    snapshots = load_symbol_bars_snapshot_dir(tmp_path / "inputs")
    assert list(snapshots) == [("sample", "AAA")]
    bars = snapshots[("sample", "AAA")]
    assert bars.closes == [100.0] * 5
    assert bars.seed_closes == [100.0] * 20
    assert len(bars.timestamps) == 5
    assert bars.highs == [101.0] * 5
    assert bars.lows == [99.0] * 5
    assert bars.bar_alignment == "yahoo_hourly"

    def forbidden_loader(symbol, *, start, end):
        raise AssertionError("snapshot replay must not download")

    replay = run_strategy_matrix_study(
        windows=[window],
        symbols=["AAA"],
        variants=[StrategyVariant("hold", 0.03, 0.05, entry_confirmations=2)],
        symbol_settings={},
        budget_usd=1_000,
        bars_loader=forbidden_loader,
        input_snapshots_by_key=snapshots,
    )
    assert replay["reports"][0]["variants"][0]["portfolio_return"] == pytest.approx(
        original["reports"][0]["variants"][0]["portfolio_return"]
    )


def test_input_snapshots_preserve_ibkr_alignment_metadata(tmp_path):
    window = StudyWindow("aligned", date(2027, 1, 4), date(2027, 1, 8))
    times = [datetime(2027, 1, 4, hour, 0, tzinfo=ET) for hour in range(10, 15)]
    aligned_bars = SymbolBars(
        times,
        [100.0] * len(times),
        [100.0] * 20,
        bar_alignment="ibkr_aligned",
        live_alignment_incomplete_bar_count=1,
        live_alignment_missing_component_count=2,
        live_alignment_unexpected_component_count=3,
    )
    study = run_strategy_matrix_study(
        windows=[window],
        symbols=["AAA"],
        variants=[StrategyVariant("hold", 0.03, 0.05)],
        symbol_settings={},
        budget_usd=1_000,
        bars_loader=lambda symbol, *, start, end: aligned_bars,
    )
    write_strategy_study_outputs(study, outdir=tmp_path)

    snapshots = load_symbol_bars_snapshot_dir(tmp_path / "inputs")

    loaded = snapshots[("aligned", "AAA")]
    assert loaded.bar_alignment == "ibkr_aligned"
    assert loaded.live_alignment_incomplete_bar_count == 1
    assert loaded.live_alignment_missing_component_count == 2
    assert loaded.live_alignment_unexpected_component_count == 3


def test_committed_item7_research_spec_and_settings_are_loadable():
    root = Path(__file__).resolve().parents[1]
    variants = resolve_strategy_variants(
        variant_spec=root / "research" / "item7_variants.json",
        variant_names="current_symbol_settings,uniform_1_2",
    )
    names = {variant.name for variant in variants}
    assert "current_symbol_settings" in names
    assert "uniform_1_2" in names
    for expected in ("b3_s5_c2", "b3_s5_c2_hard2p25", "b3_s4_c2", "b3_s5_c2_hard2_cd2"):
        assert expected in names
    settings = load_symbol_settings(root / "research" / "item7_current_config.json", ["SN", "CRWD", "FTNT", "ACN", "PANW"])
    assert settings["SN"] == {"buy_rise": 0.01, "sell_drop": 0.015}
    assert settings["PANW"] == {"buy_rise": 0.01, "sell_drop": 0.05}
