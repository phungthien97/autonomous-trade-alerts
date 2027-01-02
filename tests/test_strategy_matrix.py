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
    aggregate_live_aligned_hourly_rows,
    estimate_next_open_execution_cost,
    run_strategy_matrix,
    simulate_controlled_strategy,
    simulate_controlled_strategy_next_open,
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


def test_live_aligned_aggregation_uses_opening_half_hour_then_on_the_hour_bars():
    raw_rows = []

    def add(day, hour, minute, close):
        open_price = close - 0.25
        raw_rows.append((
            datetime(2027, 1, day, hour, minute, tzinfo=ET),
            float(close),
            float(open_price),
            float(close + 0.5),
            float(open_price - 0.5),
        ))

    add(4, 9, 30, 100.0)
    for hour in range(10, 16):
        add(4, hour, 0, 100.0 + hour)
        add(4, hour, 30, 100.5 + hour)

    aggregated, diagnostics = aggregate_live_aligned_hourly_rows(raw_rows)

    assert len(aggregated) == 7
    assert diagnostics == {
        "incomplete_bar_count": 0,
        "missing_component_count": 0,
        "unexpected_component_count": 0,
    }
    assert aggregated[0][0].time().replace(tzinfo=None) == datetime(2027, 1, 4, 9, 30).time()
    assert aggregated[0][1] == 100.0
    assert aggregated[1][0].time().replace(tzinfo=None) == datetime(2027, 1, 4, 10, 0).time()
    assert aggregated[1][1] == 110.5
    assert aggregated[1][2] == 109.75
    assert aggregated[1][3] == 111.0
    assert aggregated[1][4] == 109.25
    ends = _infer_hourly_bar_end_timestamps([row[0] for row in aggregated])
    assert [row.time().replace(tzinfo=None) for row in ends[:2]] == [
        datetime(2027, 1, 4, 10, 0).time(),
        datetime(2027, 1, 4, 11, 0).time(),
    ]
    assert ends[-1].time().replace(tzinfo=None) == datetime(2027, 1, 4, 16, 0).time()


def test_live_aligned_aggregation_builds_full_final_hour_on_early_close():
    raw_rows = []
    for hour, minute in [(9, 30), (10, 0), (10, 30), (11, 0), (11, 30), (12, 0), (12, 30)]:
        close = 100.0 + hour + minute / 100.0
        raw_rows.append((
            datetime(2027, 11, 26, hour, minute, tzinfo=ET),
            close,
            close - 0.1,
            close + 0.2,
            close - 0.2,
        ))

    aggregated, diagnostics = aggregate_live_aligned_hourly_rows(raw_rows)

    assert len(aggregated) == 4
    assert diagnostics["incomplete_bar_count"] == 0
    assert aggregated[-1][0].time().replace(tzinfo=None) == datetime(2027, 11, 26, 12, 0).time()
    assert aggregated[-1][1] == pytest.approx(112.3)
    ends = _infer_hourly_bar_end_timestamps([row[0] for row in aggregated])
    assert ends[-1].time().replace(tzinfo=None) == datetime(2027, 11, 26, 13, 0).time()


