"""Dashboard controls that only touch state_live files. No secrets."""

from __future__ import annotations

import copy
import json
import time
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from app.atomic import write_json_atomic
from app.live.budget import (
    RebalanceOrder,
    RebalancePlanResult,
    RebalanceSkip,
    invested_usd,
    plan_rebalance_to_equal,
    plan_reduce_to_budget,
)
from app.audit.log import AuditLog
from app.broker.base import order_fill_timestamp
from app.audit.fills import record_broker_order
from app.fees import default_ibkr_us_stock_schedule, estimate_equity_order_fees
from app.live.config import load_live_config, save_live_config, update_live_config
from app.live.control_plane import control_plane_lock, update_json_object
from app.live.allocation_targets import (
    TargetGenerationError,
    allocation_price_policy,
    broker_target_price_snapshot,
    broker_target_price_snapshot_details,
    calculate_allocation_target_set,
    clean_symbols,
    ensure_allocation_target_set,
    evaluate_target_budget_drift,
    ordered_allocation_symbols,
    target_drift_approved,
    target_set_is_current,
    target_set_public_summary,
    sync_rows_from_target_set,
)
from app.live.maintenance import (
    maintenance_lock,
    stop_worker_timer_and_wait_idle,
    systemd_active_state,
    verify_broker_ordering_quiescent,
)
from app.live.order_protection import (
    max_buy_limit_price,
    reference_buy_cost_cap,
    submit_order_with_cost_protection,
)
from app.live.order_time import broker_requires_order_time_recheck
from app.live.order_counters import (
    COUNTED_ORDER_STATUSES,
    orders_today_for_symbol,
    record_order_submission,
    reset_order_counters_if_new_day,
)
from app.notifier import notify_live_event
from app.live.capital_plan import (
    COMPLETED,
    DEFERRED,
    PARTIAL,
    RUNNING,
    cancel_capital_plan,
    load_capital_plan,
    mark_capital_plan_execution_started,
    plan_budget_usd,
    save_capital_plan,
    schedule_capital_plan,
    touch_capital_plan_execution,
)
from app.live.session import is_us_equity_rth, next_rth_open
from app.live.state_merge import MergedStateWriter
from app.paths import LivePaths, PickerPaths, ROOT
from app.picker.active import clear_entry_pending, load_active, save_active
from app.picker.trend_gate import seeded_bounce_entry
from app.risk.escalate import RiskController

# Hard bounds for dashboard edits (paper soak + live safety).
DAILY_ORDER_CAP_MIN = 1
DAILY_ORDER_CAP_MAX = 50
TRADING_BUDGET_USD_MAX = 50_000_000.0


def _paths(paths: LivePaths | None) -> LivePaths:
    return paths or LivePaths()


def _state_for_update(paths: LivePaths, state: dict[str, Any] | None = None) -> dict[str, Any]:
    if state is not None:
        raw = state
    elif paths.state_path.exists():
        loaded = json.loads(paths.state_path.read_text(encoding="utf-8"))
        raw = loaded if isinstance(loaded, dict) else {}
    else:
        raw = {"assets": {}}
    if not isinstance(raw.get("assets"), dict):
        raw["assets"] = {}
    return raw


def _write_state(paths: LivePaths, state: Mapping[str, Any]) -> None:
    write_json_atomic(paths.state_path, dict(state), backup=True)


def _publish_state(
    paths: LivePaths,
    state: dict[str, Any],
    state_writer: MergedStateWriter | None,
    *,
    actor: str,
    cause: str,
    initiated_by: str | None = None,
) -> None:
    """Publish manual-action state without overwriting concurrent controls."""
    if state_writer is None:
        raise RuntimeError("merged state writer is required for manual-order state publication")
    conflicts = state_writer.write()
    if conflicts:
        AuditLog(paths.audit_log_path).append(
            "control_plane_write_conflict",
            {
                "conflict_count": len(conflicts),
                "conflicts": conflicts,
                "decision": "Concurrent manual/operator state changes were merged; true leaf conflicts were resolved explicitly.",
            },
            actor=actor,
            cause=cause,
            initiated_by=initiated_by,
        )


def _configured_daily_order_cap(paths: LivePaths) -> int:
    if not paths.config_path.exists():
        return 5
    return max(1, int(load_live_config(paths.config_path).daily_order_cap or 5))


def _trigger_order_cap_incident(
    paths: LivePaths,
    now: datetime | None,
    *,
    symbol: str,
    count: int,
    order_cap: int,
) -> None:
    _, created = RiskController(paths.risk_path).trigger(
        "max_orders", now or datetime.now(timezone.utc)
    )
    if not created:
        return
    alerts = {}
    if paths.config_path.exists():
        alerts = load_live_config(paths.config_path).alerts
    body = "\n".join(
        [
            f"Daily order cap hit — {symbol}",
            "",
            "What happened",
            f"  {symbol} orders today: {count} (cap is {order_cap} per symbol).",
            "  This symbol is blocked until the counter resets next Eastern day or you raise the cap. Ack only prevents auto-stop.",
            "  Other symbols can still trade under their own caps.",
            "  Raise the per-symbol cap in Live → Controls if you need more room today.",
            "  Trading will auto-stop in 2 hours if you do not acknowledge.",
        ]
    )
    try:
        notify_live_event(
            "risk_alert",
            body,
            alerts,
            cooldown_path=paths.alert_cooldown_path,
            account_id=paths.account_id,
            incident_key=f"daily-order-cap-{symbol}",
        )
    except Exception as exc:  # noqa: BLE001
        print(f"notify risk_alert failed: {exc}")


def _incomplete_order_skip(order: RebalanceOrder, result: Any) -> RebalanceSkip | None:
    """Visible retry state when a submitted order did not complete its target."""
    filled = max(0.0, float(getattr(result, "filled_qty", 0.0) or 0.0))
    if filled + 1e-9 >= float(order.shares):
        return None
    status = str(getattr(result, "status", "") or "")
    if status == "rejected":
        reason = "order_rejected"
    elif order.side == "BUY":
        reason = "cost_cap_unfilled"
    else:
        reason = "order_incomplete"
    return RebalanceSkip(
        symbol=order.symbol,
        reason=reason,
        target_usd=order.target_usd,
        current_usd=order.current_usd,
        price=order.price,
        target_shares=order.target_shares,
    )


def _order_cap_skip(order: RebalanceOrder) -> RebalanceSkip:
    return RebalanceSkip(
        symbol=order.symbol,
        reason="order_cap",
        target_usd=order.target_usd,
        current_usd=order.current_usd,
        price=order.price,
    )


def _record_counted_control_order(
    paths: LivePaths,
    state: dict[str, Any],
    *,
    symbol: str,
    status: str,
    order_cap: int,
    now: datetime | None,
    state_writer: MergedStateWriter | None = None,
    actor: str = "system",
    cause: str = "manual_order_count",
) -> int:
    count = record_order_submission(state, symbol, status, now)
    if str(status) in COUNTED_ORDER_STATUSES:
        _publish_state(paths, state, state_writer, actor=actor, cause=cause)
    if count >= order_cap:
        _trigger_order_cap_incident(
            paths,
            now,
            symbol=symbol,
            count=count,
            order_cap=order_cap,
        )
    return count


def live_status(paths: LivePaths | None = None) -> dict:
    chosen = _paths(paths)
    status = {
        "mode": "live_dry_run",
        "symbols": [],
        "trading_enabled": False,
        "incident": None,
        "assets": {},
        "daily_order_cap": 5,
        "orders_today": 0,
        "orders_today_by_symbol": {},
    }
    if chosen.config_path.exists():
        config = load_live_config(chosen.config_path)
        status["mode"] = config.mode.value
        status["symbols"] = list(config.symbols)
        status["trading_enabled"] = config.trading_enabled
        status["daily_order_cap"] = int(config.daily_order_cap)
    if chosen.risk_path.exists():
        raw = json.loads(chosen.risk_path.read_text(encoding="utf-8"))
        status["trading_enabled"] = bool(raw.get("trading_enabled", status["trading_enabled"]))
        status["incident"] = raw.get("open_incident")
    if chosen.state_path.exists():
        state = json.loads(chosen.state_path.read_text(encoding="utf-8"))
        status["assets"] = state.get("assets", {})
        status["orders_today"] = int(state.get("orders_today") or 0)
        by_sym = state.get("orders_today_by_symbol")
        status["orders_today_by_symbol"] = dict(by_sym) if isinstance(by_sym, dict) else {}
        gate_preview = state.get("capital_allocation_gate_preview")
        if isinstance(gate_preview, dict):
            status["capital_allocation_gate_preview"] = gate_preview
    plan = load_capital_plan(chosen.capital_plan_path)
    if plan is not None:
        status["capital_plan"] = {
            "amount": plan.amount,
            "currency": plan.currency,
            "status": plan.status,
            "created_at": plan.created_at,
            "id": plan.id,
            "result": plan.result,
            "note": plan.note,
        }
    return status


def set_daily_order_cap(paths: LivePaths | None = None, cap: int = 5) -> int:
    """Persist a new per-symbol daily order cap. Returns the value written."""
    chosen = _paths(paths)
    chosen.state_dir.mkdir(parents=True, exist_ok=True)
    value = int(cap)
    if value < DAILY_ORDER_CAP_MIN or value > DAILY_ORDER_CAP_MAX:
        raise ValueError(
            f"daily_order_cap must be between {DAILY_ORDER_CAP_MIN} and {DAILY_ORDER_CAP_MAX}"
        )
    if not chosen.config_path.exists():
        raise FileNotFoundError(f"missing live config: {chosen.config_path}")
    previous = 0

    def mutate_cap(config):
        nonlocal previous
        previous = int(config.daily_order_cap)
        config.daily_order_cap = value

    update_live_config(chosen.config_path, mutate_cap)
    if previous != value:
        AuditLog(chosen.audit_log_path).append(
            "setting_change",
            {
                "setting": "daily_order_cap", "previous": previous, "current": value,
                "decision": "Daily order limit changed", "reason": "User changed the account control.",
            },
            actor="user",
            cause="manual_control_change",
        )
    return value


