from datetime import datetime, timezone

from app.live.market_data_policy import (
    HOURLY_FRESHNESS_SUMMARY_KEY,
    evaluate_hourly_decision_freshness,
    expected_confirmed_hourly_bar_end,
    hourly_decision_price_policy,
)
from app.live_worker import _latest_price_details


def _meta(bar_end: str, captured: str = "2026-12-30T16:14:00+00:00") -> dict:
    return {
        "price_source": "ibkr_confirmed_hourly_trade_close",
        "bar_start_at": "unused",
        "bar_end_at": bar_end,
        "captured_at_utc": captured,
        "confirmation_method": "later_bar_present",
        "bar_complete": True,
    }


def test_hourly_decision_policy_is_delayed_only_for_paper() -> None:
    paper = hourly_decision_price_policy("broker_paper")
    live = hourly_decision_price_policy("live")
    assert paper.name == "paper_delayed_accepted"
    assert paper.expected_feed_lag.total_seconds() == 30 * 60
    assert paper.max_age_after_bar_end.total_seconds() == 90 * 60
    assert live.name == "strict_realtime"
    assert live.expected_feed_lag.total_seconds() == 5 * 60
    assert live.max_age_after_bar_end.total_seconds() == 75 * 60


def test_expected_confirmed_hourly_bar_end_uses_production_boundaries() -> None:
    assert expected_confirmed_hourly_bar_end(datetime(2026, 12, 30, 14, 59, tzinfo=timezone.utc)) is None
    assert expected_confirmed_hourly_bar_end(datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)) == datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
    assert expected_confirmed_hourly_bar_end(datetime(2026, 12, 30, 15, 59, tzinfo=timezone.utc)) == datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
    assert expected_confirmed_hourly_bar_end(datetime(2026, 12, 30, 16, 0, tzinfo=timezone.utc)) == datetime(2026, 12, 30, 16, 0, tzinfo=timezone.utc)
    assert expected_confirmed_hourly_bar_end(datetime(2026, 12, 27, 16, 0, tzinfo=timezone.utc)) is None


def test_expected_confirmed_hourly_bar_end_clamps_to_early_close() -> None:
    # 2026-11-27 is a 13:00 ET early close (18:00 UTC during EST). References
    # later that afternoon must not pretend that 14:00/15:00 bars exist.
    assert expected_confirmed_hourly_bar_end(datetime(2026, 11, 27, 17, 59, tzinfo=timezone.utc)) == datetime(2026, 11, 27, 17, 0, tzinfo=timezone.utc)
    assert expected_confirmed_hourly_bar_end(datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc)) == datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc)
    assert expected_confirmed_hourly_bar_end(datetime(2026, 11, 27, 19, 30, tzinfo=timezone.utc)) == datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc)


def test_early_close_policy_requires_final_bar_but_does_not_invent_later_bars() -> None:
    missing_final = {"AAA": _meta("2026-11-27T17:00:00+00:00", "2026-11-27T17:59:00+00:00")}
    annotated, stale, summary = evaluate_hourly_decision_freshness(
        ["AAA"],
        missing_final,
        now_utc=datetime(2026, 11, 27, 18, 10, tzinfo=timezone.utc),
        mode_value="live",
    )
    assert stale == ["AAA"]
    assert "bar_end_behind_expected_feed_lag" in annotated["AAA"]["hourly_freshness_problems"]
    assert summary["expected_bar_end_at"].startswith("2026-11-27T18:00:00")

    final = {"AAA": _meta("2026-11-27T18:00:00+00:00", "2026-11-27T18:05:00+00:00")}
    _annotated, fresh_stale, final_summary = evaluate_hourly_decision_freshness(
        ["AAA"],
        final,
        now_utc=datetime(2026, 11, 27, 19, 10, tzinfo=timezone.utc),
        mode_value="live",
    )
    assert fresh_stale == []
    assert final_summary["expected_bar_end_at"].startswith("2026-11-27T18:00:00")


def test_paper_accepts_normal_delayed_hourly_sawtooth_age() -> None:
    annotated, stale, summary = evaluate_hourly_decision_freshness(
        ["AAA"],
        {"AAA": _meta("2026-12-30T15:00:00+00:00")},
        now_utc=datetime(2026, 12, 30, 16, 14, tzinfo=timezone.utc),
        mode_value="broker_paper",
    )
    assert stale == []
    assert annotated["AAA"]["data_delay_class"] == "delayed_accepted"
    assert annotated["AAA"]["hourly_freshness_status"] == "fresh"
    assert annotated["AAA"]["age_after_bar_end_seconds"] == 74 * 60
    assert summary["stale_symbols"] == []


def test_paper_rejects_hourly_bar_behind_expected_delayed_feed() -> None:
    annotated, stale, summary = evaluate_hourly_decision_freshness(
        ["AAA"],
        {"AAA": _meta("2026-12-30T14:00:00+00:00")},
        now_utc=datetime(2026, 12, 30, 16, 14, tzinfo=timezone.utc),
        mode_value="broker_paper",
    )
    assert stale == ["AAA"]
    assert annotated["AAA"]["data_delay_class"] == "stale_rejected"
    assert "bar_end_behind_expected_feed_lag" in annotated["AAA"]["hourly_freshness_problems"]
    assert summary["stale_symbols"] == ["AAA"]