def test_load_yahoo_symbol_bars_can_aggregate_live_aligned_recent_half_hour_bars(monkeypatch):
    rows = []
    for day in (4, 5, 6, 7):
        sequence = 0
        for hour, minute in [(9, 30)] + [(hour, minute) for hour in range(10, 16) for minute in (0, 30)]:
            close = 100.0 + day + sequence / 100.0
            rows.append({
                "Datetime": datetime(2027, 1, day, hour, minute, tzinfo=ET),
                "Open": close - 0.2,
                "High": close + 0.4,
                "Low": close - 0.4,
                "Close": close,
            })
            sequence += 1

    def fake_half_hourly(symbol, *, start, end):
        return pd.DataFrame(rows)

    monkeypatch.setattr("app.research.strategy_matrix.download_half_hourly", fake_half_hourly)
    eval_day = datetime(2027, 1, 7).date()
    bars = load_yahoo_symbol_bars(
        "AAA",
        start=eval_day,
        end=eval_day,
        complete_shortened_sessions=True,
        bar_alignment="ibkr_aligned",
    )

    assert bars.bar_alignment == "ibkr_aligned"
    assert len(bars.closes) == 7
    assert bars.live_alignment_incomplete_bar_count == 0
    assert bars.open_timestamps[0].time().replace(tzinfo=None) == datetime(2027, 1, 7, 9, 30).time()
    assert bars.timestamps[0].time().replace(tzinfo=None) == datetime(2027, 1, 7, 10, 0).time()
    assert bars.timestamps[1].time().replace(tzinfo=None) == datetime(2027, 1, 7, 11, 0).time()
    assert bars.timestamps[-1].time().replace(tzinfo=None) == datetime(2027, 1, 7, 16, 0).time()
    assert bars.closes[0] == pytest.approx(107.0)
    assert bars.closes[1] == pytest.approx(107.02)
    assert len(bars.seed_closes) == 20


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
    assert bars.open_timestamps is not None
    assert bars.open_timestamps[0].hour == 9
    assert bars.open_timestamps[0].minute == 30


def test_loader_can_complete_omitted_early_close_final_bar(monkeypatch):
    rows = []
    for day in (4, 5, 6):
        for hour in (9, 10, 11, 12, 13, 14, 15):
            rows.append({
                "Datetime": datetime(2027, 1, day, hour, 30, tzinfo=ET),
                "Open": 99.5,
                "Close": 100.0,
            })
    early_day = datetime(2027, 1, 7).date()
    for hour in (9, 10, 11):
        rows.append({
            "Datetime": datetime(2027, 1, 7, hour, 30, tzinfo=ET),
            "Open": 99.5,
            "Close": 100.0,
            "High": 100.5,
            "Low": 99.0,
        })
    action_rows = [{
        "Date": early_day,
        "Close": 110.0,
        "Adj Close": 110.0,
        "Dividends": 0.0,
        "Stock Splits": 0.0,
    }]
    monkeypatch.setattr("app.research.strategy_matrix.download_hourly", lambda symbol, *, start, end: pd.DataFrame(rows))
    monkeypatch.setattr("app.research.strategy_matrix.download_daily_actions", lambda symbol, *, start, end: pd.DataFrame(action_rows))

    plain = load_yahoo_symbol_bars("AAA", start=early_day, end=early_day)
    assert len(plain.closes) == 3
    assert plain.timestamps[-1].hour == 12
    assert plain.estimated_shortened_session_dates == []

    completed = load_yahoo_symbol_bars(
        "AAA",
        start=early_day,
        end=early_day,
        complete_shortened_sessions=True,
    )
    assert len(completed.closes) == 4
    assert completed.closes[-1] == 110.0
    assert completed.opens[-1] == 100.0
    assert completed.highs[-1] == 110.0
    assert completed.lows[-1] == 100.0
    assert completed.timestamps[-1].hour == 13
    assert completed.timestamps[-1].minute == 0
    assert completed.estimated_shortened_session_dates == [early_day]


def test_daily_closes_in_hourly_units_only_unwinds_splits_outside_request():
    from app.research.strategy_matrix import _daily_closes_in_hourly_units

    day = datetime(2027, 1, 7).date()
    splits = {
        datetime(2027, 1, 20).date(): 4.0,
        datetime(2027, 3, 1).date(): 2.0,
    }
    inside = _daily_closes_in_hourly_units(
        {day: 100.0}, splits, evaluation_end=datetime(2027, 1, 31).date()
    )
    outside = _daily_closes_in_hourly_units(
        {day: 100.0}, splits, evaluation_end=datetime(2027, 1, 10).date()
    )
    assert inside[day] == pytest.approx(200.0)
    assert outside[day] == pytest.approx(800.0)