def set_trading_budget_usd(
    paths: LivePaths | None = None,
    budget_usd: float = 0.0,
    *,
    state: dict[str, Any] | None = None,
    audit_actor: str = "user",
    audit_cause: str = "manual_budget_edit",
    audit_initiated_by: str | None = None,
    allocation_id: str | None = None,
) -> float:
    """Persist trading budget (USD wallet). Does not place orders."""
    chosen = _paths(paths)
    chosen.state_dir.mkdir(parents=True, exist_ok=True)
    value = float(budget_usd)
    if value < 0 or value > TRADING_BUDGET_USD_MAX:
        raise ValueError(f"trading_budget_usd must be between 0 and {TRADING_BUDGET_USD_MAX:,.0f}")
    if not chosen.config_path.exists():
        raise FileNotFoundError(f"missing live config: {chosen.config_path}")
    previous = None
    with control_plane_lock(chosen.config_path):
        config = load_live_config(chosen.config_path)
        previous = config.trading_budget_usd
        config.trading_budget_usd = value
        save_live_config(chosen.config_path, config)
        # Echo onto dashboard state inside the same transaction. If a worker
        # supplied its in-memory state, update that object for the current
        # cycle but do not publish the whole stale object over newer disk state.
        if state is not None:
            state["trading_budget_usd"] = value
        if chosen.state_path.exists():
            disk_state = _state_for_update(chosen)
            disk_state["trading_budget_usd"] = value
            _write_state(chosen, disk_state)
    if previous is None or float(previous) != value:
        if audit_cause == "manual_budget_edit":
            reason = "User changed the account budget."
        elif audit_cause == "capital_plan_fx_conversion":
            reason = "Worker converted the scheduled allocation currency and updated the execution budget."
        elif audit_cause in {"capital_plan_execution", "capital_plan_retry"}:
            reason = "Worker updated the execution budget while applying the scheduled capital allocation."
        elif audit_cause == "manual_rebalance":
            reason = "User confirmed the budget and rebalance."
        elif audit_cause == "manual_reduce":
            reason = "User confirmed the budget reduction."
        else:
            reason = f"Trading budget changed because of {audit_cause.replace('_', ' ')}."
        payload = {
            "previous_usd": previous, "current_usd": value,
            "decision": "Trading budget changed", "reason": reason,
        }
        if allocation_id:
            payload["allocation_id"] = allocation_id
        AuditLog(chosen.audit_log_path).append(
            "budget_change",
            payload,
            actor=audit_actor,
            cause=audit_cause,
            initiated_by=audit_initiated_by,
        )
    return value


def schedule_allocation(paths: LivePaths | None = None, *, amount: float, currency: str) -> dict[str, Any]:
    """Save an allocation intention for the next worker cycle in US RTH."""
    chosen = _paths(paths)
    value = float(amount)
    if value < 0:
        raise ValueError("allocation must be zero or greater")
    unit = str(currency or "").upper()
    if unit not in {"CAD", "USD"}:
        raise ValueError("allocation currency must be CAD or USD")
    plan = schedule_capital_plan(chosen.capital_plan_path, amount=value, currency=unit)
    AuditLog(chosen.audit_log_path).append(
        "capital_plan_scheduled",
        {"id": plan.id, "amount": plan.amount, "currency": plan.currency},
        actor="user",
        cause="capital_plan_schedule",
    )
    return {
        "id": plan.id,
        "amount": plan.amount,
        "currency": plan.currency,
        "status": plan.status,
        "created_at": plan.created_at,
    }


def cancel_scheduled_allocation(paths: LivePaths | None = None) -> dict[str, Any] | None:
    chosen = _paths(paths)
    plan = cancel_capital_plan(chosen.capital_plan_path)
    if plan is None:
        return None
    AuditLog(chosen.audit_log_path).append(
        "capital_plan_cancelled",
        {"id": plan.id, "status": plan.status},
        actor="user",
        cause="capital_plan_cancel",
    )
    return {"id": plan.id, "status": plan.status, "note": plan.note}


def _broker_open_orders_for_review(broker: Any, account_id: str | None) -> list[Any]:
    getter = getattr(broker, "get_open_orders", None)
    if getter is None:
        raise RuntimeError("broker open-order verification is unavailable; refusing allocation retry")
    try:
        rows = getter(account_id=account_id)
    except TypeError:
        rows = getter()
    return list(rows or [])


def retry_deferred_allocation(
    paths: LivePaths | None = None,
    *,
    broker: Any | None = None,
    operator_reviewed: bool = False,
) -> dict[str, Any]:
    """Approve one deferred allocation for a fresh worker replan.

    This is deliberately not an automatic retry. Interrupted attempts may have
    submitted broker orders before the process died. The operator must affirm
    review, and this control verifies that no broker orders are currently open
    before requeueing. Execution then plans from fresh positions/prices rather
    than replaying stale order rows.
    """
    if not operator_reviewed:
        raise ValueError("review broker positions/open orders before approving allocation retry")
    chosen = _paths(paths)
    plan = load_capital_plan(chosen.capital_plan_path)
    if plan is None or plan.status != DEFERRED:
        raise ValueError("only a deferred allocation can be approved for retry")
    if broker is None:
        raise ValueError("broker open-order verification is required before allocation retry")
    open_orders = _broker_open_orders_for_review(broker, chosen.account_id)
    if open_orders:
        raise RuntimeError(
            f"{len(open_orders)} broker order(s) are still open; cancel/reconcile them before retrying the allocation"
        )
    recovery = None
    if isinstance(plan.result, dict):
        candidate = plan.result.get("recovery")
        if isinstance(candidate, dict):
            recovery = dict(candidate)
    reviewed_at = datetime.now(timezone.utc).isoformat()
    plan.status = PARTIAL
    plan.note = (
        "Operator reviewed the interrupted/deferred allocation and approved a fresh "
        "broker-state replan; no stale orders are replayed."
    )
    plan.execution_started_at = None
    plan.execution_heartbeat_at = None
    plan.execution_attempt_id = None
    plan.execution_phase = "operator_retry_approved"
    save_capital_plan(chosen.capital_plan_path, plan)
    payload = {
        "id": plan.id,
        "status": plan.status,
        "reviewed_at": reviewed_at,
        "open_order_count": len(open_orders),
        "recovery_classification": recovery.get("classification") if recovery else None,
        "fresh_replan": True,
    }
    AuditLog(chosen.audit_log_path).append(
        "capital_plan_retry_approved",
        payload,
        actor="user",
        cause="capital_plan_retry_approval",
    )
    return payload


def approve_allocation_target_drift(paths: LivePaths | None = None) -> dict[str, Any]:
    """Approve the currently evaluated over-budget fixed-share target cost.

    The approval is bounded to the evaluated cost. If the estimate rises further,
    execution becomes blocked again and needs a fresh approval.
    """
    chosen = _paths(paths)
    approval: dict[str, Any] = {}
    target_set: dict[str, Any] = {}

    def mutate_approval(raw: dict[str, Any]) -> None:
        nonlocal approval, target_set
        current_target = raw.get("allocation_target_set")
        if not isinstance(current_target, dict):
            raise ValueError("no allocation target set exists")
        evaluation = current_target.get("latest_budget_drift")
        if not isinstance(evaluation, dict) or not evaluation.get("over_budget"):
            raise ValueError("allocation target set is not currently over budget")
        approved_cost = float(evaluation.get("estimated_cost_usd") or 0.0)
        approval = {
            "approved_at_utc": datetime.now(timezone.utc).isoformat(),
            "approved_estimated_cost_usd": approved_cost,
            "budget_usd": float(current_target.get("budget_usd") or 0.0),
            "difference_usd": float(evaluation.get("difference_usd") or 0.0),
            "approval_scope": "current_estimated_cost_only",
        }
        current_target["budget_drift_approval"] = approval
        current_target["drift_status"] = "approved_over_budget"
        raw["allocation_target_set"] = current_target
        target_set = current_target

    update_json_object(chosen.state_path, mutate_approval, default={"assets": {}})
    AuditLog(chosen.audit_log_path).append(
        "allocation_target_drift_approved",
        {
            "target_set_id": target_set.get("target_set_id"),
            **approval,
            "reason": (
                "User approved current over-budget fixed-target estimate: "
                f"${float(approval.get('approved_estimated_cost_usd') or 0.0):,.2f} vs ${float(target_set.get('budget_usd') or 0.0):,.2f} budget."
            ),
        },
        actor="user",
        cause="allocation_drift_approval",
    )
    return {
        "target_set_id": target_set.get("target_set_id"),
        "drift_status": target_set.get("drift_status"),
        "budget_drift_approval": dict(approval),
    }


def bot_book_symbols(paths: LivePaths | None = None) -> list[str]:
    """Symbols the bot may touch: live config ∪ active_selection (incl. exit_only).

    Never expand to arbitrary IBKR longs — Reduce/rebalance must stay inside this set.
    """
    chosen = _paths(paths)
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(raw: object) -> None:
        sym = str(raw or "").upper().strip()
        if not sym or sym in seen:
            return
        seen.add(sym)
        ordered.append(sym)

    if chosen.config_path.exists():
        config = load_live_config(chosen.config_path)
        for sym in config.symbols:
            _add(sym)
    picker_paths = PickerPaths(project_root=chosen.project_root, account_id=chosen.account_id)
    active = load_active(picker_paths.active_selection_path)
    if active is not None:
        for row in active.symbols:
            _add(row.symbol)
    return ordered


def scoped_bot_positions(
    paths: LivePaths | None,
    positions: Mapping[str, float],
) -> dict[str, float]:
    """Longs in ``positions`` that belong to the bot book (fail closed if book empty)."""
    book = {s.upper() for s in bot_book_symbols(paths)}
    if not book:
        return {}
    out: dict[str, float] = {}
    for key, qty in positions.items():
        sym = str(key).upper()
        if sym not in book:
            continue
        shares = float(qty or 0.0)
        if shares > 1e-9:
            out[sym] = shares
    return out


def preview_reduce_to_budget(
    *,
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    budget_usd: float,
    paths: LivePaths | None = None,
) -> list[dict[str, Any]]:
    """Dry-run reduce plan (no orders). Scopes to bot book when ``paths`` is set."""
    scoped = (
        scoped_bot_positions(paths, positions)
        if paths is not None
        else {str(k).upper(): float(v) for k, v in positions.items() if float(v or 0) > 1e-9}
    )
    sells = plan_reduce_to_budget(scoped, prices, budget_usd=float(budget_usd))
    return [
        {
            "symbol": s.symbol,
            "shares": s.shares,
            "price": s.price,
            "notional": round(s.notional, 2),
        }
        for s in sells
    ]


def _market_data_broker(broker: Any) -> Any:
    return getattr(broker, "inner", broker)


def _entry_close_series(
    broker: Any,
    symbols: Sequence[str],
    provided: Mapping[str, Sequence[float]] | None,
) -> dict[str, list[float]]:
    """Completed RTH hourly close series keyed by symbol, best effort."""
    wanted = [str(sym).upper() for sym in symbols]
    out: dict[str, list[float]] = {}
    for sym, series in (provided or {}).items():
        key = str(sym).upper()
        if key not in wanted or not isinstance(series, (list, tuple)):
            continue
        values: list[float] = []
        for raw in series:
            try:
                values.append(float(raw))
            except (TypeError, ValueError):
                continue
        if values:
            out[key] = values
    missing = [sym for sym in wanted if sym not in out]
    if missing and hasattr(broker, "latest_hourly_closes"):
        try:
            result = broker.latest_hourly_closes(missing, use_rth=True)
            series_map = result[2] if len(result) >= 3 else {}
            for sym, series in (series_map or {}).items():
                key = str(sym).upper()
                values = []
                for raw in series or []:
                    try:
                        values.append(float(raw))
                    except (TypeError, ValueError):
                        continue
                if values:
                    out[key] = values
        except Exception:  # noqa: BLE001 - missing history fails closed below
            pass
    return out


