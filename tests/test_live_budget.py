"""Trading budget: unused pool, clamp, reduce plan, control set-only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.fees.model import FeeSchedule
from app.fees.model import default_ibkr_us_stock_schedule, estimate_equity_order_fees
from app.live.order_protection import reference_buy_cost_cap
from app.live.budget import (
    budget_state,
    effective_buy_pool,
    flat_buy_pool_usd,
    invested_usd,
    plan_rebalance_to_equal,
    plan_reduce_to_budget,
    reserve_underweight_longs_usd,
    unused_budget,
    withdrawable_cash_usd,
)
from app.live.allocation import (
    AllocationState,
    AllocationStore,
    BaseSleeve,
    buy_next_extra_share,
    initialize_allocation,
    record_normal_sell,
    sync_allocation_state,
)


def test_hard_budget_state_caps_gains_and_tracks_unallocated_profit() -> None:
    state = budget_state(1000, cash_usd=300, invested_usd=900)
    assert state.available_bot_usd == 1200
    assert state.effective_usd == 1000
    assert state.unallocated_profit_usd == 200


def test_hard_budget_state_reduces_capacity_after_loss() -> None:
    state = budget_state(1000, cash_usd=100, invested_usd=700)
    assert state.effective_usd == 800
    assert state.unallocated_profit_usd == 0


def test_budget_increase_releases_previously_unallocated_bot_cash() -> None:
    before = budget_state(1000, cash_usd=300, invested_usd=900)
    after = budget_state(1200, cash_usd=300, invested_usd=900)
    assert before.effective_usd == 1000
    assert after.effective_usd == 1200
    assert after.unallocated_profit_usd == 0


def _no_fee_schedule():
    return FeeSchedule(
        plan="fixed", commission_min_usd=0.0, commission_per_share=0.0,
        commission_max_pct=1.0, sec_rate=0.0, taf_per_share=0.0, cat_per_share=0.0,
        clearing_per_share=0.0, pass_through_fraction=0.0, slippage_bps=0.0,
        fx_manual_min_usd=0.0, fx_manual_bps=0.0, fx_auto_bps=0.0,
    )


def test_initialize_base_sleeves_rounds_to_whole_shares_and_shares_remainder():
    state = initialize_allocation(["AAA", "BBB"], {"AAA": 30, "BBB": 40}, 200,
                                  schedule=_no_fee_schedule())
    assert state.sleeves["AAA"].base_shares == 3
    assert state.sleeves["BBB"].base_shares == 2
    assert state.extra_cash_pool_usd == 30


def test_base_sleeve_requires_at_least_one_whole_share_after_fees():
    with pytest.raises(ValueError, match="one whole share"):
        initialize_allocation(["AAA"], {"AAA": 100}, 50, schedule=_no_fee_schedule())


def test_base_share_and_remainder_include_estimated_ibkr_fee():
    schedule = default_ibkr_us_stock_schedule()
    state = initialize_allocation(["AAA"], {"AAA": 40}, 100, schedule=schedule)
    fee = estimate_equity_order_fees("BUY", state.sleeves["AAA"].base_shares, 40, schedule)["total"]
    assert state.sleeves["AAA"].base_shares == 2
    assert 2 * 40 + fee + state.extra_cash_pool_usd == pytest.approx(100)


def test_extra_pool_skips_non_signal_then_uses_priority_for_first_affordable():
    state = AllocationState(1000, ["AAA", "BBB"],
                            {"AAA": BaseSleeve(1), "BBB": BaseSleeve(1)}, 55)
    bought = buy_next_extra_share(state, prices={"AAA": 60, "BBB": 50},
                                  bounce_signals={"AAA": True, "BBB": True},
                                  schedule=_no_fee_schedule())
    assert bought == "BBB"
    assert state.sleeves["BBB"].extra_shares == 1
    assert state.extra_cash_pool_usd == 5


def test_simultaneous_signals_resolve_by_priority():
    state = AllocationState(1000, ["BBB", "AAA"],
                            {"AAA": BaseSleeve(1), "BBB": BaseSleeve(1)}, 100)
    assert buy_next_extra_share(state, prices={"AAA": 20, "BBB": 30},
                                bounce_signals={"AAA": True, "BBB": True},
                                schedule=_no_fee_schedule()) == "BBB"


def test_normal_sell_attributes_net_proceeds_and_enforces_budget_cap():
    state = AllocationState(100, ["AAA"], {"AAA": BaseSleeve(2, 1, 0)}, 0)
    result = record_normal_sell(state, "AAA", price=20, current_holdings_value_after_sell=0,
                                schedule=_no_fee_schedule())
    assert result == {"net_proceeds_usd": 60, "base_proceeds_usd": 40, "extra_proceeds_usd": 20}
    assert state.sleeves["AAA"].reserved_cash == 40
    assert state.extra_cash_pool_usd == 20
    # If all cap room is already represented elsewhere, no proceeds are redeployed.
    capped = AllocationState(100, ["AAA"], {"AAA": BaseSleeve(1, 1)}, 0)
    result2 = record_normal_sell(capped, "AAA", price=40,
                                 current_holdings_value_after_sell=100,
                                 schedule=_no_fee_schedule())
    assert result2["base_proceeds_usd"] == result2["extra_proceeds_usd"] == 0


def test_normal_sell_modeled_fees_are_not_double_counted():
    from app.fees import ibkr_pro_fixed_us_stock_schedule

    state = AllocationState(100, ["AAA"], {"AAA": BaseSleeve(1, 1, 0)}, 0)
    result = record_normal_sell(
        state,
        "AAA",
        price=50,
        current_holdings_value_after_sell=0,
        schedule=ibkr_pro_fixed_us_stock_schedule(),
    )
    # Fixed-plan non-slippage cost for two shares at $50 is the $1 commission
    # minimum plus SEC/TAF/CAT: exactly 1.002456. Slippage is price execution,
    # not an extra broker fee, and must not be double-counted through "total".
    assert result["net_proceeds_usd"] == pytest.approx(98.997544)
    assert result["base_proceeds_usd"] == pytest.approx(49.498772)


def test_allocation_store_round_trip(tmp_path):
    path = tmp_path / "allocation.json"
    state = AllocationState(1000, ["AAA"], {"AAA": BaseSleeve(2, 1, 4)}, 50)
    AllocationStore(path).save(state)
    assert AllocationStore(path).load() == state


def test_extra_pool_uses_bot_budget_after_reserving_missing_base_shares():
    common = {
        "priority": ["AAA", "BBB"],
        "targets": {"AAA": 4, "BBB": 4},
        "positions": {"AAA": 0, "BBB": 0},
        "prices": {"AAA": 10, "BBB": 10},
        "cash_usd": 120,
        "budget_usd": 100,
        "schedule": _no_fee_schedule(),
    }

    fresh = sync_allocation_state(**common)
    stale = sync_allocation_state(
        **common,
        existing=AllocationState(
            100, ["AAA", "BBB"],
            {"AAA": BaseSleeve(), "BBB": BaseSleeve()},
            extra_cash_pool_usd=40,
        ),
    )

    # The $20 above the bot budget must not be counted. Of the $100 bot
    # budget, $80 is still committed to the eight missing Base shares.
    assert fresh.extra_cash_pool_usd == 20
    assert stale.extra_cash_pool_usd == 20


def test_extra_pool_is_zero_when_base_shares_use_the_whole_bot_budget():
    state = sync_allocation_state(
        priority=["AAA", "BBB"],
        targets={"AAA": 5, "BBB": 5},
        positions={"AAA": 0, "BBB": 0},
        prices={"AAA": 10, "BBB": 10},
        cash_usd=150,
        budget_usd=100,
        schedule=_no_fee_schedule(),
    )

    assert state.extra_cash_pool_usd == 0
from app.live.control import set_trading_budget_usd
from app.live.config import LiveConfig, SymbolParams, save_live_config
from app.paths import LivePaths


def test_unused_and_effective_pool() -> None:
    assert unused_budget(150.0, 100.0) == pytest.approx(50.0)
    assert effective_buy_pool(150.0, invested_usd=100.0, spendable_usd=500.0) == pytest.approx(50.0)
    assert effective_buy_pool(200.0, invested_usd=0.0, spendable_usd=80.0) == pytest.approx(80.0)
    assert effective_buy_pool(200.0, invested_usd=0.0, spendable_usd=0.0) == 0.0
    assert effective_buy_pool(0.0, invested_usd=100.0, spendable_usd=500.0) == 0.0


def test_flat_buy_pool_reserves_underweight_long() -> None:
    # 500k budget / 5 = 100k target. P at 70k → reserve 30k; unused 330k → flats 300k.
    symbols = ["P", "FICO", "HUM", "AMGN", "VLO"]
    positions = {"P": 700.0, "AMGN": 200.0, "FICO": 0.0, "HUM": 0.0, "VLO": 0.0}
    prices = {"P": 100.0, "AMGN": 500.0, "FICO": 700.0, "HUM": 400.0, "VLO": 380.0}
    # invested = 70k + 100k = 170k; unused = 330k
    invested = 170_000.0
    reserved = reserve_underweight_longs_usd(
        500_000.0, symbols=symbols, positions=positions, prices=prices
    )
    assert reserved == pytest.approx(30_000.0)
    pool = flat_buy_pool_usd(
        500_000.0,
        symbols=symbols,
        positions=positions,
        prices=prices,
        invested_usd=invested,
        spendable_usd=1_000_000.0,
    )
    assert pool == pytest.approx(300_000.0)
    assert pool / 3 == pytest.approx(100_000.0)


def test_invested_usd_sums_longs() -> None:
    assert invested_usd({"A": 10.0, "B": 0.0}, {"A": 5.0, "B": 9.0}) == pytest.approx(50.0)


def test_withdrawable_cash() -> None:
    # Budget 110, invested 100 → reserve 10 of cash; cash 50 → withdrawable 40.
    assert withdrawable_cash_usd(cash_usd=50.0, budget_usd=110.0, invested_usd=100.0) == pytest.approx(
        40.0
    )


def test_reduce_plan_pro_rata() -> None:
    positions = {"A": 100.0, "B": 50.0}
    prices = {"A": 1.0, "B": 1.0}  # invested 150
    sells = plan_reduce_to_budget(positions, prices, budget_usd=110.0)
    sold = sum(s.notional for s in sells)
    assert sold == pytest.approx(40.0, abs=1.0)
    assert all(s.shares >= 1 for s in sells)


def test_reduce_budget_zero_sells_all() -> None:
    positions = {"A": 10.0, "B": 2.0}
    prices = {"A": 50.0, "B": 100.0}
    sells = plan_reduce_to_budget(positions, prices, budget_usd=0.0)
    assert {s.symbol for s in sells} == {"A", "B"}
    assert sum(s.shares for s in sells) == pytest.approx(12.0)


def test_rebalance_equal_targets_sell_and_buy() -> None:
    # budget 300 / 3 = 100 each; A=150 → sell 50; B=0 → buy 100; C=100 → flat
    positions = {"A": 150.0, "B": 0.0, "C": 100.0}
    prices = {"A": 1.0, "B": 1.0, "C": 1.0}
    plan = plan_rebalance_to_equal(
        ["A", "B", "C"],
        positions,
        prices,
        budget_usd=300.0,
        spendable_usd=200.0,
        bounce_ok={"A": True, "B": True, "C": True},
    )
    assert plan.target_per_sleeve == pytest.approx(100.0)
    assert {o.symbol: o.shares for o in plan.sells} == {"A": 50.0}
    assert {o.symbol: o.shares for o in plan.buys} == {"B": 100.0}


def test_rebalance_bounce_gate_blocks_underweight_buy() -> None:
    positions = {"A": 0.0, "B": 0.0}
    prices = {"A": 10.0, "B": 10.0}
    plan = plan_rebalance_to_equal(
        ["A", "B"],
        positions,
        prices,
        budget_usd=200.0,
        spendable_usd=500.0,
        bounce_ok={"A": True, "B": False},
    )
    assert [o.symbol for o in plan.buys] == ["A"]
    assert any(s.symbol == "B" and s.reason == "bounce_gate" for s in plan.skipped)


def test_rebalance_zero_quantity_is_detected_before_bounce_gate() -> None:
    plan = plan_rebalance_to_equal(
        ["A"],
        {"A": 3.0},
        {"A": 30.0},
        budget_usd=100.0,
        spendable_usd=100.0,
        bounce_ok={"A": False},
    )
    assert not plan.buys
    assert any(s.symbol == "A" and s.reason == "zero_quantity" for s in plan.skipped)
    assert not any(s.symbol == "A" and s.reason == "bounce_gate" for s in plan.skipped)


def test_rebalance_cash_clamp() -> None:
    positions = {"A": 0.0, "B": 0.0}
    prices = {"A": 1.0, "B": 1.0}
    plan = plan_rebalance_to_equal(
        ["A", "B"],
        positions,
        prices,
        budget_usd=200.0,
        spendable_usd=50.0,  # can only fund 50 total buys
        bounce_ok={"A": True, "B": True},
    )
    assert sum(o.notional for o in plan.buys) == pytest.approx(49.0)
    schedule = default_ibkr_us_stock_schedule()
    assert sum(reference_buy_cost_cap(o.shares, o.price, schedule) for o in plan.buys) <= 50.0


def test_rebalance_budget_zero_sells_all() -> None:
    positions = {"A": 10.0, "B": 2.0}
    prices = {"A": 5.0, "B": 5.0}
    plan = plan_rebalance_to_equal(
        ["A", "B"],
        positions,
        prices,
        budget_usd=0.0,
        spendable_usd=100.0,
        bounce_ok={"A": True, "B": True},
    )
    assert not plan.buys
    assert {o.symbol: o.shares for o in plan.sells} == {"A": 10.0, "B": 2.0}


def test_rebalance_missing_price_skipped() -> None:
    plan = plan_rebalance_to_equal(
        ["A", "B"],
        {"A": 1.0},
        {"A": 10.0},
        budget_usd=100.0,
        spendable_usd=100.0,
        bounce_ok={"A": True, "B": True},
    )
    assert any(s.symbol == "B" and s.reason == "missing_price" for s in plan.skipped)


def test_rebalance_shrinks_for_exit_only_invested() -> None:
    """Soft-rotate overlap: exit-only capital shrinks active equal targets."""
    from app.live.budget import deployable_budget_usd, equal_sleeve_target_usd

    # Wallet 500; exit-only still holds 200 → deployable 300 / 3 actives = 100.
    assert deployable_budget_usd(500.0, 200.0) == pytest.approx(300.0)
    assert equal_sleeve_target_usd(500.0, 3, exit_only_invested_usd=200.0) == pytest.approx(
        100.0
    )
    positions = {"A": 50.0, "B": 0.0, "C": 0.0}  # A underweight vs 100 target
    prices = {"A": 1.0, "B": 1.0, "C": 1.0}
    plan = plan_rebalance_to_equal(
        ["A", "B", "C"],
        positions,
        prices,
        budget_usd=500.0,
        spendable_usd=1_000.0,
        bounce_ok={"A": True, "B": True, "C": True},
        exit_only_invested_usd=200.0,
    )
    assert plan.deployable_budget_usd == pytest.approx(300.0)
    assert plan.target_per_sleeve == pytest.approx(100.0)
    assert plan.exit_only_invested_usd == pytest.approx(200.0)
    # Without the exit-only haircut, targets would be ~166 each and A would buy more.
    assert not plan.sells
    assert {o.symbol: o.shares for o in plan.buys} == {"A": 50.0, "B": 100.0, "C": 100.0}
    # Active mark after buys + exit-only = wallet (300 + 200), not 500 + 200.
    assert sum(o.notional for o in plan.buys) + 50.0 + 200.0 == pytest.approx(500.0)


def test_reserve_underweight_uses_deployable() -> None:
    # Budget 500, exit-only 200 → target 100. P at 70 → reserve 30 (not 96.6).
    reserved = reserve_underweight_longs_usd(
        500.0,
        symbols=["P", "FICO", "HUM"],
        positions={"P": 70.0, "FICO": 0.0, "HUM": 0.0},
        prices={"P": 1.0, "FICO": 1.0, "HUM": 1.0},
        exit_only_invested_usd=200.0,
    )
    assert reserved == pytest.approx(30.0)


def test_set_trading_budget_does_not_require_broker(tmp_path: Path) -> None:
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    cfg = LiveConfig(
        symbols=["P"],
        total_cash=1000.0,
        trading_budget_usd=500.0,
        assets=[SymbolParams(symbol="P")],
    )
    save_live_config(paths.config_path, cfg)
    paths.state_path.write_text(json.dumps({"assets": {}}), encoding="utf-8")
    written = set_trading_budget_usd(paths, 750.0)
    assert written == 750.0
    raw = json.loads(paths.config_path.read_text(encoding="utf-8"))
    assert raw["trading_budget_usd"] == 750.0
    state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert state["trading_budget_usd"] == 750.0