def test_loader_completion_converts_daily_close_to_hourly_split_units(monkeypatch):
    rows = []
    for day in (4, 5, 6):
        for hour in (9, 10, 11, 12, 13, 14, 15):
            rows.append({
                "Datetime": datetime(2027, 1, day, hour, 30, tzinfo=ET),
                "Open": 399.5,
                "Close": 400.0,
            })
    early_day = datetime(2027, 1, 7).date()
    for hour in (9, 10, 11):
        rows.append({
            "Datetime": datetime(2027, 1, 7, hour, 30, tzinfo=ET),
            "Open": 399.5,
            "Close": 400.0,
        })
    action_rows = [
        {
            "Date": early_day,
            "Close": 110.0,
            "Adj Close": 110.0,
            "Dividends": 0.0,
            "Stock Splits": 0.0,
        },
        {
            "Date": datetime(2027, 2, 1).date(),
            "Close": 105.0,
            "Adj Close": 105.0,
            "Dividends": 0.0,
            "Stock Splits": 4.0,
        },
    ]
    monkeypatch.setattr("app.research.strategy_matrix.download_hourly", lambda symbol, *, start, end: pd.DataFrame(rows))
    monkeypatch.setattr("app.research.strategy_matrix.download_daily_actions", lambda symbol, *, start, end: pd.DataFrame(action_rows))

    completed = load_yahoo_symbol_bars(
        "AAA",
        start=early_day,
        end=early_day,
        complete_shortened_sessions=True,
    )
    assert completed.closes[-1] == pytest.approx(440.0)
    assert completed.opens[-1] == pytest.approx(400.0)
    assert completed.estimated_shortened_session_dates == [early_day]
    assert completed.skipped_shortened_session_dates == []


def test_loader_completion_skips_implausibly_inconsistent_daily_close(monkeypatch):
    rows = []
    for day in (4, 5, 6):
        for hour in (9, 10, 11, 12, 13, 14, 15):
            rows.append({
                "Datetime": datetime(2027, 1, day, hour, 30, tzinfo=ET),
                "Open": 99.5,
                "Close": 100.0,
            })
    early_day = datetime(2027, 1, 7).date()
    for hour in (9, 10, 11):
        rows.append({
            "Datetime": datetime(2027, 1, 7, hour, 30, tzinfo=ET),
            "Open": 99.5,
            "Close": 100.0,
        })
    action_rows = [{
        "Date": early_day,
        "Close": 25.0,
        "Adj Close": 25.0,
        "Dividends": 0.0,
        "Stock Splits": 0.0,
    }]
    monkeypatch.setattr("app.research.strategy_matrix.download_hourly", lambda symbol, *, start, end: pd.DataFrame(rows))
    monkeypatch.setattr("app.research.strategy_matrix.download_daily_actions", lambda symbol, *, start, end: pd.DataFrame(action_rows))

    completed = load_yahoo_symbol_bars(
        "AAA",
        start=early_day,
        end=early_day,
        complete_shortened_sessions=True,
    )
    assert len(completed.closes) == 3
    assert completed.estimated_shortened_session_dates == []
    assert completed.skipped_shortened_session_dates == [early_day]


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


def test_loader_does_not_split_convert_dividend_when_split_is_outside_hourly_request(monkeypatch):
    rows = []
    for day in (4, 5, 6, 7):
        for hour in (9, 10, 11, 12, 13, 14, 15):
            rows.append({
                "Datetime": datetime(2027, 1, day, hour, 30, tzinfo=ET),
                "Open": 99.5,
                "Close": 100.0,
            })
    action_rows = [
        {
            "Date": datetime(2027, 1, 7).date(),
            "Close": 100.0,
            "Adj Close": 100.0,
            "Dividends": 2.0,
            "Stock Splits": 0.0,
        },
        {
            "Date": datetime(2027, 2, 1).date(),
            "Close": 100.0,
            "Adj Close": 100.0,
            "Dividends": 0.0,
            "Stock Splits": 4.0,
        },
    ]
    monkeypatch.setattr("app.research.strategy_matrix.download_hourly", lambda symbol, *, start, end: pd.DataFrame(rows))
    monkeypatch.setattr("app.research.strategy_matrix.download_daily_actions", lambda symbol, *, start, end: pd.DataFrame(action_rows))

    bars = load_yahoo_symbol_bars(
        "AAA",
        start=datetime(2027, 1, 7).date(),
        end=datetime(2027, 1, 7).date(),
        include_corporate_actions=True,
    )
    assert bars.dividends_by_date == {datetime(2027, 1, 7).date(): 2.0}
    assert bars.splits_by_date == {datetime(2027, 2, 1).date(): 4.0}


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


