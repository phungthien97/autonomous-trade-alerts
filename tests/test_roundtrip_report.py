import json

from app.live.roundtrip_report import build_report, reconstruct_cycles


def _event(ts, side, qty, price, expected, decision, commission=0.35, reason="Trailing rule signal"):
    return {
        "ts": ts,
        "event_type": "fill",
        "payload": {
            "symbol": "AAA",
            "side": side,
            "filled_qty": qty,
            "avg_price": price,
            "expected_price": expected,
            "decision_price": decision,
            "commission": commission,
            "estimated_fees": 1.0,
            "signal_reason": reason,
            "source": "Automatic",
            "sleeve": "Base",
            "price_source": "ibkr_confirmed_minute_trade_close",
            "decision_price_source": "ibkr_confirmed_hourly_trade_close",
        },
    }


def test_roundtrip_cost_decomposition_exact_for_equal_quantities():
    # Buy: decision 100, order ref 101, fill 102.
    # Sell: decision 110, order ref 109, fill 108.
    # Decision P&L +10; market-move cost +2; execution cost +2; gross +6.
    events = [
        _event("2027-01-04T15:00:00+00:00", "BUY", 10, 102, 101, 100),
        _event("2027-01-04T17:00:00+00:00", "SELL", 10, 108, 109, 110),
    ]
    report = reconstruct_cycles(events, sleeve_capital_usd=2000)
    row = report["cycles"][0]
    assert row["gross_pnl"] == 60
    assert row["decision_reference_pnl"] == 100
    assert row["decision_to_order_market_cost"] == 20
    assert row["order_to_fill_execution_cost"] == 20
    assert row["decomposition_residual"] == 0
    assert row["net_pnl"] == 59.3
    assert row["classification"] == "ordinary_signal"
    assert row["provenance_complete"] is True


def test_rapid_whipsaw_guardrail_and_operational_classification():
    events = [
        _event("2027-01-04T15:00:00+00:00", "BUY", 10, 100, 100, 100),
        _event("2027-01-04T16:00:00+00:00", "SELL", 10, 97, 97, 97, reason="Required sell to reach the new base allocation"),
    ]
    report = reconstruct_cycles(events, sleeve_capital_usd=2000)
    row = report["cycles"][0]
    assert row["classification"] == "allocation_or_ops_involved"
    assert row["rapid_whipsaw_loss"] is True
    assert report["summary"]["rapid_whipsaw_loss_count"] == 1
    assert report["summary"]["net_pnl_ordinary_signal_cycles"] == 0


def test_rapid_whipsaw_uses_trading_hours_across_overnight_gap():
    events = [
        _event("2027-01-04T20:30:00+00:00", "BUY", 10, 100, 100, 100),
        _event("2027-01-05T14:45:00+00:00", "SELL", 10, 97, 97, 97),
    ]
    report = reconstruct_cycles(events, sleeve_capital_usd=2000)
    row = report["cycles"][0]
    assert row["duration_hours"] > 2.0
    assert row["trading_duration_hours"] == 0.75
    assert row["rapid_whipsaw_loss"] is True


def test_missing_provenance_is_reported_not_guessed(tmp_path):
    row = _event("2027-01-04T15:00:00+00:00", "BUY", 1, 100, 100, 100)
    row["payload"].pop("decision_price")
    events = [row, _event("2027-01-04T18:00:00+00:00", "SELL", 1, 101, 101, 101)]
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    report = build_report(path, baseline_capital_usd=10_000, sleeve_count=5)
    cycle = report["cycles"][0]
    assert cycle["provenance_complete"] is False
    assert cycle["decision_reference_pnl"] is None
    assert report["summary"]["provenance_missing_fill_count"] == 1
    assert report["summary"]["stage1_hard_fail"] is True


def test_open_position_entry_costs_and_commissions_are_visible():
    events = [
        _event("2027-01-04T15:00:00+00:00", "BUY", 10, 102, 101, 100),
    ]
    report = reconstruct_cycles(events, sleeve_capital_usd=2000)
    row = report["open_positions"][0]
    assert row["buy_decision_reference_avg"] == 100
    assert row["buy_order_reference_avg"] == 101
    assert row["buy_fill_avg"] == 102
    assert row["buy_decision_to_order_market_cost"] == 10
    assert row["buy_order_to_fill_execution_cost"] == 10
    assert row["buy_decision_to_fill_market_cost"] == 20
    assert row["buy_actual_commissions"] == 0.35
    assert row["entry_cost_provenance_complete"] is True

    summary = report["summary"]
    assert summary["cycle_count"] == 0
    assert summary["actual_commissions"] == 0
    assert summary["all_actual_commissions"] == 0.35
    assert summary["all_estimated_or_modeled_fees"] == 1.0
    assert summary["open_position_buy_actual_commissions"] == 0.35
    assert summary["open_position_buy_decision_to_order_market_cost"] == 10
    assert summary["open_position_buy_order_to_fill_execution_cost"] == 10
    assert summary["open_position_entry_cost_incomplete_count"] == 0
