from datetime import datetime, timezone
from pathlib import Path

from app.remote.health import build_health_strip


def test_build_health_strip_fresh_worker(tmp_path: Path) -> None:
    log = tmp_path / "gateway-health.log"
    log.write_text(
        "2026-10-17 08:00:17 PM EDT status=OK port4002=1 api_ok=1 java=1\n",
        encoding="utf-8",
    )
    now = datetime(2026, 10, 17, 20, 5, tzinfo=timezone.utc)
    strip = build_health_strip(
        live_status={
            "mode": "broker_paper",
            "trading_enabled": True,
            "incident": None,
            "last_cycle": {
                "at_utc": "2026-10-17T20:00:00+00:00",
                "rth_ok": False,
                "price_source": "ibkr_rth_hourly",
            },
        },
        gateway_health_log=log,
        now=now,
    )
    assert strip["worker_fresh"] is True
    assert strip["stale_minutes"] == 5.0
    assert strip["trading_on"] is True
    assert strip["risk_open"] is False
    assert strip["gateway_ok"] is True
    assert strip["api_ok"] is True
    assert strip["price_source"] == "ibkr_rth_hourly"


def test_build_health_strip_missing_optional_files() -> None:
    strip = build_health_strip(
        live_status={"mode": "live_dry_run", "trading_enabled": False, "incident": {"reason": "x"}},
        gateway_health_log=None,
    )
    assert strip["worker_fresh"] is False
    assert strip["gateway_ok"] is None
    assert strip["risk_open"] is True
    assert strip["trading_on"] is False


def test_health_strip_carries_delayed_allocation_price_label_data() -> None:
    strip = build_health_strip(
        live_status={
            "mode": "broker_paper",
            "trading_enabled": True,
            "incident": None,
            "last_cycle": {
                "at_utc": "2026-10-17T20:00:00+00:00",
                "price_source": "ibkr_rth_hourly",
                "allocation_price_status": "available",
                "allocation_price_data_delay_class": "delayed_accepted",
                "allocation_price_snapshot": {"common_bar_start_at": "2026-10-17T19:43:00+00:00"},
            },
        },
        now=datetime(2026, 10, 17, 20, 5, tzinfo=timezone.utc),
    )
    assert strip["allocation_price_data_delay_class"] == "delayed_accepted"
    assert strip["allocation_price_status"] == "available"
    assert strip["allocation_price_bar"] == "2026-10-17T19:43:00+00:00"
    assert strip["allocation_price_age_seconds"] is None


def test_dashboard_instant_display_uses_eastern_time() -> None:
    from app.remote.ui import _fmt_eastern, _fmt_eastern_exact

    assert _fmt_eastern_exact("2026-12-31T14:59:00+00:00") == "2026-12-31 09:59:00 AM EST"
    assert _fmt_eastern_exact("2026-07-01T14:59:00+00:00") == "2026-07-01 10:59:00 AM EDT"
    compact = _fmt_eastern("2026-12-31T14:59:00+00:00")
    assert "9:59 AM EST" in compact
    assert "+00:00" not in compact


def test_allocation_price_label_displays_snapshot_in_eastern_time() -> None:
    from app.remote.ui import _price_source_label

    label = _price_source_label(
        "ibkr_rth_hourly",
        allocation_delay_class="delayed_accepted",
        allocation_price_status="available",
        allocation_price_bar="2026-12-31T14:59:00+00:00",
    )

    assert label is not None
    assert "9:59 AM EST" in label
    assert "+00:00" not in label
