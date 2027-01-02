import gzip
import json
from datetime import datetime, timezone

import pytest

from app.live.baseline_report import (
    allocation_target_efficiency,
    build_baseline_status_report,
    negative_edge_roundtrip_diagnostics,
    signal_decision_summary,
)
from app.live.baseline_validation import baseline_stage_schedule, regular_session_close_utc, regular_session_dates_from


def test_negative_edge_diagnostics_splits_closed_signal_cycles(tmp_path):
    live_dir = tmp_path / "live"
    picker_dir = tmp_path / "picker"
    ranking_dir = picker_dir / "ranking_runs"
    ranking_dir.mkdir(parents=True)
    live_dir.mkdir()
    (picker_dir / "active_selection.json").write_text(json.dumps({"run_id": "run1"}), encoding="utf-8")
    (ranking_dir / "run1.json.gz").write_bytes(gzip.compress(json.dumps({
        "selected": [
            {"symbol": "AAA", "edge": 0.05},
            {"symbol": "BBB", "edge": -0.02},
        ]
    }).encode("utf-8")))
    cycles = [
        {"symbol": "AAA", "classification": "ordinary_signal", "net_pnl": 30.0},
        {"symbol": "BBB", "classification": "ordinary_signal", "net_pnl": -10.0},
        {"symbol": "BBB", "classification": "allocation_or_ops_involved", "net_pnl": 100.0},
    ]
    report = negative_edge_roundtrip_diagnostics(state_dir=live_dir, cycles=cycles)
    assert report["status"] == "ok"
    assert report["negative_edge_symbols"] == ["BBB"]
    assert report["all_signal_net_pnl"] == 20.0
    assert report["excluding_negative_edge_net_pnl"] == 30.0
    assert report["negative_edge_net_pnl"] == -10.0


def test_regular_session_dates_skip_new_years_day():
    start = datetime.fromisoformat("2026-12-31T14:30:00+00:00")
    sessions = regular_session_dates_from(start, 3)
    assert [day.isoformat() for day in sessions] == ["2026-12-31", "2027-01-04", "2027-01-05"]


def test_regular_session_dates_and_close_use_early_close_time():
    before_close = datetime.fromisoformat("2026-11-27T17:59:00+00:00")  # 12:59 ET
    after_close = datetime.fromisoformat("2026-11-27T18:01:00+00:00")  # 13:01 ET
    assert regular_session_dates_from(before_close, 1)[0].isoformat() == "2026-11-27"
    assert regular_session_dates_from(after_close, 1)[0].isoformat() == "2026-11-30"
    assert regular_session_close_utc(regular_session_dates_from(before_close, 1)[0]).isoformat() == "2026-11-27T18:00:00+00:00"


def test_baseline_stage_schedule_has_exact_stage_boundaries():
    schedule = baseline_stage_schedule({
        "start_at_utc": "2026-12-31T14:30:00+00:00",
        "stage1_sessions": 10,
        "stage2_sessions": 30,
    })
    assert schedule["stage1"]["start_date"] == "2026-12-31"
    assert schedule["stage1"]["end_date"] == "2027-01-14"
    assert schedule["stage1"]["end_at_utc"] == "2027-01-14T21:00:00+00:00"
    assert schedule["stage2"]["start_date"] == "2027-01-15"
    assert schedule["stage2"]["end_date"] == "2027-03-01"
    assert len(schedule["stage1"]["dates"]) == 10
    assert len(schedule["stage2"]["dates"]) == 30


def test_allocation_target_efficiency_accepts_state_symbol_mapping():
    efficiency = allocation_target_efficiency({
        "allocation_target_set": {
            "target_set_id": "abc",
            "budget_usd": 10_000,
            "estimated_cost_usd": 8_100,
            "estimated_unallocated_usd": 1_900,
            "symbols": {
                "AAA": {"target_shares": 10, "reference_price": 400.0},
                "BBB": {"target_shares": 20, "reference_price": 200.0},
            },
        }
    })
    assert efficiency["status"] == "ok"
    assert efficiency["target_id"] == "abc"
    assert efficiency["target_share_notional_usd"] == pytest.approx(8_000)
    assert efficiency["target_share_cash_use_pct"] == pytest.approx(0.8)
    assert len(efficiency["symbols"]) == 2


