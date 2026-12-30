import json
from datetime import datetime, timezone

from app.live.baseline_validation import (
    append_baseline_value,
    baseline_value_snapshot,
    load_baseline_values,
    write_baseline_metadata,
)


def _fill(ts, side, qty, price, commission=0.35):
    return {
        "ts": ts,
        "event_type": "fill",
        "payload": {
            "symbol": "AAA",
            "side": side,
            "filled_qty": qty,
            "avg_price": price,
            "commission": commission,
            "expected_price": price,
            "decision_price": price,
            "price_source": "ibkr_confirmed_minute_trade_close",
            "decision_price_source": "ibkr_confirmed_hourly_trade_close",
        },
    }


def test_virtual_wallet_value_includes_cash_time_and_open_position(tmp_path):
    meta = write_baseline_metadata(
        tmp_path / "baseline_validation.json",
        start_at_utc=datetime(2027, 1, 4, 14, 0, tzinfo=timezone.utc),
        initial_capital_usd=10_000,
        symbols=["AAA", "BBB"],
    )
    events = tmp_path / "events.jsonl"
    rows = [_fill("2027-01-04T15:00:00+00:00", "BUY", 10, 100)]
    events.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    snap = baseline_value_snapshot(
        events_path=events,
        metadata=meta,
        positions={"AAA": 10},
        marks={"AAA": 110},
        at_utc=datetime(2027, 1, 4, 16, 0, tzinfo=timezone.utc),
        usd_cad_rate=1.4,
    )
    assert snap["cash_basis_usd"] == 9000 - 0.35
    assert snap["position_value_usd"] == 1100
    assert snap["baseline_value_usd"] == 10100 - 0.35
    assert snap["baseline_value_cad"] == (10100 - 0.35) * 1.4

    path = tmp_path / "baseline_value.csv"
    append_baseline_value(path, snap)
    loaded = load_baseline_values(path)
    assert loaded[0]["baseline_value_usd"] == snap["baseline_value_usd"]
    assert loaded[0]["usd_cad_rate"] == 1.4


def test_pre_start_fills_are_ignored(tmp_path):
    meta = write_baseline_metadata(
        tmp_path / "baseline_validation.json",
        start_at_utc=datetime(2027, 1, 4, 14, 0, tzinfo=timezone.utc),
        initial_capital_usd=10_000,
        symbols=["AAA"],
    )
    events = tmp_path / "events.jsonl"
    rows = [_fill("2027-01-04T13:00:00+00:00", "BUY", 10, 100)]
    events.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    snap = baseline_value_snapshot(
        events_path=events,
        metadata=meta,
        positions={},
        marks={},
        at_utc=datetime(2027, 1, 4, 16, 0, tzinfo=timezone.utc),
    )
    assert snap["cash_basis_usd"] == 10_000
    assert snap["fill_count"] == 0
