"""Shared outage classification for audit writers and history presentation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.live.session import is_us_equity_rth, next_rth_open

NY = ZoneInfo("America/New_York")

# IBC on the production host is configured for a daily 23:45 UTC Gateway
# restart. Keep a narrow tolerance around that operational window; broker
# failures outside it remain reviewable rather than being silently excused.
_GATEWAY_RESTART_START_MINUTE = 23 * 60 + 30
_GATEWAY_RESTART_END_MINUTE = 15
_NON_RTH_RECOVERY_GRACE = timedelta(minutes=75)


def _as_utc(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _in_gateway_restart_window(moment: datetime) -> bool:
    minute = moment.hour * 60 + moment.minute
    return minute >= _GATEWAY_RESTART_START_MINUTE or minute <= _GATEWAY_RESTART_END_MINUTE


def _result(
    outage_class: str,
    display: str,
    severity: str,
    explanation: str,
    *,
    provisional: bool = False,
) -> dict[str, Any]:
    return {
        "outage_class": outage_class,
        "outage_display": display,
        "outage_severity": severity,
        "outage_class_reason": explanation,
        "outage_classification_provisional": provisional,
    }


def classify_worker_outage(
    reason: str,
    started_at: datetime | None,
    *,
    recovered_at: datetime | None = None,
) -> dict[str, Any]:
    """Classify an outage conservatively without changing recovery behavior.

    ``recovered_at`` lets read-side history distinguish a normal overnight data
    gap from one that extended far into the next regular session. At write time
    recovery is unknown, so non-RTH data classifications are marked provisional.
    """
    text = str(reason or "")
    start = _as_utc(started_at)
    recovery = _as_utc(recovered_at)
    lower = text.lower()

    if "position change has no matching bot fill" in lower:
        return _result(
            "abnormal_position_drift",
            "Abnormal — broker position does not match bot fill history",
            "abnormal",
            "A broker position changed without a matching bot fill; this always requires review.",
        )

    if "market prices unavailable" in lower:
        provisional = recovery is None
        deadline = None
        started_in_warmup = False
        if start is not None and is_us_equity_rth(start):
            local = start.astimezone(NY)
            session_open = local.replace(hour=9, minute=30, second=0, microsecond=0).astimezone(timezone.utc)
            deadline = session_open + _NON_RTH_RECOVERY_GRACE
            started_in_warmup = start < deadline
            if not started_in_warmup:
                return _result(
                    "abnormal_price_outage",
                    "Abnormal — market prices unavailable during regular hours",
                    "abnormal",
                    "The outage began after the regular-session data warmup window.",
                )
        elif start is not None:
            try:
                deadline = next_rth_open(start) + _NON_RTH_RECOVERY_GRACE
            except (RuntimeError, ValueError):
                deadline = None
        if deadline is not None and recovery is not None and recovery > deadline:
            return _result(
                "abnormal_extended_price_outage",
                "Abnormal — price outage extended beyond regular-hours warmup",
                "abnormal",
                "The outage recovery completed after the regular-session warmup deadline.",
            )
        if start is None or deadline is None:
            return _result(
                "unclassified_price_outage",
                "Needs review — market prices unavailable",
                "needs_review",
                "The price outage timing could not be evaluated against the market calendar.",
            )
        if started_in_warmup:
            return _result(
                "expected_market_data_warmup",
                "Expected — regular-session market-data warmup",
                "expected",
                "The outage began during the documented first-bar warmup window and recovery stayed within that window."
                if not provisional else
                "The outage began during the documented first-bar warmup window; final classification depends on when recovery completes.",
                provisional=provisional,
            )
        return _result(
            "expected_non_rth_data_unavailable",
            "Expected — overnight/non-trading-hours market data unavailable",
            "expected",
            "The outage began outside regular trading hours and recovery stayed within the expected session warmup window."
            if not provisional else
            "The outage began outside regular trading hours; final classification depends on when recovery completes.",
            provisional=provisional,
        )

    if "connectionrefusederror" in lower or "timeouterror" in lower or "connection failed" in lower:
        if start is not None and _in_gateway_restart_window(start):
            return _result(
                "expected_gateway_restart",
                "Expected — configured Gateway auto-restart window",
                "expected",
                "The connection failure overlaps the configured daily 23:45 UTC Gateway restart window.",
            )
        return _result(
            "unclassified_broker_connectivity",
            "Needs review — broker connection unavailable",
            "needs_review",
            "The broker connection failure did not overlap the configured Gateway restart window.",
        )

    if "worker cycle failed" in lower:
        return _result(
            "unclassified_worker_failure",
            "Needs review — worker cycle failed",
            "needs_review",
            "A worker exception paused trading; the underlying exception requires inspection.",
        )

    return _result(
        "unclassified_outage",
        "Needs review — unclassified outage",
        "needs_review",
        "The outage reason does not match a known expected maintenance pattern.",
    )
