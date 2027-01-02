"""Live-variant cycle.

Usage:
    python -m app.live_worker --mode broker_paper --broker ibkr
    python -m app.live_worker --mode live_dry_run --broker memory
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.account_snapshot import currency_field_semantics
from app.atomic import backup_path_for, write_json_atomic
from app.audit.log import AuditLog
from app.broker.base import order_fill_timestamp
from app.broker.memory import InMemoryBroker
from app.fees import default_ibkr_us_stock_schedule, estimate_equity_order_fees
from app.broker.gateway import BrokerGateway
from app.live.config import (
    bootstrap_live_state,
    explicit_trading_budget_required,
    load_live_config,
    update_live_config,
    trading_budget_or_total_cash,
)
from app.live.capital_plan import (
    DEFERRED,
    PARTIAL,
    PENDING,
    load_capital_plan,
    recover_interrupted_capital_plan,
)
from app.live.capital_plan_audit import (
    append_capital_plan_result_transition,
    capital_plan_summary,
)
from app.live.control import execute_scheduled_allocation, preview_allocation_gate, reconcile_trading_enablement
from app.live.order_counters import (
    orders_today_for_symbol,
    record_order_submission,
    reset_order_counters_if_new_day,
)
from app.live.executor import execute_intent, expire_pending_queue
from app.notifier import clear_alert_cooldown, notify_live_event
from app.live.idempotency import IdempotencyStore
from app.live.integrity import StateIntegrityError, validate_critical_json_files
from app.live.market_data_policy import (
    HOURLY_FRESHNESS_SUMMARY_KEY,
    evaluate_hourly_decision_freshness,
)
from app.live.modes import TradingMode, parse_mode
from app.live.planner import plan_from_signal
from app.live.queue import PendingIntentStore
from app.live.reconcile import (
    LocalSleeveState,
    audited_fill_deltas,
    reconcile,
    unexplained_position_changes,
)
from app.live.session import is_us_equity_rth
from app.live.state_merge import merge_and_write_worker_state
from app.paths import ROOT, LivePaths, PickerPaths
from app.picker.active import (
    ROTATION_IDLE,
    clear_entry_pending,
    load_active,
    prune_exit_only_if_flat,
    prune_flat_exit_only,
    reconcile_entry_pending,
    save_active,
)
from app.picker.apply import maybe_apply_pending
from app.picker.apply_live import remove_symbol_from_live_config
from app.picker.pending import load_pending
from app.live.account_nav import upsert_account_nav
from app.live.baseline_validation import (
    append_baseline_value,
    baseline_value_snapshot,
    load_baseline_metadata,
)
from app.live.allocation_targets import (
    TargetGenerationError,
    allocation_price_policy,
    allocation_signature as build_allocation_signature,
    broker_target_price_snapshot,
    broker_target_price_snapshot_details,
    ensure_allocation_target_set,
    evaluate_target_budget_drift,
    rows_match_target_set,
    target_drift_approved,
    target_set_is_current,
)
from app.live.allocation import (
    AllocationState,
    AllocationStore,
    all_base_shares_funded,
    record_normal_sell,
    sync_allocation_state,
)
from app.live.account_runner import run_account
from app.live.budget import (
    budget_state,
    effective_buy_pool,
    equal_sleeve_target_usd,
    flat_buy_pool_usd,
    invested_usd,
    unused_budget,
)
from app.picker.sizing import resolve_equal_buy_cash_cap
from app.picker.trend_gate import seeded_bounce_entry
from app.risk.escalate import RiskController
from app.strategy import StrategyState, portfolio_value, step_signal

# Default max broker order submits per symbol per Eastern day
# (overridden by config.daily_order_cap).
DAILY_ORDER_CAP = 5


def _daily_order_cap(config) -> int:
    """Per-symbol daily submit cap (not account-wide)."""
    raw = getattr(config, "daily_order_cap", DAILY_ORDER_CAP)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DAILY_ORDER_CAP
    return value if value > 0 else DAILY_ORDER_CAP


def _orders_today_for_symbol(raw: dict, symbol: str) -> int:
    return orders_today_for_symbol(raw, symbol)


def _broker_open_order_ids(broker) -> set[str] | None:
    """Return active broker order IDs, or None when status cannot be checked."""
    getter = getattr(broker, "get_open_orders", None)
    if not callable(getter):
        return None
    try:
        rows = getter()
    except Exception:
        return None
    found: set[str] = set()
    unidentifiable = False
    for row in rows or []:
        if isinstance(row, dict):
            order_id = row.get("order_id", row.get("orderId", row.get("id")))
        else:
            order = getattr(row, "order", None)
            order_id = getattr(row, "order_id", None) or getattr(order, "orderId", None)
        if order_id is None:
            unidentifiable = True
        else:
            found.add(str(order_id))
    if unidentifiable:
        return None
    return found


def _fmt_usd(value: float) -> str:
    return f"${float(value):,.2f}"


def _zero_buy_qty_reason(*, price: float, cash: float) -> str:
    return (
        f"Buy signal, but cash {_fmt_usd(cash)} can't buy 1 share at {_fmt_usd(price)} "
        f"(need at least {_fmt_usd(price)})"
    )


def _audit_allocation_target_error_once(
    audit,
    raw_state: dict,
    error: Exception,
    *,
    symbols: list[str],
    budget_usd: float,
    source: str,
) -> bool:
    """Preserve target-generation failures without appending duplicates every cycle."""
    message = str(error)
    if raw_state.get("allocation_target_error") == message:
        return False
    audit.append(
        "allocation_target_error",
        {
            "error": message,
            "symbols": list(symbols),
            "budget_usd": float(budget_usd),
            "source": str(source),
        },
        actor="worker",
        cause="allocation_target_error",
    )
    return True


def _waiting_buy_reason(*, price: float, trough: float, buy_rise: float) -> str:
    trigger = float(trough) * (1.0 + float(buy_rise))
    pct = float(buy_rise) * 100.0
    return (
        f"Waiting: need {_fmt_usd(trigger)} "
        f"(+{pct:g}% from low {_fmt_usd(trough)}); now {_fmt_usd(price)}"
    )


def _waiting_sell_reason(*, price: float, peak: float, sell_drop: float) -> str:
    trigger = float(peak) * (1.0 - float(sell_drop))
    pct = float(sell_drop) * 100.0
    return (
        f"Holding: sell if at/under {_fmt_usd(trigger)} "
        f"(-{pct:g}% from high {_fmt_usd(peak)}); now {_fmt_usd(price)}"
    )


def _completed_bar_age_seconds(now_utc: datetime, bar_ts: str | None) -> float | None:
    if not bar_ts:
        return None
    try:
        started = datetime.fromisoformat(str(bar_ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return max(0.0, (now_utc - (started + timedelta(hours=1))).total_seconds())


def _humanize_signal_reason(
    signal: str | None,
    *,
    price: float,
    trough_before: float | None,
    peak_before: float | None,
    fallback: str,
    shares: float = 0.0,
    buy_rise: float | None = None,
    sell_drop: float | None = None,
    trough_now: float | None = None,
    peak_now: float | None = None,
) -> str:
    if signal == "BUY" and trough_before is not None:
        return (
            f"Buy signal: price {_fmt_usd(price)} bounced from recent low "
            f"{_fmt_usd(trough_before)}"
        )
    if signal == "SELL" and peak_before is not None:
        return (
            f"Sell signal: price {_fmt_usd(price)} dropped from recent high "
            f"{_fmt_usd(peak_before)}"
        )
    if signal is None and fallback == "No signal":
        if shares <= 0 and trough_now is not None and buy_rise is not None:
            return _waiting_buy_reason(price=price, trough=trough_now, buy_rise=buy_rise)
        if shares > 0 and peak_now is not None and sell_drop is not None:
            return _waiting_sell_reason(price=price, peak=peak_now, sell_drop=sell_drop)
    return fallback


def _load_state(path: Path) -> dict:
    if not path.exists():
        return {"assets": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_state(path: Path, state: dict) -> None:
    write_json_atomic(path, state, backup=True)


def _position_sync_checkpoint(raw: dict, state_path: Path, now_utc: datetime) -> datetime:
    """Find when the saved share counts were last checked against IBKR."""
    saved = raw.get("positions_synced_at_utc")
    if saved:
        try:
            parsed = datetime.fromisoformat(str(saved).replace("Z", "+00:00"))
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(state_path.stat().st_mtime, tz=timezone.utc)
    except OSError:
        return now_utc.astimezone(timezone.utc)


def _position_drift(
    audit: AuditLog,
    checkpoint: datetime,
    saved_shares: dict[str, float],
    broker_shares: dict[str, float],
) -> list[dict[str, float | str]]:
    deltas = audited_fill_deltas(audit.read_all(), after=checkpoint)
    return unexplained_position_changes(saved_shares, broker_shares, deltas)


def _pause_for_position_drift(
    paths: LivePaths,
    risk: RiskController,
    audit: AuditLog,
    alerts: dict | None,
    now_utc: datetime,
    mismatches: list[dict[str, float | str]],
) -> None:
    """Pause the account and record a broker change with no bot fill record."""
    from app.live.outage import mark_outage

    summary = "; ".join(
        f"{row['symbol']}: saved {float(row['saved_shares']):g}, "
        f"IBKR {float(row['broker_shares']):g}, "
        f"bot fills {float(row['recorded_fill_change']):+g} "
        f"(expected {float(row['expected_shares']):g})"
        for row in mismatches
    )
    reason = f"IBKR position change has no matching bot fill: {summary}"
    mark_outage(paths, reason=reason, now=now_utc)
    _, created = risk.trigger("broker_position_drift", now_utc)
    risk.disable()
    audit.append(
        "position_drift",
        {
            "positions": mismatches,
            "decision": "Trading paused until the position change is reviewed",
            "message": reason,
        },
        actor="worker",
        cause="position_drift_detected",
    )
    print(f"position_drift trading_paused {summary}", file=sys.stderr)
    if created:
        _safe_notify(
            "risk_alert",
            "\n".join([
                "Trading paused because IBKR reported an unexplained position change.",
                "",
                "Share counts",
                *[f"  {row['symbol']}: saved {float(row['saved_shares']):g}; "
                  f"IBKR {float(row['broker_shares']):g}; "
                  f"bot fills {float(row['recorded_fill_change']):+g}; "
                  f"expected {float(row['expected_shares']):g}"
                  for row in mismatches],
                "",
                "No further orders will be sent. Review the broker position and bot history, "
                "then acknowledge the risk incident and resume trading.",
            ]),
            alerts,
            incident_key="position-drift",
        )


def _append_equity(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["Datetime", "symbol", "Price", "Portfolio_Value"])
        if new_file:
            writer.writeheader()
        writer.writerow(row)


def _quarantine_interrupted_capital_plan(
    paths: LivePaths,
    audit: AuditLog,
    alerts: dict | None,
    now_utc: datetime,
) -> dict | None:
    """Startup janitor for interrupted capital-plan execution.

    Runs before market-data/order-capable paths. A stale ``running`` row is
    quarantined into deferred review and never retried automatically.
    """
    interrupted = recover_interrupted_capital_plan(
        paths.capital_plan_path,
        paths.audit_log_path,
        now=now_utc,
    )
    if interrupted is None:
        return None
    recovery = dict(interrupted.get("recovery") or {})
    audit.append(
        "capital_plan_result",
        dict(interrupted.get("summary") or {}),
        actor="worker",
        cause="capital_plan_recovery",
        initiated_by="user",
    )
    _safe_notify(
        "risk_alert",
        "\n".join([
            "Capital allocation interrupted — review required",
            "",
            str(recovery.get("detail") or "Broker outcome is unknown."),
            f"Classification: {recovery.get('classification') or 'unknown'}",
            "The plan is deferred and will not retry automatically. Review positions/open orders, then explicitly retry or cancel it on the dashboard.",
        ]),
        alerts,
        incident_key=f"capital-plan-interrupted-{getattr(interrupted.get('plan'), 'id', 'unknown')}",
    )
    return interrupted


def run_live_once(
    paths: LivePaths,
    broker,
    risk: RiskController,
    audit: AuditLog,
    now_utc: datetime,
    price_by_symbol: dict[str, float],
    bar_ts_by_symbol: dict[str, str],
    closes_by_symbol: dict[str, list[float]] | None = None,
    price_meta_by_symbol: dict[str, dict] | None = None,
) -> dict:
    _set_alert_paths(paths)
    bootstrap_live_state(paths.state_dir)
    validate_critical_json_files(paths)
    audit.prune()
    config = load_live_config(paths.config_path)
    control_enabled, control_diverged = reconcile_trading_enablement(paths)
    if control_diverged:
        print("config/risk trading enablement diverged; forcing both disabled", file=sys.stderr)
    config.trading_enabled = control_enabled
    previous_symbols = list(config.symbols)
    previous_settings = {
        row.symbol: {"buy": row.buy_rise_pct, "sell": row.sell_drop_pct}
        for row in config.assets
    }
    decision_source = "Unknown"
    if paths.account_id:
        try:
            from app.accounts import AccountRegistry
            registry = AccountRegistry(paths.registry_path)
            record = registry.load().get(paths.account_id)
            if record is not None:
                decision_source = "Manual" if record.stock_source == "manual" else "Automatic"
        except (OSError, ValueError):
            pass
    broker = broker if isinstance(broker, BrokerGateway) else BrokerGateway(broker, config.mode)
    stopped_now = risk.tick(now_utc)
    if stopped_now:
        _safe_notify(
            "trading_stopped",
            "\n".join(
                [
                    "Trading was auto-stopped",
                    "",
                    "What happened",
                    "  A risk alert sat unacknowledged for 2 hours.",
                    "  The live worker will not place new orders until you re-enable trading.",
                    "",
                    "What to do",
                    "  Ack the incident on the dashboard (or risk control), then re-enable trading.",
                ]
            ),
            config.alerts,
        )
    _quarantine_interrupted_capital_plan(paths, audit, config.alerts, now_utc)

    if not risk.trading_enabled or not config.trading_enabled:
        return {"skipped": "trading_disabled"}

    if explicit_trading_budget_required(config) and config.trading_budget_usd is None:
        print("missing explicit trading_budget_usd; refusing broker-order cycle")
        return {
            "actions": [],
            "mode": config.mode.value,
            "decisions": [],
            "rth_ok": is_us_equity_rth(now_utc),
            "skipped": "missing_trading_budget",
            "trading_enabled": False,
            "use_account_cash": bool(config.use_account_cash),
        }

    picker_paths = PickerPaths(project_root=paths.project_root, account_id=paths.account_id)
    rth_ok = is_us_equity_rth(now_utc)
    pending_before_apply = load_pending(picker_paths.pending_selection_path)
    apply_result = maybe_apply_pending(
        picker_paths,
        paths,
        now_utc,
        rth_ok=rth_ok,
    )
    if apply_result.applied:
        # Applying a pending selection writes the live config and active
        # selection to disk. The config loaded above is the pre-apply snapshot;
        # use the persisted post-apply config in the audit event.
        applied_config = load_live_config(paths.config_path)
        applied_active = load_active(picker_paths.active_selection_path)
        allocation_symbols = (
            [row.symbol for row in applied_active.symbols if not row.exit_only]
            if applied_active is not None
            else [row.symbol for row in applied_config.assets if row.enabled]
        )
        from app.live.capital_plan import reconcile_capital_plan_symbols
        superseded_plan, replacement_plan = reconcile_capital_plan_symbols(
            paths.capital_plan_path, allocation_symbols
        )
        note = pending_before_apply.notes if pending_before_apply is not None else ""
        picker_initiated_by = "user" if "user confirmed" in str(note).lower() else "scheduler"
        audit.append(
            "picker_applied",
            {
                "run_id": apply_result.run_id, "reason": apply_result.reason,
                "previous_symbols": previous_symbols, "symbols": list(applied_config.symbols),
                "source": decision_source,
                "previous_settings": previous_settings,
                "settings": {row.symbol: {"buy": row.buy_rise_pct, "sell": row.sell_drop_pct}
                             for row in applied_config.assets},
                "decision": "Stock list and settings applied",
                "message": note or "The queued picker result is now active.",
            },
            actor="scheduler",
            cause="picker_apply",
            initiated_by=picker_initiated_by,
        )
        if replacement_plan is not None and superseded_plan is not None:
            audit.append(
                "capital_plan_reconciled",
                {
                    "superseded_plan_id": superseded_plan.id,
                    "superseded_status": superseded_plan.status,
                    "previous_symbols": list(superseded_plan.symbols or []),
                    "replacement_plan_id": replacement_plan.id,
                    "symbols": list(replacement_plan.symbols or []),
                    "amount": replacement_plan.amount,
                    "currency": replacement_plan.currency,
                    "status": replacement_plan.status,
                },
                actor="worker",
                cause="picker_capital_plan_rebind",
                initiated_by=picker_initiated_by,
            )
        from app.picker.notify import manual_pending_apply_requires_email

        if paths.account_id and manual_pending_apply_requires_email(note):
            from app.picker.notify import send_account_event_email
            try:
                send_account_event_email(
                    paths.project_root or Path.cwd(), paths.account_id,
                    "Manual bot change applied",
                    f"Run id: {apply_result.run_id}\nApply reason: {apply_result.reason}",
                )
            except Exception as exc:  # noqa: BLE001 - email trouble must not interrupt worker
                print(f"manual_apply_email_failed account={paths.account_id} error={exc}")
        config = load_live_config(paths.config_path)
    active = load_active(picker_paths.active_selection_path)
    active_flags = {row.symbol: row for row in (active.symbols if active else [])}
    flattening = bool(active is not None and active.is_flattening)
    closes_by_symbol = closes_by_symbol or {}
    price_meta_by_symbol = price_meta_by_symbol or {}

    raw = _load_state(paths.state_path)
    base_raw = copy.deepcopy(raw)
    # Reset daily order counters on Eastern calendar day change.
    reset_order_counters_if_new_day(raw, now_utc)
    assets = raw.setdefault("assets", {})
    position_checkpoint = _position_sync_checkpoint(raw, paths.state_path, now_utc)
    saved_shares = {
        str(symbol).upper(): float(row.get("shares", 0.0) or 0.0)
        for symbol, row in assets.items()
        if isinstance(row, dict)
    }
    local = LocalSleeveState(
        cash=float(raw.get("cash_usd", config.total_cash)),
        shares={symbol: float(assets.get(symbol, {}).get("shares", 0.0)) for symbol in config.symbols},
    )
    report = reconcile(local, broker)
    initial_position_drift = _position_drift(
        audit, position_checkpoint, saved_shares, report.broker_positions
    )
    if initial_position_drift:
        _pause_for_position_drift(
            paths, risk, audit, config.alerts, now_utc, initial_position_drift
        )
        return {
            "actions": ["position_drift_detected"],
            "mode": config.mode.value,
            "decisions": [],
            "rth_ok": is_us_equity_rth(now_utc),
            "skipped": "unexplained_position_drift",
            "position_drift": initial_position_drift,
            "trading_enabled": False,
        }
    raw["cash_usd"] = report.corrected.cash

    fee_schedule = default_ibkr_us_stock_schedule()
    snapshot = broker.get_account_snapshot()
    # Never infer the hard wallet from whole-account cash. Order-enabled
    # broker modes fail closed above when the explicit budget is absent;
    # legacy non-ordering simulations use total_cash only through the
    # explicit-preserving helper below.
    actions: list[str] = []
    decisions: list[dict] = []
    idem = IdempotencyStore(paths.idempotency_path)
    queue = PendingIntentStore(paths.queue_path)
    active_dirty = False
    open_order_ids = _broker_open_order_ids(broker)

    if config.mode in (TradingMode.broker_paper, TradingMode.live) and (
        open_order_ids is None or open_order_ids != set()
    ):
        # A crashed/killed worker can leave a broker order working even though
        # no Python exception had a chance to write the outage marker. Never
        # calculate or submit fresh decisions beside that unknown order. The
        # next price-healthy startup goes through outage recovery, which cancels
        # scoped legacy orders before fresh state is trusted.
        from app.live.outage import mark_outage

        reason = (
            "Could not verify broker open orders before trading"
            if open_order_ids is None
            else "Broker orders were already open before the worker cycle: "
                 + ", ".join(sorted(open_order_ids))
        )
        mark_outage(paths, reason=reason, now=now_utc)
        actions.append("preexisting_open_orders")
        return {
            "actions": actions,
            "mode": config.mode.value,
            "decisions": decisions,
            "rth_ok": rth_ok,
            "skipped": "preexisting_open_orders",
            "open_order_ids": sorted(open_order_ids) if open_order_ids is not None else None,
            "trading_enabled": bool(config.trading_enabled) and bool(risk.trading_enabled),
            "cash_usd": raw.get("cash_usd"),
            "trading_budget_usd": raw.get("trading_budget_usd"),
            "orders_today": int(raw.get("orders_today") or 0),
            "orders_today_by_symbol": raw.get("orders_today_by_symbol") or {},
            "daily_order_cap": _daily_order_cap(config),
        }

    # Stale entry marker: already long at broker → treat as entered.
    # Skip during hard-rotate flatten — kept names are still long until sold.
    broker_pos = broker.get_positions()
    share_map = {
        str(k).upper(): float(v)
        for k, v in {**report.corrected.shares, **broker_pos}.items()
    }
    rotation_starting_symbols = (
        {
            str(symbol).upper()
            for symbol in config.symbols
            if float(share_map.get(str(symbol).upper(), 0.0) or 0.0) > 1e-9
        }
        if flattening
        else set()
    )
    allocation_symbols = [
        str(symbol).upper()
        for symbol in config.symbols
        if not (active_flags.get(str(symbol).upper()) and active_flags[str(symbol).upper()].exit_only)
    ]
    allocation_budget_usd = float(trading_budget_or_total_cash(config))
    allocation_signature = build_allocation_signature(allocation_symbols, allocation_budget_usd)
    previous_signature = raw.get("allocation_signature")
    existing_target_set = raw.get("allocation_target_set")
    cycle_start_target_set_id = str((existing_target_set or {}).get("target_set_id") or "") if isinstance(existing_target_set, dict) else ""
    target_contract_missing = bool(config.symbols) and not target_set_is_current(
        existing_target_set,
        allocation_symbols,
        allocation_budget_usd,
    )
    target_rows_missing = bool(config.symbols) and target_set_is_current(
        existing_target_set,
        allocation_symbols,
        allocation_budget_usd,
    ) and not rows_match_target_set(raw, existing_target_set, allocation_symbols)
    needs_allocation_change = bool(raw.get("allocation_change_pending")) or (
        isinstance(previous_signature, dict) and previous_signature != allocation_signature
    ) or (previous_signature is None and bool(config.symbols)) or target_contract_missing or target_rows_missing
    allocation_target_contract_changed = False
    allocation_exit_symbols = [
        str(symbol).upper()
        for symbol in config.symbols
        if active_flags.get(str(symbol).upper()) and active_flags[str(symbol).upper()].exit_only
    ]
    allocation_price_symbols = list(dict.fromkeys([*allocation_symbols, *allocation_exit_symbols]))
    # In-memory/test brokers use their explicit price book as a controlled
    # oracle. IBKR does not expose that attribute, so production cannot use
    # this compatibility path.
    oracle_book = getattr(broker, "inner", broker)
    if hasattr(oracle_book, "last_prices"):
        for symbol, value in price_by_symbol.items():
            try:
                px = float(value)
            except (TypeError, ValueError):
                continue
            if px > 0:
                oracle_book.last_prices[str(symbol).upper()] = px
    allocation_oracle_prices: dict[str, float] = {}
    allocation_oracle_sources: dict[str, str] = {}
    allocation_oracle_bars: dict[str, str] = {}
    allocation_oracle_snapshot_meta: dict = {}
    allocation_oracle_error: str | None = None
    allocation_oracle_can_run = bool(
        allocation_price_symbols and (rth_ok or hasattr(oracle_book, "last_prices"))
    )
    if allocation_oracle_can_run:
        delay_policy, max_age = allocation_price_policy(config.mode.value)
        try:
            (
                allocation_oracle_prices,
                allocation_oracle_sources,
                allocation_oracle_bars,
                allocation_oracle_snapshot_meta,
            ) = broker_target_price_snapshot_details(
                broker,
                allocation_price_symbols,
                captured_at=now_utc.isoformat(),
                max_age=max_age,
                delay_policy=delay_policy,
            )
        except TargetGenerationError as exc:
            allocation_oracle_error = str(exc)
    elif allocation_price_symbols:
        allocation_oracle_error = "outside US regular market hours"
    allocation_oracle_metadata = dict(allocation_oracle_snapshot_meta.get("symbols") or {})
    allocation_oracle_available = bool(
        allocation_price_symbols
        and all(symbol in allocation_oracle_prices for symbol in allocation_price_symbols)
    )
    if needs_allocation_change:
        capital_plan_for_targets = load_capital_plan(paths.capital_plan_path)
        capital_owns_target_generation = bool(
            capital_plan_for_targets
            and capital_plan_for_targets.status in {PENDING, PARTIAL, DEFERRED}
        )
        if not capital_owns_target_generation and not rth_ok:
            message = "waiting for US regular market hours to generate fixed allocation targets"
            print(f"allocation target generation waiting: {message}")
            _audit_allocation_target_error_once(
                audit,
                raw,
                TargetGenerationError(message),
                symbols=list(allocation_price_symbols),
                budget_usd=float(trading_budget_or_total_cash(config)),
                source="worker_allocation",
            )
            raw["allocation_target_error"] = message
        elif not capital_owns_target_generation and not allocation_oracle_available:
            message = allocation_oracle_error or "confirmed minute-bar allocation snapshot unavailable"
            print(f"allocation target generation waiting: {message}")
            _audit_allocation_target_error_once(
                audit,
                raw,
                TargetGenerationError(message),
                symbols=list(allocation_price_symbols),
                budget_usd=float(trading_budget_or_total_cash(config)),
                source="worker_allocation",
            )
            raw["allocation_target_error"] = message
        elif not capital_owns_target_generation:
            mark_prices = dict(allocation_oracle_prices)
            live_positions = {str(k).upper(): float(v) for k, v in broker_pos.items()}
            active_symbols = [
                str(symbol).upper()
                for symbol in config.symbols
                if not (active_flags.get(str(symbol).upper()) and active_flags[str(symbol).upper()].exit_only)
            ]
            exit_symbols = [
                str(symbol).upper()
                for symbol in config.symbols
                if active_flags.get(str(symbol).upper()) and active_flags[str(symbol).upper()].exit_only
            ]
            entry_pending_symbols = [
                str(symbol).upper() for symbol, flags in active_flags.items() if flags.entry_pending
            ]
            exit_positions = {
                symbol: float(live_positions.get(symbol, 0.0) or 0.0) for symbol in exit_symbols
            }
            exit_only_invested = invested_usd(exit_positions, mark_prices)
            wallet_usd = float(trading_budget_or_total_cash(config))
            prior_target_id = str((raw.get("allocation_target_set") or {}).get("target_set_id") or "")
            target_created_at = now_utc.isoformat()
            target_prices = dict(allocation_oracle_prices)
            target_price_sources = dict(allocation_oracle_sources)
            target_price_bar_timestamps = dict(allocation_oracle_bars)
            target_snapshot_meta = dict(allocation_oracle_snapshot_meta)
            try:
                if not target_set_is_current(raw.get("allocation_target_set"), active_symbols, wallet_usd):
                    exit_only_invested = invested_usd(exit_positions, target_prices)
                target_set, targets_changed = ensure_allocation_target_set(
                    raw,
                    configured_symbols=config.symbols,
                    active_symbols=active_symbols,
                    positions=live_positions,
                    prices=target_prices,
                    budget_usd=wallet_usd,
                    exit_only_symbols=exit_symbols,
                    entry_pending_symbols=entry_pending_symbols,
                    exit_only_invested_usd=exit_only_invested,
                    fee_schedule=fee_schedule,
                    source="worker_allocation",
                    price_sources=target_price_sources,
                    price_bar_timestamps=target_price_bar_timestamps,
                    price_snapshot_meta=target_snapshot_meta,
                    created_at=target_created_at,
                )
            except TargetGenerationError as exc:
                print(f"allocation target generation waiting: {exc}")
                _audit_allocation_target_error_once(
                    audit,
                    raw,
                    exc,
                    symbols=list(active_symbols),
                    budget_usd=wallet_usd,
                    source="worker_allocation",
                )
                raw["allocation_target_error"] = str(exc)
            else:
                raw.pop("allocation_target_error", None)
                allocation_target_contract_changed = str(target_set.get("target_set_id") or "") != prior_target_id
                if allocation_target_contract_changed:
                    audit.append(
                        "allocation_target_set_created",
                        {
                            "target_set_id": target_set.get("target_set_id"),
                            "source": target_set.get("source"),
                            "budget_usd": target_set.get("budget_usd"),
                            "target_shares": target_set.get("target_shares"),
                            "estimated_cost_usd": target_set.get("estimated_cost_usd"),
                            "estimated_unallocated_usd": target_set.get("estimated_unallocated_usd"),
                            "created_at_utc": target_set.get("created_at_utc"),
                            "price_snapshot": target_set.get("price_snapshot"),
                            "reason": "Fixed allocation targets created: " + ", ".join(
                                f"{symbol} {shares} sh"
                                for symbol, shares in (target_set.get("target_shares") or {}).items()
                            ),
                        },
                        actor="worker",
                        cause="worker_allocation_target_refresh",
                    )
                raw["allocation_change_pending"] = False
    required_sells_pending = any(
        float((assets.get(str(symbol).upper()) or {}).get("required_sell_qty") or 0.0) > 1e-9
        for symbol in config.symbols
    )
    if active is not None and not flattening:
        entries_with_existing_shares = {
            row.symbol
            for row in active.symbols
            if row.entry_pending and float(share_map.get(row.symbol, 0.0) or 0.0) > 1e-9
        }
        if reconcile_entry_pending(active, share_map):
            active_dirty = True
            # Recover safely if the worker stopped after IBKR filled an entry
            # but before this process saved the new top-up marker.
            for symbol in entries_with_existing_shares:
                row = assets.setdefault(symbol, {})
                held = float(share_map.get(symbol, 0.0) or 0.0)
                target = max(0, int(row.get("base_target_shares") or 0))
                if target > held:
                    row["topup_pending"] = True
                    if not float(row.get("topup_trough") or 0.0):
                        seed = float(
                            price_by_symbol.get(symbol)
                            or row.get("last_price")
                            or 0.0
                        )
                        row["topup_trough"] = seed if seed > 0 else None
            active_flags = {row.symbol: row for row in active.symbols}

    # Flat exit-only orphans: IBKR omits zero positions, so per-symbol prune
    # never sees them. Sweep all exit_only names; missing shares ⇒ 0.
    if active is not None:
        for sym in prune_flat_exit_only(active, share_map):
            active_dirty = True
            updated = remove_symbol_from_live_config(paths.config_path, sym)
            if updated is not None:
                config = updated
            assets.pop(sym, None)
            assets.pop(str(sym).upper(), None)
            print(f"pruned flat exit_only symbol={sym}")
        if active_dirty:
            active_flags = {row.symbol: row for row in active.symbols}
            # Keep config.symbols / sleeve loop in sync after removals.
            config = load_live_config(paths.config_path) if paths.config_path.exists() else config

    # If hard-rotate apply found an already-flat book, leave flattening now so
    # this same cycle can check the seeded bounce entry.
    if active is not None and flattening:
        still_long = any(
            float(share_map.get(str(sym).upper(), 0.0) or 0.0) > 1e-9
            for sym in config.symbols
        )
        if not still_long:
            active.rotation_phase = ROTATION_IDLE
            flattening = False
            active_dirty = True
            for sym in prune_flat_exit_only(active, share_map):
                updated = remove_symbol_from_live_config(paths.config_path, sym)
                if updated is not None:
                    config = updated
                assets.pop(sym, None)
                assets.pop(str(sym).upper(), None)
                print(f"pruned flat exit_only symbol={sym}")
            active_flags = {row.symbol: row for row in active.symbols}
            if paths.config_path.exists():
                config = load_live_config(paths.config_path)
            print("hard_rotate: already flat at apply — entering new slate this cycle")

    # Flush parked outside-RTH intents once the session is open.
    capital_plan = load_capital_plan(paths.capital_plan_path)
    capital_pending = bool(capital_plan and capital_plan.status in {PENDING, PARTIAL, DEFERRED})
    capital_ready = bool(capital_plan and capital_plan.status in {PENDING, PARTIAL})
    capital_action_ran = False
    if capital_ready and rth_ok and not flattening:
        # A capital plan supersedes signal quantities prepared before the user
        # changed allocation. Re-plan fresh, then let ordinary signals resume
        # on a later worker cycle.
        old_intents = queue.drop_side("BUY")
        if old_intents:
            for row in old_intents:
                audit.append(
                    "queue_dropped",
                    {"symbol": row.symbol, "side": row.side, "bar_ts": row.bar_ts, "reason": "capital_plan"},
                    actor="worker",
                    cause="capital_plan_queue_drop",
                )
        allocation = execute_scheduled_allocation(
            broker,
            paths=paths,
            now=now_utc,
            state=raw,
            state_base=base_raw,
            entry_closes=closes_by_symbol,
        )
        allocation_status = (allocation or {}).get("status")
        capital_action_ran = bool(
            allocation is not None
            and (allocation_status != PARTIAL or (allocation or {}).get("orders"))
        )
        actions.append(f"allocation:{(allocation or {}).get('status', 'unknown')}")
        append_capital_plan_result_transition(
            audit,
            raw,
            capital_plan_summary(allocation or {}),
            now=now_utc,
        )
        report = reconcile(
            LocalSleeveState(
                cash=float(broker.get_account_snapshot().cash_usd),
                shares={symbol: float(broker.get_positions().get(symbol, 0.0)) for symbol in config.symbols},
            ),
            broker,
        )
        raw["cash_usd"] = report.corrected.cash
        snapshot = broker.get_account_snapshot()
        config = load_live_config(paths.config_path)
        allocation_budget_usd = float(trading_budget_or_total_cash(config))
        allocation_signature = build_allocation_signature(allocation_symbols, allocation_budget_usd)
        capital_plan = load_capital_plan(paths.capital_plan_path)
        capital_pending = bool(capital_plan and capital_plan.status in {PENDING, PARTIAL, DEFERRED})

    # Parked outside-RTH intents are stale decision artifacts, not executable
    # orders. Expire them before the normal loop recalculates fresh decisions
    # with current prices, targets, budget state, and account positions.
    if rth_ok:
        expired = expire_pending_queue(queue, audit=audit)
        for row in expired:
            actions.append(f"queue:{row.get('symbol')}:{row.get('status')}")

    # Persist the Base sleeves and one shared Extra pool for this account.
    allocation_store = AllocationStore(paths.allocation_path)
    prior_allocation = allocation_store.load()
    allocation_positions = {
        str(key).upper(): float(value or 0.0) for key, value in broker.get_positions().items()
    }
    allocation_prices = dict(allocation_oracle_prices)
    allocation_price_guard_blocks_buys = bool(rth_ok and allocation_price_symbols and not allocation_oracle_available)
    allocation_invested = invested_usd(allocation_positions, allocation_prices)
    allocation_budget = budget_state(
        float(trading_budget_or_total_cash(config)),
        cash_usd=float(snapshot.spendable_usd), invested_usd=allocation_invested,
    ).effective_usd
    allocation_targets = {
        str(symbol).upper(): max(0, int((assets.get(str(symbol).upper()) or {}).get("base_target_shares") or 0))
        for symbol in config.symbols
        if not (active_flags.get(str(symbol).upper()) and active_flags[str(symbol).upper()].exit_only)
    }
    allocation_priority = [
        str(symbol).upper() for symbol in config.symbols
        if str(symbol).upper() in allocation_targets
    ]
    allocation_target_set = raw.get("allocation_target_set")
    current_target_set_id = str((allocation_target_set or {}).get("target_set_id") or "") if isinstance(allocation_target_set, dict) else ""
    if current_target_set_id != cycle_start_target_set_id:
        allocation_target_contract_changed = True
    allocation_drift_blocks = allocation_price_guard_blocks_buys
    allocation_drift: dict = {
        "evaluable": False,
        "over_budget": False,
        "reason": allocation_oracle_error or "confirmed minute-bar allocation snapshot unavailable",
        "evaluated_at": now_utc.isoformat(),
    }
    if allocation_price_guard_blocks_buys:
        allocation_drift["price_snapshot"] = {
            "status": "unavailable",
            "error": allocation_oracle_error,
            "data_delay_policy": allocation_oracle_snapshot_meta.get("data_delay_policy"),
        }
    if isinstance(allocation_target_set, dict) and allocation_oracle_available:
        allocation_drift = evaluate_target_budget_drift(
            allocation_target_set,
            positions=allocation_positions,
            prices=allocation_prices,
            fee_schedule=fee_schedule,
            evaluated_at=now_utc.isoformat(),
        )
        allocation_drift["price_snapshot"] = dict(allocation_oracle_snapshot_meta)
        allocation_drift_blocks = allocation_price_guard_blocks_buys or (
            bool(allocation_drift.get("over_budget")) and not target_drift_approved(
                allocation_target_set,
                allocation_drift,
            )
        )
        if allocation_drift_blocks:
            allocation_target_set["drift_status"] = "over_budget_pending_review"
        elif allocation_drift.get("over_budget"):
            allocation_target_set["drift_status"] = "approved_over_budget"
        else:
            allocation_target_set["drift_status"] = "within_budget"
        allocation_target_set["latest_budget_drift"] = allocation_drift
    base_funding_complete = all_base_shares_funded(
        allocation_priority, allocation_targets, allocation_positions
    )
    if allocation_oracle_available:
        allocation_state = sync_allocation_state(
            priority=allocation_priority, targets=allocation_targets,
            positions=allocation_positions, prices=allocation_prices,
            cash_usd=float(snapshot.spendable_usd), budget_usd=allocation_budget,
            existing=prior_allocation if not allocation_target_contract_changed else None,
            schedule=fee_schedule,
        )
        allocation_store.save(allocation_state)
    else:
        # Do not corrupt base/extra sleeve accounting when the allocation
        # oracle is unavailable. Reuse the prior ledger and block buys below.
        allocation_state = prior_allocation or AllocationState(
            configured_budget_usd=float(trading_budget_or_total_cash(config)),
            priority=list(allocation_priority),
        )
    extra_bounce_signals: dict[str, bool] = {}
    for symbol in allocation_priority:
        row = assets.setdefault(symbol, {})
        px = float(allocation_prices.get(symbol, 0.0) or 0.0)
        held = float(allocation_positions.get(symbol, 0.0) or 0.0)
        target = allocation_targets.get(symbol, 0)
        flags = active_flags.get(symbol)
        eligible = (
            base_funding_complete and px > 0 and target > 0 and held + 1e-9 >= target
            and not (flags and (flags.exit_only or flags.entry_pending))
            and float(row.get("required_sell_qty") or 0.0) <= 1e-9
        )
        if not eligible:
            extra_bounce_signals[symbol] = False
            continue
        low = float(row.get("extra_trough") or px)
        low = min(low, px)
        row["extra_trough"] = low
        buy_rise = float(flags.buy_rise if flags else 0.02)
        extra_bounce_signals[symbol] = px >= low * (1.0 + buy_rise)
    extra_buy_symbol = None
    if not flattening and not capital_pending and not required_sells_pending:
        for symbol in allocation_state.priority:
            if not extra_bounce_signals.get(symbol, False):
                continue
            px = float(allocation_prices.get(symbol, 0.0) or 0.0)
            cost = px + estimate_equity_order_fees("BUY", 1, px, fee_schedule)["total"] if px > 0 else float("inf")
            if cost <= allocation_state.extra_cash_pool_usd + 1e-9:
                extra_buy_symbol = symbol
                break

    n_active = sum(1 for row in (active.symbols if active else []) if not row.exit_only) or len(
        [a for a in config.assets if a.enabled]
    )
    n_long = sum(
        1
        for symbol in config.symbols
        if float(report.corrected.shares.get(symbol, assets.get(symbol, {}).get("shares", 0.0))) > 0
        and not (active_flags.get(symbol) and active_flags[symbol].exit_only)
    )
    # Same-cycle BUY notional reserved until spendable/invested catch up to fills.
    inflight_buy_usd = 0.0

    for asset in config.assets:
        symbol = asset.symbol
        if not asset.enabled or symbol not in price_by_symbol:
            continue
        price = float(price_by_symbol[symbol])
        hourly_price_meta = dict(price_meta_by_symbol.get(symbol) or price_meta_by_symbol.get(str(symbol).upper()) or {})
        allocation_symbol_price = float(allocation_oracle_prices.get(symbol) or allocation_oracle_prices.get(str(symbol).upper()) or 0.0)
        allocation_symbol_meta = dict(allocation_oracle_metadata.get(symbol) or allocation_oracle_metadata.get(str(symbol).upper()) or {})
        price_book = getattr(broker, "inner", broker)
        if hasattr(price_book, "last_prices"):
            price_book.last_prices[symbol] = price
        stored = assets.get(
            symbol,
            {"cash": config.total_cash / max(len(config.symbols), 1), "shares": 0.0, "peak": None, "trough": None},
        )
        # Fresh broker read each symbol — reconcile snapshot can lag mid-cycle fills.
        live_positions = broker.get_positions()
        observed_drift = _position_drift(
            audit, position_checkpoint, saved_shares, live_positions
        )
        if observed_drift:
            _pause_for_position_drift(
                paths, risk, audit, config.alerts, now_utc, observed_drift
            )
            actions.append("position_drift_detected")
            mismatch = observed_drift[0]
            decisions.append({
                "symbol": str(mismatch["symbol"]),
                "signal": None,
                "signal_reason": "Trading paused: IBKR share count does not match saved shares and recorded bot fills",
                "plan": "position review required",
                "action": None,
                "shares": float(mismatch["broker_shares"]),
                "gate": "broker_position_drift",
            })
            return {
                "actions": actions,
                "mode": config.mode.value,
                "decisions": decisions,
                "rth_ok": rth_ok,
                "skipped": "unexplained_position_drift",
                "position_drift": observed_drift,
                "trading_enabled": False,
                "cash_usd": raw.get("cash_usd"),
                "trading_budget_usd": raw.get("trading_budget_usd"),
                "orders_today": int(raw.get("orders_today") or 0),
                "orders_today_by_symbol": raw.get("orders_today_by_symbol") or {},
                "daily_order_cap": _daily_order_cap(config),
            }
        broker_shares = float(live_positions.get(symbol, report.corrected.shares.get(symbol, 0.0)))
        exit_pending = bool(stored.get("exit_pending"))
        required_sell_qty = max(0.0, float(stored.get("required_sell_qty") or 0.0))
        required_sell_order_id = stored.get("required_sell_order_id")
        if required_sell_qty > 1e-9:
            target_shares = max(0.0, float(stored.get("base_target_shares") or 0.0))
            required_sell_qty = max(0.0, broker_shares - target_shares)
            stored["required_sell_qty"] = required_sell_qty
        required_sell_open = bool(
            required_sell_qty > 1e-9
            and required_sell_order_id is not None
            and (open_order_ids is None or str(required_sell_order_id) in open_order_ids)
        )
        if required_sell_order_id is not None and not required_sell_open:
            stored.pop("required_sell_order_id", None)
            target_shares = max(0.0, float(stored.get("base_target_shares") or 0.0))
            required_sell_qty = max(0.0, broker_shares - target_shares)
            stored["required_sell_qty"] = required_sell_qty
        if broker_shares < -1e-9:
            assets[symbol] = {
                **stored,
                "shares": broker_shares,
                "last_price": price,
                "exit_pending": True,
            }
            decisions.append(
                {
                    "symbol": symbol,
                    "price": price,
                    "signal": None,
                    "signal_reason": f"SHORT BLOCKED: broker has {broker_shares:g} shares — cover manually",
                    "plan": "short_blocked",
                    "action": None,
                    "shares": broker_shares,
                    "peak": stored.get("peak"),
                    "trough": stored.get("trough"),
                    "rth_ok": rth_ok,
                    "gate": "never_short",
                }
            )
            actions.append(f"{symbol}:short_blocked")
            _safe_notify(
                "risk_alert",
                "\n".join(
                    [
                        f"Short detected on {symbol}",
                        "",
                        "Trading path blocked for this symbol.",
                        f"Broker shares: {broker_shares:g}",
                        "Cover to flat before re-enabling normal signals.",
                    ]
                ),
                config.alerts,
                incident_key=f"short-detected-{symbol}",
            )
            continue
        if exit_pending and broker_shares <= 1e-9:
            exit_pending = False
            stored["exit_pending"] = False
            stored["shares"] = 0.0
            stored["peak"] = None
            stored["first_entry_filled_at"] = None
            stored["first_entry_order_id"] = None
        # While an exit is in flight, ignore strategy buys and only finish the sell.
        strategy_shares = max(0.0, broker_shares)
        before = StrategyState(
            cash=float(stored.get("cash", 0.0)),
            shares=0.0 if exit_pending and broker_shares <= 1e-9 else strategy_shares,
            peak=None if stored.get("peak") is None else float(stored["peak"]),
            trough=None if stored.get("trough") is None else float(stored["trough"]),
        )
        probe = StrategyState(cash=before.cash, shares=before.shares, peak=before.peak, trough=before.trough)
        trough_before = None if before.trough is None else float(before.trough)
        peak_before = None if before.peak is None else float(before.peak)
        if flattening and broker_shares > 1e-9:
            signal, signal_reason = "SELL", "Hard rotate — flattening book before new sleeves"
            probe = StrategyState(
                cash=before.cash,
                shares=broker_shares,
                peak=before.peak,
                trough=before.trough,
            )
        elif flattening:
            signal, signal_reason = None, "Hard rotate — waiting for book to go flat"
        elif required_sell_open:
            signal, signal_reason = None, "Required rebalance sell is still open at the broker"
        elif required_sell_qty > 1e-9 and broker_shares > 1e-9:
            protective_probe = StrategyState(
                cash=before.cash, shares=broker_shares,
                peak=before.peak, trough=before.trough,
            )
            protective_signal, protective_reason = step_signal(
                protective_probe, price,
                asset.buy_rise_pct / 100.0,
                asset.sell_drop_pct / 100.0,
            )
            if protective_signal == "SELL":
                signal, signal_reason, probe = protective_signal, protective_reason, protective_probe
            else:
                signal, signal_reason = "SELL", "Required sell to reach the new base allocation"
        elif exit_pending and broker_shares > 1e-9:
            signal, signal_reason = "SELL", "Exit pending — selling remaining broker shares"
            probe = StrategyState(cash=before.cash, shares=broker_shares, peak=before.peak, trough=before.trough)
        else:
            signal, signal_reason = step_signal(
                probe,
                price,
                asset.buy_rise_pct / 100.0,
                asset.sell_drop_pct / 100.0,
            )
        # A new position may only be evaluated against a completed hourly bar
        # that starts after its first fill. This excludes stale/pre-entry bars
        # and the hour containing the fill.
        first_fill_at = stored.get("first_entry_filled_at")
        decision_bar = bar_ts_by_symbol.get(symbol)
        if first_fill_at and decision_bar:
            wait_reason = None
            try:
                fill_dt = datetime.fromisoformat(str(first_fill_at).replace("Z", "+00:00"))
                bar_dt = datetime.fromisoformat(str(decision_bar).replace("Z", "+00:00"))
                if fill_dt.tzinfo is None:
                    fill_dt = fill_dt.replace(tzinfo=timezone.utc)
                if bar_dt.tzinfo is None:
                    bar_dt = bar_dt.replace(tzinfo=timezone.utc)
                if bar_dt <= fill_dt:
                    wait_reason = "First-entry trailing sell waits for a completed post-entry bar"
            except ValueError:
                wait_reason = "First-entry trailing sell waits for a timestamped bar"
            if wait_reason is not None:
                probe = StrategyState(
                    cash=before.cash, shares=before.shares,
                    peak=before.peak, trough=before.trough,
                )
                if signal == "SELL":
                    signal = None
                    signal_reason = wait_reason
        if capital_action_ran and not flattening:
            # Do not combine ordinary peak/trough orders with allocation
            # orders that were submitted in this same worker cycle.
            signal = None
            signal_reason = "Capital allocation plan controls orders this cycle"
        elif capital_pending and not flattening and signal == "BUY":
            # An active allocation owns buy sizing. Protective strategy sells
            # remain available while allocation waits for a bounce or cash.
            signal = None
            signal_reason = "Allocation active — ordinary buys paused"
        flags = active_flags.get(symbol)
        first_entry_buy = bool(
            flags is not None and flags.entry_pending and broker_shares <= 1e-9
        )
        gate_reason = None
        if signal == "BUY" and flattening:
            signal = None
            gate_reason = "hard_rotate_flattening"
            signal_reason = "Hard rotate — buys blocked until book is flat"
        if signal == "BUY" and exit_pending:
            signal = None
            gate_reason = "exit_pending"
            signal_reason = "Exit pending — buys blocked until flat"
        if signal == "BUY" and required_sells_pending:
            signal = None
            gate_reason = "required_sells_pending"
            signal_reason = "Rebalance sells must complete before related buys"
        if signal == "BUY" and flags is not None and flags.exit_only:
            signal = None
            gate_reason = "exit_only"
            signal_reason = "Dropped from picker — sells only; buys blocked"
        elif flags is not None and flags.entry_pending and broker_shares <= 1e-9:
            history = closes_by_symbol.get(symbol) or []
            ready, seed_low, qualifies = seeded_bounce_entry(
                # Active picker settings are fractions (e.g. 0.01 = 1%).
                history, price=price, buy_rise=float(flags.buy_rise)
            )
            if not ready:
                signal = None
                gate_reason = "entry_history_pending"
                signal_reason = f"Entry waiting: need 20 regular-hours hourly closes (have {len(history)})"
            else:
                # Seed the new sleeve at the lowest completed hourly close.
                probe.trough = min(float(probe.trough), seed_low) if probe.trough else seed_low
                if qualifies:
                    signal = "BUY"
                    signal_reason = f"Entry bounce reached from 20-hour low ${seed_low:.2f}"
                else:
                    signal = None
                    gate_reason = "entry_bounce_waiting"
                    signal_reason = f"Entry waiting for bounce from 20-hour low ${seed_low:.2f}"
        target_shares = max(0.0, float(stored.get("base_target_shares") or 0.0))
        if (
            broker_shares > 0
            and target_shares > broker_shares + 1e-9
            and not stored.get("topup_pending")
            and signal != "SELL"
        ):
            stored["topup_pending"] = True
            stored["topup_trough"] = allocation_symbol_price if allocation_symbol_price > 0 else None
        if stored.get("topup_pending") and broker_shares > 0 and signal != "SELL":
            if broker_shares >= target_shares - 1e-9:
                stored["topup_pending"] = False
                stored["topup_trough"] = None
            elif allocation_symbol_price <= 0:
                signal = None
                gate_reason = "allocation_price_unavailable"
                signal_reason = "Base top-up waiting for a confirmed minute-bar allocation price"
            else:
                existing_trough = float(stored.get("topup_trough") or allocation_symbol_price)
                topup_trough = min(existing_trough, allocation_symbol_price)
                stored["topup_trough"] = topup_trough
                if allocation_symbol_price >= topup_trough * (1.0 + float(asset.buy_rise_pct) / 100.0):
                    signal = "BUY"
                    gate_reason = None
                    signal_reason = f"Base top-up bounce reached from ${topup_trough:.2f}"
                else:
                    signal = None
                    gate_reason = "base_topup_bounce_waiting"
                    signal_reason = f"Base top-up waiting for bounce from ${topup_trough:.2f}"
        extra_buy_order = False
        if signal is None and symbol == extra_buy_symbol and gate_reason is None:
            signal = "BUY"
            extra_buy_order = True
            signal_reason = f"Extra-pool bounce reached from ${float(stored.get('extra_trough') or price):.2f}"
        if signal == "BUY" and allocation_drift_blocks:
            signal = None
            if allocation_price_guard_blocks_buys:
                gate_reason = "allocation_price_unavailable"
                signal_reason = "Confirmed minute-bar allocation prices unavailable - buys fail closed"
            else:
                gate_reason = "hard_budget_drift"
                signal_reason = "Fixed allocation target exceeds the hard budget at current prices - review required"
        # This is the final BUY gate. Entry, top-up, and extra-pool logic above
        # may propose a buy, but none may override an unresolved allocation.
        if capital_pending and not flattening and signal == "BUY":
            signal = None
            gate_reason = "capital_plan_pending"
            signal_reason = "Allocation plan pending or deferred — ordinary buys paused"
        if gate_reason is not None:
            # Discard probe fill; keep cash sleeve and update trough only.
            trough = before.trough
            if before.shares <= 0:
                trough = price if trough is None else min(float(trough), price)
            probe = StrategyState(
                cash=before.cash,
                shares=before.shares,
                peak=before.peak,
                trough=trough,
            )

        order_reference_price = float(price)
        order_reference_meta = dict(hourly_price_meta)
        if allocation_symbol_price > 0:
            # The minute bar never changes whether an ordinary hourly signal
            # fires. It is only the execution-time reference used for sizing,
            # cost control, and slippage measurement; the signal audit still
            # records the hourly strategy close separately.
            order_reference_price = allocation_symbol_price
            order_reference_meta = dict(allocation_symbol_meta)

        buy_cap = None
        buy_sizing_context = None
        allow_frac = bool(
            config.allow_fractional_default and broker.supports_fractional(symbol)
        )
        if signal == "BUY":
            if config.use_account_cash:
                # Wallet pool for flats: unused minus USD reserved to top
                # underweight longs up to budget/N, then equal among flats
                # (+ 1-share stretch). Missing FX → 0.
                # Also subtract same-cycle in-flight BUY notional so submitted
                # (not-yet-filled) orders cannot oversubscribe cash.
                live_pos = broker.get_positions()
                marks = dict(allocation_prices)
                invested = invested_usd(live_pos, marks)
                account_budget = budget_state(
                    float(trading_budget_or_total_cash(config)),
                    cash_usd=float(snapshot.spendable_usd),
                    invested_usd=invested,
                )
                sizing_budget = account_budget.effective_usd
                active_syms = [
                    a.symbol
                    for a in config.assets
                    if a.enabled and not (active_flags.get(a.symbol) and active_flags[a.symbol].exit_only)
                ] or list(config.symbols)
                exit_only_inv = invested_usd(
                    {
                        a.symbol: float(live_pos.get(a.symbol, 0.0) or 0.0)
                        for a in config.assets
                        if active_flags.get(a.symbol) and active_flags[a.symbol].exit_only
                    },
                    marks,
                )
                pool = flat_buy_pool_usd(
                    sizing_budget,
                    symbols=active_syms,
                    positions=live_pos,
                    prices=marks,
                    invested_usd=invested,
                    spendable_usd=float(snapshot.spendable_usd),
                    exit_only_invested_usd=exit_only_inv,
                    target_shares=allocation_targets,
                )
                pool = max(0.0, float(pool) - float(inflight_buy_usd))
                acct_ccy = str(getattr(snapshot, "account_currency", "") or "").upper()
                if pool <= 0 and acct_ccy not in {"USD", ""} and float(snapshot.spendable_usd) <= 0:
                    print(
                        f"{symbol}: BUY blocked — {acct_ccy} account has no IBKR FX "
                        f"path to USD (refusing {acct_ccy}-as-USD sizing)"
                    )
                elif pool <= 0 and config.trading_budget_usd is not None:
                    print(
                        f"{symbol}: BUY blocked — unused trading budget is 0 "
                        f"(budget={float(config.trading_budget_usd):.2f} invested={invested:.2f})"
                    )
                buy_cap = resolve_equal_buy_cash_cap(
                    pool,
                    n_active_non_exit_only=n_active,
                    n_already_long=n_long,
                    price=order_reference_price,
                    allow_fractional=allow_frac,
                    fee_schedule=fee_schedule,
                )
                # Fixed whole-share targets are authoritative. Dollar sleeves are
                # indicative only; the exact base-cost cap is applied below.
                if stored.get("topup_pending") and broker_shares > 0:
                    # Keep the retained sleeve's reserved rebalance money for
                    # this buy. Flat-sleeve sizing subtracts that reserve.
                    target_shares = max(0.0, float(stored.get("base_target_shares") or 0.0))
                    topup_gap_shares = max(0.0, target_shares - broker_shares)
                    topup_gap = topup_gap_shares * max(0.0, float(order_reference_price))
                    if topup_gap_shares > 0 and order_reference_price > 0:
                        topup_gap += estimate_equity_order_fees(
                            "BUY", topup_gap_shares, order_reference_price, fee_schedule
                        )["total"]
                    remaining_wallet = max(0.0, sizing_budget - invested)
                    buy_cap = min(
                        topup_gap,
                        remaining_wallet,
                        max(0.0, float(snapshot.spendable_usd)),
                    )
            else:
                # Fixed paper book: sleeve cash, else budget-clamped spendable.
                sleeve_cash = max(0.0, float(before.cash))
                buy_cap = sleeve_cash if sleeve_cash > 0 else None
                if buy_cap is None:
                    live_pos = broker.get_positions()
                    invested = invested_usd(live_pos, allocation_prices)
                    account_budget = budget_state(
                        float(trading_budget_or_total_cash(config)),
                        cash_usd=float(snapshot.spendable_usd),
                        invested_usd=invested,
                    )
                    book = effective_buy_pool(
                        account_budget.effective_usd,
                        invested_usd=invested,
                        spendable_usd=float(snapshot.spendable_usd),
                    )
                    book = max(0.0, float(book) - float(inflight_buy_usd))
                    buy_cap = resolve_equal_buy_cash_cap(
                        book,
                        n_active_non_exit_only=n_active,
                        n_already_long=n_long,
                        price=order_reference_price,
                        allow_fractional=allow_frac,
                        fee_schedule=fee_schedule,
                    )

            if extra_buy_order:
                # Extra pool buys are always one whole share; only the first
                # affordable bounce in priority order is allowed this cycle.
                buy_cap = order_reference_price + estimate_equity_order_fees("BUY", 1, order_reference_price, fee_schedule)["total"]
            else:
                base_target = max(0, int(stored.get("base_target_shares") or 0))
                base_gap = max(0, base_target - int(broker_shares + 1e-9))
                if base_target <= 0 and not stored.get("topup_pending"):
                    # Keep the signal visible to the user, but prevent a buy
                    # until this symbol has an affordable whole-share target.
                    buy_cap = 0.0
                elif base_gap > 0:
                    base_cost = base_gap * order_reference_price + estimate_equity_order_fees(
                        "BUY", base_gap, order_reference_price, fee_schedule
                    )["total"]
                    buy_cap = min(float(buy_cap or base_cost), base_cost)

            if config.use_account_cash and 'pool' in locals():
                target_cap = (
                    equal_sleeve_target_usd(sizing_budget, n_active, exit_only_invested_usd=exit_only_inv)
                    if n_active > 0 else 0.0
                )
                buy_sizing_context = {
                    "configured_budget_usd": float(trading_budget_or_total_cash(config)),
                    "effective_budget_usd": float(sizing_budget),
                    "invested_before_buy_usd": float(invested),
                    "spendable_before_buy_usd": float(snapshot.spendable_usd),
                    "pool_after_reserves_usd": float(pool),
                    "inflight_reserve_usd": float(inflight_buy_usd),
                    "active_sleeves": int(n_active),
                    "already_long_sleeves": int(n_long),
                    "flat_sleeves_remaining": max(0, int(n_active - n_long)),
                    "equal_sleeve_target_usd": float(target_cap),
                    "final_buy_cash_cap_usd": float(buy_cap or 0.0),
                    "reference_price_usd": float(order_reference_price),
                    "signal_reference_price_usd": float(price),
                }

        intent, plan_why = plan_from_signal(
            symbol,
            signal,
            before if not (exit_pending and broker_shares > 1e-9) else StrategyState(
                cash=before.cash,
                shares=broker_shares,
                peak=before.peak,
                trough=before.trough,
            ),
            order_reference_price,
            allow_frac,
            snapshot,
            fee_schedule,
            bar_ts_by_symbol.get(symbol, now_utc.isoformat()),
            buy_cash_cap=buy_cap,
            broker_shares=broker_shares,
            sell_quantity=(
                required_sell_qty
                if required_sell_qty > 1e-9
                and signal_reason == "Required sell to reach the new base allocation"
                else None
            ),
            sizing_context=buy_sizing_context,
            price_metadata=order_reference_meta,
        )
        if intent is not None:
            intent.signal_reason = signal_reason
            intent.decision_price = float(price)
            intent.decision_price_source = hourly_price_meta.get("price_source") or "hourly_close"
            intent.decision_price_bar_ts = bar_ts_by_symbol.get(symbol)
            intent.decision_price_bar_end = hourly_price_meta.get("bar_end_at")
            intent.decision_price_captured_at = hourly_price_meta.get("captured_at_utc")
            intent.decision_price_age_after_end_seconds = hourly_price_meta.get("age_after_bar_end_seconds")
            intent.decision_price_confirmation = hourly_price_meta.get("confirmation_method")
            intent.decision_price_data_delay_class = hourly_price_meta.get("data_delay_class")
        if gate_reason and intent is None and plan_why == "no signal":
            if gate_reason == "entry_history_pending":
                plan_why = "waiting on 20 regular-hours hourly closes"
            elif gate_reason == "entry_bounce_waiting":
                plan_why = "waiting for bounce from 20-hour low"
            elif gate_reason == "exit_only":
                plan_why = "sells only"
            elif gate_reason == "hard_rotate_flattening":
                plan_why = "hard rotate flatten"
            elif gate_reason in {"required_sells_pending", "required_sell_open"}:
                plan_why = "waiting for required allocation sells"
            else:
                plan_why = gate_reason
        if signal == "BUY" and plan_why == "zero quantity":
            cash_for_msg = float(buy_cap) if buy_cap is not None else float(before.cash)
            signal_reason = _zero_buy_qty_reason(price=price, cash=cash_for_msg)
            plan_why = "can't afford 1 share"
        if signal in {"BUY", "SELL"}:
            audit.append("signal_decision", {
                "symbol": symbol,
                "side": signal,
                "reason": signal_reason,
                "decision_price": float(price),
                "order_reference_price": float(order_reference_price),
                "order_reference_source": order_reference_meta.get("price_source"),
                "order_reference_bar_ts": order_reference_meta.get("bar_start_at"),
                "order_reference_bar_end": order_reference_meta.get("bar_end_at"),
                "order_reference_data_delay_class": order_reference_meta.get("data_delay_class"),
                "price_bar_ts": bar_ts_by_symbol.get(symbol),
                "price_source": hourly_price_meta.get("price_source") or "hourly_close",
                "price_bar_end": hourly_price_meta.get("bar_end_at"),
                "price_captured_at": hourly_price_meta.get("captured_at_utc"),
                "price_age_after_end_seconds": hourly_price_meta.get("age_after_bar_end_seconds"),
                "price_confirmation": hourly_price_meta.get("confirmation_method"),
                "price_data_delay_class": hourly_price_meta.get("data_delay_class"),
                "position_qty": float(broker_shares),
                "first_entry_filled_at": stored.get("first_entry_filled_at"),
                "first_entry_order_id": stored.get("first_entry_order_id"),
                "peak_before": peak_before,
                "peak_after": probe.peak,
                "sell_drop_pct": float(asset.sell_drop_pct),
                "sell_threshold": (
                    float(peak_before) * (1.0 - float(asset.sell_drop_pct) / 100.0)
                    if peak_before is not None and broker_shares > 0 else None
                ),
                "selection_symbols": list(config.symbols),
                "selection_run_id": active.run_id if active is not None else None,
                "worker_cycle_id": now_utc.isoformat(),
                "bar_complete": bool(hourly_price_meta.get("bar_complete", False)),
                "bar_age_seconds": (
                    hourly_price_meta.get("age_after_bar_end_seconds")
                    if hourly_price_meta.get("age_after_bar_end_seconds") is not None
                    else _completed_bar_age_seconds(now_utc, bar_ts_by_symbol.get(symbol))
                ),
                "capital_plan_id": capital_plan.id if capital_plan is not None else None,
                "quantity": float(intent.quantity) if intent is not None else None,
                "plan": plan_why,
            }, actor="worker", cause="strategy_signal")
        has_fill = False
        exec_status = None
        orders_for_sym = _orders_today_for_symbol(raw, symbol)
        # Operator controls can change while this cycle is calculating prices
        # or waiting on broker calls. Re-read the atomic control files at the
        # last order-capable point so disable/cap edits take effect before a
        # new order hits the wire. Corrupt/unreadable controls fail the cycle
        # closed through the normal worker error path rather than trading on
        # stale in-memory permission.
        fresh_config = load_live_config(paths.config_path)
        fresh_trading_enabled = bool(fresh_config.trading_enabled) and bool(risk.trading_enabled)
        order_cap = _daily_order_cap(fresh_config)
        if intent is not None and not fresh_trading_enabled:
            exec_status = "skipped"
            plan_why = "trading disabled"
            actions.append(f"{symbol}:trading_disabled")
            audit.append(
                "control_gate_blocked_order",
                {
                    "symbol": symbol,
                    "side": intent.side,
                    "quantity": float(intent.quantity),
                    "decision": "Order blocked because trading was disabled during the worker cycle",
                },
                actor="worker",
                cause="control_plane_gate",
            )
            intent = None
        required_rebalance_sell = bool(
            intent is not None and intent.side == "SELL" and required_sell_qty > 1e-9
        )
        if intent is not None and orders_for_sym >= order_cap and not required_rebalance_sell:
            # Per-symbol cap already hit — skip this ticker only; do not re-spam email.
            _, created = risk.trigger("max_orders", now_utc)
            exec_status = "skipped"
            plan_why = "daily order cap"
            actions.append(f"{symbol}:order_cap")
            if created:
                _safe_notify(
                    "risk_alert",
                    "\n".join(
                        [
                            f"Daily order cap hit — {symbol}",
                            "",
                            "What happened",
                            f"  {symbol} orders today: {orders_for_sym} (cap is {order_cap} per symbol).",
                            "  This symbol is blocked until the counter resets next Eastern day or you raise the cap. Ack only prevents auto-stop.",
                            "  Other symbols can still trade under their own caps.",
                            "  Raise the per-symbol cap in Live → Controls if you need more room today.",
                            "  Trading will auto-stop in 2 hours if you do not acknowledge.",
                        ]
                    ),
                    config.alerts,
                    incident_key=f"daily-order-cap-{symbol}",
                )
            intent = None
        if intent is not None:
            intent.source = decision_source
            active_row = active_flags.get(symbol)
            if active_row is not None:
                intent.buy_setting = float(active_row.buy_rise)
                intent.sell_setting = float(active_row.sell_drop)
            base_target = max(0.0, float(stored.get("base_target_shares") or 0.0))
            extra_held = max(0.0, broker_shares - base_target)
            if intent.side == "BUY":
                intent.sleeve = "Base" if broker_shares + 1e-9 < base_target else "Extra pool"
            else:
                intent.sleeve = "Both" if extra_held > 1e-9 and intent.quantity + 1e-9 >= broker_shares else "Base"
            result = execute_intent(
                intent,
                broker,
                idem,
                audit,
                config.mode,
                rth_ok,
                queue,
            )
            exec_status = result.status
            actions.append(f"{symbol}:{result.status}")
            if extra_buy_order and result.status == "filled":
                stored["extra_trough"] = price
            if (
                intent.side == "SELL" and result.status == "filled"
                and signal_reason != "Required sell to reach the new base allocation"
                and float(broker.get_positions().get(symbol, 0.0) or 0.0) <= 1e-9
            ):
                sleeve = allocation_state.sleeves.get(symbol)
                if sleeve is not None and sleeve.base_shares + sleeve.extra_shares > 0:
                    after_positions = broker.get_positions()
                    after_value = invested_usd(after_positions, allocation_prices)
                    record_normal_sell(
                        allocation_state, symbol,
                        price=float(result.avg_price or price),
                        current_holdings_value_after_sell=after_value,
                        schedule=fee_schedule, actual_fees_usd=result.commission,
                    )
                    allocation_store.save(allocation_state)
            if result.status in {"filled", "partial", "submitted", "cancelled"}:
                # Cancelled still hit the wire (wait-timeout cancel). Count it so
                # a stuck flatten cannot spam IBKR every 5m without bound.
                record_order_submission(raw, symbol, result.status, now_utc)
            if result.status == "rejected":
                raw["reject_streak"] = int(raw.get("reject_streak", 0)) + 1
            else:
                raw["reject_streak"] = 0
            if raw["reject_streak"] >= 3:
                _, created = risk.trigger("reject_storm", now_utc)
                if created:
                    _safe_notify(
                        "risk_alert",
                        "\n".join(
                            [
                                "Repeated order rejects",
                                "",
                                "What happened",
                                "  Three rejects in a row — risk incident opened.",
                                "  Trading will auto-stop in 2 hours if you do not acknowledge.",
                                "",
                                f"Latest: {symbol} {intent.side}",
                            ]
                        ),
                        config.alerts,
                        incident_key=f"reject-storm-{symbol}",
                    )
            if _orders_today_for_symbol(raw, symbol) >= order_cap:
                _, created = risk.trigger("max_orders", now_utc)
                if created:
                    used_sym = _orders_today_for_symbol(raw, symbol)
                    _safe_notify(
                        "risk_alert",
                        "\n".join(
                            [
                                f"Daily order cap hit — {symbol}",
                                "",
                                "What happened",
                                f"  {symbol} orders today: {used_sym} (cap is {order_cap} per symbol).",
                                "  This symbol is blocked until the counter resets next Eastern day or you raise the cap. Ack only prevents auto-stop.",
                                "  Other symbols can still trade under their own caps.",
                                "  Raise the per-symbol cap in Live → Controls if you need more room today.",
                                "  Trading will auto-stop in 2 hours if you do not acknowledge.",
                            ]
                        ),
                        config.alerts,
                        incident_key=f"daily-order-cap-{symbol}",
                    )
            if result.status == "filled":
                qty = intent.quantity
                qty_txt = f"{qty:g}" if float(qty) == int(qty) else f"{qty:.4f}"
                _safe_notify(
                    "fill",
                    "\n".join(
                        [
                            f"{intent.side} {symbol} filled — {qty_txt} share(s)",
                            "",
                            "Details",
                            f"  Symbol:   {symbol}",
                            f"  Side:     {intent.side}",
                            f"  Quantity: {qty_txt}",
                            f"  Mode:     {config.mode.value}",
                            f"  Price ~   {price:.2f}",
                        ]
                    ),
                    config.alerts,
                )
            elif result.status == "rejected":
                _safe_notify(
                    "reject",
                    "\n".join(
                        [
                            f"{intent.side} {symbol} was rejected",
                            "",
                            "What this means",
                            "  The broker did not accept the order.",
                            "  No shares changed for this attempt.",
                            "",
                            "Details",
                            f"  Symbol:   {symbol}",
                            f"  Side:     {intent.side}",
                            f"  Quantity: {intent.quantity}",
                            f"  Mode:     {config.mode.value}",
                            f"  Price ~   {price:.2f}",
                        ]
                    ),
                    config.alerts,
                )
            has_fill = (
                result.status in {"filled", "partial"}
                and float(getattr(result, "filled_qty", 0.0) or 0.0) > 1e-9
            )
            if has_fill:
                # Advance the in-cycle reconciliation baseline from the
                # broker-confirmed fill. Audit timestamps and filesystem
                # mtimes can have different precision, so a fill written in
                # this cycle must not be lost behind the prior checkpoint.
                post_fill_positions = broker.get_positions()
                saved_shares[symbol] = float(post_fill_positions.get(symbol, 0.0) or 0.0)
                position_checkpoint = datetime.now(timezone.utc)
            snapshot = broker.get_account_snapshot()
            # Arm exit_pending only when shares actually moved. Arming on bare
            # ``submitted`` zeroed local shares while IBKR cancelled the DAY
            # order on oneshot disconnect (Nov 3 NCLH stuck long).
            if (
                intent.side == "SELL"
                and result.status in {"filled", "partial"}
                and required_sell_qty <= 1e-9
            ):
                exit_pending = True
            if intent.side == "SELL" and required_sell_qty > 1e-9:
                if result.status == "submitted":
                    stored["required_sell_order_id"] = result.order_id
                elif result.status in {"filled", "partial"}:
                    refreshed_positions = broker.get_positions()
                    remaining_shares = float(refreshed_positions.get(symbol, 0.0) or 0.0)
                    target_shares = max(0.0, float(stored.get("base_target_shares") or 0.0))
                    stored["required_sell_qty"] = max(0.0, remaining_shares - target_shares)
                    if stored["required_sell_qty"] <= 1e-9:
                        stored.pop("required_sell_order_id", None)
                    else:
                        current_open_ids = _broker_open_order_ids(broker)
                        if current_open_ids is None or str(result.order_id) in current_open_ids:
                            stored["required_sell_order_id"] = result.order_id
                        else:
                            stored.pop("required_sell_order_id", None)
                elif result.status in {"rejected", "cancelled"}:
                    stored.pop("required_sell_order_id", None)
            # Reserve this sleeve in the equal-split denominator as soon as a BUY
            # is live at the broker. Waiting for fill + entry_pending clear
            # left n_long stuck, so later same-cycle buys got spendable/n_flat
            # after cash already dropped → undersized sleeves.
            # Also reserve estimated notional so later legs cannot oversubscribe
            # while spendable still shows pre-fill cash.
            if intent.side == "BUY" and result.status in {"submitted", "filled", "partial"}:
                n_long += 1
                # Filled/partial shares are already represented by the fresh
                # broker positions used for the next symbol's sizing. Reserve
                # only an entirely unfilled order that remains submitted.
                if result.status == "submitted":
                    remaining = float(getattr(result, "remaining_qty", 0.0) or intent.quantity)
                    est = remaining * float(price) + float(
                        getattr(intent, "estimated_fees", 0.0) or 0.0
                    )
                    inflight_buy_usd += max(0.0, est)
        saved = probe if (signal is None or has_fill) else before
        if has_fill:
            saved.shares = float(broker.get_positions().get(symbol, saved.shares))
            saved.cash = 0.0 if saved.shares > 0 and signal == "BUY" else snapshot.cash_usd
            first_fill_from_flat = (
                signal == "BUY" and broker_shares <= 1e-9
                and float(getattr(result, "filled_qty", 0.0) or 0.0) > 1e-9
            )
            if first_fill_from_flat:
                fill_price = float(getattr(result, "avg_price", 0.0) or price)
                saved.peak = fill_price
                saved.trough = None
                stored["first_entry_filled_at"] = order_fill_timestamp(result, fallback=now_utc)
                stored["first_entry_order_id"] = str(getattr(result, "order_id", "") or "")
            if active is not None and signal == "BUY" and saved.shares > 1e-9:
                if clear_entry_pending(active, symbol):
                    active_dirty = True
            if signal == "BUY":
                # A new entry or a later top-up may fill only part of its
                # target. Treat each actual fill as a fresh held-stock top-up:
                # start a new normal-bounce low from the fill price, and keep
                # retrying the remaining whole-share gap on later cycles.
                target_shares = max(0, int(stored.get("base_target_shares") or 0))
                stored["topup_pending"] = saved.shares + 1e-9 < target_shares
                if stored["topup_pending"]:
                    seed = float(getattr(result, "avg_price", 0.0) or price)
                    stored["topup_trough"] = seed if seed > 0 else price
                else:
                    stored["topup_trough"] = None
            if (
                active is not None
                and signal == "SELL"
                and prune_exit_only_if_flat(active, symbol, saved.shares)
            ):
                active_dirty = True
                updated = remove_symbol_from_live_config(paths.config_path, symbol)
                if updated is not None:
                    config = updated
                assets.pop(symbol, None)
                active_flags = {row.symbol: row for row in active.symbols}
        if exit_pending:
            # Optimistically flat locally so strategy cannot re-fire a full-size SELL.
            saved = StrategyState(
                cash=float(saved.cash),
                shares=0.0,
                peak=None,
                trough=price if saved.trough is None else saved.trough,
            )
        stored.update({
            "cash": saved.cash,
            "shares": max(0.0, float(saved.shares)),
            "peak": saved.peak,
            "trough": saved.trough,
            "last_price": price,
            "first_entry_filled_at": stored.get("first_entry_filled_at"),
            "first_entry_order_id": stored.get("first_entry_order_id"),
            "exit_pending": bool(exit_pending),
            "topup_pending": bool(stored.get("topup_pending", False)),
            "topup_trough": stored.get("topup_trough"),
            "base_target_shares": int(stored.get("base_target_shares") or 0),
            "required_sell_qty": float(stored.get("required_sell_qty") or 0.0),
            "required_sell_order_id": stored.get("required_sell_order_id"),
        })
        assets[symbol] = stored
        history = closes_by_symbol.get(symbol) or []
        sell_threshold = (
            float(peak_before) * (1.0 - float(asset.sell_drop_pct) / 100.0)
            if peak_before is not None and broker_shares > 0
            else None
        )
        decisions.append(
            {
                "symbol": symbol,
                "price": price,
                "price_bar_ts": bar_ts_by_symbol.get(symbol),
                "price_source": hourly_price_meta.get("price_source") or "hourly_close",
                "price_bar_end": hourly_price_meta.get("bar_end_at"),
                "price_bar_complete": hourly_price_meta.get("bar_complete"),
                "price_confirmation": hourly_price_meta.get("confirmation_method"),
                "price_age_after_end_seconds": hourly_price_meta.get("age_after_bar_end_seconds"),
                "order_reference_price": float(order_reference_price),
                "order_reference_source": order_reference_meta.get("price_source"),
                "order_reference_bar_ts": order_reference_meta.get("bar_start_at"),
                "order_reference_data_delay_class": order_reference_meta.get("data_delay_class"),
                "signal": signal,
                "signal_reason": signal_reason,
                "plan": plan_why,
                "action": exec_status,
                "shares": saved.shares,
                "peak": saved.peak,
                "peak_before": peak_before,
                "sell_drop_pct": float(asset.sell_drop_pct),
                "sell_threshold": sell_threshold,
                "trough": saved.trough,
                "rth_ok": rth_ok,
                "gate": gate_reason,
            }
        )
        wait_reasons = {
            "waiting for 20 regular-hours hourly closes",
            "waiting for bounce from 20-hour low",
            "waiting for required allocation sells",
            "required_sell_open", "required_sells_pending", "can't afford 1 share",
            "waiting for first buy signal",
        }
        previous_wait = stored.get("last_history_wait")
        if plan_why in wait_reasons and plan_why != previous_wait:
            audit.append(
                "waiting",
                {
                    "symbol": symbol, "source": decision_source, "reason": plan_why,
                    "decision": "Waiting", "message": f"{symbol}: {plan_why}.",
                },
                actor="worker",
                cause="strategy_wait_state",
            )
            stored["last_history_wait"] = plan_why
        elif previous_wait and plan_why not in wait_reasons:
            audit.append(
                "wait_cleared",
                {
                    "symbol": symbol, "source": decision_source,
                    "reason": previous_wait, "decision": "Wait ended",
                    "message": f"{symbol} is no longer waiting for {previous_wait}.",
                },
                actor="worker",
                cause="strategy_wait_state",
            )
            stored["last_history_wait"] = None
        _append_equity(
            paths.equity_path,
            {
                "Datetime": now_utc.isoformat(),
                "symbol": symbol,
                "Price": price,
                "Portfolio_Value": portfolio_value(saved, price),
            },
        )

    raw["assets"] = assets
    final_target_set = raw.get("allocation_target_set")
    if target_set_is_current(final_target_set, allocation_symbols, allocation_budget_usd) and rows_match_target_set(
        raw,
        final_target_set,
        allocation_symbols,
    ):
        raw["allocation_signature"] = allocation_signature
    else:
        raw.pop("allocation_signature", None)
    end_snapshot = broker.get_account_snapshot()
    end_report = reconcile(
        LocalSleeveState(
            cash=end_snapshot.cash_usd,
            shares={symbol: float(row.get("shares", 0.0)) for symbol, row in assets.items()},
        ),
        broker,
    )
    raw["cash_usd"] = end_report.corrected.cash
    for symbol, shares in end_report.corrected.shares.items():
        sh = float(shares)
        if symbol in assets:
            if sh < -1e-9:
                # Never persist a short as a normal long sleeve; keep blocked.
                assets[symbol]["shares"] = sh
                assets[symbol]["exit_pending"] = True
            elif bool(assets[symbol].get("exit_pending")) and sh > 1e-9:
                # Exit still working — keep local shares at 0 so we don't re-sell full size.
                assets[symbol]["shares"] = 0.0
            else:
                assets[symbol]["shares"] = max(0.0, sh)
                if sh <= 1e-9:
                    assets[symbol]["exit_pending"] = False
        if active is not None and prune_exit_only_if_flat(active, symbol, max(0.0, sh)):
            active_dirty = True
            updated = remove_symbol_from_live_config(paths.config_path, symbol)
            if updated is not None:
                config = updated
            assets.pop(symbol, None)
            active_flags = {row.symbol: row for row in active.symbols}

    # Second sweep: flats omitted from broker/reconcile maps (same as start-of-cycle).
    end_pos = broker.get_positions()
    end_position_drift = _position_drift(
        audit, position_checkpoint, saved_shares, end_pos
    )
    end_open_order_ids = _broker_open_order_ids(broker)
    synced_positions_at_utc: str | None = None
    if end_position_drift:
        _pause_for_position_drift(
            paths, risk, audit, config.alerts, now_utc, end_position_drift
        )
        raw["position_drift"] = end_position_drift
        # Keep the exact share snapshot paired with position_checkpoint. The
        # next cycle will apply post-checkpoint fills once when it checks IBKR.
        for symbol, row in assets.items():
            if isinstance(row, dict):
                key = str(symbol).upper()
                row["shares"] = saved_shares.get(key, 0.0)
    elif end_open_order_ids != set():
        # An active or unverifiable order can still change these positions.
        # Keep the prior shares/checkpoint pair and route the next cycle through
        # outage recovery, which cancels old orders before taking fresh state.
        from app.live.outage import mark_outage

        reason = (
            "Could not verify broker open orders at the end of the worker cycle"
            if end_open_order_ids is None
            else "Broker orders remain open at the end of the worker cycle: "
                 + ", ".join(sorted(end_open_order_ids))
        )
        mark_outage(paths, reason=reason, now=now_utc)
        actions.append("open_orders_pending")
        for symbol, row in assets.items():
            if isinstance(row, dict):
                row["shares"] = saved_shares.get(str(symbol).upper(), 0.0)
    else:
        raw.pop("position_drift", None)
        end_positions_by_symbol = {
            str(symbol).upper(): float(shares or 0.0)
            for symbol, shares in end_pos.items()
        }
        for symbol in set(config.symbols) | set(assets):
            row = assets.get(symbol)
            if not isinstance(row, dict):
                continue
            shares = end_positions_by_symbol.get(str(symbol).upper(), 0.0)
            if shares < -1e-9:
                row["shares"] = shares
                row["exit_pending"] = True
            elif bool(row.get("exit_pending")) and shares > 1e-9:
                row["shares"] = 0.0
            else:
                row["shares"] = max(0.0, shares)
                if shares <= 1e-9:
                    row["exit_pending"] = False
        # The broker snapshot above and the saved share counts now agree. The
        # checkpoint is recorded with that snapshot below, after all completed
        # fills from this cycle have been audited. Do not use ``now_utc`` here:
        # that is the cycle start time and can precede this cycle's fills.
        synced_positions_at_utc = datetime.now(timezone.utc).isoformat()

    end_share_map = {
        str(k).upper(): float(v)
        for k, v in {**end_report.corrected.shares, **end_pos}.items()
    }
    # The broker omits flat positions. Treat that omission as zero for every
    # configured symbol so a just-filled flatten can finish this cycle.
    for sym in config.symbols:
        end_share_map[str(sym).upper()] = float(end_pos.get(sym, 0.0) or 0.0)
    if active is not None:
        for sym in prune_flat_exit_only(active, end_share_map):
            active_dirty = True
            updated = remove_symbol_from_live_config(paths.config_path, sym)
            if updated is not None:
                config = updated
            assets.pop(sym, None)
            assets.pop(str(sym).upper(), None)
            print(f"pruned flat exit_only symbol={sym}")
        if active_dirty:
            active_flags = {row.symbol: row for row in active.symbols}

    # Hard rotate: once every bot-book symbol is flat, leave flattening and allow buys.
    if active is not None and active.is_flattening:
        still_long = False
        for sym in rotation_starting_symbols:
            sh = float(end_share_map.get(sym, 0.0) or 0.0)
            if sh > 1e-9:
                still_long = True
                break
        if not still_long:
            active.rotation_phase = ROTATION_IDLE
            active_dirty = True
            for sym in prune_flat_exit_only(active, end_share_map):
                updated = remove_symbol_from_live_config(paths.config_path, sym)
                if updated is not None:
                    config = updated
                assets.pop(sym, None)
                assets.pop(str(sym).upper(), None)
                print(f"pruned flat exit_only symbol={sym}")
            active_flags = {row.symbol: row for row in active.symbols}
            print("hard_rotate: book flat — entering new slate with seeded bounce entries")

    # Raw AF kept for logging. Buy path uses trading_budget + spendable_usd.
    raw_af = getattr(end_snapshot, "available_funds_usd", None)
    spendable_native = max(
        0.0,
        float(getattr(end_snapshot, "spendable_native", None) or end_snapshot.spendable_usd),
    )
    spendable_usd = max(0.0, float(end_snapshot.spendable_usd))
    # Valuation marks may include the last hourly decision price or a saved
    # mark solely for end-of-cycle account display. They are not allocation
    # decision inputs; allocation accounting below uses only the minute oracle.
    valuation_marks = dict(price_by_symbol)
    for sym, row in assets.items():
        lp = row.get("last_price")
        if lp is not None and sym not in valuation_marks:
            try:
                valuation_marks[sym] = float(lp)
            except (TypeError, ValueError):
                pass
    end_invested = invested_usd(end_pos, valuation_marks)
    # Baseline measurement is not a trading input, so it can use the freshest
    # validated minute marks without changing the legacy account/budget view.
    baseline_marks = dict(valuation_marks)
    for symbol, value in allocation_oracle_prices.items():
        try:
            minute_mark = float(value)
        except (TypeError, ValueError):
            continue
        if minute_mark > 0:
            baseline_marks[str(symbol).upper()] = minute_mark
    allocation_end_marks = dict(allocation_prices)
    # Persist the allocation view from final broker fills and cash, so partial
    # fills and normal sells are reflected before the next worker cycle.
    final_allocation_targets = {
        str(symbol).upper(): max(
            0, int((assets.get(str(symbol).upper()) or {}).get("base_target_shares") or 0)
        )
        for symbol in config.symbols
        if not (active_flags.get(str(symbol).upper()) and active_flags[str(symbol).upper()].exit_only)
    }
    final_allocation_priority = [
        str(symbol).upper() for symbol in config.symbols
        if str(symbol).upper() in final_allocation_targets
    ]
    if allocation_oracle_available:
        allocation_state = sync_allocation_state(
            priority=final_allocation_priority,
            targets=final_allocation_targets,
            positions=end_pos,
            prices=allocation_end_marks,
            cash_usd=float(end_snapshot.spendable_usd),
            budget_usd=budget_state(
                float(trading_budget_or_total_cash(config)),
                cash_usd=float(end_snapshot.spendable_usd), invested_usd=end_invested,
            ).effective_usd,
            existing=allocation_state,
            schedule=fee_schedule,
        )
        allocation_store.save(allocation_state)
    if config.use_account_cash:
        # NAV display only — do NOT set trading_budget from equity (deposits
        # must not auto-enlarge the wallet). Park unused budget (native) on
        # flat sleeves for dashboard labels; longs keep cash at 0.
        equity = float(getattr(end_snapshot, "equity_usd", 0.0) or 0.0)
        if equity > 0:
            config.total_cash = equity  # account NAV mirror, not buy ceiling
            update_live_config(
                paths.config_path,
                lambda current: setattr(current, "total_cash", equity),
            )
        unused_usd = (
            unused_budget(float(config.trading_budget_usd), end_invested)
            if config.trading_budget_usd is not None
            else 0.0
        )
        # Convert unused USD → native for sleeve labels when CAD/BASE account.
        rate = getattr(end_snapshot, "usd_cad_rate", None)
        if rate is not None and float(rate) > 0:
            unused_native = unused_usd * float(rate)
        else:
            unused_native = unused_usd
        unused_native = min(unused_native, spendable_native)
        flat_syms: list[str] = []
        for sym in config.symbols:
            row = assets.setdefault(
                sym,
                {"cash": 0.0, "shares": 0.0, "peak": None, "trough": None, "last_price": None},
            )
            if float(row.get("shares") or 0.0) > 0:
                row["cash"] = 0.0
            elif not (active_flags.get(sym) and active_flags[sym].exit_only):
                flat_syms.append(sym)
        if flat_syms and unused_native > 0:
            each = unused_native / float(len(flat_syms))
            for sym in flat_syms:
                assets[sym]["cash"] = each
        elif flat_syms:
            for sym in flat_syms:
                assets[sym]["cash"] = 0.0

    raw["assets"] = assets
    raw["available_funds_usd"] = float(raw_af) if raw_af is not None else spendable_native
    raw["spendable_usd"] = spendable_usd
    raw["trading_budget_usd"] = (
        float(config.trading_budget_usd) if config.trading_budget_usd is not None else None
    )
    raw["invested_usd"] = end_invested
    budget_view = budget_state(
        float(trading_budget_or_total_cash(config)),
        cash_usd=float(end_snapshot.spendable_usd),
        invested_usd=end_invested,
    )
    raw["available_bot_usd"] = budget_view.available_bot_usd
    raw["effective_budget_usd"] = budget_view.effective_usd
    raw["unallocated_profit_usd"] = budget_view.unallocated_profit_usd
    raw["account_currency"] = str(getattr(end_snapshot, "account_currency", None) or "USD")
    rate = getattr(end_snapshot, "usd_cad_rate", None)
    fx_map = getattr(end_snapshot, "fx_rates", None)
    valid_fx_map = (
        {str(k).upper(): float(v) for k, v in fx_map.items() if float(v) > 0}
        if isinstance(fx_map, dict) else {}
    )
    currency = str(raw["account_currency"]).upper()
    has_usd_cad_quote = (
        {"USD", "CAD"}.issubset(valid_fx_map)
        or (currency == "CAD" and valid_fx_map.get("USD", 0) > 0)
        or (currency == "USD" and valid_fx_map.get("CAD", 0) > 0)
        or (currency == "CAD" and rate is not None and float(rate) > 0)
    )
    if rate is not None and float(rate) > 0:
        raw["usd_cad_rate"] = float(rate)
    elif "usd_cad_rate" not in raw:
        raw["usd_cad_rate"] = None
    if has_usd_cad_quote:
        raw["fx_rate_at_utc"] = now_utc.astimezone(timezone.utc).isoformat()
    elif "fx_rate_at_utc" not in raw:
        raw["fx_rate_at_utc"] = None
    if valid_fx_map:
        raw["fx_rates"] = valid_fx_map
    equity_for_nav = float(getattr(end_snapshot, "equity_usd", 0.0) or 0.0)
    if equity_for_nav <= 0 and config.use_account_cash:
        equity_for_nav = float(config.total_cash or 0.0)
    raw["broker_equity_usd"] = equity_for_nav if equity_for_nav > 0 else None
    gross = getattr(end_snapshot, "gross_position_value_usd", None)
    raw["gross_position_value_usd"] = float(gross) if gross is not None else None
    accrued = getattr(end_snapshot, "accrued_cash_usd", None)
    raw["accrued_cash_usd"] = float(accrued) if accrued is not None else None
    raw_cash = raw.get("cash_usd")
    raw["cash_native"] = (
        float(raw_cash) if isinstance(raw_cash, (int, float)) else float(end_snapshot.cash_native)
    )
    raw["available_funds_native"] = float(raw["available_funds_usd"])
    raw["spendable_native"] = spendable_native
    raw["broker_equity_native"] = raw["broker_equity_usd"]
    raw["gross_position_value_native"] = raw["gross_position_value_usd"]
    raw["accrued_cash_native"] = raw["accrued_cash_usd"]
    raw["currency_field_semantics"] = currency_field_semantics(currency)
    if synced_positions_at_utc is not None:
        raw["positions_synced_at_utc"] = synced_positions_at_utc

    end_capital_plan = load_capital_plan(paths.capital_plan_path)
    if end_capital_plan is not None and end_capital_plan.status in {PENDING, PARTIAL}:
        try:
            gate_symbols = [
                str(symbol).upper()
                for symbol in (end_capital_plan.symbols or allocation_symbols)
            ]
            gate_positions = {
                str(symbol).upper(): float(shares or 0.0)
                for symbol, shares in end_pos.items()
            }
            gate_prices: dict[str, float] = {
                symbol: float(allocation_oracle_prices[symbol])
                for symbol in gate_symbols
                if symbol in allocation_oracle_prices
            }
            gate_sources: dict[str, str] = {
                symbol: str(allocation_oracle_sources.get(symbol) or "confirmed_minute_oracle")
                for symbol in gate_symbols
                if symbol in allocation_oracle_prices
            }
            gate_metadata: dict[str, dict] = {
                symbol: dict(allocation_oracle_metadata.get(symbol) or {})
                for symbol in gate_symbols
                if symbol in allocation_oracle_metadata
            }
            if len(gate_prices) != len(set(gate_symbols)):
                raise TargetGenerationError(
                    "capital allocation gate preview requires a complete confirmed minute-bar snapshot"
                )
            allowed, reasons, details = preview_allocation_gate(
                paths,
                gate_symbols,
                gate_prices,
                gate_positions,
                broker=getattr(broker, "inner", broker),
                state=copy.deepcopy(raw),
                entry_closes=closes_by_symbol,
                allocation_id=end_capital_plan.id,
                price_sources=gate_sources,
                price_metadata=gate_metadata,
                now=now_utc,
            )
            order_cap = _daily_order_cap(config)
            for symbol in gate_symbols:
                key = str(symbol).upper()
                target_qty = int((allocation_targets or {}).get(key, 0) or 0)
                held_qty = float(gate_positions.get(key, 0.0) or 0.0)
                if allocation_drift_blocks and target_qty > held_qty + 1e-9:
                    allowed[key] = False
                    block_reason = "allocation_price_unavailable" if allocation_price_guard_blocks_buys else "hard_budget_drift"
                    reasons[key] = block_reason
                    detail = details.setdefault(key, {})
                    if isinstance(detail, dict):
                        detail["gate"] = block_reason
                        detail["reason"] = block_reason
                        detail["allowed"] = False
                        detail["hard_budget_drift"] = allocation_drift
                    continue
                if not bool((allowed or {}).get(key)):
                    continue
                if orders_today_for_symbol(raw, key) < order_cap:
                    continue
                allowed[key] = False
                reasons[key] = "order_cap"
                detail = details.setdefault(key, {})
                if isinstance(detail, dict):
                    detail["reason"] = "order_cap"
                    detail["allowed"] = False
            raw["capital_allocation_gate_preview"] = {
                "at_utc": now_utc.astimezone(timezone.utc).isoformat(),
                "plan_id": end_capital_plan.id,
                "symbols": gate_symbols,
                "allowed": allowed,
                "reasons": reasons,
                "details": details,
                "target_shares": dict(allocation_targets),
                "price_basis": "confirmed_minute_allocation_snapshot",
                "price_snapshot": dict(allocation_oracle_snapshot_meta),
            }
        except Exception as exc:  # noqa: BLE001 - display preview must not stop trading
            raw["capital_allocation_gate_preview"] = {
                "at_utc": now_utc.astimezone(timezone.utc).isoformat(),
                "plan_id": end_capital_plan.id,
                "error": str(exc),
            }
    else:
        raw.pop("capital_allocation_gate_preview", None)

    try:
        baseline_meta = load_baseline_metadata(paths.baseline_validation_path)
        if baseline_meta and str(baseline_meta.get("status") or "") == "active":
            baseline_snapshot = baseline_value_snapshot(
                events_path=paths.audit_log_path,
                metadata=baseline_meta,
                positions=end_pos,
                marks=baseline_marks,
                at_utc=max(now_utc.astimezone(timezone.utc), datetime.now(timezone.utc)),
                usd_cad_rate=raw.get("usd_cad_rate"),
            )
            if baseline_snapshot is not None:
                append_baseline_value(paths.baseline_value_path, baseline_snapshot)
                raw["baseline_value_usd"] = baseline_snapshot.get("baseline_value_usd")
                raw["baseline_value_cad"] = baseline_snapshot.get("baseline_value_cad")
                raw["baseline_value_missing_marks"] = baseline_snapshot.get("missing_mark_count")
    except Exception as exc:  # noqa: BLE001 - measurement must not block trading safety paths
        raw["baseline_value_error"] = str(exc)

    final_config = load_live_config(paths.config_path)
    final_trading_enabled = bool(final_config.trading_enabled) and bool(risk.trading_enabled)
    raw, state_merge_conflicts = merge_and_write_worker_state(
        paths,
        base=base_raw,
        worker=raw,
    )
    if state_merge_conflicts:
        audit.append(
            "control_plane_write_conflict",
            {
                "conflict_count": len(state_merge_conflicts),
                "conflicts": state_merge_conflicts,
                "decision": "Concurrent worker/operator state changes were merged; true leaf conflicts were resolved explicitly.",
            },
            actor="worker",
            cause="control_plane_merge",
        )
    if equity_for_nav > 0:
        upsert_account_nav(paths.account_nav_path, equity=equity_for_nav, at=now_utc)
    if active_dirty and active is not None:
        save_active(picker_paths.active_selection_path, active)
    return {
        "actions": actions,
        "mode": config.mode.value,
        "decisions": decisions,
        "rth_ok": rth_ok,
        "skipped": (
            "unexplained_position_drift" if end_position_drift
            else "open_orders_pending" if end_open_order_ids != set()
            else None
        ),
        "position_drift": end_position_drift or None,
        "cash_usd": raw.get("cash_usd"),
        "cash_native": raw.get("cash_native"),
        "available_funds_usd": raw.get("available_funds_usd"),
        "available_funds_native": raw.get("available_funds_native"),
        "spendable_usd": raw.get("spendable_usd"),
        "spendable_native": raw.get("spendable_native"),
        "trading_budget_usd": raw.get("trading_budget_usd"),
        "invested_usd": raw.get("invested_usd"),
        "available_bot_usd": raw.get("available_bot_usd"),
        "effective_budget_usd": raw.get("effective_budget_usd"),
        "unallocated_profit_usd": raw.get("unallocated_profit_usd"),
        "account_currency": raw.get("account_currency"),
        "usd_cad_rate": raw.get("usd_cad_rate"),
        "fx_rates": raw.get("fx_rates"),
        "fx_rate_at_utc": raw.get("fx_rate_at_utc"),
        "currency_field_semantics": raw.get("currency_field_semantics"),
        "trading_enabled": final_trading_enabled,
        "use_account_cash": config.use_account_cash,
        "book_equity": config.total_cash if config.use_account_cash else None,
        "gross_position_value_usd": raw.get("gross_position_value_usd"),
        "gross_position_value_native": raw.get("gross_position_value_native"),
        "accrued_cash_usd": raw.get("accrued_cash_usd"),
        "accrued_cash_native": raw.get("accrued_cash_native"),
        "broker_equity_native": raw.get("broker_equity_native"),
        "orders_today": int(raw.get("orders_today") or 0),
        "orders_today_by_symbol": {
            str(k): int(v)
            for k, v in (raw.get("orders_today_by_symbol") or {}).items()
            if v is not None
        },
        "daily_order_cap": _daily_order_cap(config),
        "allocation_price_snapshot": dict(allocation_oracle_snapshot_meta),
        "allocation_price_status": (
            "available" if allocation_oracle_available else "unavailable"
        ),
        "allocation_price_error": allocation_oracle_error,
        "allocation_price_data_delay_class": allocation_oracle_snapshot_meta.get("data_delay_class"),
    }


_ALERT_PATHS: LivePaths | None = None


def _set_alert_paths(paths: LivePaths) -> None:
    """Bind this oneshot worker process to its account-scoped alert store."""
    global _ALERT_PATHS
    _ALERT_PATHS = paths


def _safe_notify(kind: str, body: str, flags: dict | None, *, incident_key: str | None = None) -> None:
    try:
        kwargs = {}
        if _ALERT_PATHS is not None:
            kwargs = {
                "cooldown_path": _ALERT_PATHS.alert_cooldown_path,
                "account_id": _ALERT_PATHS.account_id,
            }
        if incident_key is not None:
            kwargs["incident_key"] = incident_key
        notify_live_event(kind, body, flags, **kwargs)
    except Exception as exc:  # noqa: BLE001
        print(f"notify_failed kind={kind} error={exc}")


def _latest_prices_yahoo(
    symbols: list[str],
) -> tuple[dict[str, float], dict[str, str], dict[str, list[float]]]:
    """Yahoo hourly closes (fallback when IBKR bars unavailable)."""
    import yfinance as yf

    prices: dict[str, float] = {}
    bars: dict[str, str] = {}
    closes: dict[str, list[float]] = {}
    now_iso = datetime.now(timezone.utc).isoformat()
    for symbol in symbols:
        ticker = yf.Ticker(symbol)
        hist = ticker.history(period="5d", interval="1h")
        if hist is None or hist.empty:
            hist = ticker.history(period="5d", interval="1d")
        if hist is None or hist.empty:
            print(f"price_missing symbol={symbol}", file=sys.stderr)
            continue
        series = [float(x) for x in hist["Close"].tolist()]
        closes[symbol] = series
        last = hist.iloc[-1]
        prices[symbol] = float(last["Close"])
        idx = hist.index[-1]
        bars[symbol] = idx.isoformat() if hasattr(idx, "isoformat") else f"{symbol}:{now_iso}"
    return prices, bars, closes


def _unpack_hourly_book(
    result: object,
) -> tuple[dict[str, float], dict[str, str], dict[str, list[float]]]:
    """Accept 2-tuple (legacy) or 3-tuple (prices, bars, closes) from brokers."""
    if not isinstance(result, tuple):
        return {}, {}, {}
    if len(result) >= 3:
        prices, bars, closes = result[0], result[1], result[2]
        return dict(prices or {}), dict(bars or {}), dict(closes or {})
    if len(result) == 2:
        prices, bars = result
        return dict(prices or {}), dict(bars or {}), {}
    return {}, {}, {}


def _latest_price_details(
    symbols: list[str],
    broker_inner=None,
    *,
    allow_yahoo_fallback: bool = False,
    enforce_hourly_freshness: bool = False,
    mode_value: str | None = None,
    now_utc: datetime | None = None,
) -> tuple[dict[str, float], dict[str, str], dict[str, list[float]], str, dict[str, dict]]:
    """Hourly strategy oracle plus per-symbol completion provenance."""
    if not symbols:
        return {}, {}, {}, "no_symbols", {}
    if broker_inner is not None and (
        hasattr(broker_inner, "latest_hourly_close_details") or hasattr(broker_inner, "latest_hourly_closes")
    ):
        try:
            if hasattr(broker_inner, "latest_hourly_close_details"):
                result = broker_inner.latest_hourly_close_details(list(symbols), use_rth=True)
                prices = dict(result[0] or {}) if len(result) >= 1 else {}
                bars = dict(result[1] or {}) if len(result) >= 2 else {}
                closes = dict(result[2] or {}) if len(result) >= 3 else {}
                meta = dict(result[3] or {}) if len(result) >= 4 else {}
            else:
                prices, bars, closes = _unpack_hourly_book(
                    broker_inner.latest_hourly_closes(list(symbols), use_rth=True)
                )
                meta = {}
            if prices and enforce_hourly_freshness:
                evaluated_meta, stale_symbols, freshness_summary = evaluate_hourly_decision_freshness(
                    list(symbols),
                    meta,
                    now_utc=now_utc or datetime.now(timezone.utc),
                    mode_value=mode_value,
                )
                meta = evaluated_meta
                meta[HOURLY_FRESHNESS_SUMMARY_KEY] = freshness_summary
                if stale_symbols:
                    print(
                        "price_source=ibkr_stale_hourly; refusing stale decision bars "
                        + ",".join(stale_symbols),
                        file=sys.stderr,
                    )
                    return {}, {}, closes, "ibkr_stale_hourly", meta
            if prices:
                print(f"price_source=ibkr_rth_hourly n={len(prices)} closes={len(closes)}")
                return prices, bars, closes, "ibkr_rth_hourly", meta
            print("price_source=ibkr_empty; refusing yahoo on live path", file=sys.stderr)
            if not allow_yahoo_fallback:
                return {}, {}, closes, "ibkr_unavailable", meta
        except Exception as exc:  # noqa: BLE001
            print(
                f"price_source=ibkr_error ({exc}); refusing yahoo on live path",
                file=sys.stderr,
            )
            if not allow_yahoo_fallback:
                return {}, {}, {}, "ibkr_unavailable", {}
    if not allow_yahoo_fallback:
        print("price_source=unavailable; no yahoo fallback", file=sys.stderr)
        return {}, {}, {}, "ibkr_unavailable", {}
    prices, bars, closes = _latest_prices_yahoo(list(symbols))
    if prices:
        print(f"price_source=yahoo_fallback n={len(prices)} closes={len(closes)}")
    return prices, bars, closes, "yahoo_fallback", {}


def _latest_prices(
    symbols: list[str],
    broker_inner=None,
    *,
    allow_yahoo_fallback: bool = False,
) -> tuple[dict[str, float], dict[str, str], dict[str, list[float]], str]:
    """IBKR RTH hourly TRADES primary.

    Yahoo is fail-closed off for live IBKR cycles (wrong SMA/signals → real orders).
    Memory/paper brokers may pass ``allow_yahoo_fallback=True``.
    Also returns completed regular-hours hourly closes for seeded entry decisions.
    """
    if not symbols:
        return {}, {}, {}, "no_symbols"
    if broker_inner is not None and hasattr(broker_inner, "latest_hourly_closes"):
        try:
            prices, bars, closes = _unpack_hourly_book(
                broker_inner.latest_hourly_closes(list(symbols), use_rth=True)
            )
            if prices:
                print(f"price_source=ibkr_rth_hourly n={len(prices)} closes={len(closes)}")
                return prices, bars, closes, "ibkr_rth_hourly"
            print("price_source=ibkr_empty; refusing yahoo on live path", file=sys.stderr)
            if not allow_yahoo_fallback:
                return {}, {}, closes, "ibkr_unavailable"
        except Exception as exc:  # noqa: BLE001
            print(
                f"price_source=ibkr_error ({exc}); refusing yahoo on live path",
                file=sys.stderr,
            )
            if not allow_yahoo_fallback:
                return {}, {}, {}, "ibkr_unavailable"
    if not allow_yahoo_fallback:
        print("price_source=unavailable; no yahoo fallback", file=sys.stderr)
        return {}, {}, {}, "ibkr_unavailable"
    prices, bars, closes = _latest_prices_yahoo(list(symbols))
    if prices:
        print(f"price_source=yahoo_fallback n={len(prices)} closes={len(closes)}")
    return prices, bars, closes, "yahoo_fallback"


def _early_rth_hourly_warmup(now_utc: datetime, *, minutes: float = 75.0) -> bool:
    """True while the first completed current-session hourly bar is not due yet.

    Paper IBKR often only has delayed data. Even with real-time data, the first
    regular-session hourly bar cannot complete immediately after the 09:30 open.
    Treating this predictable warmup as a broker outage creates false recovery
    cycles; after the warmup window, missing prices again fail closed.
    """
    if not is_us_equity_rth(now_utc):
        return False
    local = now_utc.astimezone(ZoneInfo("America/New_York"))
    open_at = local.replace(hour=9, minute=30, second=0, microsecond=0)
    elapsed = (local - open_at).total_seconds() / 60.0
    return 0.0 <= elapsed < float(minutes)


def _integrity_failure_kind(exc: Exception) -> str:
    return str(getattr(exc, "kind", "config"))


def _integrity_failure_path(paths: LivePaths, exc: Exception) -> Path:
    value = getattr(exc, "path", None)
    if value is not None:
        return Path(value)
    kind = _integrity_failure_kind(exc)
    if kind == "state":
        return paths.state_path
    if kind == "risk":
        return paths.risk_path
    return paths.config_path


def _fail_closed_integrity(paths: LivePaths, exc: Exception, *, mode_value: str) -> int:
    """Record corruption as an operator-visible fail-closed incident."""
    now = datetime.now(timezone.utc)
    kind = _integrity_failure_kind(exc)
    path = _integrity_failure_path(paths, exc)
    reason = str(exc)
    incident = {
        "at_utc": now.isoformat(),
        "kind": kind,
        "path": str(path),
        "backup_path": str(backup_path_for(path)),
        "error": reason,
        "decision": "Trading remains fail-closed until the corrupt file is repaired or deliberately restored.",
    }
    try:
        write_json_atomic(paths.integrity_incident_path, incident, backup=True)
    except Exception as write_exc:  # noqa: BLE001 - continue best-effort reporting
        print(f"integrity_incident_write_failed: {write_exc}", file=sys.stderr)
    try:
        AuditLog(paths.audit_log_path).append(
            "state_integrity_failure",
            incident,
            actor="worker",
            cause="corrupt_control_plane_file",
        )
    except Exception as audit_exc:  # noqa: BLE001
        print(f"integrity_audit_write_failed: {audit_exc}", file=sys.stderr)
    try:
        from app.live.outage import mark_outage
        mark_outage(paths, reason=f"Safety-critical {kind} file is corrupt: {reason}", now=now)
    except Exception as outage_exc:  # noqa: BLE001
        print(f"integrity_outage_write_failed: {outage_exc}", file=sys.stderr)
    _safe_notify(
        "risk_alert",
        "\n".join(
            [
                "Trading paused because a safety-critical state file is corrupt",
                "",
                "What happened",
                f"  File: {path}",
                f"  Error: {reason}",
                "",
                "What to do",
                "  Do not delete state blindly. Inspect the file and its .bak sibling, repair or deliberately restore it,",
                "  then remove integrity_incident.json/outage.json only after reviewing positions and orders.",
            ]
        ),
        None,
        incident_key=f"state-integrity-{kind}",
    )
    try:
        _write_last_cycle(
            paths,
            {
                "ok": False,
                "error": "state_integrity_failure",
                "reason": reason,
                "integrity": incident,
                "at_utc": now.isoformat(),
                "mode": mode_value,
            },
        )
    except Exception as cycle_exc:  # noqa: BLE001
        print(f"integrity_last_cycle_write_failed: {cycle_exc}", file=sys.stderr)
    print(f"state_integrity_failure: {reason}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one live-variant cycle")
    parser.add_argument("--mode", required=True, choices=[m.value for m in TradingMode if m != TradingMode.sim])
    parser.add_argument("--broker", default="memory", choices=["memory", "ibkr"])
    parser.add_argument("--account-id", help="IBKR account ID to run; required when a registry is configured")
    args = parser.parse_args(argv)
    mode = parse_mode(args.mode)
    if mode is TradingMode.live and os.environ.get("LIVE_TRADING_CONFIRM") != "YES":
        print("Refusing live mode without LIVE_TRADING_CONFIRM=YES", file=sys.stderr)
        raise SystemExit(1)
    if mode is TradingMode.live_dry_run:
        print("DRY RUN — NO ORDERS SENT")
    from app.deployment import prepare_deployment_root
    try:
        broker_deployment = prepare_deployment_root(ROOT, mode.value)
    except (RuntimeError, ValueError) as exc:
        print(f"Refusing deployment configuration: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    from app.accounts import AccountRegistry

    configured_accounts = AccountRegistry(LivePaths().state_dir.parent / "bot_accounts.json").load()
    if mode is TradingMode.live and not configured_accounts:
        raise SystemExit("Live trading requires an explicitly added bot account in its clean state root")
    account_id = args.account_id
    if configured_accounts:
        if account_id is None and len(configured_accounts) == 1:
            account_id = next(iter(configured_accounts))
        if account_id not in configured_accounts:
            raise SystemExit("Choose a configured IBKR account with --account-id")
        if configured_accounts[account_id].setup_status != "ready":
            raise SystemExit("This IBKR account is inactive; finish account setup before running it")
    paths = LivePaths(account_id=account_id)
    _set_alert_paths(paths)
    bootstrap_live_state(paths.state_dir)
    audit = AuditLog(paths.audit_log_path)
    try:
        validate_critical_json_files(paths)
        config = load_live_config(paths.config_path)
    except (StateIntegrityError, OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, KeyError) as exc:
        return _fail_closed_integrity(paths, exc, mode_value=mode.value)
    config = update_live_config(
        paths.config_path,
        lambda current: setattr(current, "mode", mode),
    )
    _quarantine_interrupted_capital_plan(
        paths,
        audit,
        config.alerts,
        datetime.now(timezone.utc),
    )
    if explicit_trading_budget_required(config) and config.trading_budget_usd is None:
        message = "missing explicit trading_budget_usd; refusing broker-order worker startup"
        print(message, file=sys.stderr)
        _write_last_cycle(
            paths,
            {
                "ok": False,
                "error": "missing_trading_budget",
                "reason": message,
                "at_utc": datetime.now(timezone.utc).isoformat(),
                "mode": config.mode.value,
            },
        )
        return 1
    ibkr_connection_public = None
    if args.broker == "ibkr":
        from app.broker.connection_policy import (
            ConnectionPolicyError,
            connection_attestation,
            expected_api_port,
        )
        from app.broker.ibkr import IbkrBroker

        host = os.environ.get("IB_HOST", "127.0.0.1")
        try:
            port = int(os.environ.get("IB_PORT", str(expected_api_port(broker_deployment))))
        except ValueError:
            message = "invalid IB_PORT; refusing broker-order worker startup"
            print(message, file=sys.stderr)
            _write_ibkr_connection_attestation(
                paths,
                connection_attestation(
                    deployment=broker_deployment,
                    host=host,
                    port=None,
                    account_id=account_id,
                    errors=["invalid_ib_port"],
                ),
            )
            _write_last_cycle(
                paths,
                {
                    "ok": False,
                    "error": "ibkr_connection_policy_failed",
                    "reason": "invalid_ib_port",
                    "at_utc": datetime.now(timezone.utc).isoformat(),
                    "mode": config.mode.value,
                },
            )
            return 1
        try:
            inner = IbkrBroker(
                dry_run=mode is TradingMode.live_dry_run,
                host=host,
                port=port,
                account_id=account_id,
                required_deployment=broker_deployment,
            )
            clear_alert_cooldown(
                "disconnect",
                paths.alert_cooldown_path,
                account_id=account_id,
            )
        except ConnectionPolicyError as exc:
            message = (
                "IBKR connection failed deployment identity validation: "
                + ";".join(exc.errors)
            )
            print(message, file=sys.stderr)
            _write_ibkr_connection_attestation(
                paths, {**exc.attestation, "mode": config.mode.value}
            )
            _write_last_cycle(
                paths,
                {
                    "ok": False,
                    "error": "ibkr_connection_policy_failed",
                    "reason": ";".join(exc.errors),
                    "at_utc": datetime.now(timezone.utc).isoformat(),
                    "mode": config.mode.value,
                },
            )
            return 1
        except Exception as exc:  # noqa: BLE001
            print(f"ibkr_connect_failed: {exc}", file=sys.stderr)
            from app.live.outage import mark_outage
            mark_outage(paths, reason=f"IBKR connection failed: {type(exc).__name__}: {exc}")
            _safe_notify(
                "disconnect",
                "\n".join(
                    [
                        "IBKR Gateway connection failed",
                        "",
                        "What this means",
                        "  The live worker could not log in to IBKR this cycle.",
                        "  No orders will be placed until the connection recovers.",
                        "  Repeat disconnect emails are suppressed for ~6 hours.",
                        "",
                        "Details",
                        f"  Port:  {port}",
                        f"  Error: {exc}",
                        "",
                        "If AutoRestart failed",
                        "  1. Update paper login: ~/set_ib_paper_login.sh",
                        "  2. Restart gateway: systemctl restart ibgateway.service",
                    ]
                ),
                config.alerts,
            )
            _write_last_cycle(
                paths,
                {
                    "ok": False,
                    "error": f"ibkr_connect_failed: {exc}",
                    "at_utc": datetime.now(timezone.utc).isoformat(),
                    "at_eastern": datetime.now(ZoneInfo("America/Toronto")).strftime(
                        "%Y-%m-%d %I:%M:%S %p %Z"
                    ),
                    "mode": config.mode.value,
                },
            )
            return 1
        attestation = getattr(inner, "connection_attestation", None)
        if isinstance(attestation, dict):
            attestation = {**attestation, "mode": config.mode.value}
            _write_ibkr_connection_attestation(paths, attestation)
            ibkr_connection_public = {
                key: attestation.get(key)
                for key in (
                    "ok", "deployment", "mode", "host", "port", "expected_port",
                    "account_id", "account_id_family", "managed_account_count",
                    "account_type", "paper_flag_source",
                )
            }
    else:
        inner = InMemoryBroker(cash_usd=config.total_cash)
    broker = BrokerGateway(inner, mode, account_id=account_id)
    risk = RiskController(paths.risk_path)
    now = datetime.now(timezone.utc)
    # Live IBKR: fail closed without Yahoo. Memory broker may use Yahoo for local soak.
    allow_yahoo = str(args.broker).lower() == "memory"
    prices, bars, closes, price_source, price_meta_by_symbol = _latest_price_details(
        list(config.symbols),
        broker_inner=inner,
        allow_yahoo_fallback=allow_yahoo,
        enforce_hourly_freshness=str(args.broker).lower() == "ibkr",
        mode_value=config.mode.value,
        now_utc=now,
    )
    hourly_price_freshness = price_meta_by_symbol.get(HOURLY_FRESHNESS_SUMMARY_KEY)
    if not prices:
        allocation_only = False
        if is_us_equity_rth(now):
            plan = load_capital_plan(paths.capital_plan_path)
            allocation_only = bool(plan and plan.status in {PENDING, PARTIAL})
        if not allocation_only and str(args.broker).lower() == "ibkr" and _early_rth_hourly_warmup(now):
            print("No completed hourly decision prices yet; early-session warmup", file=sys.stderr)
            _write_last_cycle(
                paths,
                {
                    "ok": True,
                    "error": None,
                    "skipped": "early_rth_hourly_warmup",
                    "at_utc": now.isoformat(),
                    "at_eastern": datetime.now(ZoneInfo("America/Toronto")).strftime(
                        "%Y-%m-%d %I:%M:%S %p %Z"
                    ),
                    "mode": config.mode.value,
                    "price_source": price_source,
                    "hourly_price_freshness": hourly_price_freshness,
                },
            )
            return 0
        if not allocation_only:
            print("No prices available; skipping cycle", file=sys.stderr)
            from app.live.outage import mark_outage
            mark_outage(paths, reason=f"Market prices unavailable ({price_source})", now=now)
            expected_non_rth = not is_us_equity_rth(now)
            cycle_payload = {
                "ok": expected_non_rth,
                "error": None if expected_non_rth else "no_prices",
                "at_utc": now.isoformat(),
                "at_eastern": datetime.now(ZoneInfo("America/Toronto")).strftime(
                    "%Y-%m-%d %I:%M:%S %p %Z"
                ),
                "mode": config.mode.value,
                "price_source": price_source,
                "hourly_price_freshness": hourly_price_freshness,
            }
            if expected_non_rth:
                cycle_payload["skipped"] = "expected_non_rth_data_unavailable"
            _write_last_cycle(paths, cycle_payload)
            return 0 if expected_non_rth else 1
        price_source = f"{price_source}_allocation_only"
        print(
            "No completed hourly decision prices yet; running allocation-only cycle",
            file=sys.stderr,
        )
    if paths.outage_path.exists():
        from app.live.outage import recover_from_outage
        recovery = recover_from_outage(paths, broker, audit=audit)
        if not recovery.get("recovered"):
            _write_last_cycle(paths, {
                "ok": False, "error": "outage_recovery_pending",
                "reason": recovery.get("reason"), "at_utc": now.isoformat(),
                "mode": config.mode.value, "price_source": price_source,
            })
            return 1
    try:
        result = run_account(
            account_id or "legacy-single-account",
            lambda: run_live_once(
                paths,
                broker,
                risk,
                audit,
                now,
                prices,
                bars,
                closes_by_symbol=closes,
                price_meta_by_symbol=price_meta_by_symbol,
            ),
        )
        if not result.ok:
            raise RuntimeError(result.error or "account run failed")
        summary = result.value
        print(summary)
        _write_last_cycle(
            paths,
            {
                "ok": True,
                "at_utc": now.isoformat(),
                "at_eastern": datetime.now(ZoneInfo("America/Toronto")).strftime(
                    "%Y-%m-%d %I:%M:%S %p %Z"
                ),
                "mode": summary.get("mode", config.mode.value),
                "price_source": price_source,
                "hourly_price_freshness": hourly_price_freshness,
                "rth_ok": summary.get("rth_ok"),
                "cash_usd": summary.get("cash_usd"),
                "cash_native": summary.get("cash_native"),
                "available_funds_usd": summary.get("available_funds_usd"),
                "available_funds_native": summary.get("available_funds_native"),
                "spendable_usd": summary.get("spendable_usd"),
                "spendable_native": summary.get("spendable_native"),
                "trading_budget_usd": summary.get("trading_budget_usd"),
                "invested_usd": summary.get("invested_usd"),
                "account_currency": summary.get("account_currency"),
                "usd_cad_rate": summary.get("usd_cad_rate"),
                "fx_rates": summary.get("fx_rates"),
                "fx_rate_at_utc": summary.get("fx_rate_at_utc"),
                "currency_field_semantics": summary.get("currency_field_semantics"),
                "actions": summary.get("actions", []),
                "decisions": summary.get("decisions", []),
                "skipped": summary.get("skipped"),
                "position_drift": summary.get("position_drift"),
                "trading_enabled": summary.get("trading_enabled"),
                "use_account_cash": summary.get("use_account_cash"),
                "book_equity": summary.get("book_equity"),
                "gross_position_value_usd": summary.get("gross_position_value_usd"),
                "gross_position_value_native": summary.get("gross_position_value_native"),
                "accrued_cash_usd": summary.get("accrued_cash_usd"),
                "accrued_cash_native": summary.get("accrued_cash_native"),
                "broker_equity_native": summary.get("broker_equity_native"),
                "orders_today": summary.get("orders_today"),
                "orders_today_by_symbol": summary.get("orders_today_by_symbol"),
                "daily_order_cap": summary.get("daily_order_cap"),
                "allocation_price_snapshot": summary.get("allocation_price_snapshot"),
                "allocation_price_status": summary.get("allocation_price_status"),
                "allocation_price_error": summary.get("allocation_price_error"),
                "allocation_price_data_delay_class": summary.get("allocation_price_data_delay_class"),
                "ibkr_connection": ibkr_connection_public,
            },
        )
    except Exception as exc:  # noqa: BLE001 - hold account in outage recovery until next healthy cycle
        from app.live.outage import mark_outage
        mark_outage(paths, reason=f"Worker cycle failed: {type(exc).__name__}: {exc}", now=now)
        _write_last_cycle(paths, {
            "ok": False, "error": f"worker_cycle_failed: {type(exc).__name__}: {exc}",
            "at_utc": now.isoformat(), "mode": config.mode.value, "price_source": price_source,
        })
        print(f"worker_cycle_failed: {exc}", file=sys.stderr)
        return 1
    finally:
        ib = getattr(inner, "ib", None)
        if ib is not None and getattr(ib, "isConnected", lambda: False)():
            ib.disconnect()
    return 0


def _write_ibkr_connection_attestation(paths: LivePaths, payload: dict) -> None:
    from app.accounts import atomic_json_write

    atomic_json_write(paths.ibkr_connection_attestation_path, payload)


def _write_last_cycle(paths: LivePaths, payload: dict) -> None:
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(paths.last_cycle_path, payload)


if __name__ == "__main__":
    raise SystemExit(main())
