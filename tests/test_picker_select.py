from app.picker.rank import select_symbols


def test_select_symbols_ranks_by_strategy_profit_without_buy_hold_gate() -> None:
    rows = [
        # High edge but tiny profit — should rank below bigger profits
        {"symbol": "COHR", "edge": 0.25, "strategy_return": 0.01, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        # Negative edge despite big profit — eligible because edge is diagnostic-only
        {"symbol": "MRNA", "edge": -0.20, "strategy_return": 0.50, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        # Negative strategy despite positive edge (SKYD-style) — excluded
        {"symbol": "SKYD", "edge": 0.23, "strategy_return": -0.09, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "P", "edge": 0.10, "strategy_return": 0.29, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "FICO", "edge": 0.35, "strategy_return": 0.16, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "HUM", "edge": 0.06, "strategy_return": 0.15, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "AMGN", "edge": 0.01, "strategy_return": 0.14, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "VLO", "edge": 0.05, "strategy_return": 0.12, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "SKIP", "edge": 0.40, "strategy_return": 0.99, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": True},
    ]
    selected = select_symbols(rows, max_n=5)
    assert [s.symbol for s in selected] == ["MRNA", "P", "FICO", "HUM", "AMGN"]
    assert selected[0].edge < 0
    assert all(s.strategy_return >= 0 for s in selected)


def test_select_symbols_all_negative_edge_can_still_be_selected() -> None:
    rows = [
        {"symbol": "X", "edge": -0.1, "strategy_return": 0.5, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "Y", "edge": -0.2, "strategy_return": 0.4, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
    ]
    assert [row.symbol for row in select_symbols(rows)] == ["X", "Y"]


def test_select_symbols_negative_strategy_excluded_even_with_edge() -> None:
    rows = [
        {"symbol": "SKYD", "edge": 0.23, "strategy_return": -0.09, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "FICO", "edge": 0.35, "strategy_return": 0.16, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
    ]
    selected = select_symbols(rows, max_n=5)
    assert [s.symbol for s in selected] == ["FICO"]


def test_select_symbols_tie_break_symbol_without_buy_hold_edge() -> None:
    rows = [
        {"symbol": "BB", "edge": 0.05, "strategy_return": 0.2, "buy_rise": 0.01, "sell_drop": 0.02, "skipped": False},
        {"symbol": "AA", "edge": 0.10, "strategy_return": 0.2, "buy_rise": 0.01, "sell_drop": 0.02, "skipped": False},
        {"symbol": "CC", "edge": 0.01, "strategy_return": 0.2, "buy_rise": 0.01, "sell_drop": 0.02, "skipped": False},
    ]
    selected = select_symbols(rows, max_n=3)
    # Same strategy_return → alphabetical ticker.
    assert [s.symbol for s in selected] == ["AA", "BB", "CC"]


def test_select_symbols_priority_cash_skips_unaffordable_and_fills_from_list() -> None:
    rows = [
        {"symbol": "RICH", "edge": 0.5, "strategy_return": 0.9, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "A", "edge": 0.1, "strategy_return": 0.5, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "B", "edge": 0.1, "strategy_return": 0.4, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "C", "edge": 0.1, "strategy_return": 0.3, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "D", "edge": 0.1, "strategy_return": 0.2, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "E", "edge": 0.1, "strategy_return": 0.1, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
    ]
    prices = {"RICH": 5000.0, "A": 100.0, "B": 100.0, "C": 100.0, "D": 100.0, "E": 100.0}
    selected = select_symbols(rows, max_n=5, prices=prices, total_cash=1000.0)
    assert [s.symbol for s in selected] == ["A", "B", "C", "D", "E"]
    assert all(s.allocated_cash and s.allocated_cash >= 100.0 for s in selected)


def test_select_symbols_priority_cash_stretches_top_name() -> None:
    rows = [
        {"symbol": "P", "edge": 0.1, "strategy_return": 0.5, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
        {"symbol": "HUM", "edge": 0.1, "strategy_return": 0.4, "buy_rise": 0.02, "sell_drop": 0.03, "skipped": False},
    ]
    selected = select_symbols(
        rows,
        max_n=2,
        prices={"P": 800.0, "HUM": 400.0},
        total_cash=1200.0,
    )
    assert [s.symbol for s in selected] == ["P", "HUM"]
    assert selected[0].shares_budget == 1
    assert selected[0].allocated_cash is not None and selected[0].allocated_cash >= 800.0
    assert selected[1].allocated_cash is not None and selected[1].allocated_cash >= 400.0
    assert abs(sum(s.allocated_cash or 0 for s in selected) - 1200.0) < 0.02
