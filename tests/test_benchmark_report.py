from datetime import datetime, timezone

import pandas as pd
import pytest

from app.live.benchmark_report import (
    _regular_session_day_for_snapshot,
    adjusted_close_rows,
    bracketed_prices,
    compare_baseline_to_zsp,
)


def test_adjusted_close_rows_prefers_adjusted_close():
    frame = pd.DataFrame(
        {"Close": [100.0, 101.0], "Adj Close": [99.0, 102.0]},
        index=pd.to_datetime(["2027-01-04", "2027-01-05"]),
    )
    rows = adjusted_close_rows(frame)
    assert rows[0]["adj_close"] == 99.0
    assert rows[1]["adj_close"] == 102.0
    assert rows[0]["close"] == 100.0
    assert rows[1]["close"] == 101.0


def test_snapshot_session_selection_uses_early_close_boundary():
    at_close = datetime.fromisoformat("2026-11-27T18:00:00+00:00")  # 13:00 ET
    after_close = datetime.fromisoformat("2026-11-27T18:00:01+00:00")
    assert _regular_session_day_for_snapshot(at_close).isoformat() == "2026-11-27"
    assert _regular_session_day_for_snapshot(after_close) is None


def test_adjusted_close_rows_scales_open_by_distribution_adjustment():
    frame = pd.DataFrame(
        {
            "Open": [50.0, 101.0],
            "Close": [100.0, 101.0],
            "Adj Close": [99.0, 102.0],
        },
        index=pd.to_datetime(["2027-01-04", "2027-01-05"]),
    )
    rows = adjusted_close_rows(frame)
    assert rows[0]["adj_open"] == pytest.approx(49.5)
    assert rows[1]["adj_open"] == pytest.approx(101.0 * 102.0 / 101.0)


def test_bracketed_prices_uses_first_on_or_after_start_and_last_before_end():
    rows = [
        {"date": pd.Timestamp("2027-01-02").date(), "adj_close": 90},
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 100},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 110},
        {"date": pd.Timestamp("2027-01-12").date(), "adj_close": 120},
    ]
    out = bracketed_prices(rows, start_day=pd.Timestamp("2027-01-03").date(), end_day=pd.Timestamp("2027-01-09").date())
    assert out["start_adj_close"] == 100
    assert out["end_adj_close"] == 110
    assert out["total_return"] == 0.10000000000000009


def test_compare_baseline_to_zsp_includes_fx_and_conversion_cost_overlay():
    metadata = {
        "start_at_utc": "2027-01-04T14:00:00+00:00",
        "initial_capital_usd": 10_000,
    }
    values = [
        {
            "at_utc": "2027-01-04T21:00:00+00:00",
            "baseline_value_usd": 10_000,
            "usd_cad_rate": 1.40,
        },
        {
            "at_utc": "2027-01-08T21:00:00+00:00",
            "baseline_value_usd": 10_300,
            "usd_cad_rate": 1.40,
        },
    ]
    zsp = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 100},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 101.5},
    ]
    fx = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 1.40},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 1.40},
    ]
    report = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        fx_rows=fx,
        as_of_utc=datetime(2027, 1, 9, tzinfo=timezone.utc),
    )
    assert report["status"] == "ok"
    assert report["bot_usd_return"] == pytest.approx(0.03)
    assert report["bot_cad_return"] == pytest.approx(0.03)
    assert report["bot_cad_return_after_estimated_conversion"] < 0.03
    assert report["zsp"]["total_return"] == pytest.approx(0.015)
    assert report["excess_vs_zsp_cad"] > 0
    assert report["beats_zsp_cad"] is True


def test_compare_baseline_to_zsp_uses_first_adjusted_open_when_available():
    metadata = {
        "start_at_utc": "2027-01-04T14:35:00+00:00",
        "initial_capital_usd": 10_000,
    }
    values = [
        {"at_utc": "2027-01-04T21:00:00+00:00", "baseline_value_usd": 10_000, "usd_cad_rate": 1.4},
        {"at_utc": "2027-01-08T21:00:00+00:00", "baseline_value_usd": 10_000, "usd_cad_rate": 1.4},
    ]
    zsp = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_open": 99.0, "adj_close": 100.0},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_open": 101.0, "adj_close": 101.0},
    ]
    report = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        as_of_utc=datetime(2027, 1, 9, tzinfo=timezone.utc),
    )
    assert report["zsp"]["start_price_field"] == "adj_open"
    assert report["zsp"]["start_price"] == pytest.approx(99.0)
    assert report["zsp"]["total_return"] == pytest.approx(101.0 / 99.0 - 1.0)


