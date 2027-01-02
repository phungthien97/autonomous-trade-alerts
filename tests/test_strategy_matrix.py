from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from app.fees import ibkr_pro_fixed_us_stock_schedule
from app.picker.simulator import simulate_strategy
from app.research.strategy_matrix import (
    StrategyVariant,
    SymbolBars,
    _infer_hourly_bar_end_timestamps,
    estimate_next_open_execution_cost,
    run_strategy_matrix,
    simulate_controlled_strategy,
    load_yahoo_symbol_bars,
)

ET = ZoneInfo("America/New_York")


def ts(day, hour, minute=30):
    return datetime(2027, 1, day, hour, minute, tzinfo=ET)


def test_controlled_simulation_matches_picker_simulator_without_optional_controls():
    seed = [100.0] * 20
    prices = [99.0, 101.0, 102.0, 100.0, 97.0]
    times = [ts(4, 9), ts(4, 10), ts(4, 11), ts(4, 12), ts(4, 13)]
    baseline = simulate_strategy(
        prices,
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
    )
    controlled = simulate_controlled_strategy(
        times,
        prices,
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
    )
    assert controlled.strategy_final_value == pytest.approx(baseline.strategy_final_value)
    assert controlled.bh_final_value == pytest.approx(baseline.bh_final_value)
    assert controlled.equity_curve[-1] == pytest.approx(controlled.strategy_final_value)
    assert controlled.round_trips == baseline.round_trips
    assert controlled.fees_paid == pytest.approx(baseline.fees_paid)


def test_yahoo_hourly_bar_end_inference_full_and_shortened_sessions():
    full_day = [
        datetime(2027, 1, 4, hour, 30, tzinfo=ET)
        for hour in (9, 10, 11, 12, 13, 14, 15)
    ]
    ends = _infer_hourly_bar_end_timestamps(full_day)
    assert [row.time().replace(tzinfo=None) for row in ends] == [
        datetime(2027, 1, 4, hour, 30).time()
        for hour in (10, 11, 12, 13, 14, 15)
    ] + [datetime(2027, 1, 4, 16, 0).time()]

    shortened = [
        datetime(2027, 11, 26, hour, 30, tzinfo=ET)
        for hour in (9, 10, 11, 12)
    ]
    short_end = _infer_hourly_bar_end_timestamps(shortened)[-1]
    assert short_end.hour == 13
    assert short_end.minute == 0


def test_load_yahoo_symbol_bars_converts_bar_starts_to_decision_bar_ends(monkeypatch):
    rows = []
    for day in (4, 5, 6, 7):
        for hour in (9, 10, 11, 12, 13, 14, 15):
            rows.append({
                "Datetime": datetime(2027, 1, day, hour, 30, tzinfo=ET),
                "Open": 99.5,
                "Close": 100.0,
            })

    def fake_download(symbol, *, start, end):
        return pd.DataFrame(rows)

    monkeypatch.setattr("app.research.strategy_matrix.download_hourly", fake_download)
    bars = load_yahoo_symbol_bars("AAA", start=datetime(2027, 1, 7).date(), end=datetime(2027, 1, 7).date())
    assert len(bars.closes) == 7
    assert bars.timestamps[0].hour == 10
    assert bars.timestamps[0].minute == 30
    assert bars.timestamps[-1].hour == 16
    assert bars.timestamps[-1].minute == 0
    assert len(bars.seed_closes) == 20
    assert bars.opens is not None and len(bars.opens) == len(bars.closes)


def test_corporate_action_helpers_convert_dividend_units():
    from app.research.strategy_matrix import _dividends_in_split_adjusted_units

    dividends = _dividends_in_split_adjusted_units(
        {ts(4, 9).date(): 2.0, ts(5, 9).date(): 2.0},
        {ts(5, 9).date(): 4.0},
    )
    assert dividends[ts(4, 9).date()] == pytest.approx(0.5)
    assert dividends[ts(5, 9).date()] == pytest.approx(2.0)


