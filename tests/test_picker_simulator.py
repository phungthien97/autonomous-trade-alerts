from app.fees import FeeSchedule, default_ibkr_us_stock_schedule
from app.picker.simulator import SEED_BAR_COUNT, simulate_strategy


def _schedule(*, bps=0.0, fee=0.0):
    base = default_ibkr_us_stock_schedule()
    return FeeSchedule(
        plan=base.plan,
        commission_min_usd=fee,
        commission_per_share=0.0,
        commission_max_pct=0.0,
        sec_rate=0.0,
        taf_per_share=0.0,
        cat_per_share=0.0,
        clearing_per_share=0.0,
        pass_through_fraction=0.0,
        slippage_bps=bps,
        fx_manual_min_usd=base.fx_manual_min_usd,
        fx_manual_bps=base.fx_manual_bps,
        fx_auto_bps=base.fx_auto_bps,
    )


def test_engine_requires_20_prior_regular_hour_closes():
    try:
        simulate_strategy(
            [101], seed_closes=[100] * (SEED_BAR_COUNT - 1),
            buy_rise=0.01, sell_drop=0.05, budget_usd=1000, schedule=_schedule(),
        )
    except ValueError as exc:
        assert "20 prior" in str(exc)
    else:
        raise AssertionError("missing seed bars must be rejected")


def test_engine_buys_only_whole_shares_and_never_borrows():
    result = simulate_strategy(
        [40], seed_closes=[35] * 20, buy_rise=0.1, sell_drop=0.1,
        budget_usd=100, schedule=_schedule(),
    )
    assert result.orders[0]["quantity"] == 2
    assert result.cash == 20
    too_expensive = simulate_strategy(
        [501], seed_closes=[500] * 20, buy_rise=0, sell_drop=0.1,
        budget_usd=500, schedule=_schedule(),
    )
    assert too_expensive.orders == []
    assert too_expensive.cash == 500
    assert too_expensive.reasons[0]["reason"] == "cannot_afford_one_share_after_costs"


def test_engine_applies_same_adverse_slippage_to_buys_and_sells():
    result = simulate_strategy(
        [100, 120, 90], seed_closes=[90] * 20, buy_rise=0.1, sell_drop=0.1,
        budget_usd=1000, schedule=_schedule(bps=100),
    )
    buy, sell = result.orders
    assert buy["fill_price"] == 101
    assert sell["fill_price"] == 89.1
    assert abs(result.slippage_paid - 17.1) < 1e-9
    assert buy["fees"] == sell["fees"] == 0


def test_engine_charges_configured_ibkr_fees():
    zero_fee = simulate_strategy(
        [100], seed_closes=[90] * 20, buy_rise=0.1, sell_drop=0.1,
        budget_usd=1000, schedule=_schedule(),
    )
    with_fee = simulate_strategy(
        [100], seed_closes=[90] * 20, buy_rise=0.1, sell_drop=0.1,
        budget_usd=1000, schedule=default_ibkr_us_stock_schedule(),
    )
    assert with_fee.orders[0]["fees"] > 0
    assert with_fee.orders[0]["quantity"] < zero_fee.orders[0]["quantity"]


def test_realized_profit_is_reported_but_parked_above_hard_cap():
    result = simulate_strategy(
        [100, 120, 108, 80, 88], seed_closes=[90] * 20,
        buy_rise=0.1, sell_drop=0.1, budget_usd=1000, schedule=_schedule(),
    )
    assert result.parked_profit == 80
    assert result.orders[0]["quantity"] == 10
    assert result.orders[-1]["quantity"] == 11  # parked $80 did not fund share 12
    assert result.strategy_final_value == 1080


def test_realized_loss_reduces_later_buy_capacity():
    result = simulate_strategy(
        [100, 90, 100], seed_closes=[90] * 20,
        buy_rise=0.1, sell_drop=0.05, budget_usd=1000, schedule=_schedule(),
    )
    assert result.orders[0]["quantity"] == 10
    assert result.orders[1]["quantity"] == 10
    assert result.orders[-1]["quantity"] == 9
    assert result.cash == 0
    assert result.parked_profit == 0
    assert result.strategy_final_value == 900


def test_simulation_result_and_trace_are_deterministic():
    kwargs = dict(
        prices=[100, 110, 120, 100], seed_closes=[95] * 20,
        buy_rise=0.05, sell_drop=0.1, budget_usd=1000, schedule=_schedule(fee=1),
    )
    assert simulate_strategy(**kwargs) == simulate_strategy(**kwargs)