def test_independent_market_fx_is_preferred_over_stale_broker_ledger():
    metadata = {
        "start_at_utc": "2027-01-04T14:00:00+00:00",
        "initial_capital_usd": 10_000,
    }
    values = [
        {"at_utc": "2027-01-04T21:00:00+00:00", "baseline_value_usd": 10_000, "usd_cad_rate": 1.0},
        {"at_utc": "2027-01-08T21:00:00+00:00", "baseline_value_usd": 10_300, "usd_cad_rate": 1.0},
    ]
    zsp = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 100.0},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 100.0},
    ]
    fx = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 1.40},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 1.50},
    ]

    report = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        fx_rows=fx,
        as_of_utc=datetime(2027, 1, 9, tzinfo=timezone.utc),
    )

    assert report["fx"]["source"] == "independent_yfinance_usdcad"
    assert report["start_usd_cad_rate"] == pytest.approx(1.40)
    assert report["end_usd_cad_rate"] == pytest.approx(1.50)
    assert report["fx"]["broker_start_rate"] == pytest.approx(1.0)
    assert report["fx"]["broker_end_rate"] == pytest.approx(1.0)
    assert report["bot_cad_return"] == pytest.approx(1.03 * 1.50 / 1.40 - 1.0)


def test_missing_independent_fx_falls_back_to_broker_with_preliminary_label():
    metadata = {
        "start_at_utc": "2027-01-04T14:00:00+00:00",
        "initial_capital_usd": 10_000,
    }
    values = [
        {"at_utc": "2027-01-04T21:00:00+00:00", "baseline_value_usd": 10_000, "usd_cad_rate": 1.40},
        {"at_utc": "2027-01-08T21:00:00+00:00", "baseline_value_usd": 10_300, "usd_cad_rate": 1.40},
    ]
    zsp = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 100.0},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 100.0},
    ]

    report = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        fx_rows=[],
        as_of_utc=datetime(2027, 1, 9, tzinfo=timezone.utc),
    )

    assert report["fx"]["source"] == "broker_ledger_snapshot_fallback"
    assert report["fx"]["fallback_reason"] == "independent_fx_rows_unavailable"
    assert report["comparison_preliminary"] is True
    assert "beats_zsp_cad" not in report
    assert report["beats_zsp_cad_preliminary"] is True
    assert any("broker ledger fallback" in row for row in report["preliminary_reasons"])


def test_same_session_comparison_is_preliminary_until_regular_close():
    metadata = {
        "start_at_utc": "2027-01-04T14:00:00+00:00",
        "initial_capital_usd": 10_000,
    }
    values = [
        {"at_utc": "2027-01-04T21:00:00+00:00", "baseline_value_usd": 10_000, "usd_cad_rate": 1.40},
        {"at_utc": "2027-01-08T18:00:00+00:00", "baseline_value_usd": 10_300, "usd_cad_rate": 1.40},
    ]
    zsp = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 100.0},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 100.0},
    ]
    fx = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 1.40},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 1.40},
    ]

    preliminary = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        fx_rows=fx,
        as_of_utc=datetime(2027, 1, 8, 18, 0, tzinfo=timezone.utc),
    )
    assert preliminary["comparison_preliminary"] is True
    assert "beats_zsp_cad" not in preliminary
    assert preliminary["beats_zsp_cad_preliminary"] is True
    assert "benchmark end session is incomplete or unproven" in preliminary["preliminary_reasons"]

    complete = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        fx_rows=fx,
        as_of_utc=datetime(2027, 1, 8, 21, 1, tzinfo=timezone.utc),
    )
    assert complete["comparison_preliminary"] is False
    assert complete["beats_zsp_cad"] is True
    assert "beats_zsp_cad_preliminary" not in complete