def test_loader_does_not_double_adjust_split_prices_and_returns_dividend_events(monkeypatch):
    rows = []
    for day in (4, 5, 6, 7):
        for hour in (9, 10, 11, 12, 13, 14, 15):
            rows.append({
                "Datetime": datetime(2027, 1, day, hour, 30, tzinfo=ET),
                "Open": 99.5,
                "Close": 100.0,
            })
    action_rows = [{
        "Date": datetime(2027, 1, 7).date(),
        "Close": 100.0,
        "Adj Close": 100.0,
        "Dividends": 2.0,
        "Stock Splits": 2.0,
    }]

    monkeypatch.setattr("app.research.strategy_matrix.download_hourly", lambda symbol, *, start, end: pd.DataFrame(rows))
    monkeypatch.setattr("app.research.strategy_matrix.download_daily_actions", lambda symbol, *, start, end: pd.DataFrame(action_rows))
    bars = load_yahoo_symbol_bars(
        "AAA",
        start=datetime(2027, 1, 7).date(),
        end=datetime(2027, 1, 7).date(),
        include_corporate_actions=True,
    )
    assert bars.seed_closes == [100.0] * 20
    assert bars.closes == [100.0] * 7
    assert bars.dividends_by_date == {datetime(2027, 1, 7).date(): 2.0}
    assert bars.splits_by_date == {datetime(2027, 1, 7).date(): 2.0}
    assert bars.corporate_actions_enabled is True


def test_cash_dividend_is_credited_to_held_strategy_and_buyhold():
    seed = [100.0] * 20
    times = [ts(4, 9), ts(4, 10), ts(5, 9), ts(5, 10)]
    prices = [101.5, 101.5, 101.5, 101.5]
    dividend_date = datetime(2027, 1, 5).date()
    with_dividend = simulate_controlled_strategy(
        times,
        prices,
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
        dividends_by_date={dividend_date: 2.0},
    )
    without_dividend = simulate_controlled_strategy(
        times,
        prices,
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
    )
    quantity = with_dividend.orders[0]["quantity"]
    assert with_dividend.dividends_received == pytest.approx(quantity * 2.0)
    assert with_dividend.strategy_final_value - without_dividend.strategy_final_value == pytest.approx(quantity * 2.0)
    assert with_dividend.equity_curve[-1] == pytest.approx(with_dividend.strategy_final_value)
    assert with_dividend.bh_dividends_received > 0
    assert with_dividend.bh_final_value - without_dividend.bh_final_value == pytest.approx(with_dividend.bh_dividends_received)


def test_cash_dividend_is_not_credited_to_entries_on_ex_date():
    seed = [100.0] * 20
    times = [ts(4, 9), ts(4, 10)]
    prices = [101.5, 101.5]
    result = simulate_controlled_strategy(
        times,
        prices,
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
        dividends_by_date={datetime(2027, 1, 4).date(): 2.0},
    )
    assert result.orders and result.orders[0]["side"] == "BUY"
    assert result.dividends_received == 0
    assert result.bh_dividends_received == 0


def test_next_open_cost_estimate_uses_order_side_signed_market_movement():
    orders = [
        {"bar_index": 0, "side": "BUY", "quantity": 10},
        {"bar_index": 0, "side": "SELL", "quantity": 10},
        {"bar_index": 1, "side": "BUY", "quantity": 5},
    ]
    estimate = estimate_next_open_execution_cost(
        [100.0, 104.0],
        [99.0, 102.0],
        orders,
        budget_usd=1_000,
    )
    # BUY loses $20 when the next open rises to 102; SELL gains $20.
    # They cancel in net cost but are visible in adverse/favorable totals.
    assert estimate["next_open_order_count"] == 2
    assert estimate["next_open_missing_count"] == 1
    assert estimate["next_open_net_market_cost"] == pytest.approx(0.0)
    assert estimate["next_open_adverse_market_cost"] == pytest.approx(20.0)
    assert estimate["next_open_favorable_market_offset"] == pytest.approx(20.0)
    assert estimate["estimated_next_open_return_delta"] == pytest.approx(0.0)


