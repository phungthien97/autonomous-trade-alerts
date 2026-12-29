from app.picker.soft_change import plan_base_shares, plan_soft_change


def test_soft_change_keeps_shared_adds_new_and_removes_dropped() -> None:
    plan = plan_soft_change(["AAA", "BBB", "CCC"], ["BBB", "DDD", "AAA"])
    assert plan.kept == ["BBB", "AAA"]
    assert plan.added == ["DDD"]
    assert plan.removed == ["CCC"]
    assert plan.priority_changed is True
    assert plan.requires_rebalance is True


def test_soft_change_rank_only_change_rebalances() -> None:
    plan = plan_soft_change(["AAA", "BBB"], ["BBB", "AAA"])
    assert plan.kept == ["BBB", "AAA"]
    assert plan.priority_changed is True
    assert plan.requires_rebalance is True


def test_soft_change_same_order_with_new_settings_does_not_rebalance() -> None:
    # Settings are deliberately not planner inputs: unchanged membership and
    # order means a weekly settings refresh does not move holdings.
    plan = plan_soft_change(["AAA", "BBB"], ["AAA", "BBB"])
    assert plan.kept == ["AAA", "BBB"]
    assert plan.settings_only is True


def test_soft_change_budget_change_rebalances_without_list_change() -> None:
    plan = plan_soft_change(["AAA", "BBB"], ["AAA", "BBB"], budget_changed=True)
    assert plan.priority_changed is False
    assert plan.requires_rebalance is True


def test_soft_change_normalizes_symbols_and_removes_duplicates() -> None:
    plan = plan_soft_change([" aaa ", "AAA", "bbb"], ["BBB", "ccc", "CCC"])
    assert plan.prior == ["AAA", "BBB"]
    assert plan.target == ["BBB", "CCC"]


def test_base_share_targets_sell_removed_and_overweight_whole_shares():
    plan = plan_base_shares(
        ["AAA", "BBB", "DROP"],
        {"AAA": 12, "BBB": 2, "DROP": 4},
        {"AAA": 50, "BBB": 100, "DROP": 25},
        1000,
        exit_only_symbols=["DROP"],
    )
    assert plan.base_shares == {"AAA": 9, "BBB": 4}
    assert plan.required_sell_shares == {"AAA": 3, "DROP": 4}
    assert plan.topup_shares == {"BBB": 2}


def test_base_share_targets_wait_for_entry_seed_for_added_symbols():
    plan = plan_base_shares(
        ["AAA", "NEW"],
        {"AAA": 4, "NEW": 0},
        {"AAA": 100, "NEW": 50},
        1000,
        entry_pending_symbols=["NEW"],
    )
    assert plan.base_shares == {"AAA": 4, "NEW": 9}
    assert plan.topup_shares == {}


def test_base_share_target_includes_estimated_ibkr_buy_fee():
    plan = plan_base_shares(["AAA"], {}, {"AAA": 50}, 100)
    assert plan.base_shares == {"AAA": 1}