def test_matrix_reports_whether_opening_exclusion_can_bind():
    times = [datetime(2027, 1, 4, 10, 30, tzinfo=ET), datetime(2027, 1, 4, 11, 30, tzinfo=ET)]
    bars = {"AAA": SymbolBars(times, [101.5, 101.5], [100.0] * 20)}
    report = run_strategy_matrix(
        bars_by_symbol=bars,
        variants=[
            StrategyVariant("open30", 0.01, 0.02, entry_start_minutes_after_open=30),
            StrategyVariant("no_exclusion", 0.01, 0.02),
        ],
        symbol_settings={},
        budget_usd=2_000,
    )
    open30 = report["variants"][0]
    row = open30["per_symbol"][0]
    assert row["entry_start_minutes_after_open"] == 30
    assert row["opening_exclusion_binding"] is False
    assert open30["opening_exclusion_binding_symbol_count"] == 0
    assert open30["opening_exclusion_nonbinding_symbol_count"] == 1
    assert report["variants"][1]["per_symbol"][0]["opening_exclusion_binding"] is None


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


def test_close_mode_rapid_whipsaw_uses_trading_hours_across_overnight_gap():
    result = simulate_controlled_strategy(
        [
            datetime(2027, 1, 4, 16, 0, tzinfo=ET),
            datetime(2027, 1, 5, 10, 30, tzinfo=ET),
        ],
        [101.0, 98.0],
        seed_closes=[100.0] * 20,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
    )
    assert result.round_trips == 1
    assert result.closed_roundtrip_hours == pytest.approx([1.0])
    assert result.rapid_whipsaw_loss_count == 1


def test_next_open_recursive_execution_delays_and_reprices_roundtrip():
    close_times = [ts(4, 10), ts(4, 11), ts(4, 12)]
    open_times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    result = simulate_controlled_strategy_next_open(
        close_times,
        [101.5, 95.0, 95.0],
        opens=[100.0, 102.0, 94.0],
        open_timestamps=open_times,
        seed_closes=[100.0] * 20,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
    )

    assert [order["side"] for order in result.orders] == ["BUY", "SELL"]
    buy, sell = result.orders
    assert buy["bar_index"] == 1
    assert buy["decision_bar_index"] == 0
    assert buy["reference_price"] == pytest.approx(102.0)
    assert buy["decision_reference_price"] == pytest.approx(101.5)
    assert buy["next_open_market_cost"] == pytest.approx((102.0 - 101.5) * buy["quantity"])
    assert sell["bar_index"] == 2
    assert sell["decision_bar_index"] == 1
    assert sell["reference_price"] == pytest.approx(94.0)
    assert sell["decision_reference_price"] == pytest.approx(95.0)
    assert sell["next_open_market_cost"] == pytest.approx((95.0 - 94.0) * sell["quantity"])
    assert result.round_trips == 1
    assert result.closed_roundtrip_pnls[0] < 0
    assert result.equity_curve[-1] == pytest.approx(result.strategy_final_value)