def test_matrix_reports_first_order_next_open_execution_sensitivity():
    seed = [100.0] * 20
    times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    bars = {
        "AAA": SymbolBars(
            times,
            [101.5, 101.5, 101.5],
            seed,
            opens=[101.5, 102.5, 101.5],
        )
    }
    report = run_strategy_matrix(
        bars_by_symbol=bars,
        variants=[StrategyVariant("buy", 0.01, 0.02)],
        symbol_settings={},
        budget_usd=2_000,
    )
    row = report["variants"][0]["per_symbol"][0]
    assert row["next_open_order_count"] == 1
    assert row["next_open_net_market_cost"] > 0
    assert row["estimated_next_open_return"] < row["strategy_return"]
    assert report["variants"][0]["next_open_net_market_cost"] == row["next_open_net_market_cost"]
    assert report["variants"][0]["mean_estimated_next_open_edge"] is not None


def test_opening_exclusion_skips_first_regular_hour_entry():
    seed = [100.0] * 20
    prices = [101.5, 101.5]
    times = [ts(4, 9), ts(4, 10)]
    result = simulate_controlled_strategy(
        times,
        prices,
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
        entry_start_minutes_after_open=30,
    )
    assert len(result.orders) == 1
    assert result.orders[0]["timestamp"] == times[1].isoformat()


def test_two_entry_confirmations_delay_buy_until_second_qualifying_close():
    seed = [100.0] * 20
    prices = [101.5, 101.5, 101.5]
    times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    result = simulate_controlled_strategy(
        times,
        prices,
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
        entry_confirmations=2,
    )
    assert len(result.orders) == 1
    assert result.orders[0]["timestamp"] == times[1].isoformat()


def test_drawdown_metrics_distinguish_cash_from_buyhold_decline():
    seed = [100.0] * 20
    result = simulate_controlled_strategy(
        [ts(4, 9), ts(4, 10), ts(4, 11)],
        [90.0, 80.0, 70.0],
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
    )
    assert result.round_trips == 0
    assert result.max_drawdown == pytest.approx(0.0)
    assert result.bh_max_drawdown > 0.15


def test_minimum_holding_bars_delay_exit():
    seed = [100.0] * 20
    times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    result = simulate_controlled_strategy(
        times,
        [101.5, 95.0, 95.0],
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
        min_holding_bars=2,
    )
    assert [order["side"] for order in result.orders] == ["BUY", "SELL"]
    assert result.orders[1]["timestamp"] == times[2].isoformat()


def test_hard_stop_from_entry_can_tighten_wide_trailing_exit():
    seed = [100.0] * 20
    times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    result = simulate_controlled_strategy(
        times,
        [101.5, 98.0, 98.0],
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.05,
        budget_usd=2_000,
        hard_stop_from_entry=0.02,
    )
    assert [order["side"] for order in result.orders] == ["BUY", "SELL"]
    assert result.orders[1]["timestamp"] == times[1].isoformat()

    without_hard_stop = simulate_controlled_strategy(
        times,
        [101.5, 98.0, 98.0],
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.05,
        budget_usd=2_000,
    )
    assert [order["side"] for order in without_hard_stop.orders] == ["BUY"]


def test_breakeven_stop_requires_gain_before_tightening_exit():
    seed = [100.0] * 20
    times = [ts(4, 9), ts(4, 10), ts(4, 11), ts(4, 12)]
    result = simulate_controlled_strategy(
        times,
        [101.5, 104.0, 100.0, 100.0],
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.05,
        budget_usd=2_000,
        breakeven_stop_after_gain=0.02,
    )
    assert [order["side"] for order in result.orders] == ["BUY", "SELL"]
    assert result.orders[1]["timestamp"] == times[2].isoformat()

    below_gain = simulate_controlled_strategy(
        times,
        [101.5, 102.0, 100.0, 100.0],
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.05,
        budget_usd=2_000,
        breakeven_stop_after_gain=0.02,
    )
    assert [order["side"] for order in below_gain.orders] == ["BUY"]


def test_cooldown_bars_delay_reentry_after_sell():
    seed = [100.0] * 20
    times = [ts(4, 9), ts(4, 10), ts(4, 11), ts(4, 12)]
    result = simulate_controlled_strategy(
        times,
        [101.5, 95.0, 96.5, 96.5],
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
        cooldown_bars_after_sell=2,
    )
    buys = [order for order in result.orders if order["side"] == "BUY"]
    assert len(buys) == 2
    assert buys[1]["timestamp"] == times[3].isoformat()