def test_adjusted_close_rows_ignores_nonfinite_holiday_rows():
    frame = pd.DataFrame(
        {"Close": [1.44, float("nan")], "Adj Close": [1.44, float("nan")]},
        index=pd.to_datetime(["2026-12-31", "2027-01-01"]),
    )

    rows = adjusted_close_rows(frame, ticker="USDCAD=X")

    assert len(rows) == 1
    assert rows[0]["date"].isoformat() == "2026-12-31"


def test_bracketed_prices_ignores_nonfinite_end_rows():
    rows = [
        {"date": pd.Timestamp("2026-12-31").date(), "adj_close": 1.44},
        {"date": pd.Timestamp("2027-01-01").date(), "adj_close": float("nan")},
    ]

    out = bracketed_prices(
        rows,
        start_day=pd.Timestamp("2026-12-31").date(),
        end_day=pd.Timestamp("2027-01-01").date(),
    )

    assert out is not None
    assert out["end_date"] == "2026-12-31"
    assert out["end_adj_close"] == pytest.approx(1.44)


def test_non_rth_snapshots_do_not_move_benchmark_end_to_holiday():
    metadata = {
        "start_at_utc": "2026-12-31T14:30:00+00:00",
        "initial_capital_usd": 10_000,
    }
    values = [
        {
            "at_utc": "2026-12-31T20:58:00+00:00",
            "baseline_value_usd": 10_050,
            "usd_cad_rate": 1.40,
        },
        {
            # 23:59 in New York on Dec 31 but already Jan 1 in UTC. This is
            # outside regular hours and must not become the benchmark end.
            "at_utc": "2027-01-01T04:59:00+00:00",
            "baseline_value_usd": 9_999,
            "usd_cad_rate": 1.50,
        },
    ]
    zsp = [
        {"date": pd.Timestamp("2026-12-31").date(), "adj_open": 100.0, "adj_close": 101.0},
    ]
    fx = [
        {"date": pd.Timestamp("2026-12-31").date(), "adj_close": 1.44},
        {"date": pd.Timestamp("2027-01-01").date(), "adj_close": float("nan")},
    ]

    report = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        fx_rows=fx,
        as_of_utc=datetime(2027, 1, 2, tzinfo=timezone.utc),
    )

    assert report["status"] == "ok"
    assert report["latest_snapshot_at_utc"] == "2026-12-31T20:58:00+00:00"
    assert report["latest_value_usd"] == pytest.approx(10_050)
    assert report["zsp"]["end_date"] == "2026-12-31"
    assert report["fx"]["source"] == "independent_yfinance_usdcad"
    assert report["fx"]["end_as_of_date"] == "2026-12-31"
    assert report["valuation_snapshot_selection"]["excluded_non_regular_session_row_count"] == 1
    assert report["comparison_preliminary"] is False


def _fill_event(ts, side, qty, price, commission=1.0, symbol="AAA"):
    return {
        "ts": ts,
        "event_type": "fill",
        "payload": {
            "symbol": symbol,
            "side": side,
            "filled_qty": qty,
            "avg_price": price,
            "commission": commission,
        },
    }


def test_independent_session_close_revaluation_replaces_stale_worker_endpoint():
    metadata = {
        "start_at_utc": "2027-01-04T14:00:00+00:00",
        "initial_capital_usd": 10_000,
    }
    values = [
        {"at_utc": "2027-01-04T21:00:00+00:00", "baseline_value_usd": 10_000, "usd_cad_rate": 1.4},
        {"at_utc": "2027-01-08T20:58:00+00:00", "baseline_value_usd": 10_000, "usd_cad_rate": 1.4},
    ]
    events = [_fill_event("2027-01-05T15:00:00+00:00", "BUY", 10, 100.0)]
    zsp = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 100.0},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 100.0},
    ]
    fx = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 1.4},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 1.4},
    ]
    closes = {"AAA": [{"date": pd.Timestamp("2027-01-08").date(), "close": 110.0}]}

    report = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        fx_rows=fx,
        audit_events=events,
        symbol_close_rows=closes,
        as_of_utc=datetime(2027, 1, 9, tzinfo=timezone.utc),
    )

    endpoint = report["bot_valuation"]["independent_endpoint"]
    assert report["bot_valuation"]["endpoint_method"] == "independent_yfinance_raw_session_close_revaluation"
    assert endpoint["cash_basis_usd"] == pytest.approx(8_999.0)
    assert endpoint["marked_position_value_usd"] == pytest.approx(1_100.0)
    assert endpoint["value_usd"] == pytest.approx(10_099.0)
    assert report["latest_value_usd"] == pytest.approx(10_099.0)
    assert report["latest_worker_snapshot_value_usd"] == pytest.approx(10_000.0)
    assert report["bot_valuation"]["worker_minus_endpoint_usd"] == pytest.approx(-99.0)
    assert report["bot_usd_return"] == pytest.approx(0.0099)
    assert report["comparison_preliminary"] is False

    before_close = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        fx_rows=fx,
        audit_events=events,
        symbol_close_rows=closes,
        as_of_utc=datetime(2027, 1, 8, 20, 0, tzinfo=timezone.utc),
    )
    assert before_close["bot_valuation"]["endpoint_method"] == "worker_snapshot_fallback"
    assert before_close["comparison_preliminary"] is True


