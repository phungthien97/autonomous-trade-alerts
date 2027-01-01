import json
from datetime import datetime, timezone
import pytest

from app.fees.calibration import (
    calibrate_weekly_slippage,
    current_slippage_bps,
    infer_commission_plan_from_fill,
    measure_fill_slippage_bps,
)


def _record(path, event, payload, stamp):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"ts": stamp.isoformat(), "event_type": event, "payload": payload}) + "\n")


def test_measures_adverse_buy_and_sell_slippage_only():
    assert measure_fill_slippage_bps({"side": "BUY", "expected_price": 100, "avg_price": 100.1, "price_source": "ibkr_confirmed_minute_trade_close", "price_data_delay_class": "realtime_like"}) == pytest.approx(10)
    assert measure_fill_slippage_bps({"side": "SELL", "expected_price": 100, "avg_price": 99.9, "price_source": "ibkr_confirmed_minute_trade_close", "price_data_delay_class": "realtime_like"}) > 9
    assert measure_fill_slippage_bps({"side": "BUY", "expected_price": 100, "avg_price": 99.9, "price_source": "ibkr_confirmed_minute_trade_close", "price_data_delay_class": "realtime_like"}) == 0


def test_needs_two_distinct_account_fills_then_uses_median(tmp_path):
    from datetime import timedelta
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    path = tmp_path / "accounts" / "U1" / "live" / "audit" / "events.jsonl"
    _record(path, "fill", {"order_id": "1", "side": "BUY", "expected_price": 100, "avg_price": 100.1, "price_source": "ibkr_confirmed_minute_trade_close", "price_data_delay_class": "realtime_like"}, now)
    _record(path, "fill", {"order_id": "3", "side": "BUY", "expected_price": 100, "avg_price": 100.2, "price_source": "ibkr_confirmed_minute_trade_close", "price_data_delay_class": "realtime_like"}, now)
    _record(path, "partial", {"order_id": "2", "side": "SELL", "expected_price": 100, "avg_price": 99.9, "price_source": "ibkr_confirmed_minute_trade_close", "price_data_delay_class": "realtime_like"}, now)
    # Repeated status for order 1 is one actual fill, not a second order.
    _record(path, "fill", {"order_id": "1", "side": "BUY", "expected_price": 100, "avg_price": 100.1, "price_source": "ibkr_confirmed_minute_trade_close", "price_data_delay_class": "realtime_like"}, now)
    first = calibrate_weekly_slippage(tmp_path, now=now)
    assert first["status"] == "updated"
    assert first["assumption_buy_bps"] == pytest.approx(15)
    assert first["assumption_sell_bps"] == 5.0
    # Next week's sell median pools two accounts; identical order IDs stay distinct.
    now = now + timedelta(days=8)
    other = tmp_path / "accounts" / "U2" / "live" / "audit" / "events.jsonl"
    _record(other, "fill", {"order_id": "2", "side": "SELL", "expected_price": 100, "avg_price": 99.8, "price_source": "ibkr_confirmed_minute_trade_close", "price_data_delay_class": "realtime_like"}, now)
    _record(path, "fill", {"order_id": "3", "side": "SELL", "expected_price": 100, "avg_price": 99.8, "price_source": "ibkr_confirmed_minute_trade_close", "price_data_delay_class": "realtime_like"}, now)
    second = calibrate_weekly_slippage(tmp_path, now=now)
    assert second["status"] == "updated"
    assert second["fill_count"] == 2
    assert second["buy_fill_count"] == 0 and second["sell_fill_count"] == 2
    assert second["assumption_buy_bps"] == pytest.approx(15)
    assert second["assumption_sell_bps"] > 14
    assert current_slippage_bps(tmp_path, "BUY") == second["assumption_buy_bps"]


def test_delayed_reference_fill_is_excluded_from_execution_slippage() -> None:
    fill = {
        "side": "BUY",
        "expected_price": 100.0,
        "avg_price": 100.5,
        "price_source": "ibkr_confirmed_minute_trade_close",
        "price_data_delay_class": "delayed_accepted",
        "price_age_after_end_seconds": 960.0,
    }
    assert measure_fill_slippage_bps(fill) is None


def test_stale_reference_fill_is_excluded_even_without_delay_label() -> None:
    fill = {
        "side": "BUY",
        "expected_price": 100.0,
        "avg_price": 100.5,
        "price_source": "ibkr_confirmed_minute_trade_close",
        "price_age_after_end_seconds": 960.0,
    }
    assert measure_fill_slippage_bps(fill) is None