def test_explicit_fee_schedule_propagates_and_is_recorded():
    seed = [100.0] * 20
    times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    bars = {"AAA": SymbolBars(times, [101.5, 95.0, 96.5], seed)}
    schedule = ibkr_pro_fixed_us_stock_schedule()
    from dataclasses import replace

    schedule = replace(schedule, buy_slippage_bps=6.7, sell_slippage_bps=50.0)
    report = run_strategy_matrix(
        bars_by_symbol=bars,
        variants=[StrategyVariant("uniform_1_2", buy_rise=0.01, sell_drop=0.02)],
        symbol_settings={},
        budget_usd=2_000,
        sleeve_count=1,
        fee_schedule=schedule,
    )
    expected = simulate_controlled_strategy(
        times,
        [101.5, 95.0, 96.5],
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
        schedule=schedule,
    )
    row = report["variants"][0]["per_symbol"][0]
    assert row["strategy_final_value"] == pytest.approx(expected.strategy_final_value)
    assert expected.equity_curve[-1] == pytest.approx(expected.strategy_final_value)
    assert report["cost_model"]["commission_plan"] == "fixed"
    assert report["cost_model"]["buy_slippage_bps"] == pytest.approx(6.7)
    assert report["cost_model"]["sell_slippage_bps"] == pytest.approx(50.0)


def test_matrix_reports_aligned_portfolio_drawdown():
    times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    seed = [100.0] * 20
    bars = {
        "AAA": SymbolBars(times, [100.0, 100.0, 100.0], seed),
        "BBB": SymbolBars(times, [100.0, 100.0, 100.0], seed),
    }
    report = run_strategy_matrix(
        bars_by_symbol=bars,
        variants=[StrategyVariant("flat", buy_rise=0.01, sell_drop=0.02)],
        symbol_settings={},
        budget_usd=2_000,
        sleeve_count=2,
    )
    row = report["variants"][0]
    assert row["portfolio_max_drawdown"] == pytest.approx(0.0)
    assert row["portfolio_bh_max_drawdown"] is not None
    assert row["portfolio_bh_max_drawdown"] >= 0.0

    misaligned = dict(bars)
    misaligned["BBB"] = SymbolBars([ts(4, 10), ts(4, 11), ts(4, 12)], [100.0, 100.0, 100.0], seed)
    report = run_strategy_matrix(
        bars_by_symbol=misaligned,
        variants=[StrategyVariant("flat", buy_rise=0.01, sell_drop=0.02)],
        symbol_settings={},
        budget_usd=2_000,
        sleeve_count=2,
    )
    assert report["variants"][0]["portfolio_max_drawdown"] is not None


def test_matrix_aggregates_variant_metrics():
    seed = [100.0] * 20
    times = [ts(4, 9), ts(4, 10), ts(4, 11), ts(4, 12)]
    bars = {
        "AAA": SymbolBars(times, [99.0, 101.0, 102.0, 100.0], seed),
        "BBB": SymbolBars(times, [100.0, 100.5, 101.0, 101.5], seed),
    }
    report = run_strategy_matrix(
        bars_by_symbol=bars,
        variants=[StrategyVariant("uniform_1_2", buy_rise=0.01, sell_drop=0.02)],
        symbol_settings={},
        budget_usd=10_000,
        sleeve_count=5,
    )
    row = report["variants"][0]
    assert row["variant"] == "uniform_1_2"
    assert len(row["per_symbol"]) == 2
    assert row["portfolio_final_value"] == pytest.approx(
        sum(item["strategy_final_value"] for item in row["per_symbol"]) + 6_000
    )
    assert row["unassigned_cash_usd"] == pytest.approx(6_000)
    assert report["sleeve_budget_usd"] == 2_000


def test_high_priced_stock_zero_quantity_signal_is_counted():
    seed = [100.0] * 20
    times = [ts(4, 9), ts(4, 10)]
    result = simulate_controlled_strategy(
        times,
        [101.5, 101.5],
        seed_closes=seed,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=90.0,
    )
    assert result.zero_quantity_signals == 2
    assert result.shares == 0