def test_missing_independent_close_uses_worker_fallback_and_is_preliminary():
    metadata = {
        "start_at_utc": "2027-01-04T14:00:00+00:00",
        "initial_capital_usd": 10_000,
    }
    values = [
        {"at_utc": "2027-01-04T21:00:00+00:00", "baseline_value_usd": 10_000, "usd_cad_rate": 1.4},
        {"at_utc": "2027-01-08T20:58:00+00:00", "baseline_value_usd": 10_100, "usd_cad_rate": 1.4},
    ]
    events = [_fill_event("2027-01-05T15:00:00+00:00", "BUY", 10, 100.0)]
    zsp = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 100.0},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 100.0},
    ]
    fx = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 1.4},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 1.4},
    ]

    report = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        fx_rows=fx,
        audit_events=events,
        symbol_close_rows={"AAA": []},
        as_of_utc=datetime(2027, 1, 9, tzinfo=timezone.utc),
    )

    assert report["bot_valuation"]["endpoint_method"] == "worker_snapshot_fallback"
    assert report["bot_valuation"]["independent_endpoint"]["missing_close_symbols"] == ["AAA"]
    assert report["latest_value_usd"] == pytest.approx(10_100.0)
    assert report["comparison_preliminary"] is True
    assert any("independent endpoint valuation incomplete" in row for row in report["preliminary_reasons"])


def test_missing_commission_makes_independent_endpoint_incomplete():
    metadata = {
        "start_at_utc": "2027-01-04T14:00:00+00:00",
        "initial_capital_usd": 10_000,
    }
    values = [
        {"at_utc": "2027-01-04T21:00:00+00:00", "baseline_value_usd": 10_000, "usd_cad_rate": 1.4},
        {"at_utc": "2027-01-08T20:58:00+00:00", "baseline_value_usd": 10_100, "usd_cad_rate": 1.4},
    ]
    events = [_fill_event("2027-01-05T15:00:00+00:00", "BUY", 10, 100.0, commission=None)]
    zsp = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 100.0},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 100.0},
    ]
    fx = [
        {"date": pd.Timestamp("2027-01-04").date(), "adj_close": 1.4},
        {"date": pd.Timestamp("2027-01-08").date(), "adj_close": 1.4},
    ]
    closes = {"AAA": [{"date": pd.Timestamp("2027-01-08").date(), "close": 110.0}]}

    report = compare_baseline_to_zsp(
        metadata=metadata,
        value_rows=values,
        zsp_rows=zsp,
        fx_rows=fx,
        audit_events=events,
        symbol_close_rows=closes,
        as_of_utc=datetime(2027, 1, 9, tzinfo=timezone.utc),
    )

    endpoint = report["bot_valuation"]["independent_endpoint"]
    assert endpoint["commission_data_complete"] is False
    assert endpoint["end_data_complete"] is False
    assert report["bot_valuation"]["endpoint_method"] == "worker_snapshot_fallback"
    assert report["comparison_preliminary"] is True


def test_adjusted_close_rows_does_not_mislabel_adjusted_close_as_raw_close():
    frame = pd.DataFrame(
        {"Adj Close": [99.0], "Open": [50.0]},
        index=pd.to_datetime(["2027-01-04"]),
    )

    rows = adjusted_close_rows(frame)

    assert rows[0]["adj_close"] == 99.0
    assert "close" not in rows[0]
    assert rows[0]["adj_open"] == pytest.approx(50.0)
