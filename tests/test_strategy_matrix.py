from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.picker.simulator import simulate_strategy
from app.research.strategy_matrix import (
    StrategyVariant,
    SymbolBars,
    run_strategy_matrix,
    simulate_controlled_strategy,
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
    assert controlled.round_trips == baseline.round_trips
    assert controlled.fees_paid == pytest.approx(baseline.fees_paid)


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