def test_next_open_recursive_credits_ex_date_dividend_before_open_fill():
    day2 = datetime(2027, 1, 5, tzinfo=ET).date()
    close_times = [
        datetime(2027, 1, 4, 10, 30, tzinfo=ET),
        datetime(2027, 1, 4, 11, 30, tzinfo=ET),
        datetime(2027, 1, 5, 10, 30, tzinfo=ET),
    ]
    open_times = [
        datetime(2027, 1, 4, 9, 30, tzinfo=ET),
        datetime(2027, 1, 4, 10, 30, tzinfo=ET),
        datetime(2027, 1, 5, 9, 30, tzinfo=ET),
    ]
    result = simulate_controlled_strategy_next_open(
        close_times,
        [101.0, 95.0, 95.0],
        opens=[100.0, 101.0, 95.0],
        open_timestamps=open_times,
        seed_closes=[100.0] * 20,
        buy_rise=0.01,
        sell_drop=0.04,
        budget_usd=2_000,
        dividends_by_date={day2: 0.50},
    )
    assert [order["side"] for order in result.orders] == ["BUY", "SELL"]
    quantity = result.orders[0]["quantity"]
    assert result.dividends_received == pytest.approx(quantity * 0.50)
    assert result.round_trips == 1


def test_next_open_recursive_ex_date_buy_is_not_dividend_entitled():
    day2 = datetime(2027, 1, 5, tzinfo=ET).date()
    result = simulate_controlled_strategy_next_open(
        [
            datetime(2027, 1, 4, 15, 30, tzinfo=ET),
            datetime(2027, 1, 5, 10, 30, tzinfo=ET),
        ],
        [101.0, 101.0],
        opens=[100.0, 101.0],
        open_timestamps=[
            datetime(2027, 1, 4, 14, 30, tzinfo=ET),
            datetime(2027, 1, 5, 9, 30, tzinfo=ET),
        ],
        seed_closes=[100.0] * 20,
        buy_rise=0.01,
        sell_drop=0.04,
        budget_usd=2_000,
        dividends_by_date={day2: 0.50},
    )
    assert [order["side"] for order in result.orders] == ["BUY"]
    assert result.dividends_received == 0.0


def test_modeled_session_duration_bridges_missing_intermediate_bars():
    from app.research.strategy_matrix import _modeled_session_duration_hours

    close_times = [
        datetime(2027, 1, 4, 10, 30, tzinfo=ET),
        datetime(2027, 1, 4, 16, 0, tzinfo=ET),
    ]
    open_times = [
        datetime(2027, 1, 4, 9, 30, tzinfo=ET),
        datetime(2027, 1, 4, 15, 30, tzinfo=ET),
    ]
    measured = _modeled_session_duration_hours(
        datetime(2027, 1, 4, 10, 30, tzinfo=ET),
        datetime(2027, 1, 4, 16, 0, tzinfo=ET),
        close_times,
        open_times,
    )
    assert measured == pytest.approx(5.5)


def test_close_mode_rapid_whipsaw_uses_actual_early_close_bar_duration():
    close_times = [
        datetime(2027, 1, 4, 10, 30, tzinfo=ET),
        datetime(2027, 1, 4, 11, 30, tzinfo=ET),
        datetime(2027, 1, 4, 12, 30, tzinfo=ET),
        datetime(2027, 1, 4, 13, 0, tzinfo=ET),
        datetime(2027, 1, 5, 10, 30, tzinfo=ET),
    ]
    open_times = [
        datetime(2027, 1, 4, 9, 30, tzinfo=ET),
        datetime(2027, 1, 4, 10, 30, tzinfo=ET),
        datetime(2027, 1, 4, 11, 30, tzinfo=ET),
        datetime(2027, 1, 4, 12, 30, tzinfo=ET),
        datetime(2027, 1, 5, 9, 30, tzinfo=ET),
    ]
    kwargs = dict(
        seed_closes=[100.0] * 20,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
    )

    session_fallback = simulate_controlled_strategy(close_times, [99.0, 99.5, 99.5, 100.0, 97.0], **kwargs)
    bar_measured = simulate_controlled_strategy(
        close_times,
        [99.0, 99.5, 99.5, 100.0, 97.0],
        **kwargs,
        bar_open_timestamps=open_times,
    )

    assert session_fallback.closed_roundtrip_hours == pytest.approx([4.0])
    assert session_fallback.rapid_whipsaw_loss_count == 0
    assert bar_measured.closed_roundtrip_hours == pytest.approx([1.0])
    assert bar_measured.rapid_whipsaw_loss_count == 1