def test_signal_decision_summary_counts_zero_quantity_and_unconfirmed():
    start = datetime.fromisoformat("2027-01-04T14:30:00+00:00")
    rows = [
        {
            "ts": "2027-01-04T15:00:00+00:00",
            "event_type": "signal_decision",
            "payload": {
                "symbol": "AAA",
                "side": "BUY",
                "plan": "can't afford 1 share",
                "quantity": None,
                "bar_complete": False,
            },
        }
    ]
    summary = signal_decision_summary(rows, start=start)
    assert summary["actionable_signal_count"] == 1
    assert summary["zero_quantity_buy_signal_count"] == 1
    assert summary["unconfirmed_or_forming_bar_decision_count"] == 1
    assert summary["missing_signal_provenance_count"] == 1


def _write_state_dir(tmp_path):
    state_dir = tmp_path / "live"
    audit_dir = state_dir / "audit"
    audit_dir.mkdir(parents=True)
    metadata = {
        "status": "active",
        "start_at_utc": "2026-12-31T14:30:00+00:00",
        "initial_capital_usd": 10_000,
        "sleeve_count": 5,
        "symbols": ["AAA", "BBB", "CCC", "DDD", "EEE"],
        "stage1_sessions": 10,
        "stage2_sessions": 30,
    }
    (state_dir / "baseline_validation.json").write_text(json.dumps(metadata), encoding="utf-8")
    (audit_dir / "events.jsonl").write_text("", encoding="utf-8")
    (state_dir / "state.json").write_text(json.dumps({}), encoding="utf-8")
    return state_dir


def test_baseline_status_report_has_stage_calendar_and_progress(tmp_path):
    state_dir = _write_state_dir(tmp_path)
    report = build_baseline_status_report(
        state_dir,
        now=datetime.fromisoformat("2026-12-31T15:00:00+00:00"),
        fetch_benchmark=False,
    )
    assert report["status"] == "ok"
    assert report["stage1"]["status"] == "in_progress"
    assert report["stage1"]["end_date"] == "2027-01-14"
    assert report["stage2"]["end_date"] == "2027-03-01"
    assert report["valuation"]["status"] == "no_valuation_snapshots"
    methodology = report["valuation_measurement_methodology"]
    assert methodology["raw_rows"] == "append_only_not_rewritten"
    assert "minute-oracle" in methodology["current_snapshot_method"]
    assert "independent Yahoo raw closes" in methodology["benchmark_endpoint_method"]
    assert report["whole_share_efficiency"]["zero_quantity_buy_signal_count"] == 0


def test_unconfirmed_signal_after_stage1_does_not_rewrite_stage1(tmp_path):
    state_dir = _write_state_dir(tmp_path)
    event = {
        "ts": "2027-01-15T15:00:00+00:00",
        "event_type": "signal_decision",
        "payload": {
            "symbol": "AAA",
            "side": "BUY",
            "decision_price": 100.0,
            "order_reference_price": 100.1,
            "order_reference_source": "minute",
            "order_reference_bar_ts": "2027-01-15T14:59:00+00:00",
            "order_reference_bar_end": "2027-01-15T15:00:00+00:00",
            "price_bar_ts": "2027-01-15T14:30:00+00:00",
            "price_bar_end": "2027-01-15T15:00:00+00:00",
            "price_captured_at": "2027-01-15T15:00:01+00:00",
            "price_confirmation": "later_bar_present",
            "bar_complete": False,
            "quantity": 1,
            "plan": "market buy",
        },
    }
    (state_dir / "audit" / "events.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    report = build_baseline_status_report(
        state_dir,
        now=datetime.fromisoformat("2027-01-15T16:00:00+00:00"),
        fetch_benchmark=False,
    )
    assert report["stage1"]["status"] != "failed"
    assert report["signal_quality"]["unconfirmed_or_forming_bar_decision_count"] == 1
    assert report["stage1_signal_quality"]["unconfirmed_or_forming_bar_decision_count"] == 0


def test_unconfirmed_actionable_signal_fails_stage1(tmp_path):
    state_dir = _write_state_dir(tmp_path)
    event = {
        "ts": "2026-12-31T15:00:00+00:00",
        "event_type": "signal_decision",
        "payload": {
            "symbol": "AAA",
            "side": "BUY",
            "reason": "test",
            "decision_price": 100.0,
            "order_reference_price": 100.1,
            "order_reference_source": "minute",
            "order_reference_bar_ts": "2026-12-31T14:59:00+00:00",
            "order_reference_bar_end": "2026-12-31T15:00:00+00:00",
            "price_bar_ts": "2026-12-31T14:30:00+00:00",
            "price_bar_end": "2026-12-31T15:00:00+00:00",
            "price_captured_at": "2026-12-31T15:00:01+00:00",
            "price_confirmation": "later_bar_present",
            "bar_complete": False,
            "quantity": 1,
            "plan": "market buy",
        },
    }
    (state_dir / "audit" / "events.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    report = build_baseline_status_report(
        state_dir,
        now=datetime.fromisoformat("2026-12-31T16:00:00+00:00"),
        fetch_benchmark=False,
    )
    assert report["stage1"]["status"] == "failed"
    assert "unconfirmed_or_forming_bar_decision" in report["stage1"]["hard_fail_reasons"]


