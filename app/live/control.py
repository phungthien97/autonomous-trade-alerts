"""Dashboard controls that only touch state_live files. No secrets."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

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
from app.live.config import load_live_config, save_live_config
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
    plan_budget_usd,
    save_capital_plan,
    schedule_capital_plan,
)
from app.live.session import is_us_equity_rth, next_rth_open
from app.paths import LivePaths, PickerPaths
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
    paths.state_path.parent.mkdir(parents=True, exist_ok=True)
    temp = paths.state_path.with_suffix(paths.state_path.suffix + ".tmp")
    temp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    for attempt in range(5):
        try:
            temp.replace(paths.state_path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05)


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
        notify_live_event("risk_alert", body, alerts)
    except Exception as exc:  # noqa: BLE001
        print(f"notify risk_alert failed: {exc}")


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
) -> int:
    count = record_order_submission(state, symbol, status, now)
    if str(status) in COUNTED_ORDER_STATUSES:
        _write_state(paths, state)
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
    config = load_live_config(chosen.config_path)
    previous = int(config.daily_order_cap)
    config.daily_order_cap = value
    save_live_config(chosen.config_path, config)
    if previous != value:
        AuditLog(chosen.audit_log_path).append("setting_change", {
            "setting": "daily_order_cap", "previous": previous, "current": value,
            "decision": "Daily order limit changed", "reason": "User changed the account control.",
        })
    return value


def set_trading_budget_usd(
    paths: LivePaths | None = None,
    budget_usd: float = 0.0,
    *,
    state: dict[str, Any] | None = None,
) -> float:
    """Persist trading budget (USD wallet). Does not place orders."""
    chosen = _paths(paths)
    chosen.state_dir.mkdir(parents=True, exist_ok=True)
    value = float(budget_usd)
    if value < 0 or value > TRADING_BUDGET_USD_MAX:
        raise ValueError(f"trading_budget_usd must be between 0 and {TRADING_BUDGET_USD_MAX:,.0f}")
    if not chosen.config_path.exists():
        raise FileNotFoundError(f"missing live config: {chosen.config_path}")
    config = load_live_config(chosen.config_path)
    previous = config.trading_budget_usd
    config.trading_budget_usd = value
    save_live_config(chosen.config_path, config)
    if previous is None or float(previous) != value:
        AuditLog(chosen.audit_log_path).append("budget_change", {
            "previous_usd": previous, "current_usd": value,
            "decision": "Trading budget changed", "reason": "User changed the account budget.",
        })
    # Echo onto state for dashboard without waiting for a worker cycle.
    if state is not None or chosen.state_path.exists():
        raw = _state_for_update(chosen, state)
        raw["trading_budget_usd"] = value
        _write_state(chosen, raw)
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
    )
    return {"id": plan.id, "status": plan.status, "note": plan.note}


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
    picker_paths = PickerPaths(project_root=chosen.project_root)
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


def _broker_prices_with_sources(
    broker: Any,
    symbols: Sequence[str] | None = None,
) -> tuple[dict[str, float], dict[str, str]]:
    """Best-effort USD last prices, plus the source used for each price."""
    prices: dict[str, float] = {}
    sources: dict[str, str] = {}
    price_book = getattr(broker, "last_prices", None) or {}
    for sym, px in price_book.items():
        try:
            prices[str(sym).upper()] = float(px)
            sources[str(sym).upper()] = "broker_price_book"
        except (TypeError, ValueError):
            continue
    ib = getattr(broker, "ib", None)
    if ib is not None and hasattr(ib, "portfolio"):
        for p in ib.portfolio():
            sym = getattr(getattr(p, "contract", None), "symbol", None)
            if not sym:
                continue
            try:
                px = float(getattr(p, "marketPrice", 0) or 0)
            except (TypeError, ValueError):
                px = 0.0
            key = str(sym).upper()
            if px > 0 and key not in prices:
                prices[key] = px
                sources[key] = "broker_portfolio_mark"
    if symbols and hasattr(broker, "latest_hourly_closes"):
        try:
            px_map, _bars, _closes = broker.latest_hourly_closes(
                [str(s) for s in symbols], use_rth=True
            )
            for sym, px in (px_map or {}).items():
                try:
                    val = float(px)
                except (TypeError, ValueError):
                    continue
                key = str(sym).upper()
                if val > 0 and key not in prices:
                    prices[key] = val
                    sources[key] = "hourly_close"
        except Exception:  # noqa: BLE001
            pass
    return prices, sources


def _broker_prices(broker: Any, symbols: Sequence[str] | None = None) -> dict[str, float]:
    """Best-effort USD last prices from broker book + portfolio."""
    return _broker_prices_with_sources(broker, symbols)[0]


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
    now: datetime | None = None,
    persist: bool = True,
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
            "fresh_start": not (existing_value > 0 and same_episode),
            "persisted_trough": existing_value if existing_value > 0 and same_episode else None,
            "would_ratchet": bool(existing_value > 0 and same_episode and px < existing_value),
        }

    if persist:
        _write_state(paths, raw)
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
        now=now,
        persist=False,
    )


def _exit_only_symbols(paths: LivePaths) -> set[str]:
    """Symbols currently marked exit_only in active_selection (rotate leftovers)."""
    picker_paths = PickerPaths(project_root=paths.project_root)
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


def _order_row(o: Any) -> dict[str, Any]:
    return {
        "symbol": o.symbol,
        "side": o.side,
        "shares": o.shares,
        "price": o.price,
        "notional": round(float(o.notional), 2),
        "target_usd": round(float(o.target_usd), 2),
        "current_usd": round(float(o.current_usd), 2),
    }


def _skip_row(s: Any) -> dict[str, Any]:
    return {
        "symbol": s.symbol,
        "reason": s.reason,
        "target_usd": round(float(s.target_usd), 2),
        "current_usd": round(float(s.current_usd), 2),
        "price": None if s.price is None else round(float(s.price), 4),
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
) -> dict[str, Any]:
    """Dry-run equal-sleeve rebalance (no orders)."""
    plan = plan_rebalance_to_equal(
        symbols,
        positions,
        prices,
        budget_usd=float(budget_usd),
        spendable_usd=float(spendable_usd),
        bounce_ok=bounce_ok,
        gate_reasons=gate_reasons,
        exit_only_invested_usd=float(exit_only_invested_usd),
    )
    return _rebalance_summary(plan, dry_run=True, budget_usd=float(budget_usd))


def preview_rebalance_from_broker(
    broker: Any,
    *,
    symbols: Sequence[str],
    budget_usd: float,
    spendable_usd: float | None = None,
    fallback_prices: Mapping[str, float] | None = None,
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
    prices, price_sources = _broker_prices_with_sources(broker, price_syms)
    for sym, px in (fallback_prices or {}).items():
        key = str(sym).upper()
        try:
            val = float(px)
        except (TypeError, ValueError):
            continue
        if key not in prices and val > 0:
            prices[key] = val
            price_sources[key] = "fallback_price"
    bounce_ok, gate_reasons, _details = preview_allocation_gate(
        chosen,
        syms,
        prices,
        positions,
        broker=broker,
        price_sources=price_sources,
    )
    if spendable_usd is None:
        snap = broker.get_account_snapshot()
        spendable = float(getattr(snap, "spendable_usd", 0.0) or 0.0)
    else:
        spendable = float(spendable_usd)
    exit_only_inv = _exit_only_invested_usd(chosen, positions, prices)
    summary = preview_rebalance_to_equal(
        symbols=syms,
        positions=positions,
        prices=prices,
        budget_usd=float(budget_usd),
        spendable_usd=spendable,
        bounce_ok=bounce_ok,
        gate_reasons=gate_reasons,
        exit_only_invested_usd=exit_only_inv,
    )
    counter_state = _state_for_update(chosen)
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


def _require_rth(now: datetime | None = None) -> None:
    ts = now or datetime.now(timezone.utc)
    if is_us_equity_rth(ts):
        return
    nxt = next_rth_open(ts)
    raise RuntimeError(
        f"Not US regular hours — rebalance refused. Next RTH open ≈ {nxt.isoformat()}"
    )


def _pause_live_worker(*, dry_run: bool) -> None:
    from app.live.paper_reset import systemctl

    systemctl(["stop", "live-worker.timer"], dry_run=dry_run)
    systemctl(["stop", "live-worker.service"], dry_run=dry_run)


def _resume_live_worker(*, dry_run: bool) -> None:
    from app.live.paper_reset import systemctl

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

    _write_state(paths, raw)

    picker_paths = PickerPaths(project_root=paths.project_root)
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
    sell_targets: Mapping[str, float] | None = None,
    state: dict[str, Any] | None = None,
    entry_closes: Mapping[str, Sequence[float]] | None = None,
    allocation_id: str | None = None,
) -> dict[str, Any]:
    """Equal-sleeve rebalance: SELL overweight, BUY underweight after a bounce.

    Stops live-worker for the duration when ``pause_worker`` and not dry_run.
    """
    chosen = _paths(paths)
    _require_trading_enabled(chosen)
    if not dry_run:
        _require_rth(now)

    syms = [str(s).upper() for s in symbols if str(s).strip()]
    if not syms:
        raise ValueError("no symbols to rebalance")

    worker_paused = False
    if pause_worker and not dry_run:
        _pause_live_worker(dry_run=False)
        worker_paused = True

    try:
        counter_state = _state_for_update(chosen, state)
        reset_order_counters_if_new_day(counter_state, now)
        order_cap = _configured_daily_order_cap(chosen)
        cap_skips: list[RebalanceSkip] = []
        set_trading_budget_usd(chosen, float(budget_usd), state=counter_state)
        positions = {
            str(k).upper(): float(v) for k, v in (broker.get_positions() or {}).items()
        }
        exit_syms = _exit_only_symbols(chosen)
        price_syms = list(dict.fromkeys([*syms, *sorted(exit_syms)]))
        prices, price_sources = _broker_prices_with_sources(broker, price_syms)
        # State last_price fallback.
        if state is not None or chosen.state_path.exists():
            for sym, row in (counter_state.get("assets") or {}).items():
                key = str(sym).upper()
                if key in prices:
                    continue
                try:
                    px = float(row.get("last_price"))
                except (TypeError, ValueError):
                    continue
                if px > 0:
                    prices[key] = px
                    price_sources[key] = "state_last_price"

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
            now=now,
        )
        snap = broker.get_account_snapshot()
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
        )
        if sell_targets is not None:
            fixed_sells = []
            from math import floor
            for sym, target_shares in sell_targets.items():
                key = str(sym).upper()
                px = float(prices.get(key) or 0.0)
                held = max(0.0, float(positions.get(key, 0.0) or 0.0))
                qty = min(float(floor(held)), float(floor(max(0.0, held - float(target_shares)))))
                if px > 0 and qty >= 1:
                    fixed_sells.append(RebalanceOrder(key, "SELL", qty, px, qty * px,
                                                      float(plan.target_per_sleeve), held * px))
            plan = RebalancePlanResult(
                orders=fixed_sells + plan.buys,
                skipped=plan.skipped,
                target_per_sleeve=plan.target_per_sleeve,
                n_symbols=plan.n_symbols,
                deployable_budget_usd=plan.deployable_budget_usd,
                exit_only_invested_usd=plan.exit_only_invested_usd,
            )
        summary = _rebalance_summary(plan, dry_run=dry_run, budget_usd=float(budget_usd))
        if dry_run:
            summary = _apply_order_cap_preview(summary, counter_state, order_cap)
        summary["gate_details"] = gate_details
        if dry_run or not plan.orders:
            return summary

        ib = getattr(broker, "ib", None)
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
            result = broker.place_market_order(o.symbol, "SELL", o.shares)
            submitted_sells.append(o)
            _record_counted_control_order(
                chosen,
                counter_state,
                symbol=o.symbol,
                status=str(getattr(result, "status", "")),
                order_cap=order_cap,
                now=now,
            )
            record_broker_order(AuditLog(chosen.audit_log_path), result, symbol=o.symbol,
                                side="SELL", quantity=o.shares, expected_price=o.price,
                                reason="User rebalance", sleeve="Base",
                                estimated_fees=estimate_equity_order_fees("SELL", o.shares, o.price,
                                    default_ibkr_us_stock_schedule())["total"])
            print(
                f"rebalance: SELL {o.symbol} x {o.shares} -> {getattr(result, 'status', result)}"
            )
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
        )
        bought_syms: list[str] = []
        submitted_buys: list[RebalanceOrder] = []
        buy_fill_state: dict[str, dict[str, Any]] = {}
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
            result = broker.place_market_order(o.symbol, "BUY", o.shares)
            submitted_buys.append(o)
            _record_counted_control_order(
                chosen,
                counter_state,
                symbol=o.symbol,
                status=str(getattr(result, "status", "")),
                order_cap=order_cap,
                now=now,
            )
            record_broker_order(AuditLog(chosen.audit_log_path), result, symbol=o.symbol,
                                side="BUY", quantity=o.shares, expected_price=o.price,
                                reason="User rebalance", sleeve="Base",
                                estimated_fees=estimate_equity_order_fees("BUY", o.shares, o.price,
                                    default_ibkr_us_stock_schedule())["total"])
            print(
                f"rebalance: BUY {o.symbol} x {o.shares} -> {getattr(result, 'status', result)}"
            )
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
        )
        out = _rebalance_summary(
            final_plan, dry_run=False, budget_usd=float(budget_usd), executed=True
        )
        out["gate_details"] = gate_details
        if sell_targets is None:
            out["sell_targets"] = {
                o.symbol: max(0.0, float(positions.get(o.symbol, 0.0) or 0.0) - float(o.shares))
                for o in submitted_sells
            }
        else:
            out["sell_targets"] = {str(k).upper(): float(v) for k, v in sell_targets.items()}
        return out
    finally:
        if worker_paused:
            try:
                _resume_live_worker(dry_run=False)
            except Exception as exc:  # noqa: BLE001
                print(f"rebalance: failed to restart live-worker.timer: {exc}")


def execute_scheduled_allocation(
    broker: Any,
    *,
    paths: LivePaths | None = None,
    now: datetime | None = None,
    state: dict[str, Any] | None = None,
    entry_closes: Mapping[str, Sequence[float]] | None = None,
) -> dict[str, Any] | None:
    """Execute one queued allocation request from inside the live worker.

    This intentionally plans from fresh broker state.  It is called by the
    worker itself, so it must not stop/restart the worker timer.
    """
    chosen = _paths(paths)
    plan = load_capital_plan(chosen.capital_plan_path)
    if plan is None or plan.status not in {"scheduled", PARTIAL}:
        return None
    plan.status = RUNNING
    plan.note = None
    save_capital_plan(chosen.capital_plan_path, plan)
    try:
        snapshot = broker.get_account_snapshot()
        if plan.budget_usd is None:
            plan.budget_usd = plan_budget_usd(
                plan,
                fx_rates=getattr(snapshot, "fx_rates", None),
                account_currency=str(getattr(snapshot, "account_currency", "USD")),
            )
        budget_usd = float(plan.budget_usd)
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
        if budget_usd <= 1e-9:
            # Equalizing active sleeves alone would leave a retired
            # ``exit_only`` sleeve behind. A zero allocation is the explicit
            # full-exit request for the bot book, never for unrelated IBKR
            # holdings.
            set_trading_budget_usd(chosen, 0.0)
            result = execute_reduce_to_budget(
                broker,
                budget_usd=0.0,
                dry_run=False,
                paths=chosen,
                pause_worker=False,
                now=now,
                state=state,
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
                sell_targets=plan.sell_targets,
                state=state,
                entry_closes=entry_closes,
                allocation_id=plan.id,
            )
        skipped = list(result.get("skipped") or [])
        retryable_reasons = {"bounce_gate", "cash_clamp", "entry_history_pending", "entry_bounce_waiting", "order_cap"}
        retryable = [row for row in skipped if row.get("reason") in retryable_reasons]
        blocking = [row for row in skipped if row.get("reason") not in retryable_reasons | {"zero_quantity"}]
        plan.result = {**result, "budget_usd": budget_usd}
        if plan.symbols is None:
            plan.symbols = list(symbols)
        if plan.sell_targets is None:
            plan.sell_targets = dict(result.get("sell_targets") or {})
        if blocking:
            plan.status = DEFERRED
            plan.note = "Allocation needs review: " + ", ".join(
                f"{row.get('symbol', 'unknown')} ({row.get('reason', 'unknown')})" for row in blocking
            )
        elif retryable:
            plan.status = PARTIAL
            plan.note = "Waiting to complete: " + ", ".join(
                f"{row.get('symbol', 'unknown')} ({row.get('reason', 'waiting')})" for row in retryable
            )
        else:
            plan.status = COMPLETED
            plan.note = "Allocation applied using fresh broker positions and prices."
        save_capital_plan(chosen.capital_plan_path, plan)
        return {"status": plan.status, "budget_usd": budget_usd, "symbols": list(symbols), **result}
    except Exception as exc:
        # Keep it available for a later user review; no hidden retry means no
        # surprise order days after the user scheduled it.
        plan.status = DEFERRED
        plan.note = str(exc)
        save_capital_plan(chosen.capital_plan_path, plan)
        return {"status": DEFERRED, "error": str(exc)}


def execute_reduce_to_budget(
    broker: Any,
    *,
    budget_usd: float,
    dry_run: bool = True,
    paths: LivePaths | None = None,
    pause_worker: bool = True,
    now: datetime | None = None,
    state: dict[str, Any] | None = None,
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
    if pause_worker and not dry_run:
        _pause_live_worker(dry_run=False)
        worker_paused = True

    try:
        counter_state = _state_for_update(chosen, state)
        reset_order_counters_if_new_day(counter_state, now)
        order_cap = _configured_daily_order_cap(chosen)
        raw_positions = {
            str(k).upper(): float(v) for k, v in (broker.get_positions() or {}).items()
        }
        positions = scoped_bot_positions(chosen, raw_positions)
        prices = _broker_prices(broker, list(dict.fromkeys([*book, *positions])))
        # State last_price fallback for marks.
        if state is not None or chosen.state_path.exists():
            for sym, row in (counter_state.get("assets") or {}).items():
                key = str(sym).upper()
                if key in prices:
                    continue
                try:
                    px = float(row.get("last_price"))
                except (TypeError, ValueError):
                    continue
                if px > 0:
                    prices[key] = px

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

        ib = getattr(broker, "ib", None)

        def submit_counted_reduce_order(symbol: str, side: str, quantity: float):
            if str(side).upper() != "SELL":
                raise ValueError("reduce order submitter only supports SELL")
            order_count = orders_today_for_symbol(counter_state, symbol)
            if order_count >= order_cap:
                raise RuntimeError(f"{symbol} daily order cap reached")
            result = broker.place_market_order(symbol, "SELL", quantity)
            _record_counted_control_order(
                chosen,
                counter_state,
                symbol=symbol,
                status=str(getattr(result, "status", "")),
                order_cap=order_cap,
                now=now,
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
                                reason="User reduce budget", sleeve="Both",
                                estimated_fees=estimate_equity_order_fees("SELL", s.shares, s.price,
                                    default_ibkr_us_stock_schedule())["total"])
            print(
                f"reduce: SELL {s.symbol} x {s.shares} -> {getattr(result, 'status', result)}"
            )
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
            _write_state(chosen, raw)
        return summary
    finally:
        if worker_paused:
            try:
                _resume_live_worker(dry_run=False)
            except Exception as exc:  # noqa: BLE001
                print(f"reduce: failed to restart live-worker.timer: {exc}")


def disable_trading(paths: LivePaths | None = None) -> None:
    chosen = _paths(paths)
    chosen.state_dir.mkdir(parents=True, exist_ok=True)
    RiskController(chosen.risk_path).disable()
    if chosen.config_path.exists():
        config = load_live_config(chosen.config_path)
        config.trading_enabled = False
        save_live_config(chosen.config_path, config)


def enable_trading(paths: LivePaths | None = None) -> None:
    chosen = _paths(paths)
    chosen.state_dir.mkdir(parents=True, exist_ok=True)
    RiskController(chosen.risk_path).enable()
    if chosen.config_path.exists():
        config = load_live_config(chosen.config_path)
        config.trading_enabled = True
        save_live_config(chosen.config_path, config)


def ack_risk(paths: LivePaths | None = None, now: datetime | None = None) -> None:
    chosen = _paths(paths)
    chosen.state_dir.mkdir(parents=True, exist_ok=True)
    RiskController(chosen.risk_path).ack(now or datetime.now(timezone.utc))