def test_next_open_rapid_whipsaw_uses_trading_hours_across_overnight_gap():
    result = simulate_controlled_strategy_next_open(
        [
            datetime(2027, 1, 4, 14, 30, tzinfo=ET),
            datetime(2027, 1, 4, 16, 0, tzinfo=ET),
            datetime(2027, 1, 5, 10, 30, tzinfo=ET),
        ],
        [101.0, 95.0, 95.0],
        opens=[100.0, 101.0, 95.0],
        open_timestamps=[
            datetime(2027, 1, 4, 13, 30, tzinfo=ET),
            datetime(2027, 1, 4, 15, 30, tzinfo=ET),
            datetime(2027, 1, 5, 9, 30, tzinfo=ET),
        ],
        seed_closes=[100.0] * 20,
        buy_rise=0.01,
        sell_drop=0.04,
        budget_usd=2_000,
    )
    assert result.round_trips == 1
    assert result.closed_roundtrip_hours == pytest.approx([0.5])
    assert result.rapid_whipsaw_loss_count == 1


def test_intrabar_hard_stop_requires_hourly_lows():
    with pytest.raises(ValueError, match="highs and lows"):
        simulate_controlled_strategy_next_open(
            [ts(4, 10)],
            [100.0],
            opens=[100.0],
            seed_closes=[100.0] * 20,
            buy_rise=0.01,
            sell_drop=0.05,
            hard_stop_from_entry=0.02,
            budget_usd=1_000,
            intrabar_hard_stops=True,
        )


def test_intrabar_hard_stop_exits_before_unfilled_close_signal():
    close_times = [ts(4, 10), ts(4, 11), ts(4, 12)]
    open_times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    kwargs = dict(
        opens=[99.0, 99.0, 100.0],
        open_timestamps=open_times,
        highs=[100.0, 101.0, 101.0],
        lows=[98.5, 98.5, 98.0],
        seed_closes=[100.0] * 20,
        buy_rise=0.01,
        sell_drop=0.05,
        hard_stop_from_entry=0.02,
        budget_usd=2_000,
    )

    close_only = simulate_controlled_strategy_next_open(
        close_times,
        [99.0, 100.0, 95.0],
        **kwargs,
    )
    intrabar = simulate_controlled_strategy_next_open(
        close_times,
        [99.0, 100.0, 95.0],
        **kwargs,
        intrabar_hard_stops=True,
    )

    assert close_only.round_trips == 0
    assert len(close_only.unfilled_orders) == 1
    assert intrabar.round_trips == 1
    assert intrabar.intrabar_hard_stop_exit_count == 1
    assert intrabar.intrabar_hard_stop_close_confirmed_exit_count == 1
    assert intrabar.intrabar_hard_stop_intraday_recovery_exit_count == 0
    assert intrabar.intrabar_hard_stop_gap_through_exit_count == 0
    assert [order["side"] for order in intrabar.orders] == ["BUY", "SELL"]
    stop_order = intrabar.orders[-1]
    assert stop_order["intrabar"] is True
    assert stop_order["reference_price"] == pytest.approx(stop_order["hard_stop_trigger"])
    assert stop_order["timestamp_basis"] == "bar_end_upper_bound_intrabar_time_unknown"
    assert intrabar.closed_roundtrip_hours == pytest.approx([1.0])


def test_intrabar_hard_stop_uses_open_when_next_bar_gaps_through_stop():
    close_times = [ts(4, 10), ts(4, 11), ts(4, 12)]
    open_times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    result = simulate_controlled_strategy_next_open(
        close_times,
        [100.0, 100.5, 98.0],
        opens=[99.5, 100.5, 98.0],
        open_timestamps=open_times,
        highs=[100.5, 101.0, 98.5],
        lows=[99.0, 100.0, 97.5],
        seed_closes=[100.0] * 19 + [99.0],
        buy_rise=0.01,
        sell_drop=0.05,
        hard_stop_from_entry=0.02,
        budget_usd=2_000,
        intrabar_hard_stops=True,
    )

    assert result.round_trips == 1
    stop_order = result.orders[-1]
    assert stop_order["side"] == "SELL"
    assert stop_order["intrabar"] is True
    assert stop_order["reference_price"] == pytest.approx(98.0)
    assert stop_order["reference_price"] < stop_order["hard_stop_trigger"]
    assert stop_order["gap_through_open"] is True
    assert result.intrabar_hard_stop_gap_through_exit_count == 1