def _allocation_gate_map(
    paths: LivePaths,
    symbols: Sequence[str],
    prices: Mapping[str, float],
    positions: Mapping[str, float],
    *,
    broker: Any = None,
    state: dict[str, Any] | None = None,
    entry_closes: Mapping[str, Sequence[float]] | None = None,
    allocation_id: str | None = None,
    price_sources: Mapping[str, str] | None = None,
    price_metadata: Mapping[str, Mapping[str, Any]] | None = None,
    now: datetime | None = None,
    persist: bool = True,
    state_writer: MergedStateWriter | None = None,
    audit_actor: str = "system",
    audit_cause: str = "allocation_gate_state",
) -> tuple[dict[str, bool], dict[str, str], dict[str, dict[str, Any]]]:
    """Hybrid allocation-entry gate.

    Flat symbols use the documented rolling 20-completed-hour first-entry seed.
    Already-held symbols use a fresh persisted top-up trough for the current
    allocation episode. The trough is versioned by allocation ID so a later
    list/budget change cannot accidentally inherit an older episode's low.
    """
    raw = _state_for_update(paths, state)
    assets = raw.setdefault("assets", {})
    troughs = raw.setdefault("rebalance_troughs", {})
    trough_meta = raw.setdefault("rebalance_trough_meta", {})
    cfg = load_live_config(paths.config_path) if paths.config_path.exists() else None
    pct = {row.symbol.upper(): float(row.buy_rise_pct) / 100.0 for row in (cfg.assets if cfg else [])}
    closes = _entry_close_series(broker, symbols, entry_closes)
    moment = (now or datetime.now(timezone.utc)).isoformat()
    context = str(allocation_id or "manual")
    out: dict[str, bool] = {}
    reasons: dict[str, str] = {}
    details: dict[str, dict[str, Any]] = {}

    for sym in symbols:
        key = str(sym).upper()
        try:
            px = float(prices.get(key) or 0.0)
        except (TypeError, ValueError):
            px = 0.0
        if px <= 0:
            out[key] = False
            reasons[key] = "missing_price"
            continue
        threshold = pct.get(key, 0.02)
        held = float(positions.get(key, 0.0) or 0.0) > 1e-9
        source = str((price_sources or {}).get(key) or "unknown")
        oracle_meta = dict((price_metadata or {}).get(key) or {})

        if not held:
            # First entries do not use the persisted top-up trough at all.
            troughs.pop(key, None)
            trough_meta.pop(key, None)
            row = assets.get(key)
            if isinstance(row, dict):
                row.pop("rebalance_trough", None)
                row.pop("rebalance_trough_plan_id", None)
                row.pop("rebalance_trough_updated_at", None)
            ready, seed_low, qualifies = seeded_bounce_entry(
                closes.get(key) or [],
                price=px,
                buy_rise=threshold,
            )
            if not ready:
                out[key] = False
                reasons[key] = "entry_history_pending"
            elif not qualifies:
                out[key] = False
                reasons[key] = "entry_bounce_waiting"
            else:
                out[key] = True
            details[key] = {
                "gate": "first_entry_20h",
                "price": px,
                "seed_low": seed_low,
                "threshold": threshold,
                "ready": ready,
                "price_source": source,
                "price_bar_ts": oracle_meta.get("bar_start_at"),
                "price_bar_end": oracle_meta.get("bar_end_at"),
                "price_captured_at": oracle_meta.get("captured_at_utc"),
                "price_age_after_end_seconds": oracle_meta.get("age_after_bar_end_seconds"),
                "price_confirmation": oracle_meta.get("confirmation_method"),
                "price_data_delay_class": oracle_meta.get("data_delay_class"),
            }
            continue

        existing = troughs.get(key)
        meta = trough_meta.get(key) if isinstance(trough_meta.get(key), dict) else {}
        try:
            existing_value = float(existing)
        except (TypeError, ValueError):
            existing_value = 0.0
        same_episode = str(meta.get("plan_id") or "") == context
        if existing_value <= 0 or not same_episode:
            trough = px
            started_at = moment
        else:
            trough = min(existing_value, px)
            started_at = str(meta.get("started_at") or moment)
        troughs[key] = trough
        trough_meta[key] = {
            "plan_id": context,
            "started_at": started_at,
            "updated_at": moment,
            "price_source": source,
        }
        row = assets.setdefault(key, {})
        if isinstance(row, dict):
            row["rebalance_trough"] = trough
            row["rebalance_trough_plan_id"] = context
            row["rebalance_trough_updated_at"] = moment
        allowed = bool(same_episode and existing_value > 0 and px >= trough * (1.0 + threshold))
        out[key] = allowed
        if not allowed:
            reasons[key] = "bounce_gate"
        details[key] = {
            "gate": "held_topup_fresh",
            "price": px,
            "trough": trough,
            "threshold": threshold,
            "plan_id": context,
            "price_source": source,
            "price_bar_ts": oracle_meta.get("bar_start_at"),
            "price_bar_end": oracle_meta.get("bar_end_at"),
            "price_captured_at": oracle_meta.get("captured_at_utc"),
            "price_age_after_end_seconds": oracle_meta.get("age_after_bar_end_seconds"),
            "price_confirmation": oracle_meta.get("confirmation_method"),
            "price_data_delay_class": oracle_meta.get("data_delay_class"),
            "fresh_start": not (existing_value > 0 and same_episode),
            "persisted_trough": existing_value if existing_value > 0 and same_episode else None,
            "would_ratchet": bool(existing_value > 0 and same_episode and px < existing_value),
        }

    if persist:
        _publish_state(paths, raw, state_writer, actor=audit_actor, cause=audit_cause)
    return out, reasons, details


def preview_allocation_gate(
    paths: LivePaths,
    symbols: Sequence[str],
    prices: Mapping[str, float],
    positions: Mapping[str, float],
    *,
    broker: Any = None,
    state: dict[str, Any] | None = None,
    entry_closes: Mapping[str, Sequence[float]] | None = None,
    allocation_id: str | None = None,
    price_sources: Mapping[str, str] | None = None,
    price_metadata: Mapping[str, Mapping[str, Any]] | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, bool], dict[str, str], dict[str, dict[str, Any]]]:
    """Read-only hybrid allocation-gate evaluation for worker/dashboard display."""
    return _allocation_gate_map(
        paths,
        symbols,
        prices,
        positions,
        broker=broker,
        state=state,
        entry_closes=entry_closes,
        allocation_id=allocation_id,
        price_sources=price_sources,
        price_metadata=price_metadata,
        now=now,
        persist=False,
    )


def _exit_only_symbols(paths: LivePaths) -> set[str]:
    """Symbols currently marked exit_only in active_selection (rotate leftovers)."""
    picker_paths = PickerPaths(project_root=paths.project_root, account_id=paths.account_id)
    active = load_active(picker_paths.active_selection_path)
    if active is None:
        return set()
    return {str(row.symbol).upper() for row in active.symbols if row.exit_only}


def _exit_only_invested_usd(
    paths: LivePaths,
    positions: Mapping[str, float],
    prices: Mapping[str, float],
) -> float:
    """USD mark of exit-only longs still held (counts against the wallet)."""
    exit_syms = _exit_only_symbols(paths)
    if not exit_syms:
        return 0.0
    subset = {
        sym: float(positions.get(sym, 0.0) or 0.0)
        for sym in exit_syms
    }
    return invested_usd(subset, prices)


def _allocation_symbol_context(paths: LivePaths, symbols: Sequence[str]) -> tuple[list[str], list[str], list[str], list[str]]:
    """Return configured, active, entry-pending, and exit-only allocation symbols."""
    requested = clean_symbols(symbols)
    configured: list[str] = []
    if paths.config_path.exists():
        configured = clean_symbols(load_live_config(paths.config_path).symbols)
    picker_paths = PickerPaths(project_root=paths.project_root, account_id=paths.account_id)
    active = load_active(picker_paths.active_selection_path)
    exit_only = sorted({str(row.symbol).upper() for row in active.symbols if row.exit_only}) if active else []
    entry_pending = sorted({str(row.symbol).upper() for row in active.symbols if row.entry_pending}) if active else []
    ordered = ordered_allocation_symbols(configured or requested, requested, exit_only)
    exits = set(exit_only)
    active_symbols = [symbol for symbol in ordered if symbol not in exits]
    return ordered, active_symbols, entry_pending, exit_only


def _target_generation_summary(
    exc: TargetGenerationError,
    *,
    symbols: Sequence[str],
    budget_usd: float,
    dry_run: bool,
) -> dict[str, Any]:
    ordered = clean_symbols(symbols)
    target = float(budget_usd) / len(ordered) if ordered else 0.0
    missing = set(exc.missing_symbols)
    result = RebalancePlanResult(
        skipped=[
            RebalanceSkip(
                symbol=symbol,
                reason="target_price_pending" if symbol in missing else "target_generation_pending",
                target_usd=target,
                current_usd=0.0,
            )
            for symbol in ordered
        ],
        target_per_sleeve=target,
        n_symbols=len(ordered),
        deployable_budget_usd=max(0.0, float(budget_usd)),
    )
    summary = _rebalance_summary(result, dry_run=dry_run, budget_usd=float(budget_usd))
    summary["target_generation_pending"] = True
    summary["target_generation_error"] = str(exc)
    return summary


