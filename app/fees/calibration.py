"""Weekly shared market-order slippage calibration from recorded broker fills."""

from __future__ import annotations

import json
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from app.accounts import AccountRegistry

DEFAULT_SLIPPAGE_BPS = 5.0


def _state_path(root: Path) -> Path:
    return Path(root) / "state_picker" / "slippage_calibration.json"


def current_slippage_bps(root: Path, side: str | None = None) -> float:
    try:
        raw = json.loads(_state_path(root).read_text(encoding="utf-8"))
        field = "assumption_buy_bps" if str(side).upper() == "BUY" else "assumption_sell_bps" if str(side).upper() == "SELL" else "assumption_bps"
        value = float(raw.get(field, raw.get("assumption_bps", DEFAULT_SLIPPAGE_BPS)))
        return max(0.0, value)
    except (OSError, ValueError, TypeError, AttributeError):
        return DEFAULT_SLIPPAGE_BPS


def measure_fill_slippage_bps(fill: dict) -> float | None:
    payload = fill.get("payload") if isinstance(fill.get("payload"), dict) else fill
    try:
        expected = float(payload["expected_price"])
        actual = float(payload.get("avg_price", payload.get("actual_fill_price")))
        side = str(payload["side"]).upper()
    except (KeyError, TypeError, ValueError):
        return None
    if expected <= 0 or actual <= 0 or side not in {"BUY", "SELL"}:
        return None
    # Slippage calibration is meaningful only against the same-minute
    # execution reference. Legacy fills, hourly decision references, portfolio
    # marks, and test price-book fills are not comparable execution references.
    if str(payload.get("price_source") or "") != "ibkr_confirmed_minute_trade_close":
        return None
    delay_class = str(payload.get("price_data_delay_class") or "").lower()
    if delay_class in {"delayed_accepted", "delayed_or_unknown", "delayed_rejected"}:
        return None
    try:
        age_after_end = float(payload.get("price_age_after_end_seconds"))
    except (TypeError, ValueError):
        age_after_end = None
    if age_after_end is not None and age_after_end > 300.0:
        return None
    # Count adverse execution only. A better-than-expected fill is zero cost.
    raw = (actual / expected - 1.0) if side == "BUY" else (expected / actual - 1.0)
    return max(0.0, raw * 10_000.0)


def calibrate_weekly_slippage(project_root: Path, *, now: datetime) -> dict:
    """Use the median of distinct fills from the prior seven days; need two."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    root = Path(project_root)
    calibration_path = _state_path(root)
    cycle_id = now.astimezone(timezone.utc).strftime("%G-W%V")
    try:
        old_state = json.loads(calibration_path.read_text(encoding="utf-8"))
        if old_state.get("cycle_id") == cycle_id:
            return old_state
    except (OSError, ValueError, TypeError, AttributeError):
        old_state = {}
    start = now.astimezone(timezone.utc) - timedelta(days=7)
    values: dict[str, tuple[str, float]] = {}
    accounts_dir = root / "accounts"
    configured = AccountRegistry(root / "bot_accounts.json").load()
    allowed_ids = set(configured)
    logs = (accounts_dir.glob("*/live/audit/events.jsonl") if accounts_dir.exists() else [])
    for log_path in logs:
        account_id = log_path.parent.parent.parent.name
        if allowed_ids and account_id not in allowed_ids:
            continue
        try:
            lines = log_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
                if row.get("event_type") not in {"fill", "partial"}:
                    continue
                stamp = datetime.fromisoformat(str(row.get("ts", "")).replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                if not (start <= stamp.astimezone(timezone.utc) <= now.astimezone(timezone.utc)):
                    continue
                measured = measure_fill_slippage_bps(row)
                order_id = str((row.get("payload") or {}).get("order_id") or line[:40])
                if measured is not None:
                    side = str((row.get("payload") or {}).get("side", "")).upper()
                    values.setdefault(f"{account_id}:{order_id}", (side, measured))
            except (ValueError, TypeError, AttributeError):
                continue
    prior_buy = current_slippage_bps(root, "BUY")
    prior_sell = current_slippage_bps(root, "SELL")
    buys = [value for side, value in values.values() if side == "BUY"]
    sells = [value for side, value in values.values() if side == "SELL"]
    measured_buy = statistics.median(buys) if len(buys) >= 2 else None
    measured_sell = statistics.median(sells) if len(sells) >= 2 else None
    assumption_buy = measured_buy if measured_buy is not None else prior_buy
    assumption_sell = measured_sell if measured_sell is not None else prior_sell
    result = {
        "assumption_buy_bps": float(assumption_buy),
        "assumption_sell_bps": float(assumption_sell),
        "previous_assumption_buy_bps": prior_buy,
        "previous_assumption_sell_bps": prior_sell,
        "measured_buy_median_bps": measured_buy,
        "measured_sell_median_bps": measured_sell,
        "buy_fill_count": len(buys),
        "sell_fill_count": len(sells),
        "fill_count": len(values),
        "updated_at_utc": now.astimezone(timezone.utc).isoformat(),
        "window_start_utc": start.isoformat(),
        "cycle_id": cycle_id,
        "status": "updated" if measured_buy is not None or measured_sell is not None else "kept_previous",
    }
    calibration_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = calibration_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, indent=2), encoding="utf-8")
    tmp.replace(calibration_path)
    return result