def test_intrabar_hard_stop_can_fire_when_close_recovers_above_trigger():
    close_times = [ts(4, 10), ts(4, 11), ts(4, 12)]
    open_times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    kwargs = dict(
        opens=[99.0, 99.0, 100.0],
        open_timestamps=open_times,
        highs=[100.0, 101.0, 101.0],
        lows=[98.5, 98.5, 98.0],
        seed_closes=[100.0] * 20,
        buy_rise=0.01,
        sell_drop=0.05,
        hard_stop_from_entry=0.02,
        budget_usd=2_000,
    )

    close_only = simulate_controlled_strategy_next_open(
        close_times,
        [99.0, 100.0, 98.5],
        **kwargs,
    )
    intrabar = simulate_controlled_strategy_next_open(
        close_times,
        [99.0, 100.0, 98.5],
        **kwargs,
        intrabar_hard_stops=True,
    )

    assert close_only.round_trips == 0
    assert close_only.unfilled_orders == []
    assert intrabar.round_trips == 1
    assert intrabar.intrabar_hard_stop_close_confirmed_exit_count == 0
    assert intrabar.intrabar_hard_stop_intraday_recovery_exit_count == 1
    assert intrabar.orders[-1]["close_confirmed_stop"] is False


def test_next_open_final_bar_signal_remains_unfilled():
    result = simulate_controlled_strategy_next_open(
        [ts(4, 10), ts(4, 11)],
        [101.5, 101.5],
        opens=[100.0, 101.0],
        open_timestamps=[ts(4, 9), ts(4, 10)],
        seed_closes=[100.0] * 20,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=2_000,
        entry_confirmations=2,
    )

    assert result.orders == []
    assert len(result.unfilled_orders) == 1
    assert result.unfilled_orders[0]["side"] == "BUY"
    assert result.unfilled_orders[0]["reason"] == "no next bar open"
    assert result.shares == 0


def test_next_open_buy_quantity_is_recomputed_at_fill_open():
    result = simulate_controlled_strategy_next_open(
        [ts(4, 10), ts(4, 11)],
        [101.5, 101.5],
        opens=[100.0, 101.0],
        open_timestamps=[ts(4, 9), ts(4, 10)],
        seed_closes=[100.0] * 20,
        buy_rise=0.01,
        sell_drop=0.02,
        budget_usd=90.0,
    )

    assert result.orders == []
    assert result.zero_quantity_signals == 1
    assert len(result.unfilled_orders) == 1
    assert result.cash == pytest.approx(90.0)


def test_matrix_reports_recursive_next_open_metrics():
    close_times = [ts(4, 10), ts(4, 11), ts(4, 12)]
    open_times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    bars = {
        "AAA": SymbolBars(
            close_times,
            [101.5, 95.0, 95.0],
            [100.0] * 20,
            opens=[100.0, 102.0, 94.0],
            open_timestamps=open_times,
        )
    }

    report = run_strategy_matrix(
        bars_by_symbol=bars,
        variants=[StrategyVariant("uniform_1_2", buy_rise=0.01, sell_drop=0.02)],
        symbol_settings={},
        budget_usd=2_000,
        sleeve_count=1,
    )

    variant = report["variants"][0]
    row = variant["per_symbol"][0]
    assert row["recursive_next_open_round_trips"] == 1
    assert row["recursive_next_open_orders"] == 2
    assert row["recursive_next_open_unfilled_order_count"] == 0
    assert row["recursive_next_open_return"] != pytest.approx(row["strategy_return"])
    assert row["recursive_next_open_return_delta"] == pytest.approx(
        row["recursive_next_open_return"] - row["strategy_return"]
    )
    assert row["recursive_next_open"]["round_trips"] == 1
    assert variant["recursive_next_open_round_trips"] == 1
    assert variant["recursive_next_open_orders"] == 2
    assert variant["recursive_next_open_portfolio_return"] is not None
    assert variant["mean_recursive_next_open_edge_delta"] is not None
    assert "recursive next-open simulation" in report["execution_model"]


