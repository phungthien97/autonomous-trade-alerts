"""Weekly shared market-order slippage calibration from recorded broker fills."""

from __future__ import annotations

import json
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.atomic import write_json_atomic
from app.accounts import AccountRegistry
from app.fees.model import (
    estimate_equity_order_fees,
    ibkr_pro_fixed_us_stock_schedule,
    ibkr_pro_tiered_us_stock_schedule,
)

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


def modeled_non_slippage_fees(side: str, quantity: float, price: float, schedule) -> float:
    """Published-model broker/regulatory cost, excluding slippage markup."""
    components = estimate_equity_order_fees(side, quantity, price, schedule)
    return float(components["total"]) - float(components["slippage"])


def infer_commission_plan_from_fill(fill: dict) -> dict | None:
    """Infer Fixed/Tiered from one actual billed fill when unambiguous.

    IBKR's commission report includes the small billed pass-through amounts in
    production paper fills. The small-order signatures are well separated:
    Fixed starts at a USD 1.00 commission minimum while Tiered starts at
    USD 0.35 plus clearing/pass-throughs. Ambiguous or poorly matching rows
    return ``None`` rather than weakening cost protection.
    """
    payload = fill.get("payload") if isinstance(fill.get("payload"), dict) else fill
    try:
        side = str(payload["side"]).upper()
        quantity = float(payload.get("filled_qty", payload.get("quantity")))
        price = float(payload.get("avg_price", payload.get("actual_fill_price")))
        actual = float(payload["commission"])
    except (KeyError, TypeError, ValueError):
        return None
    if side not in {"BUY", "SELL"} or quantity <= 0 or price <= 0 or actual <= 0:
        return None
    fixed = ibkr_pro_fixed_us_stock_schedule()
    tiered = ibkr_pro_tiered_us_stock_schedule()
    fixed_expected = modeled_non_slippage_fees(side, quantity, price, fixed)
    tiered_expected = modeled_non_slippage_fees(side, quantity, price, tiered)
    fixed_error = abs(actual - fixed_expected)
    tiered_error = abs(actual - tiered_expected)
    separation = abs(fixed_expected - tiered_expected)
    if separation < 0.05 or abs(fixed_error - tiered_error) < 0.02:
        return None
    plan = "fixed" if fixed_error < tiered_error else "tiered"
    error = min(fixed_error, tiered_error)
    # Reject rows whose billed cost is far from either published model. This
    # avoids mistaking unusual venue/FX/billing artifacts for a plan change.
    if error > 0.05:
        return None
    return {
        "plan": plan,
        "actual_commission": actual,
        "fixed_expected": fixed_expected,
        "tiered_expected": tiered_expected,
        "fixed_error": fixed_error,
        "tiered_error": tiered_error,
        "error": error,
        "separation": separation,
    }


def calibrate_weekly_slippage(project_root: Path, *, now: datetime) -> dict:
    """Use the median of distinct fills from the prior seven days; need two."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    root = Path(project_root)
    calibration_path = _state_path(root)
    cycle_id = now.astimezone(timezone.utc).strftime("%G-W%V")
    try:
        old_state = json.loads(calibration_path.read_text(encoding="utf-8"))
        if (
            old_state.get("cycle_id") == cycle_id
            and old_state.get("commission_plan") in {"fixed", "tiered"}
        ):
            return old_state
    except (OSError, ValueError, TypeError, AttributeError):
        old_state = {}
    start = now.astimezone(timezone.utc) - timedelta(days=7)
    values: dict[str, tuple[str, float]] = {}
    commission_values: dict[str, dict] = {}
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
                order_key = f"{account_id}:{order_id}"
                if measured is not None:
                    side = str((row.get("payload") or {}).get("side", "")).upper()
                    values.setdefault(order_key, (side, measured))
                # Commission minimums are order-level, while partial execution
                # reports can represent only one tranche. Infer plans only from
                # terminal fill rows.
                inferred_plan = infer_commission_plan_from_fill(row) if row.get("event_type") == "fill" else None
                if inferred_plan is not None:
                    commission_values.setdefault(order_key, inferred_plan)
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

    fixed_votes = [row for row in commission_values.values() if row.get("plan") == "fixed"]
    tiered_votes = [row for row in commission_values.values() if row.get("plan") == "tiered"]
    inferred_plan = None
    if len(fixed_votes) >= 2 and not tiered_votes:
        inferred_plan = "fixed"
    elif len(tiered_votes) >= 2 and not fixed_votes:
        inferred_plan = "tiered"
    prior_plan = str(old_state.get("commission_plan") or "").strip().lower()
    if prior_plan not in {"fixed", "tiered"}:
        prior_plan = "fixed"
    commission_plan = inferred_plan or prior_plan
    selected_votes = fixed_votes if commission_plan == "fixed" else tiered_votes
    commission_errors = [float(row.get("error", 0.0)) for row in selected_votes]
    had_valid_prior_plan = (
        isinstance(old_state, dict)
        and str(old_state.get("commission_plan") or "").strip().lower() in {"fixed", "tiered"}
    )
    if inferred_plan is not None:
        commission_plan_source = "inferred_from_billed_fills"
    elif had_valid_prior_plan:
        commission_plan_source = "kept_previous"
    else:
        commission_plan_source = "conservative_fixed_default"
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
        "commission_plan": commission_plan,
        "commission_plan_source": commission_plan_source,
        "commission_inference_fill_count": len(commission_values),
        "commission_fixed_fill_count": len(fixed_votes),
        "commission_tiered_fill_count": len(tiered_votes),
        "commission_plan_mean_abs_error_usd": (
            statistics.mean(commission_errors) if commission_errors else None
        ),
        "updated_at_utc": now.astimezone(timezone.utc).isoformat(),
        "window_start_utc": start.isoformat(),
        "cycle_id": cycle_id,
        "status": "updated" if measured_buy is not None or measured_sell is not None else "kept_previous",
    }
    calibration_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(calibration_path, result, backup=True)
    return result