def _current_or_transient_target_set(
    state: Mapping[str, Any],
    *,
    configured_symbols: Sequence[str],
    active_symbols: Sequence[str],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    budget_usd: float,
    exit_only_symbols: Sequence[str],
    entry_pending_symbols: Sequence[str],
    exit_only_invested_usd: float,
    source: str,
    allocation_id: str | None = None,
    amount: float | None = None,
    currency: str | None = None,
    account_currency: str | None = None,
    usd_cad_rate: float | None = None,
    price_sources: Mapping[str, str] | None = None,
    price_bar_timestamps: Mapping[str, str] | None = None,
    price_snapshot_meta: Mapping[str, Any] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    existing = state.get("allocation_target_set") if isinstance(state, Mapping) else None
    if target_set_is_current(existing, active_symbols, float(budget_usd)):
        return dict(existing)
    target_set, _ = calculate_allocation_target_set(
        configured_symbols=configured_symbols,
        active_symbols=active_symbols,
        positions=positions,
        prices=prices,
        budget_usd=float(budget_usd),
        exit_only_symbols=exit_only_symbols,
        entry_pending_symbols=entry_pending_symbols,
        exit_only_invested_usd=exit_only_invested_usd,
        fee_schedule=default_ibkr_us_stock_schedule(),
        source=source,
        allocation_id=allocation_id,
        amount=amount,
        currency=currency,
        account_currency=account_currency,
        usd_cad_rate=usd_cad_rate,
        price_sources=price_sources,
        price_bar_timestamps=price_bar_timestamps,
        price_snapshot_meta=price_snapshot_meta,
        created_at=created_at,
    )
    return target_set


def _order_row(o: Any) -> dict[str, Any]:
    return {
        "symbol": o.symbol,
        "side": o.side,
        "shares": o.shares,
        "price": o.price,
        "notional": round(float(o.notional), 2),
        "target_usd": round(float(o.target_usd), 2),
        "current_usd": round(float(o.current_usd), 2),
        "target_shares": getattr(o, "target_shares", None),
    }


def _skip_row(s: Any) -> dict[str, Any]:
    return {
        "symbol": s.symbol,
        "reason": s.reason,
        "target_usd": round(float(s.target_usd), 2),
        "current_usd": round(float(s.current_usd), 2),
        "price": None if s.price is None else round(float(s.price), 4),
        "target_shares": getattr(s, "target_shares", None),
    }


def _apply_order_cap_preview(
    summary: dict[str, Any],
    state: dict[str, Any],
    order_cap: int,
) -> dict[str, Any]:
    cap_rows: list[dict[str, Any]] = []
    for key in ("sells", "buys"):
        kept: list[dict[str, Any]] = []
        for row in list(summary.get(key) or []):
            symbol = str(row.get("symbol") or "").upper()
            if orders_today_for_symbol(state, symbol) >= order_cap:
                cap_rows.append({
                    "symbol": symbol,
                    "reason": "order_cap",
                    "target_usd": row.get("target_usd"),
                    "current_usd": row.get("current_usd"),
                    "price": row.get("price"),
                })
            else:
                kept.append(row)
        summary[key] = kept
    if cap_rows:
        summary["skipped"] = list(summary.get("skipped") or []) + cap_rows
    summary["sell_notional"] = round(sum(float(s["notional"]) for s in summary.get("sells") or []), 2)
    summary["buy_notional"] = round(sum(float(b["notional"]) for b in summary.get("buys") or []), 2)
    summary["orders"] = list(summary.get("sells") or []) + list(summary.get("buys") or [])
    return summary


def preview_rebalance_to_equal(
    *,
    symbols: Sequence[str],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    budget_usd: float,
    spendable_usd: float,
    bounce_ok: Mapping[str, bool] | None = None,
    gate_reasons: Mapping[str, str] | None = None,
    exit_only_invested_usd: float = 0.0,
    target_shares: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Dry-run fixed-share rebalance (no orders)."""
    plan = plan_rebalance_to_equal(
        symbols,
        positions,
        prices,
        budget_usd=float(budget_usd),
        spendable_usd=float(spendable_usd),
        bounce_ok=bounce_ok,
        gate_reasons=gate_reasons,
        exit_only_invested_usd=float(exit_only_invested_usd),
        target_shares=target_shares,
    )
    return _rebalance_summary(plan, dry_run=True, budget_usd=float(budget_usd))


def preview_rebalance_from_broker(
    broker: Any,
    *,
    symbols: Sequence[str],
    budget_usd: float,
    spendable_usd: float | None = None,
    paths: LivePaths | None = None,
) -> dict[str, Any]:
    """Build bounce-gated retained-stock rebalance preview."""
    chosen = _paths(paths)
    syms = [str(s).upper() for s in symbols if str(s).strip()]
    positions = {str(k).upper(): float(v) for k, v in (broker.get_positions() or {}).items()}
    for sym in syms:
        positions.setdefault(sym, 0.0)
    exit_syms = _exit_only_symbols(chosen)
    price_syms = list(dict.fromkeys([*syms, *sorted(exit_syms)]))
    try:
        live_config = load_live_config(chosen.config_path) if chosen.config_path.exists() else None
        mode_value = getattr(getattr(live_config, "mode", None), "value", getattr(live_config, "mode", None))
    except Exception:  # noqa: BLE001
        mode_value = None
    delay_policy, max_age = allocation_price_policy(mode_value)
    try:
        (
            prices,
            price_sources,
            price_bar_timestamps,
            preview_snapshot_meta,
        ) = broker_target_price_snapshot_details(
            broker,
            price_syms,
            max_age=max_age,
            delay_policy=delay_policy,
        )
    except TargetGenerationError as exc:
        return _target_generation_summary(exc, symbols=syms, budget_usd=float(budget_usd), dry_run=True)
    preview_price_metadata = dict(preview_snapshot_meta.get("symbols") or {})
    bounce_ok, gate_reasons, gate_details = preview_allocation_gate(
        chosen,
        syms,
        prices,
        positions,
        broker=broker,
        price_sources=price_sources,
        price_metadata=preview_price_metadata,
    )
    if spendable_usd is None:
        snap = broker.get_account_snapshot()
        spendable = float(getattr(snap, "spendable_usd", 0.0) or 0.0)
    else:
        spendable = float(spendable_usd)
    exit_only_inv = _exit_only_invested_usd(chosen, positions, prices)
    counter_state = _state_for_update(chosen)
    configured_symbols, active_symbols, entry_pending_symbols, context_exit_syms = _allocation_symbol_context(
        chosen, syms
    )
    if set(context_exit_syms) != set(exit_syms):
        exit_syms = set(context_exit_syms)
    snap_for_meta = broker.get_account_snapshot()
    fx_rates = getattr(snap_for_meta, "fx_rates", None) or {}
    try:
        target_set = _current_or_transient_target_set(
            counter_state,
            configured_symbols=configured_symbols,
            active_symbols=active_symbols,
            positions=positions,
            prices=prices,
            budget_usd=float(budget_usd),
            exit_only_symbols=sorted(exit_syms),
            entry_pending_symbols=entry_pending_symbols,
            exit_only_invested_usd=exit_only_inv,
            source="manual_rebalance_preview",
            account_currency=str(getattr(snap_for_meta, "account_currency", "USD")),
            usd_cad_rate=(float(fx_rates.get("USD")) if fx_rates.get("USD") is not None else None),
            price_sources=price_sources,
            price_bar_timestamps=price_bar_timestamps,
            price_snapshot_meta=preview_snapshot_meta,
        )
    except TargetGenerationError as exc:
        return _target_generation_summary(exc, symbols=syms, budget_usd=float(budget_usd), dry_run=True)
    summary = preview_rebalance_to_equal(
        symbols=syms,
        positions=positions,
        prices=prices,
        budget_usd=float(budget_usd),
        spendable_usd=spendable,
        bounce_ok=bounce_ok,
        gate_reasons=gate_reasons,
        exit_only_invested_usd=exit_only_inv,
        target_shares=target_set.get("target_shares") or {},
    )
    summary["allocation_target_set"] = target_set_public_summary(target_set)
    summary["gate_details"] = gate_details
    reset_order_counters_if_new_day(counter_state)
    return _apply_order_cap_preview(
        summary,
        counter_state,
        _configured_daily_order_cap(chosen),
    )


def _rebalance_summary(
    plan: RebalancePlanResult,
    *,
    dry_run: bool,
    budget_usd: float,
    executed: bool = False,
) -> dict[str, Any]:
    sells = [_order_row(o) for o in plan.sells]
    buys = [_order_row(o) for o in plan.buys]
    return {
        "dry_run": dry_run,
        "executed": executed,
        "budget_usd": float(budget_usd),
        "deployable_budget_usd": round(float(plan.deployable_budget_usd), 2),
        "exit_only_invested_usd": round(float(plan.exit_only_invested_usd), 2),
        "target_per_sleeve": round(float(plan.target_per_sleeve), 2),
        "target_shares": dict(plan.target_shares or {}),
        "n_symbols": int(plan.n_symbols),
        "sells": sells,
        "buys": buys,
        "skipped": [_skip_row(s) for s in plan.skipped],
        "sell_notional": round(sum(float(s["notional"]) for s in sells), 2),
        "buy_notional": round(sum(float(b["notional"]) for b in buys), 2),
        "orders": sells + buys,
    }


def _require_trading_enabled(paths: LivePaths) -> None:
    status = live_status(paths)
    if not status.get("trading_enabled"):
        raise RuntimeError("Trading is disabled — enable under Safety before rebalance.")


def _require_trading_enabled_before_order(
    paths: LivePaths,
    *,
    symbol: str,
    side: str,
    quantity: float,
    actor: str,
    cause: str,
    initiated_by: str | None = None,
) -> None:
    """Re-read the atomic operator gate at the last order-capable point."""
    try:
        _require_trading_enabled(paths)
    except RuntimeError as exc:
        if "Trading is disabled" not in str(exc):
            raise
        AuditLog(paths.audit_log_path).append(
            "control_gate_blocked_order",
            {
                "symbol": str(symbol).upper(),
                "side": str(side).upper(),
                "quantity": float(quantity),
                "decision": "Order blocked because trading was disabled during manual maintenance",
            },
            actor=actor,
            cause=cause,
            initiated_by=initiated_by,
        )
        raise


def _require_rth(now: datetime | None = None) -> None:
    ts = now or datetime.now(timezone.utc)
    if is_us_equity_rth(ts):
        return
    nxt = next_rth_open(ts)
    raise RuntimeError(
        f"Not US regular hours — rebalance refused. Next RTH open ≈ {nxt.isoformat()}"
    )


def _require_order_time_rth_if_real_broker(broker: Any) -> None:
    """Re-check the wall-clock session immediately before a real order.

    Rebalance/reduce loops can begin shortly before an early/full close and
    take material time generating targets or waiting on broker responses. The
    initial logical timestamp is therefore not sufficient for production IBKR
    order submission. In-memory test brokers do not opt into this wall-clock
    check.
    """
    if broker_requires_order_time_recheck(broker):
        _require_rth()


def _pause_live_worker(paths: LivePaths, *, dry_run: bool) -> dict[str, Any]:
    """Stop future worker cycles and prevent Gateway health from restarting them.

    The pause file is deliberate coordination metadata: gateway-health must not
    undo the timer stop while a manual order-capable action is in progress. A
    pre-existing operator pause is never removed by manual order maintenance.
    """
    root = paths.project_root or ROOT
    pause_path = root / "live-worker.pause"
    if dry_run:
        return {
            "path": pause_path,
            "created_pause": False,
            "preexisting_pause": pause_path.exists(),
            "timer_was_active": False,
            "dry_run": True,
        }
    preexisting = pause_path.exists()
    try:
        timer_was_active = systemd_active_state("live-worker.timer") == "active"
    except Exception:
        # Prior timer state is evidence for restoration only. Do not let a
        # status-read problem turn into an unwanted timer start later.
        timer_was_active = False
    created = False
    if not preexisting:
        write_json_atomic(
            pause_path,
            {
                "reason": "manual order-capable maintenance",
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
            },
        )
        created = True
    stop_worker_timer_and_wait_idle(dry_run=dry_run)
    return {
        "path": pause_path,
        "created_pause": created,
        "preexisting_pause": preexisting,
        "timer_was_active": timer_was_active,
        "dry_run": False,
    }


def _verify_manual_ordering_quiescent(paths: LivePaths, broker: Any) -> dict[str, Any]:
    """Fail closed before manual orders unless broker order state is stable."""
    try:
        return verify_broker_ordering_quiescent(broker, account_id=paths.account_id)
    except Exception as exc:
        AuditLog(paths.audit_log_path).append(
            "manual_maintenance_blocked",
            {
                "decision": "Manual order-capable action refused before submission",
                "reason": str(exc),
                "worker_timer": "left_stopped",
            },
            actor="system",
            cause="manual_order_drain_blocked",
        )
        raise


def _resume_live_worker(pause_state: dict[str, Any], *, dry_run: bool) -> None:
    from app.live.paper_reset import systemctl

    if dry_run or pause_state.get("dry_run"):
        return
    if pause_state.get("created_pause"):
        pause_state["path"].unlink(missing_ok=True)
    if pause_state.get("timer_was_active") and not pause_state.get("preexisting_pause"):
        systemctl(["start", "live-worker.timer"], dry_run=dry_run)


def _sync_state_after_rebalance(
    paths: LivePaths,
    *,
    budget_usd: float,
    broker: Any,
    prices: Mapping[str, float],
    bought: Sequence[str],
    sold: Sequence[str],
    buy_fills: Mapping[str, Mapping[str, Any]] | None = None,
    state: dict[str, Any] | None = None,
    state_writer: MergedStateWriter | None = None,
    audit_actor: str = "system",
    audit_cause: str = "manual_rebalance_state_sync",
) -> None:
    """Align sleeve shares/peak/trough/flags with broker after dashboard rebalance."""
    positions = {str(k).upper(): float(v) for k, v in broker.get_positions().items()}
    touched = {str(s).upper() for s in list(bought) + list(sold)}
    raw = _state_for_update(paths, state)
    assets = raw.setdefault("assets", {})
    raw["trading_budget_usd"] = float(budget_usd)

    for sym in touched:
        row = dict(assets.get(sym) or {})
        sh = float(positions.get(sym, 0.0) or 0.0)
        px = float(prices.get(sym) or row.get("last_price") or 0.0)
        row["shares"] = max(0.0, sh)
        if px > 0:
            row["last_price"] = px
        if sh <= 1e-9:
            row["peak"] = None
            row["exit_pending"] = False
            row["first_entry_filled_at"] = None
            row["first_entry_order_id"] = None
            # Keep trough for re-entry tracking if present.
        else:
            row["exit_pending"] = False
            fill = (buy_fills or {}).get(sym)
            if fill and float(fill.get("filled_qty", 0.0) or 0.0) > 0:
                avg = float(fill.get("avg_price", 0.0) or px)
                if bool(fill.get("from_flat")):
                    row["peak"] = avg if avg > 0 else row.get("peak")
                    row["trough"] = None
                    row["first_entry_filled_at"] = str(fill.get("filled_at"))
                    row["first_entry_order_id"] = str(fill.get("order_id") or "")
                elif row.get("peak") is None:
                    row["peak"] = avg if avg > 0 else px if px > 0 else row.get("peak")
            # Partial sell: keep peak for trail.
        assets[sym] = row

    # Also refresh shares for any listed asset from broker (reconcile).
    for sym, sh in positions.items():
        if sym in assets:
            assets[sym]["shares"] = max(0.0, float(sh))

    # Reconcile the fixed-share row contract after fills. In particular, a
    # completed allocation sell must clear required_sell_qty so the ordinary
    # worker does not sell the same excess a second time.
    target_set = raw.get("allocation_target_set")
    if isinstance(target_set, dict) and target_set.get("target_shares"):
        context_symbols = list(target_set.get("active_symbols") or sorted(positions))
        configured, active_symbols, entry_pending_symbols, exit_symbols = _allocation_symbol_context(
            paths, context_symbols
        )
        entry_pending_symbols = [
            symbol for symbol in entry_pending_symbols if symbol not in {str(s).upper() for s in bought}
        ]
        sync_rows_from_target_set(
            raw,
            target_set=target_set,
            configured_symbols=configured,
            active_symbols=active_symbols,
            positions=positions,
            exit_only_symbols=exit_symbols,
            entry_pending_symbols=entry_pending_symbols,
            reference_prices=prices,
        )
        for sym, fill in (buy_fills or {}).items():
            row = assets.get(str(sym).upper())
            if not isinstance(row, dict) or not row.get("topup_pending"):
                continue
            fill_price = float(fill.get("avg_price", 0.0) or 0.0)
            if fill_price > 0:
                row["topup_trough"] = fill_price

    _publish_state(paths, raw, state_writer, actor=audit_actor, cause=audit_cause)

    picker_paths = PickerPaths(project_root=paths.project_root, account_id=paths.account_id)
    active = load_active(picker_paths.active_selection_path)
    if active is not None:
        dirty = False
        for sym in bought:
            if clear_entry_pending(active, str(sym).upper()):
                dirty = True
        if dirty:
            save_active(picker_paths.active_selection_path, active)


def execute_rebalance_to_equal(
    broker: Any,
    *,
    symbols: Sequence[str],
    budget_usd: float,
    dry_run: bool = True,
    paths: LivePaths | None = None,
    pause_worker: bool = True,
    now: datetime | None = None,
    state: dict[str, Any] | None = None,
    entry_closes: Mapping[str, Sequence[float]] | None = None,
    allocation_id: str | None = None,
    allocation_amount: float | None = None,
    allocation_currency: str | None = None,
    allocation_budget_cause: str | None = None,
    state_base: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Rebalance toward the authoritative fixed-share allocation target set.

    Stops live-worker for the duration when ``pause_worker`` and not dry_run.
    """
    chosen = _paths(paths)
    _require_trading_enabled(chosen)
    if not dry_run:
        _require_rth(now)

    syms = [str(s).upper() for s in symbols if str(s).strip()]
    if not syms:
        raise ValueError("no symbols to rebalance")

    execution_actor = "worker" if allocation_id else "user"
    execution_cause = (
        (
            "capital_plan_retry"
            if allocation_budget_cause == "capital_plan_retry"
            else "capital_plan_execution"
        )
        if allocation_id
        else "manual_rebalance"
    )
    execution_reason = "Capital plan allocation" if allocation_id else "User rebalance"
    execution_initiated_by = "user" if allocation_id else None

    worker_paused = False
    manual_lock = None
    pause_state: dict[str, Any] | None = None
    try:
        if pause_worker and not dry_run:
            manual_lock = maintenance_lock(chosen.project_root or ROOT)
            manual_lock.acquire()
            pause_state = _pause_live_worker(chosen, dry_run=False)
            _verify_manual_ordering_quiescent(chosen, broker)
            worker_paused = True
        counter_state = _state_for_update(chosen, state)
        writer_base = (
            copy.deepcopy(counter_state)
            if state is None and state_base is None
            else state_base
        )
        state_writer = MergedStateWriter(chosen, counter_state, base=writer_base) if not dry_run else None
        reset_order_counters_if_new_day(counter_state, now)
        order_cap = _configured_daily_order_cap(chosen)
        cap_skips: list[RebalanceSkip] = []
        if not dry_run:
            set_trading_budget_usd(
                chosen,
                float(budget_usd),
                state=counter_state,
                audit_actor="worker" if allocation_id else "user",
                audit_cause=(
                    allocation_budget_cause
                    or ("capital_plan_execution" if allocation_id else "manual_rebalance")
                ),
                audit_initiated_by="user" if allocation_id else None,
                allocation_id=allocation_id,
            )
        positions = {
            str(k).upper(): float(v) for k, v in (broker.get_positions() or {}).items()
        }
        exit_syms = _exit_only_symbols(chosen)
        configured_symbols, active_symbols, entry_pending_symbols, context_exit_syms = _allocation_symbol_context(
            chosen, syms
        )
        if set(context_exit_syms) != set(exit_syms):
            exit_syms = set(context_exit_syms)
        price_syms = list(dict.fromkeys([*active_symbols, *sorted(exit_syms)]))
        # Allocation-owned actions use one complete, confirmed minute-bar
        # snapshot for target conversion, gates, drift evaluation, and order
        # sizing. There is no portfolio-mark or state-price fallback here:
        # those inputs have different freshness semantics and must remain
        # valuation/display-only rather than becoming sizing inputs.
        target_created_at = (now or datetime.now(timezone.utc)).isoformat()
        try:
            live_config = load_live_config(chosen.config_path) if chosen.config_path.exists() else None
            mode_value = getattr(getattr(live_config, "mode", None), "value", getattr(live_config, "mode", None))
        except Exception:  # noqa: BLE001
            mode_value = None
        delay_policy, max_age = allocation_price_policy(mode_value)
        try:
            capital_snapshot_details = broker_target_price_snapshot_details(
                broker,
                price_syms,
                captured_at=target_created_at,
                max_age=max_age,
                delay_policy=delay_policy,
            )
        except TargetGenerationError as exc:
            return _target_generation_summary(
                exc,
                symbols=syms,
                budget_usd=float(budget_usd),
                dry_run=dry_run,
            )
        (
            prices,
            price_sources,
            price_bar_timestamps,
            allocation_snapshot_meta,
        ) = capital_snapshot_details
        allocation_price_metadata = dict(allocation_snapshot_meta.get("symbols") or {})

        exit_only_inv = _exit_only_invested_usd(chosen, positions, prices)
        target_snapshot = broker.get_account_snapshot()
        target_fx_rates = getattr(target_snapshot, "fx_rates", None) or {}
        prior_target_id = str((counter_state.get("allocation_target_set") or {}).get("target_set_id") or "")
        target_snapshot_generation = not target_set_is_current(
            counter_state.get("allocation_target_set"), active_symbols, float(budget_usd)
        )
        try:
            target_prices = dict(prices)
            target_price_sources = dict(price_sources)
            target_price_bar_timestamps = dict(price_bar_timestamps)
            target_snapshot_meta = dict(allocation_snapshot_meta)
            target_exit_only_inv = exit_only_inv
            existing_target_set = counter_state.get("allocation_target_set")
            if not target_set_is_current(existing_target_set, active_symbols, float(budget_usd)):
                target_exit_positions = {
                    symbol: float(positions.get(symbol, 0.0) or 0.0) for symbol in exit_syms
                }
                target_exit_only_inv = invested_usd(target_exit_positions, target_prices)
            if dry_run:
                target_set = _current_or_transient_target_set(
                    counter_state,
                    configured_symbols=configured_symbols,
                    active_symbols=active_symbols,
                    positions=positions,
                    prices=target_prices,
                    budget_usd=float(budget_usd),
                    exit_only_symbols=sorted(exit_syms),
                    entry_pending_symbols=entry_pending_symbols,
                    exit_only_invested_usd=target_exit_only_inv,
                    source="capital_plan_preview" if allocation_id else "manual_rebalance_preview",
                    allocation_id=allocation_id,
                    amount=allocation_amount,
                    currency=allocation_currency,
                    account_currency=str(getattr(target_snapshot, "account_currency", "USD")),
                    usd_cad_rate=(float(target_fx_rates.get("USD")) if target_fx_rates.get("USD") is not None else None),
                    price_sources=target_price_sources,
                    price_bar_timestamps=target_price_bar_timestamps,
                    price_snapshot_meta=target_snapshot_meta,
                    created_at=target_created_at,
                )
                targets_changed = False
            else:
                target_set, targets_changed = ensure_allocation_target_set(
                    counter_state,
                    configured_symbols=configured_symbols,
                    active_symbols=active_symbols,
                    positions=positions,
                    prices=target_prices,
                    budget_usd=float(budget_usd),
                    exit_only_symbols=sorted(exit_syms),
                    entry_pending_symbols=entry_pending_symbols,
                    exit_only_invested_usd=target_exit_only_inv,
                    fee_schedule=default_ibkr_us_stock_schedule(),
                    source="capital_plan" if allocation_id else "manual_rebalance",
                    allocation_id=allocation_id,
                    amount=allocation_amount,
                    currency=allocation_currency,
                    account_currency=str(getattr(target_snapshot, "account_currency", "USD")),
                    usd_cad_rate=(float(target_fx_rates.get("USD")) if target_fx_rates.get("USD") is not None else None),
                    price_sources=target_price_sources,
                    price_bar_timestamps=target_price_bar_timestamps,
                    price_snapshot_meta=target_snapshot_meta,
                    created_at=target_created_at,
                )
        except TargetGenerationError as exc:
            return _target_generation_summary(
                exc,
                symbols=syms,
                budget_usd=float(budget_usd),
                dry_run=dry_run,
            )
        if target_snapshot_generation:
            # The first execution of a newly converted target set must use the
            # same internally consistent price snapshot that created it. Using
            # a separate mixed execution book here can manufacture immediate
            # hard-budget drift purely from price-source differences.
            prices = dict(target_prices)
            price_sources = dict(target_price_sources)

        target_id = str(target_set.get("target_set_id") or "")
        if target_id:
            counter_state.pop("allocation_target_error", None)
        if targets_changed:
            _publish_state(
                chosen,
                counter_state,
                state_writer,
                actor=execution_actor,
                cause=execution_cause,
                initiated_by=execution_initiated_by,
            )
        if not dry_run and target_id and target_id != prior_target_id:
            AuditLog(chosen.audit_log_path).append(
                "allocation_target_set_created",
                {
                    "target_set_id": target_id,
                    "source": target_set.get("source"),
                    "allocation_id": target_set.get("allocation_id"),
                    "budget_usd": target_set.get("budget_usd"),
                    "target_shares": target_set.get("target_shares"),
                    "estimated_cost_usd": target_set.get("estimated_cost_usd"),
                    "estimated_unallocated_usd": target_set.get("estimated_unallocated_usd"),
                    "created_at_utc": target_set.get("created_at_utc"),
                    "reason": "Fixed allocation targets created: " + ", ".join(
                        f"{symbol} {shares} sh"
                        for symbol, shares in (target_set.get("target_shares") or {}).items()
                    ),
                },
                actor="worker" if allocation_id else "user",
                cause=(
                    "capital_plan_target_set_created"
                    if allocation_id
                    else "manual_rebalance_target_set_created"
                ),
                initiated_by="user" if allocation_id else None,
            )

        bounce_ok, gate_reasons, gate_details = _allocation_gate_map(
            chosen,
            syms,
            prices,
            positions,
            broker=broker,
            state=counter_state,
            entry_closes=entry_closes,
            allocation_id=allocation_id,
            price_sources=price_sources,
            price_metadata=allocation_price_metadata,
            now=now,
            persist=not dry_run,
            state_writer=state_writer,
            audit_actor=execution_actor,
            audit_cause=execution_cause,
        )
        merged_target = counter_state.get("allocation_target_set")
        if isinstance(merged_target, dict) and str(merged_target.get("target_set_id") or "") == str(target_set.get("target_set_id") or ""):
            target_set = copy.deepcopy(merged_target)
        drift_eval = evaluate_target_budget_drift(
            target_set,
            positions=positions,
            prices=prices,
            fee_schedule=default_ibkr_us_stock_schedule(),
            evaluated_at=(now or datetime.now(timezone.utc)).isoformat(),
        )
        drift_eval["price_snapshot"] = dict(allocation_snapshot_meta)
        drift_is_approved = target_drift_approved(target_set, drift_eval)
        drift_blocks_buys = bool(drift_eval.get("over_budget")) and not drift_is_approved
        if drift_blocks_buys:
            target_set["drift_status"] = "over_budget_pending_review"
        elif drift_eval.get("over_budget") and drift_is_approved:
            target_set["drift_status"] = "approved_over_budget"
        else:
            target_set["drift_status"] = "within_budget"
        target_set["latest_budget_drift"] = drift_eval
        if not dry_run and isinstance(counter_state.get("allocation_target_set"), dict):
            if str((counter_state.get("allocation_target_set") or {}).get("target_set_id") or "") == str(target_set.get("target_set_id") or ""):
                counter_state["allocation_target_set"] = dict(target_set)
                _publish_state(
                    chosen,
                    counter_state,
                    state_writer,
                    actor=execution_actor,
                    cause=execution_cause,
                    initiated_by=execution_initiated_by,
                )
        if drift_blocks_buys:
            from math import floor
            for sym in syms:
                key = str(sym).upper()
                target_qty = int((target_set.get("target_shares") or {}).get(key, 0) or 0)
                held_qty = int(floor(max(0.0, float(positions.get(key, 0.0) or 0.0)) + 1e-9))
                if target_qty > held_qty:
                    bounce_ok[key] = False
                    gate_reasons[key] = "hard_budget_drift"
                    details = dict(gate_details.get(key) or {})
                    details["hard_budget_drift"] = drift_eval
                    details["gate"] = "hard_budget_drift"
                    gate_details[key] = details

        snap = target_snapshot
        spendable = float(getattr(snap, "spendable_usd", 0.0) or 0.0)
        exit_only_inv = _exit_only_invested_usd(chosen, positions, prices)

        plan = plan_rebalance_to_equal(
            syms,
            positions,
            prices,
            budget_usd=float(budget_usd),
            spendable_usd=spendable,
            bounce_ok=bounce_ok,
            gate_reasons=gate_reasons,
            exit_only_invested_usd=exit_only_inv,
            target_shares=target_set.get("target_shares") or {},
        )
        summary = _rebalance_summary(plan, dry_run=dry_run, budget_usd=float(budget_usd))
        summary["allocation_target_set"] = target_set_public_summary(target_set)
        if dry_run:
            summary = _apply_order_cap_preview(summary, counter_state, order_cap)
        summary["gate_details"] = gate_details
        if dry_run or not plan.orders:
            return summary

        ib = getattr(_market_data_broker(broker), "ib", None)
        sold_syms: list[str] = []
        submitted_sells: list[RebalanceOrder] = []
        for o in plan.sells:
            order_count = orders_today_for_symbol(counter_state, o.symbol)
            if order_count >= order_cap:
                cap_skips.append(_order_cap_skip(o))
                _trigger_order_cap_incident(
                    chosen,
                    now,
                    symbol=o.symbol,
                    count=order_count,
                    order_cap=order_cap,
                )
                print(f"rebalance: SELL {o.symbol} x {o.shares} -> order_cap")
                continue
            _require_trading_enabled_before_order(
                chosen,
                symbol=o.symbol,
                side="SELL",
                quantity=float(o.shares),
                actor=execution_actor,
                cause=execution_cause,
                initiated_by=execution_initiated_by,
            )
            _require_order_time_rth_if_real_broker(broker)
            result = broker.place_market_order(o.symbol, "SELL", o.shares)
            submitted_sells.append(o)
            _record_counted_control_order(
                chosen,
                counter_state,
                symbol=o.symbol,
                status=str(getattr(result, "status", "")),
                order_cap=order_cap,
                now=now,
                state_writer=state_writer,
                actor=execution_actor,
                cause=execution_cause,
            )
            record_broker_order(AuditLog(chosen.audit_log_path), result, symbol=o.symbol,
                                side="SELL", quantity=o.shares, expected_price=o.price,
                                reason=execution_reason, sleeve="Base",
                                estimated_fees=estimate_equity_order_fees("SELL", o.shares, o.price,
                                    default_ibkr_us_stock_schedule())["total"],
                                price_metadata=allocation_price_metadata.get(str(o.symbol).upper()),
                                actor=execution_actor, cause=execution_cause,
                                initiated_by=execution_initiated_by)
            print(
                f"rebalance: SELL {o.symbol} x {o.shares} -> {getattr(result, 'status', result)}"
            )
            incomplete = _incomplete_order_skip(o, result)
            if incomplete is not None:
                cap_skips.append(incomplete)
            sold_syms.append(o.symbol)
            if ib is not None and hasattr(ib, "sleep"):
                ib.sleep(1)

        # Wait briefly for sell proceeds / position update.
        if submitted_sells:
            deadline = time.time() + 90.0
            while time.time() < deadline:
                if ib is not None and hasattr(ib, "sleep"):
                    ib.sleep(2)
                else:
                    time.sleep(2)
                live = {
                    str(k).upper(): float(v)
                    for k, v in (broker.get_positions() or {}).items()
                }
                done = True
                for o in submitted_sells:
                    before = float(positions.get(o.symbol, 0.0) or 0.0)
                    now_sh = float(live.get(o.symbol, 0.0) or 0.0)
                    if now_sh > before - float(o.shares) + 0.5:
                        done = False
                        break
                if done:
                    break

        snap = broker.get_account_snapshot()
        spendable_after = float(getattr(snap, "spendable_usd", 0.0) or 0.0)
        live_pos = {
            str(k).upper(): float(v) for k, v in (broker.get_positions() or {}).items()
        }
        # Recompute exit-only mark after sells (drops may have sold via other path;
        # rebalance itself never sells exit_only).
        exit_only_inv_after = _exit_only_invested_usd(chosen, live_pos, prices)
        # Rebuild buys only with post-sell cash (no double-count sell proceeds).
        plan_buys = plan_rebalance_to_equal(
            syms,
            live_pos,
            prices,
            budget_usd=float(budget_usd),
            spendable_usd=spendable_after,
            bounce_ok=bounce_ok,
            gate_reasons=gate_reasons,
            exit_only_invested_usd=exit_only_inv_after,
            target_shares=target_set.get("target_shares") or {},
        )
        bought_syms: list[str] = []
        submitted_buys: list[RebalanceOrder] = []
        buy_fill_state: dict[str, dict[str, Any]] = {}
        buy_fee_schedule = default_ibkr_us_stock_schedule()
        for o in plan_buys.buys:
            order_count = orders_today_for_symbol(counter_state, o.symbol)
            if order_count >= order_cap:
                cap_skips.append(_order_cap_skip(o))
                _trigger_order_cap_incident(
                    chosen,
                    now,
                    symbol=o.symbol,
                    count=order_count,
                    order_cap=order_cap,
                )
                print(f"rebalance: BUY {o.symbol} x {o.shares} -> order_cap")
                continue
            cost_cap = reference_buy_cost_cap(o.shares, o.price, buy_fee_schedule)
            limit_price = max_buy_limit_price(o.shares, cost_cap, buy_fee_schedule)
            if limit_price is None:
                cap_skips.append(RebalanceSkip(
                    symbol=o.symbol,
                    reason="cost_protection_unavailable",
                    target_usd=o.target_usd,
                    current_usd=o.current_usd,
                    price=o.price,
                    target_shares=o.target_shares,
                ))
                AuditLog(chosen.audit_log_path).append(
                    "skipped",
                    {
                        "symbol": o.symbol,
                        "side": "BUY",
                        "quantity": float(o.shares),
                        "reason": "cost protection unavailable",
                        "approved_cost_cap_usd": cost_cap,
                    },
                    actor=execution_actor,
                    cause=execution_cause,
                    initiated_by=execution_initiated_by,
                )
                print(f"rebalance: BUY {o.symbol} x {o.shares} -> cost_protection_unavailable")
                continue
            _require_trading_enabled_before_order(
                chosen,
                symbol=o.symbol,
                side="BUY",
                quantity=float(o.shares),
                actor=execution_actor,
                cause=execution_cause,
                initiated_by=execution_initiated_by,
            )
            _require_order_time_rth_if_real_broker(broker)
            result = submit_order_with_cost_protection(
                broker,
                o.symbol,
                "BUY",
                o.shares,
                limit_price=limit_price,
            )
            submitted_buys.append(o)
            _record_counted_control_order(
                chosen,
                counter_state,
                symbol=o.symbol,
                status=str(getattr(result, "status", "")),
                order_cap=order_cap,
                now=now,
                state_writer=state_writer,
                actor=execution_actor,
                cause=execution_cause,
            )
            record_broker_order(AuditLog(chosen.audit_log_path), result, symbol=o.symbol,
                                side="BUY", quantity=o.shares, expected_price=o.price,
                                reason=execution_reason, sleeve="Base",
                                estimated_fees=estimate_equity_order_fees("BUY", o.shares, o.price,
                                    buy_fee_schedule)["total"],
                                limit_price=limit_price,
                                approved_cost_cap_usd=cost_cap,
                                price_metadata=allocation_price_metadata.get(str(o.symbol).upper()),
                                actor=execution_actor, cause=execution_cause,
                                initiated_by=execution_initiated_by)
            print(
                f"rebalance: BUY {o.symbol} x {o.shares} -> {getattr(result, 'status', result)}"
            )
            incomplete = _incomplete_order_skip(o, result)
            if incomplete is not None:
                cap_skips.append(incomplete)
            filled_qty = float(getattr(result, "filled_qty", 0.0) or 0.0)
            if filled_qty > 1e-9:
                bought_syms.append(o.symbol)
                buy_fill_state[str(o.symbol).upper()] = {
                    "filled_qty": filled_qty,
                    "avg_price": float(getattr(result, "avg_price", 0.0) or o.price),
                    "order_id": getattr(result, "order_id", None),
                    "filled_at": order_fill_timestamp(result, fallback=now),
                    "from_flat": float(live_pos.get(str(o.symbol).upper(), 0.0) or 0.0) <= 1e-9,
                }
            if ib is not None and hasattr(ib, "sleep"):
                ib.sleep(1)

        if ib is not None and hasattr(ib, "sleep"):
            ib.sleep(2)

        _sync_state_after_rebalance(
            chosen,
            budget_usd=float(budget_usd),
            broker=broker,
            prices=prices,
            bought=bought_syms,
            sold=sold_syms,
            buy_fills=buy_fill_state,
            state=counter_state,
            state_writer=state_writer,
            audit_actor=execution_actor,
            audit_cause=execution_cause,
        )
        # Refresh summary with actual order legs submitted.
        final_orders = list(submitted_sells) + list(submitted_buys)
        final_plan = RebalancePlanResult(
            orders=final_orders,
            skipped=list(plan.skipped) + cap_skips + [
                s for s in plan_buys.skipped if s.reason == "cash_clamp"
            ],
            target_per_sleeve=plan_buys.target_per_sleeve,
            n_symbols=plan.n_symbols,
            deployable_budget_usd=plan_buys.deployable_budget_usd,
            exit_only_invested_usd=plan_buys.exit_only_invested_usd,
            target_shares={str(k).upper(): int(v or 0) for k, v in (target_set.get("target_shares") or {}).items()},
        )
        out = _rebalance_summary(
            final_plan, dry_run=False, budget_usd=float(budget_usd), executed=True
        )
        out["gate_details"] = gate_details
        out["allocation_target_set"] = target_set_public_summary(target_set)
        return out
    finally:
        if worker_paused:
            try:
                _resume_live_worker(pause_state, dry_run=False)
            except Exception as exc:  # noqa: BLE001
                print(f"rebalance: failed to restart live-worker.timer: {exc}")
        if manual_lock is not None:
            manual_lock.release()


def execute_scheduled_allocation(
    broker: Any,
    *,
    paths: LivePaths | None = None,
    now: datetime | None = None,
    state: dict[str, Any] | None = None,
    state_base: Mapping[str, Any] | None = None,
    entry_closes: Mapping[str, Sequence[float]] | None = None,
) -> dict[str, Any] | None:
    """Execute one queued allocation request from inside the live worker.

    This intentionally plans from fresh broker state.  It is called by the
    worker itself, so it must not stop/restart the worker timer.
    """
    chosen = _paths(paths)
    # Serialize the read/check/mark-running transition with user cancellation
    # and picker rebinding. Otherwise a stale in-memory scheduled/partial row
    # can overwrite a cancel that committed concurrently but before execution.
    with control_plane_lock(chosen.capital_plan_path):
        plan = load_capital_plan(chosen.capital_plan_path)
        if plan is None or plan.status not in {"scheduled", PARTIAL}:
            return None
        previous_status = str(plan.status)
        plan.status = RUNNING
        plan.note = None
        mark_capital_plan_execution_started(plan, now=now)
        save_capital_plan(chosen.capital_plan_path, plan)
    try:
        snapshot = broker.get_account_snapshot()
        converted_now = plan.budget_usd is None
        if converted_now:
            plan.budget_usd = plan_budget_usd(
                plan,
                fx_rates=getattr(snapshot, "fx_rates", None),
                account_currency=str(getattr(snapshot, "account_currency", "USD")),
            )
        budget_usd = float(plan.budget_usd)
        execution_cause = (
            "capital_plan_execution" if previous_status == "scheduled" else "capital_plan_retry"
        )
        budget_change_cause = (
            "capital_plan_fx_conversion"
            if converted_now and str(plan.currency).upper() != "USD"
            else execution_cause
        )
        active = load_active(
            PickerPaths(
                project_root=chosen.project_root,
                account_id=chosen.account_id,
            ).active_selection_path
        )
        symbols = plan.symbols or (
            [str(row.symbol).upper() for row in active.symbols if not row.exit_only]
            if active is not None
            else []
        )
        if not symbols:
            config = load_live_config(chosen.config_path)
            symbols = [str(sym).upper() for sym in config.symbols]
        touch_capital_plan_execution(plan, "execution_in_progress", now=now)
        save_capital_plan(chosen.capital_plan_path, plan)
        if budget_usd <= 1e-9:
            # Equalizing active sleeves alone would leave a retired
            # ``exit_only`` sleeve behind. A zero allocation is the explicit
            # full-exit request for the bot book, never for unrelated IBKR
            # holdings.
            set_trading_budget_usd(
                chosen,
                0.0,
                audit_actor="worker",
                audit_cause=budget_change_cause,
                audit_initiated_by="user",
                allocation_id=plan.id,
            )
            result = execute_reduce_to_budget(
                broker,
                budget_usd=0.0,
                dry_run=False,
                paths=chosen,
                pause_worker=False,
                now=now,
                state=state,
                state_base=state_base,
                audit_actor="worker",
                audit_cause=execution_cause,
                audit_initiated_by="user",
            )
        else:
            result = execute_rebalance_to_equal(
                broker,
                symbols=symbols,
                budget_usd=budget_usd,
                dry_run=False,
                paths=chosen,
                pause_worker=False,
                now=now,
                state=state,
                state_base=state_base,
                entry_closes=entry_closes,
                allocation_id=plan.id,
                allocation_amount=plan.amount,
                allocation_currency=plan.currency,
                allocation_budget_cause=budget_change_cause,
            )
        skipped = list(result.get("skipped") or [])
        retryable_reasons = {
            "bounce_gate",
            "cash_clamp",
            "entry_history_pending",
            "entry_bounce_waiting",
            "order_cap",
            "hard_budget_drift",
            "target_price_pending",
            "target_generation_pending",
            "cost_cap_unfilled",
            "order_incomplete",
        }
        retryable = [row for row in skipped if row.get("reason") in retryable_reasons]
        blocking = [row for row in skipped if row.get("reason") not in retryable_reasons | {"zero_quantity"}]
        result["allocation_id"] = plan.id
        result["allocation_amount"] = plan.amount
        result["allocation_currency"] = plan.currency
        result["execution_cause"] = execution_cause
        plan.result = {**result, "budget_usd": budget_usd}
        target_set = result.get("allocation_target_set")
        if isinstance(target_set, dict) and target_set.get("target_set_id"):
            plan.target_set_id = str(target_set.get("target_set_id"))
        if plan.symbols is None:
            plan.symbols = list(symbols)
        if blocking:
            plan.status = DEFERRED
            touch_capital_plan_execution(plan, "blocking_review_required", now=now)
            plan.note = "Allocation needs review: " + ", ".join(
                f"{row.get('symbol', 'unknown')} ({row.get('reason', 'unknown')})" for row in blocking
            )
        elif retryable:
            plan.status = PARTIAL
            touch_capital_plan_execution(plan, "partial_waiting", now=now)
            plan.note = "Waiting to complete: " + ", ".join(
                f"{row.get('symbol', 'unknown')} ({row.get('reason', 'waiting')})" for row in retryable
            )
        else:
            plan.status = COMPLETED
            touch_capital_plan_execution(plan, "completed", now=now)
            plan.note = "Allocation applied using fresh broker positions and prices."
        save_capital_plan(chosen.capital_plan_path, plan)
        return {"status": plan.status, "budget_usd": budget_usd, "symbols": list(symbols), **result}
    except Exception as exc:
        # Keep it available for a later user review; no hidden retry means no
        # surprise order days after the user scheduled it.
        plan.status = DEFERRED
        touch_capital_plan_execution(plan, "exception_review_required", now=now)
        plan.note = str(exc)
        save_capital_plan(chosen.capital_plan_path, plan)
        return {
            "status": DEFERRED,
            "error": str(exc),
            "allocation_id": plan.id,
            "allocation_amount": plan.amount,
            "allocation_currency": plan.currency,
            "execution_cause": (
                "capital_plan_execution" if previous_status == "scheduled" else "capital_plan_retry"
            ),
        }


def execute_reduce_to_budget(
    broker: Any,
    *,
    budget_usd: float,
    dry_run: bool = True,
    paths: LivePaths | None = None,
    pause_worker: bool = True,
    now: datetime | None = None,
    state: dict[str, Any] | None = None,
    audit_actor: str = "user",
    audit_cause: str = "manual_reduce",
    audit_initiated_by: str | None = None,
    state_base: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Market-sell bot-book longs down to ``budget_usd`` invested.

    Scopes to live config ∪ active_selection only (never unmanaged IBKR longs).
    Requires trading enabled + US RTH when not dry-run; pauses live-worker like rebalance.
    Does not change ``trading_budget_usd`` (caller should already have set it).
    """
    from app.live.paper_reset import flatten_longs

    chosen = _paths(paths)
    book = bot_book_symbols(chosen)
    if not book:
        raise ValueError("no bot-book symbols — refusing Reduce (fail closed)")
    _require_trading_enabled(chosen)
    if not dry_run:
        _require_rth(now)

    worker_paused = False
    manual_lock = None
    pause_state: dict[str, Any] | None = None
    try:
        if pause_worker and not dry_run:
            manual_lock = maintenance_lock(chosen.project_root or ROOT)
            manual_lock.acquire()
            pause_state = _pause_live_worker(chosen, dry_run=False)
            _verify_manual_ordering_quiescent(chosen, broker)
            worker_paused = True
        counter_state = _state_for_update(chosen, state)
        writer_base = (
            copy.deepcopy(counter_state)
            if state is None and state_base is None
            else state_base
        )
        state_writer = MergedStateWriter(chosen, counter_state, base=writer_base) if not dry_run else None
        reset_order_counters_if_new_day(counter_state, now)
        order_cap = _configured_daily_order_cap(chosen)
        raw_positions = {
            str(k).upper(): float(v) for k, v in (broker.get_positions() or {}).items()
        }
        positions = scoped_bot_positions(chosen, raw_positions)
        reduce_symbols = list(dict.fromkeys([*book, *positions]))
        try:
            live_config = load_live_config(chosen.config_path) if chosen.config_path.exists() else None
            mode_value = getattr(getattr(live_config, "mode", None), "value", getattr(live_config, "mode", None))
        except Exception:  # noqa: BLE001
            mode_value = None
        delay_policy, max_age = allocation_price_policy(mode_value)
        try:
            (
                prices,
                _reduce_price_sources,
                _reduce_price_bars,
                reduce_snapshot_meta,
            ) = broker_target_price_snapshot_details(
                broker,
                reduce_symbols,
                captured_at=(now or datetime.now(timezone.utc)).isoformat(),
                max_age=max_age,
                delay_policy=delay_policy,
            )
        except TargetGenerationError as exc:
            return {
                "dry_run": dry_run,
                "budget_usd": float(budget_usd),
                "bot_book": book,
                "sells": [],
                "notional": 0.0,
                "skipped": [
                    {"symbol": symbol, "reason": "reduce_price_pending"}
                    for symbol in reduce_symbols
                ],
                "target_generation_pending": True,
                "target_generation_error": str(exc),
            }
        reduce_price_metadata = dict(reduce_snapshot_meta.get("symbols") or {})

        plan = plan_reduce_to_budget(positions, prices, budget_usd=float(budget_usd))
        summary: dict[str, Any] = {
            "dry_run": dry_run,
            "budget_usd": float(budget_usd),
            "bot_book": book,
            "sells": [
                {
                    "symbol": s.symbol,
                    "shares": s.shares,
                    "price": s.price,
                    "notional": s.notional,
                }
                for s in plan
            ],
            "notional": round(sum(s.notional for s in plan), 2),
            "skipped": [],
            "price_snapshot": dict(reduce_snapshot_meta),
        }
        if dry_run or not plan:
            if dry_run:
                summary["skipped"] = [
                    {
                        "symbol": s.symbol,
                        "reason": "order_cap",
                        "shares": s.shares,
                        "price": s.price,
                        "notional": s.notional,
                    }
                    for s in plan
                    if orders_today_for_symbol(counter_state, s.symbol) >= order_cap
                ]
                capped = {
                    str(row["symbol"]).upper()
                    for row in summary["skipped"]
                    if row.get("reason") == "order_cap"
                }
                summary["sells"] = [
                    row for row in summary["sells"]
                    if str(row.get("symbol") or "").upper() not in capped
                ]
                summary["notional"] = round(
                    sum(float(row["notional"]) for row in summary["sells"]), 2
                )
            return summary

        ib = getattr(_market_data_broker(broker), "ib", None)

        def submit_counted_reduce_order(symbol: str, side: str, quantity: float):
            if str(side).upper() != "SELL":
                raise ValueError("reduce order submitter only supports SELL")
            _require_trading_enabled_before_order(
                chosen,
                symbol=symbol,
                side=side,
                quantity=float(quantity),
                actor=audit_actor,
                cause=audit_cause,
                initiated_by=audit_initiated_by,
            )
            order_count = orders_today_for_symbol(counter_state, symbol)
            if order_count >= order_cap:
                raise RuntimeError(f"{symbol} daily order cap reached")
            _require_order_time_rth_if_real_broker(broker)
            result = broker.place_market_order(symbol, "SELL", quantity)
            _record_counted_control_order(
                chosen,
                counter_state,
                symbol=symbol,
                status=str(getattr(result, "status", "")),
                order_cap=order_cap,
                now=now,
                state_writer=state_writer,
                actor=audit_actor,
                cause=audit_cause,
            )
            return result

        submitted_reduce_sells: list[dict[str, Any]] = []
        for s in plan:
            order_count = orders_today_for_symbol(counter_state, s.symbol)
            if order_count >= order_cap:
                summary["skipped"].append({
                    "symbol": s.symbol,
                    "reason": "order_cap",
                    "shares": s.shares,
                    "price": s.price,
                    "notional": s.notional,
                })
                _trigger_order_cap_incident(
                    chosen,
                    now,
                    symbol=s.symbol,
                    count=order_count,
                    order_cap=order_cap,
                )
                print(f"reduce: SELL {s.symbol} x {s.shares} -> order_cap")
                continue
            result = submit_counted_reduce_order(s.symbol, "SELL", s.shares)
            submitted_reduce_sells.append({
                "symbol": s.symbol,
                "shares": s.shares,
                "price": s.price,
                "notional": s.notional,
            })
            record_broker_order(AuditLog(chosen.audit_log_path), result, symbol=s.symbol,
                                side="SELL", quantity=s.shares, expected_price=s.price,
                                reason=(
                                    "Capital plan full exit"
                                    if audit_actor == "worker"
                                    else "User reduce budget"
                                ), sleeve="Both",
                                estimated_fees=estimate_equity_order_fees("SELL", s.shares, s.price,
                                    default_ibkr_us_stock_schedule())["total"],
                                price_metadata=reduce_price_metadata.get(str(s.symbol).upper()),
                                actor=audit_actor, cause=audit_cause,
                                initiated_by=audit_initiated_by)
            print(
                f"reduce: SELL {s.symbol} x {s.shares} -> {getattr(result, 'status', result)}"
            )
            filled = max(0.0, float(getattr(result, "filled_qty", 0.0) or 0.0))
            if filled + 1e-9 < float(s.shares):
                summary["skipped"].append({
                    "symbol": s.symbol,
                    "reason": "order_incomplete",
                    "shares": s.shares,
                    "filled_qty": filled,
                    "price": s.price,
                    "notional": s.notional,
                })
            if ib is not None and hasattr(ib, "sleep"):
                ib.sleep(1)

        if float(budget_usd) <= 1e-9:
            # Urgent full exit of bot book only — never flatten unmanaged longs.
            left = scoped_bot_positions(chosen, broker.get_positions() or {})
            flattenable: dict[str, float] = {}
            already_cap_skipped = {
                str(row.get("symbol") or "").upper()
                for row in summary["skipped"]
                if row.get("reason") == "order_cap"
            }
            for sym, qty in left.items():
                order_count = orders_today_for_symbol(counter_state, sym)
                if order_count >= order_cap:
                    if sym not in already_cap_skipped:
                        summary["skipped"].append({
                            "symbol": sym,
                            "reason": "order_cap",
                            "shares": float(qty),
                        })
                    _trigger_order_cap_incident(
                        chosen,
                        now,
                        symbol=sym,
                        count=order_count,
                        order_cap=order_cap,
                    )
                    continue
                flattenable[sym] = qty
            if flattenable:
                flatten_longs(
                    broker,
                    flattenable,
                    dry_run=False,
                    audit=AuditLog(chosen.audit_log_path),
                    order_submitter=submit_counted_reduce_order,
                    audit_actor=audit_actor,
                    audit_cause=audit_cause,
                    audit_reason=(
                        "Capital plan full exit"
                        if audit_actor == "worker"
                        else "User requested full exit"
                    ),
                )
        elif ib is not None and hasattr(ib, "sleep"):
            ib.sleep(3)

        summary["sells"] = submitted_reduce_sells
        summary["notional"] = round(sum(float(row["notional"]) for row in submitted_reduce_sells), 2)
        summary["executed"] = True
        if state is not None or chosen.state_path.exists():
            raw = counter_state
            raw["trading_budget_usd"] = float(budget_usd)
            live_pos = {
                str(k).upper(): float(v)
                for k, v in (broker.get_positions() or {}).items()
            }
            assets = raw.setdefault("assets", {})
            if isinstance(assets, dict):
                for sym in book:
                    if sym in assets:
                        assets[sym]["shares"] = max(0.0, float(live_pos.get(sym, 0.0) or 0.0))
            _publish_state(
                chosen,
                raw,
                state_writer,
                actor=audit_actor,
                cause=audit_cause,
                initiated_by=audit_initiated_by,
            )
        return summary
    finally:
        if worker_paused:
            try:
                _resume_live_worker(pause_state, dry_run=False)
            except Exception as exc:  # noqa: BLE001
                print(f"reduce: failed to restart live-worker.timer: {exc}")
        if manual_lock is not None:
            manual_lock.release()


def disable_trading(paths: LivePaths | None = None) -> None:
    chosen = _paths(paths)
    chosen.state_dir.mkdir(parents=True, exist_ok=True)
    risk = RiskController(chosen.risk_path)
    with control_plane_lock(chosen.config_path):
        _, incident = risk._read()
        risk._write(False, incident)
        if chosen.config_path.exists():
            config = load_live_config(chosen.config_path)
            config.trading_enabled = False
            save_live_config(chosen.config_path, config)


def enable_trading(paths: LivePaths | None = None) -> None:
    chosen = _paths(paths)
    chosen.state_dir.mkdir(parents=True, exist_ok=True)
    risk = RiskController(chosen.risk_path)
    with control_plane_lock(chosen.config_path):
        risk._write(True, None)
        if chosen.config_path.exists():
            config = load_live_config(chosen.config_path)
            config.trading_enabled = True
            save_live_config(chosen.config_path, config)


def reconcile_trading_enablement(paths: LivePaths | None = None) -> tuple[bool, bool]:
    """Return effective enablement and fail closed if config/risk diverged.

    Legacy state or a crash between the two file writes can leave one control
    saying enabled and the other disabled. Never resolve that upward: force
    both sides disabled, audit the divergence, and require an explicit operator
    re-enable.
    """
    chosen = _paths(paths)
    chosen.state_dir.mkdir(parents=True, exist_ok=True)
    risk = RiskController(chosen.risk_path)
    diverged = False
    with control_plane_lock(chosen.config_path):
        risk_enabled, incident = risk._read()
        config_enabled = True
        config = None
        if chosen.config_path.exists():
            config = load_live_config(chosen.config_path)
            config_enabled = bool(config.trading_enabled)
        diverged = bool(risk_enabled) != bool(config_enabled)
        if diverged:
            risk._write(False, incident)
            if config is not None:
                config.trading_enabled = False
                save_live_config(chosen.config_path, config)
    if diverged:
        AuditLog(chosen.audit_log_path).append(
            "control_plane_divergence",
            {
                "decision": "Trading forced disabled because config and risk enablement diverged",
                "config_trading_enabled": config_enabled,
                "risk_trading_enabled": bool(risk_enabled),
            },
            actor="system",
            cause="control_plane_reconciliation",
        )
        return False, True
    return bool(risk_enabled) and bool(config_enabled), False


def ack_risk(paths: LivePaths | None = None, now: datetime | None = None) -> None:
    chosen = _paths(paths)
    chosen.state_dir.mkdir(parents=True, exist_ok=True)
    RiskController(chosen.risk_path).ack(now or datetime.now(timezone.utc))