def test_matrix_can_run_intrabar_hard_stop_sensitivity():
    close_times = [ts(4, 10), ts(4, 11), ts(4, 12)]
    open_times = [ts(4, 9), ts(4, 10), ts(4, 11)]
    bars = {
        "AAA": SymbolBars(
            close_times,
            [99.0, 100.0, 95.0],
            [100.0] * 20,
            opens=[99.0, 99.0, 100.0],
            open_timestamps=open_times,
            highs=[100.0, 101.0, 101.0],
            lows=[98.5, 98.5, 98.0],
        )
    }

    report = run_strategy_matrix(
        bars_by_symbol=bars,
        variants=[StrategyVariant("hard", 0.01, 0.05, hard_stop_from_entry=0.02)],
        symbol_settings={},
        budget_usd=2_000,
        sleeve_count=1,
        intrabar_hard_stops=True,
    )

    row = report["variants"][0]["per_symbol"][0]
    assert row["recursive_next_open_intrabar_hard_stop_exit_count"] == 1
    assert row["recursive_next_open_intrabar_hard_stop_close_confirmed_exit_count"] == 1
    assert report["variants"][0]["recursive_next_open_intrabar_hard_stop_exit_count"] == 1
    assert report["variants"][0]["recursive_next_open_intrabar_hard_stop_close_confirmed_exit_count"] == 1
    assert "hourly lows" in report["intrabar_hard_stop_model"]


def test_matrix_reports_nonstandard_session_coverage():
    close_times = []
    open_times = []
    for day, count in ((4, 7), (5, 3)):
        for slot in range(count):
            hour = 10 + slot
            close_times.append(datetime(2027, 1, day, hour, 30, tzinfo=ET))
            open_times.append(datetime(2027, 1, day, hour - 1 if hour > 10 else 9, 30, tzinfo=ET))
    bars = {
        "AAA": SymbolBars(
            close_times,
            [100.0] * len(close_times),
            [100.0] * 20,
            opens=[100.0] * len(close_times),
            open_timestamps=open_times,
        )
    }
    report = run_strategy_matrix(
        bars_by_symbol=bars,
        variants=[StrategyVariant("hold", 0.03, 0.05)],
        symbol_settings={},
        budget_usd=2_000,
    )
    quality = report["input_data_quality"]["AAA"]
    assert quality["evaluation_bar_count"] == 10
    assert quality["session_bar_counts"]["2027-01-04"] == 7
    assert quality["session_bar_counts"]["2027-01-05"] == 3
    assert quality["nonstandard_session_dates"] == ["2027-01-05"]
    assert quality["estimated_shortened_session_dates"] == []
    assert quality["skipped_shortened_session_dates"] == []
    assert quality["open_timestamps_available"] is True


def test_recursive_next_open_metrics_are_absent_without_open_prices():
    times = [ts(4, 10), ts(4, 11), ts(4, 12)]
    bars = {"AAA": SymbolBars(times, [101.5, 101.5, 101.5], [100.0] * 20)}

    report = run_strategy_matrix(
        bars_by_symbol=bars,
        variants=[StrategyVariant("uniform_1_2", buy_rise=0.01, sell_drop=0.02)],
        symbol_settings={},
        budget_usd=2_000,
    )

    variant = report["variants"][0]
    assert "recursive_next_open" not in variant["per_symbol"][0]
    assert variant["recursive_next_open_symbol_count"] == 0
    assert variant["recursive_next_open_portfolio_return"] is None
    assert variant["mean_recursive_next_open_return"] is None