def test_realtime_reference_fill_remains_in_execution_slippage() -> None:
    fill = {
        "side": "BUY",
        "expected_price": 100.0,
        "avg_price": 100.1,
        "price_source": "ibkr_confirmed_minute_trade_close",
        "price_data_delay_class": "realtime_like",
        "price_age_after_end_seconds": 60.0,
    }
    assert measure_fill_slippage_bps(fill) == pytest.approx(10.0)


def test_unlabelled_legacy_fill_is_excluded_from_execution_slippage() -> None:
    fill = {"side": "BUY", "expected_price": 100.0, "avg_price": 100.5}
    assert measure_fill_slippage_bps(fill) is None

def test_infers_fixed_plan_from_production_style_billed_fills():
    seven_share = {
        "side": "BUY",
        "filled_qty": 7.0,
        "avg_price": 269.11,
        "commission": 1.000021,
    }
    nine_share = {
        "side": "BUY",
        "filled_qty": 9.0,
        "avg_price": 213.43,
        "commission": 1.000027,
    }
    assert infer_commission_plan_from_fill(seven_share)["plan"] == "fixed"
    assert infer_commission_plan_from_fill(nine_share)["plan"] == "fixed"


def test_infers_tiered_plan_from_matching_billed_fill():
    fill = {
        "side": "BUY",
        "filled_qty": 7.0,
        "avg_price": 269.11,
        "commission": 0.35167825,
    }
    inferred = infer_commission_plan_from_fill(fill)
    assert inferred["plan"] == "tiered"
    assert inferred["error"] == pytest.approx(0.0)


def test_ambiguous_or_unmatched_commission_does_not_infer_plan():
    assert infer_commission_plan_from_fill({
        "side": "BUY",
        "filled_qty": 7.0,
        "avg_price": 269.11,
        "commission": 0.75,
    }) is None
    assert infer_commission_plan_from_fill({
        "side": "BUY",
        "filled_qty": 7.0,
        "avg_price": 269.11,
    }) is None


def test_weekly_calibration_infers_fixed_plan_even_when_slippage_is_delayed(tmp_path):
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    path = tmp_path / "accounts" / "U1" / "live" / "audit" / "events.jsonl"
    common = {
        "side": "BUY",
        "price_source": "ibkr_confirmed_minute_trade_close",
        "price_data_delay_class": "delayed_accepted",
    }
    _record(path, "fill", {**common, "order_id": "2868", "filled_qty": 7.0, "avg_price": 269.11, "commission": 1.000021}, now)
    _record(path, "fill", {**common, "order_id": "2870", "filled_qty": 9.0, "avg_price": 213.43, "commission": 1.000027}, now)
    result = calibrate_weekly_slippage(tmp_path, now=now)
    assert result["commission_plan"] == "fixed"
    assert result["commission_plan_source"] == "inferred_from_billed_fills"
    assert result["commission_inference_fill_count"] == 2
    assert result["commission_plan_mean_abs_error_usd"] == pytest.approx(0.0)
    assert result["fill_count"] == 0


def test_default_schedule_reads_inferred_commission_plan(tmp_path, monkeypatch):
    from app import paths
    from app.fees import default_ibkr_us_stock_schedule

    state = tmp_path / "state_picker" / "slippage_calibration.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"commission_plan": "tiered"}), encoding="utf-8")
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    assert default_ibkr_us_stock_schedule().plan == "tiered"

def test_partial_fill_rows_do_not_drive_commission_plan_inference(tmp_path):
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    path = tmp_path / "accounts" / "U1" / "live" / "audit" / "events.jsonl"
    payload = {
        "side": "BUY",
        "order_id": "2868",
        "filled_qty": 7.0,
        "avg_price": 269.11,
        "commission": 1.000021,
    }
    _record(path, "partial", payload, now)
    _record(path, "partial", {**payload, "order_id": "2870", "filled_qty": 9.0, "avg_price": 213.43, "commission": 1.000027}, now)
    result = calibrate_weekly_slippage(tmp_path, now=now)
    assert result["commission_inference_fill_count"] == 0
    assert result["commission_plan"] == "fixed"
    assert result["commission_plan_source"] == "conservative_fixed_default"
