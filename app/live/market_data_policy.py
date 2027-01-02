"""Deployment-aware freshness policy for hourly strategy decision bars."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from app.live.session import regular_session_close_et

NY = ZoneInfo("America/New_York")
HOURLY_FRESHNESS_SUMMARY_KEY = "__hourly_freshness_summary__"


@dataclass(frozen=True)
class HourlyDecisionFreshnessPolicy:
    """Expected feed lag and backstop age for confirmed hourly decision bars."""

    name: str
    expected_feed_lag: timedelta
    max_age_after_bar_end: timedelta


def hourly_decision_price_policy(mode_value: str | None) -> HourlyDecisionFreshnessPolicy:
    """Freshness policy for ordinary hourly trailing-strategy decisions.

    A confirmed hourly bar naturally ages through the following hour, so a
    minute-bar age threshold would be incorrect. The expected-feed lag instead
    shifts the reference time before calculating which hourly close should be
    visible. Paper's 30-minute value represents roughly 15 minutes of delayed
    market data plus 15 minutes of confirmation/processing grace. Strict modes
    use five minutes of grace. The age backstop is only a defense-in-depth
    bound for the normal sawtooth age of a confirmed hourly bar.
    """
    if str(mode_value or "").strip() == "broker_paper":
        return HourlyDecisionFreshnessPolicy(
            name="paper_delayed_accepted",
            expected_feed_lag=timedelta(minutes=30),
            max_age_after_bar_end=timedelta(minutes=90),
        )
    return HourlyDecisionFreshnessPolicy(
        name="strict_realtime",
        expected_feed_lag=timedelta(minutes=5),
        max_age_after_bar_end=timedelta(minutes=75),
    )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return _as_utc(parsed)


def expected_confirmed_hourly_bar_end(reference_utc: datetime) -> datetime | None:
    """Expected newest confirmed production hourly bar end at a feed time.

    Production IBKR regular-session bars end on the hour: the opening
    09:30-10:00 ET bar ends at 10:00, followed by hourly ends through the
    scheduled close. Shortened sessions therefore expect the final bar at
    13:00 ET rather than treating the full-session clock as authoritative.
    """
    reference = _as_utc(reference_utc)
    local = reference.astimezone(NY)
    close_et = regular_session_close_et(local.date())
    if close_et is None:
        return None
    if local.time() < time(10, 0):
        return None
    end_local = local.replace(minute=0, second=0, microsecond=0)
    close_local = local.replace(hour=close_et.hour, minute=close_et.minute, second=0, microsecond=0)
    if end_local > close_local:
        end_local = close_local
    return end_local.astimezone(timezone.utc)


def evaluate_hourly_decision_freshness(
    symbols: Sequence[str],
    metadata: Mapping[str, Mapping[str, Any]],
    *,
    now_utc: datetime,
    mode_value: str | None,
) -> tuple[dict[str, dict[str, Any]], list[str], dict[str, Any]]:
    """Annotate hourly metadata and return stale symbols plus a summary.

    The expected-feed comparison is asymmetric: a newer bar than the
    conservative reference is acceptable, while an older bar means the feed is
    behind the deployment's explicit policy. When the conservative reference
    is before the first decision bar, only the age/backstop and metadata
    integrity checks apply; this avoids rejecting the first legitimately early
    Paper confirmation.
    """
    now = _as_utc(now_utc)
    policy = hourly_decision_price_policy(mode_value)
    reference = now - policy.expected_feed_lag
    expected_end = expected_confirmed_hourly_bar_end(reference)
    annotated: dict[str, dict[str, Any]] = {}
    stale: list[str] = []
    rows: dict[str, dict[str, Any]] = {}
    for raw_symbol in symbols:
        symbol = str(raw_symbol).upper()
        raw_meta = dict(
            metadata.get(symbol)
            or metadata.get(str(raw_symbol))
            or {}
        )
        problems: list[str] = []
        bar_end = _parse_timestamp(raw_meta.get("bar_end_at"))
        captured = _parse_timestamp(raw_meta.get("captured_at_utc"))
        if bar_end is None:
            problems.append("missing_or_invalid_bar_end")
        if captured is None:
            problems.append("missing_or_invalid_captured_at")
        if raw_meta.get("bar_complete") is not True:
            problems.append("bar_not_marked_complete")
        if raw_meta.get("confirmation_method") != "later_bar_present":
            problems.append("bar_not_confirmed_by_later_bar")

        age_after_end = None
        if bar_end is not None:
            age_after_end = max(0.0, (now - bar_end).total_seconds())
            if age_after_end > policy.max_age_after_bar_end.total_seconds():
                problems.append("age_exceeds_hourly_backstop")
        expected_lag_seconds = None
        if expected_end is not None and bar_end is not None:
            expected_lag_seconds = (expected_end - bar_end).total_seconds()
            if expected_lag_seconds > 0.0:
                problems.append("bar_end_behind_expected_feed_lag")

        fresh = not problems
        if not fresh:
            stale.append(symbol)
        delay_class = (
            "delayed_accepted" if policy.name == "paper_delayed_accepted" else "realtime_like"
        ) if fresh else "stale_rejected"
        raw_meta.update({
            "age_after_bar_end_seconds": age_after_end,
            "data_delay_policy": policy.name,
            "data_delay_class": delay_class,
            "hourly_freshness_status": "fresh" if fresh else "stale_rejected",
            "hourly_freshness_problems": problems,
            "hourly_expected_feed_lag_seconds": policy.expected_feed_lag.total_seconds(),
            "hourly_max_age_after_bar_end_seconds": policy.max_age_after_bar_end.total_seconds(),
            "hourly_expected_bar_end_at": expected_end.isoformat() if expected_end else None,
            "hourly_expected_bar_end_lag_seconds": expected_lag_seconds,
            "hourly_freshness_evaluated_at_utc": now.isoformat(),
        })
        annotated[symbol] = raw_meta
        rows[symbol] = {
            "bar_end_at": bar_end.isoformat() if bar_end else None,
            "status": "fresh" if fresh else "stale_rejected",
            "problems": list(problems),
            "age_after_bar_end_seconds": age_after_end,
            "expected_bar_end_lag_seconds": expected_lag_seconds,
        }
    summary = {
        "policy": policy.name,
        "expected_feed_lag_seconds": policy.expected_feed_lag.total_seconds(),
        "max_age_after_bar_end_seconds": policy.max_age_after_bar_end.total_seconds(),
        "evaluated_at_utc": now.isoformat(),
        "reference_feed_time_utc": reference.isoformat(),
        "expected_bar_end_at": expected_end.isoformat() if expected_end else None,
        "checked_symbol_count": len(rows),
        "stale_symbol_count": len(stale),
        "stale_symbols": list(stale),
        "symbols": rows,
    }
    return annotated, stale, summary
