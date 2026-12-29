from app.picker.bars import MonthlyWindowCloses
from app.picker.six_month import (
    SixMonthCandidate,
    can_buy_one_share_after_costs,
    rank_candidates,
    rank_six_month_candidate,
    select_six_month,
)


def _windows():
    return [
        MonthlyWindowCloses(
            month=f"2026-{i:02d}",
            opt_closes=[100, 101],
            score_closes=[100, 101],
            opt_seed_closes=[100] * 20,
            score_seed_closes=[100] * 20,
        )
        for i in range(1, 7)
    ]


def _candidate(symbol, ret, count=5, cap=None):
    return SixMonthCandidate(
        symbol=symbol,
        skipped=False,
        profitable_months=count,
        compounded_return=ret,
        market_cap=cap,
    )


def test_rank_candidate_requires_six_months():
    result = rank_six_month_candidate("ABC", _windows()[:5], candidate_budget=500, latest_price=100)
    assert result.skipped and result.reason == "needs_six_months:got_5"


def test_rank_candidate_gates_and_compounds_returns(monkeypatch):
    import app.picker.six_month as module

    returns = [0.10, 0.02, -0.01, 0.04, 0.03, 0.05]
    index = iter(returns)

    class FakeResult:
        skipped = False
        reason = ""
        buy_rise = 0.02
        sell_drop = 0.03
        edge = 0.0
        bh_return = 0.0

        def as_dict(self):
            value = next(index)
            return {"skipped": False, "strategy_return": value, "bh_return": 0.0,
                    "buy_rise": self.buy_rise, "sell_drop": self.sell_drop}

    monkeypatch.setattr(module, "rank_one_symbol", lambda *a, **k: FakeResult())
    result = rank_six_month_candidate("ABC", _windows(), candidate_budget=500, latest_price=100)
    assert result.skipped is False
    assert result.profitable_months == 5
    assert result.compounded_return == pytest.approx(1.10 * 1.02 * .99 * 1.04 * 1.03 * 1.05 - 1)
    assert result.buy_rise == .02 and result.sell_drop == .03


def test_rank_candidate_reports_insufficient_affordability():
    assert not can_buy_one_share_after_costs(100, 50)
    result = rank_six_month_candidate("ABC", _windows(), candidate_budget=50, latest_price=100)
    assert result.skipped and result.reason == "cannot_afford_one_share_after_costs"


def test_rank_ties_use_count_market_cap_then_alphabetical():
    rows = [
        _candidate("Z", .5, 5, 100),
        _candidate("B", .5, 6, 1),
        _candidate("A", .5, 5, 200),
        _candidate("C", .5, 5, 200),
        _candidate("HIGH", .6, 4, 1),
    ]
    assert [c.symbol for c in rank_candidates(rows)] == ["HIGH", "B", "A", "C", "Z"]
    assert [c.symbol for c in rank_candidates([_candidate("Z", .5), _candidate("A", .5)])] == ["A", "Z"]


def test_selection_allocates_by_rank_and_skips_unaffordable_names():
    rows = [_candidate("A", .6), _candidate("B", .5), _candidate("C", .4)]
    selected = select_six_month(rows, prices={"A": 1000, "B": 10, "C": 20}, total_cash=100, max_n=2)
    assert [row[0].symbol for row in selected] == ["B", "C"]


import pytest


@pytest.mark.parametrize(
    ("returns", "reason"),
    [
        ([.1, .1, -.1, -.1, -.1, .01], "fewer_than_four_profitable_months"),
        ([.01, -.9, .01, .01, .01, .01], "non_positive_compounded_return"),
        ([.1, .1, .1, .1, .1, -.01], "latest_month_not_positive"),
    ],
)
def test_candidate_rejects_each_return_gate(monkeypatch, returns, reason):
    import app.picker.six_month as module

    values = iter(returns)

    class FakeResult:
        skipped = False
        reason = ""
        buy_rise = .02
        sell_drop = .03

        def as_dict(self):
            return {"skipped": False, "strategy_return": next(values), "bh_return": 0,
                    "buy_rise": self.buy_rise, "sell_drop": self.sell_drop}

    monkeypatch.setattr(module, "rank_one_symbol", lambda *a, **k: FakeResult())
    result = rank_six_month_candidate("ABC", _windows(), candidate_budget=500, latest_price=100)
    assert result.skipped and result.reason == reason
