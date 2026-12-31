import pandas as pd
import pytest

from app.live.benchmark_report import (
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
    report = compare_baseline_to_zsp(metadata=metadata, value_rows=values, zsp_rows=zsp)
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
    report = compare_baseline_to_zsp(metadata=metadata, value_rows=values, zsp_rows=zsp)
    assert report["zsp"]["start_price_field"] == "adj_open"
    assert report["zsp"]["start_price"] == pytest.approx(99.0)
    assert report["zsp"]["total_return"] == pytest.approx(101.0 / 99.0 - 1.0)