def test_strict_live_accepts_natural_end_of_hour_age_but_rejects_an_extra_hour_lag() -> None:
    fresh, fresh_stale, _summary = evaluate_hourly_decision_freshness(
        ["AAA"],
        {"AAA": _meta("2026-12-30T15:00:00+00:00", "2026-12-30T15:59:00+00:00")},
        now_utc=datetime(2026, 12, 30, 15, 59, tzinfo=timezone.utc),
        mode_value="live",
    )
    assert fresh_stale == []
    assert fresh["AAA"]["data_delay_class"] == "realtime_like"

    stale, stale_symbols, _summary = evaluate_hourly_decision_freshness(
        ["AAA"],
        {"AAA": _meta("2026-12-30T14:00:00+00:00", "2026-12-30T15:59:00+00:00")},
        now_utc=datetime(2026, 12, 30, 15, 59, tzinfo=timezone.utc),
        mode_value="live",
    )
    assert stale_symbols == ["AAA"]
    assert stale["AAA"]["data_delay_class"] == "stale_rejected"


def test_first_paper_bar_can_be_accepted_before_conservative_reference_is_due() -> None:
    annotated, stale, summary = evaluate_hourly_decision_freshness(
        ["AAA"],
        {"AAA": _meta("2026-12-30T15:00:00+00:00", "2026-12-30T15:20:00+00:00")},
        now_utc=datetime(2026, 12, 30, 15, 20, tzinfo=timezone.utc),
        mode_value="broker_paper",
    )
    assert summary["expected_bar_end_at"] is None
    assert stale == []
    assert annotated["AAA"]["hourly_freshness_status"] == "fresh"


def test_paper_delayed_policy_uses_early_close_final_bar_boundary() -> None:
    missing_final = {"AAA": _meta("2026-11-27T17:00:00+00:00", "2026-11-27T18:20:00+00:00")}
    annotated, stale, summary = evaluate_hourly_decision_freshness(
        ["AAA"],
        missing_final,
        now_utc=datetime(2026, 11, 27, 18, 40, tzinfo=timezone.utc),
        mode_value="broker_paper",
    )
    assert stale == ["AAA"]
    assert "bar_end_behind_expected_feed_lag" in annotated["AAA"]["hourly_freshness_problems"]
    assert summary["expected_bar_end_at"].startswith("2026-11-27T18:00:00")

    final = {"AAA": _meta("2026-11-27T18:00:00+00:00", "2026-11-27T18:20:00+00:00")}
    _annotated, fresh_stale, _summary = evaluate_hourly_decision_freshness(
        ["AAA"],
        final,
        now_utc=datetime(2026, 11, 27, 18, 40, tzinfo=timezone.utc),
        mode_value="broker_paper",
    )
    assert fresh_stale == []


def test_invalid_or_incomplete_hourly_metadata_is_rejected() -> None:
    bad = _meta("not-a-time")
    bad["bar_complete"] = False
    bad["confirmation_method"] = "wall_clock"
    annotated, stale, _summary = evaluate_hourly_decision_freshness(
        ["AAA"],
        {"AAA": bad},
        now_utc=datetime(2026, 12, 30, 16, 14, tzinfo=timezone.utc),
        mode_value="broker_paper",
    )
    assert stale == ["AAA"]
    assert "missing_or_invalid_bar_end" in annotated["AAA"]["hourly_freshness_problems"]
    assert "bar_not_marked_complete" in annotated["AAA"]["hourly_freshness_problems"]
    assert "bar_not_confirmed_by_later_bar" in annotated["AAA"]["hourly_freshness_problems"]


def test_latest_price_details_fails_closed_when_enforced_hourly_data_is_stale() -> None:
    class Broker:
        def latest_hourly_close_details(self, symbols, *, use_rth=True):
            assert symbols == ["AAA"]
            assert use_rth is True
            return (
                {"AAA": 100.0},
                {"AAA": "2026-12-30T13:30:00+00:00"},
                {"AAA": [100.0]},
                {"AAA": _meta("2026-12-30T14:00:00+00:00")},
            )

    prices, bars, closes, source, meta = _latest_price_details(
        ["AAA"],
        broker_inner=Broker(),
        enforce_hourly_freshness=True,
        mode_value="broker_paper",
        now_utc=datetime(2026, 12, 30, 16, 14, tzinfo=timezone.utc),
    )
    assert prices == {}
    assert bars == {}
    assert closes == {"AAA": [100.0]}
    assert source == "ibkr_stale_hourly"
    assert meta[HOURLY_FRESHNESS_SUMMARY_KEY]["stale_symbols"] == ["AAA"]