def _fake_roundtrip_report(cycles):
    def fake(*args, **kwargs):
        return {
            "cycles": cycles,
            "summary": {
                "ordinary_signal_cycle_count": len(cycles),
                "rapid_whipsaw_loss_count": 0,
                "large_cycle_loss_count": 0,
                "all_provenance_missing_fill_count": 0,
                "aggregate_loss_threshold_exceeded": False,
            },
        }
    return fake


def test_completed_stage2_with_four_cycles_is_inconclusive(tmp_path, monkeypatch):
    state_dir = _write_state_dir(tmp_path)
    cycles = [
        {"symbol": "AAA", "classification": "ordinary_signal", "net_pnl": 1.0}
        for _ in range(4)
    ]
    monkeypatch.setattr("app.live.baseline_report.build_roundtrip_report", _fake_roundtrip_report(cycles))
    monkeypatch.setattr(
        "app.live.baseline_report.build_benchmark_report",
        lambda state_dir, fetch=True: {"status": "ok", "beats_zsp_cad": True, "excess_vs_zsp_cad": 0.01},
    )
    report = build_baseline_status_report(
        state_dir,
        now=datetime.fromisoformat("2027-03-02T15:00:00+00:00"),
        fetch_benchmark=True,
    )
    assert report["stage2"]["status"] == "complete"
    assert report["stage2"]["closed_ordinary_signal_cycles"] == 4
    assert report["stage2"]["minimum_closed_ordinary_signal_cycles"] == 5
    assert report["stage2"]["sufficient_closed_ordinary_signal_cycles"] is False
    assert report["stage2"]["economic_verdict"] == "inconclusive_too_few_closed_cycles"
    assert "beats_zsp_cad_after_estimated_conversion" not in report["stage2"]


def test_completed_stage2_with_five_cycles_uses_benchmark_verdict(tmp_path, monkeypatch):
    state_dir = _write_state_dir(tmp_path)
    cycles = [
        {"symbol": "AAA", "classification": "ordinary_signal", "net_pnl": 1.0}
        for _ in range(5)
    ]
    monkeypatch.setattr("app.live.baseline_report.build_roundtrip_report", _fake_roundtrip_report(cycles))
    monkeypatch.setattr(
        "app.live.baseline_report.build_benchmark_report",
        lambda state_dir, fetch=True: {"status": "ok", "beats_zsp_cad": True, "excess_vs_zsp_cad": 0.01},
    )
    report = build_baseline_status_report(
        state_dir,
        now=datetime.fromisoformat("2027-03-02T15:00:00+00:00"),
        fetch_benchmark=True,
    )
    assert report["stage2"]["sufficient_closed_ordinary_signal_cycles"] is True
    assert report["stage2"]["economic_verdict"] == "pass"
    assert report["stage2"]["beats_zsp_cad_after_estimated_conversion"] is True


def test_completed_stage2_does_not_fail_when_benchmark_is_preliminary(tmp_path, monkeypatch):
    state_dir = _write_state_dir(tmp_path)
    cycles = [
        {"symbol": "AAA", "classification": "ordinary_signal", "net_pnl": 1.0}
        for _ in range(5)
    ]
    monkeypatch.setattr("app.live.baseline_report.build_roundtrip_report", _fake_roundtrip_report(cycles))
    monkeypatch.setattr(
        "app.live.baseline_report.build_benchmark_report",
        lambda state_dir, fetch=True: {
            "status": "ok",
            "comparison_preliminary": True,
            "preliminary_reasons": ["benchmark end session is incomplete or unproven"],
        },
    )

    report = build_baseline_status_report(
        state_dir,
        now=datetime.fromisoformat("2027-03-02T15:00:00+00:00"),
        fetch_benchmark=True,
    )

    assert report["stage2"]["sufficient_closed_ordinary_signal_cycles"] is True
    assert report["stage2"]["economic_verdict"] == "benchmark_incomplete_or_preliminary"
    assert report["stage2"]["benchmark_preliminary_reasons"] == [
        "benchmark end session is incomplete or unproven"
    ]
    assert "beats_zsp_cad_after_estimated_conversion" not in report["stage2"]
