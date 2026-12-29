from app.picker.confirmation import build_manual_change_summary


def test_manual_confirmation_summary_shows_changes_shares_cash_settings_and_exits():
    summary = build_manual_change_summary(
        current_symbols=["AAA", "OLD"],
        proposed_rows=[
            {"symbol": "AAA", "price": 100, "buy_rise": .02, "sell_drop": .04},
            {"symbol": "NEW", "price": 50, "buy_rise": .03, "sell_drop": .05},
        ],
        budget_usd=1000,
        held_positions={"OLD": {"shares": 3, "price": 120}},
        previous_settings={"AAA": {"buy_rise": .01, "sell_drop": .04}},
        apply_timing="Next regular US market session",
    )

    assert summary["kept"] == ["AAA"]
    assert summary["added"] == ["NEW"]
    assert summary["removed"] == ["OLD"]
    assert summary["priority"] == ["AAA", "NEW"]
    assert summary["removed_holdings"] == [
        {"symbol": "OLD", "shares": 3, "price": 120, "value_usd": 360}
    ]
    assert summary["planned_sells"] == [
        {"symbol": "OLD", "shares": 3, "price": 120, "value_usd": 360,
         "removed_from_list": True}
    ]
    assert [row["base_shares"] for row in summary["settings"]] == [4, 9]
    assert summary["settings"][0]["buy_rise"] == .02
    assert summary["settings"][0]["buy_changed"] is True
    assert summary["settings"][0]["sell_changed"] is False
    assert summary["shared_extra_cash_usd"] > 0
    assert "first stock in this list" in summary["extra_share_rule"]
    assert "does not place orders" in summary["order_note"]


def test_manual_confirmation_summary_handles_no_membership_change():
    summary = build_manual_change_summary(
        current_symbols=["AAA"],
        proposed_rows=[{"symbol": "AAA", "price": 100, "buy_rise": .02, "sell_drop": .04}],
        budget_usd=1000,
        apply_timing="During regular US market hours",
    )
    assert summary["kept"] == ["AAA"]
    assert summary["added"] == []
    assert summary["removed"] == []


def test_automatic_picker_summary_uses_the_actual_picker_share_plan():
    summary = build_manual_change_summary(
        current_symbols=["OLD"],
        proposed_rows=[
            {"symbol": "AAA", "price": 100, "buy_rise": .02, "sell_drop": .04,
             "shares_budget": 4, "allocated_cash": 450},
            {"symbol": "BBB", "price": 50, "buy_rise": .03, "sell_drop": .05,
             "shares_budget": 9, "allocated_cash": 550},
        ],
        budget_usd=1000,
        apply_timing="Next session",
    )
    assert [row["base_shares"] for row in summary["settings"]] == [4, 9]
    assert [row["base_cash_usd"] for row in summary["settings"]] == [450, 550]
    assert summary["removed"] == ["OLD"]


def test_summary_includes_kept_shares_above_the_new_base_target():
    summary = build_manual_change_summary(
        current_symbols=["AAA"],
        proposed_rows=[{"symbol": "AAA", "price": 100, "buy_rise": .02,
                        "sell_drop": .04, "shares_budget": 3}],
        budget_usd=1000,
        held_positions={"AAA": {"shares": 5, "price": 100}},
        apply_timing="Next session",
    )
    assert summary["planned_sells"] == [
        {"symbol": "AAA", "shares": 2, "price": 100, "value_usd": 200,
         "removed_from_list": False}
    ]