def test_latest_price_details_returns_annotated_metadata_when_hourly_data_is_fresh() -> None:
    class Broker:
        def latest_hourly_close_details(self, symbols, *, use_rth=True):
            return (
                {"AAA": 100.0},
                {"AAA": "2026-12-30T14:00:00+00:00"},
                {"AAA": [100.0]},
                {"AAA": _meta("2026-12-30T15:00:00+00:00")},
            )

    prices, _bars, _closes, source, meta = _latest_price_details(
        ["AAA"],
        broker_inner=Broker(),
        enforce_hourly_freshness=True,
        mode_value="broker_paper",
        now_utc=datetime(2026, 12, 30, 16, 14, tzinfo=timezone.utc),
    )
    assert prices == {"AAA": 100.0}
    assert source == "ibkr_rth_hourly"
    assert meta["AAA"]["data_delay_class"] == "delayed_accepted"
    assert meta[HOURLY_FRESHNESS_SUMMARY_KEY]["stale_symbols"] == []


def test_latest_price_details_rejects_whole_hourly_snapshot_when_any_symbol_is_stale() -> None:
    class Broker:
        def latest_hourly_close_details(self, symbols, *, use_rth=True):
            return (
                {"AAA": 100.0, "BBB": 200.0},
                {"AAA": "a", "BBB": "b"},
                {"AAA": [100.0], "BBB": [200.0]},
                {
                    "AAA": _meta("2026-12-30T15:00:00+00:00"),
                    "BBB": _meta("2026-12-30T14:00:00+00:00"),
                },
            )

    prices, _bars, closes, source, meta = _latest_price_details(
        ["AAA", "BBB"],
        broker_inner=Broker(),
        enforce_hourly_freshness=True,
        mode_value="broker_paper",
        now_utc=datetime(2026, 12, 30, 16, 14, tzinfo=timezone.utc),
    )
    assert prices == {}
    assert closes == {"AAA": [100.0], "BBB": [200.0]}
    assert source == "ibkr_stale_hourly"
    assert meta["AAA"]["hourly_freshness_status"] == "fresh"
    assert meta["BBB"]["hourly_freshness_status"] == "stale_rejected"
    assert meta[HOURLY_FRESHNESS_SUMMARY_KEY]["stale_symbols"] == ["BBB"]


def test_latest_price_details_rejects_partial_hourly_snapshot_when_symbol_is_missing() -> None:
    class Broker:
        def latest_hourly_close_details(self, symbols, *, use_rth=True):
            return (
                {"AAA": 100.0},
                {"AAA": "a"},
                {"AAA": [100.0], "BBB": [200.0]},
                {"AAA": _meta("2026-12-30T15:00:00+00:00")},
            )

    prices, _bars, closes, source, meta = _latest_price_details(
        ["AAA", "BBB"],
        broker_inner=Broker(),
        enforce_hourly_freshness=True,
        mode_value="broker_paper",
        now_utc=datetime(2026, 12, 30, 16, 14, tzinfo=timezone.utc),
    )
    assert prices == {}
    assert closes == {"AAA": [100.0], "BBB": [200.0]}
    assert source == "ibkr_stale_hourly"
    assert meta["AAA"]["hourly_freshness_status"] == "fresh"
    assert meta["BBB"]["hourly_freshness_status"] == "stale_rejected"
    assert "missing_or_invalid_bar_end" in meta["BBB"]["hourly_freshness_problems"]
    assert meta[HOURLY_FRESHNESS_SUMMARY_KEY]["stale_symbols"] == ["BBB"]


def test_ibkr_opening_half_hour_metadata_satisfies_paper_feed_lag_policy(monkeypatch) -> None:
    from types import SimpleNamespace

    from app.broker.ibkr import IbkrBroker

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            current = cls(2026, 12, 30, 16, 14, tzinfo=timezone.utc)
            return current.astimezone(tz) if tz else current.replace(tzinfo=None)

    class HistIB:
        def qualifyContracts(self, contract):
            return [contract]

        def reqHistoricalData(self, *args, **kwargs):
            assert kwargs.get("barSizeSetting") == "1 hour"
            return [
                SimpleNamespace(close=100.0, date=datetime(2026, 12, 30, 14, 30, tzinfo=timezone.utc)),
                SimpleNamespace(close=101.0, date=datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)),
            ]

        def sleep(self, _seconds):
            return None

    monkeypatch.setattr("app.broker.ibkr._stock_contract", lambda symbol: SimpleNamespace(symbol=symbol))
    monkeypatch.setattr("app.broker.ibkr.datetime", FrozenDateTime)
    prices, bars, _closes, raw_meta = IbkrBroker(ib=HistIB()).latest_hourly_close_details(["AAA"])
    assert prices == {"AAA": 100.0}
    assert bars["AAA"].startswith("2026-12-30T14:30:00")
    annotated, stale, summary = evaluate_hourly_decision_freshness(
        list(prices),
        raw_meta,
        now_utc=datetime(2026, 12, 30, 16, 14, tzinfo=timezone.utc),
        mode_value="broker_paper",
    )
    assert stale == []
    assert summary["stale_symbols"] == []
    assert annotated["AAA"]["bar_end_at"].startswith("2026-12-30T15:00:00")
    assert annotated["AAA"]["data_delay_class"] == "delayed_accepted"
