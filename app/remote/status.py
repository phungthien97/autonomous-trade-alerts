"""Pure on-disk status loaders for the remote Streamlit dashboard (§13)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.picker.artifact_retention import ranking_report_paths, read_json_or_gzip


def next_picker_rank_at(now: datetime | None = None) -> datetime:
    """Next weekly research start: Saturday 00:00 America/New_York, in UTC."""
    et = ZoneInfo("America/New_York")
    now_et = (now or datetime.now(timezone.utc)).astimezone(et)
    days_ahead = (5 - now_et.weekday()) % 7  # Saturday = 5
    candidate = (now_et + timedelta(days=days_ahead)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    if candidate <= now_et:
        candidate = candidate + timedelta(days=7)
    return candidate.astimezone(timezone.utc)


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def _first_present(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _positions_from_assets(assets: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for symbol, row in (assets or {}).items():
        if not isinstance(row, dict):
            continue
        rows.append(
            {
                "symbol": str(symbol),
                "shares": float(row.get("shares", 0.0) or 0.0),
                "cash": float(row.get("cash", 0.0) or 0.0),
                "last_price": row.get("last_price"),
                "peak": row.get("peak"),
                "trough": row.get("trough"),
                "initial_cash": row.get("initial_cash"),
                "last_action": row.get("last_action"),
                "exit_pending": bool(row.get("exit_pending")),
                "required_sell_qty": float(row.get("required_sell_qty") or 0.0),
                "required_sell_order_id": row.get("required_sell_order_id"),
                "first_entry_filled_at": row.get("first_entry_filled_at"),
                "topup_pending": bool(row.get("topup_pending")),
                "base_target_shares": int(row.get("base_target_shares") or 0),
                "target_set_id": row.get("target_set_id"),
            }
        )
    rows.sort(key=lambda r: r["symbol"])
    return rows


def _snapshot_age_minutes(value: Any, *, now: datetime | None = None) -> float | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return max(0.0, ((now or datetime.now(timezone.utc)) - stamp).total_seconds() / 60.0)
    except (TypeError, ValueError):
        return None


def load_live_status(state_live_dir: Path, *, project_root: Path | None = None) -> dict[str, Any]:
    """Build live dashboard snapshot from ``state_live/`` files."""
    root = Path(state_live_dir)
    registry_root = Path(project_root) if project_root is not None else root.parent
    config = _read_json(root / "config.json") or {}
    state = _read_json(root / "state.json") or {}
    risk = _read_json(root / "risk.json") or {}
    last_cycle = _read_json(root / "last_cycle.json")
    capital_plan = _read_json(root / "capital_plan.json")
    allocation = _read_json(root / "allocation.json")
    allocation = _read_json(root / "allocation.json")

    trading_enabled = bool(config.get("trading_enabled", True))
    if "trading_enabled" in risk:
        trading_enabled = bool(risk.get("trading_enabled"))

    return {
        "bot_accounts": load_bot_accounts_status(registry_root),
        "allocation": allocation,
        "allocation": allocation,
        "mode": str(config.get("mode", "live_dry_run")),
        "symbols": list(config.get("symbols") or []),
        "trading_enabled": trading_enabled,
        "incident": risk.get("open_incident"),
        "position_drift": state.get("position_drift")
        if isinstance(state.get("position_drift"), list)
        else (last_cycle or {}).get("position_drift"),
        "cash_usd": state.get("cash_usd"),
        "cash_native": _first_present(
            state.get("cash_native"),
            state.get("cash_usd"),
            (last_cycle or {}).get("cash_native"),
            (last_cycle or {}).get("cash_usd"),
        ),
        "available_funds_usd": state.get("available_funds_usd")
        if state.get("available_funds_usd") is not None
        else (last_cycle or {}).get("available_funds_usd"),
        "available_funds_native": _first_present(
            state.get("available_funds_native"),
            state.get("available_funds_usd"),
            (last_cycle or {}).get("available_funds_native"),
            (last_cycle or {}).get("available_funds_usd"),
        ),
        "spendable_usd": state.get("spendable_usd")
        if state.get("spendable_usd") is not None
        else (last_cycle or {}).get("spendable_usd"),
        "spendable_native": _first_present(
            state.get("spendable_native"),
            (last_cycle or {}).get("spendable_native"),
        ),
        "account_currency": state.get("account_currency")
        if state.get("account_currency") is not None
        else (last_cycle or {}).get("account_currency"),
        "usd_cad_rate": state.get("usd_cad_rate")
        if state.get("usd_cad_rate") is not None
        else (last_cycle or {}).get("usd_cad_rate"),
        "fx_rates": state.get("fx_rates")
        if isinstance(state.get("fx_rates"), dict)
        else (
            (last_cycle or {}).get("fx_rates")
            if isinstance((last_cycle or {}).get("fx_rates"), dict)
            else None
        ),
        "fx_rate_at_utc": state.get("fx_rate_at_utc")
        if state.get("fx_rate_at_utc") is not None
        else (last_cycle or {}).get("fx_rate_at_utc"),
        "currency_field_semantics": state.get("currency_field_semantics")
        if isinstance(state.get("currency_field_semantics"), dict)
        else (
            (last_cycle or {}).get("currency_field_semantics")
            if isinstance((last_cycle or {}).get("currency_field_semantics"), dict)
            else None
        ),
        "trading_budget_usd": state.get("trading_budget_usd")
        if state.get("trading_budget_usd") is not None
        else (
            config.get("trading_budget_usd")
            if config.get("trading_budget_usd") is not None
            else (last_cycle or {}).get("trading_budget_usd")
        ),
        "invested_usd": state.get("invested_usd")
        if state.get("invested_usd") is not None
        else (last_cycle or {}).get("invested_usd"),
        "available_bot_usd": state.get("available_bot_usd")
        if state.get("available_bot_usd") is not None
        else (last_cycle or {}).get("available_bot_usd"),
        "effective_budget_usd": state.get("effective_budget_usd")
        if state.get("effective_budget_usd") is not None
        else (last_cycle or {}).get("effective_budget_usd"),
        "unallocated_profit_usd": state.get("unallocated_profit_usd")
        if state.get("unallocated_profit_usd") is not None
        else (last_cycle or {}).get("unallocated_profit_usd"),
        "available_bot_usd": state.get("available_bot_usd")
        if state.get("available_bot_usd") is not None
        else (last_cycle or {}).get("available_bot_usd"),
        "effective_budget_usd": state.get("effective_budget_usd")
        if state.get("effective_budget_usd") is not None
        else (last_cycle or {}).get("effective_budget_usd"),
        "unallocated_profit_usd": state.get("unallocated_profit_usd")
        if state.get("unallocated_profit_usd") is not None
        else (last_cycle or {}).get("unallocated_profit_usd"),
        "broker_equity_usd": state.get("broker_equity_usd")
        if state.get("broker_equity_usd") is not None
        else (last_cycle or {}).get("book_equity"),
        "broker_equity_native": _first_present(
            state.get("broker_equity_native"),
            state.get("broker_equity_usd"),
            (last_cycle or {}).get("broker_equity_native"),
            (last_cycle or {}).get("book_equity"),
        ),
        "gross_position_value_usd": state.get("gross_position_value_usd")
        if state.get("gross_position_value_usd") is not None
        else (last_cycle or {}).get("gross_position_value_usd"),
        "gross_position_value_native": _first_present(
            state.get("gross_position_value_native"),
            state.get("gross_position_value_usd"),
            (last_cycle or {}).get("gross_position_value_native"),
            (last_cycle or {}).get("gross_position_value_usd"),
        ),
        "accrued_cash_usd": state.get("accrued_cash_usd")
        if state.get("accrued_cash_usd") is not None
        else (last_cycle or {}).get("accrued_cash_usd"),
        "accrued_cash_native": _first_present(
            state.get("accrued_cash_native"),
            state.get("accrued_cash_usd"),
            (last_cycle or {}).get("accrued_cash_native"),
            (last_cycle or {}).get("accrued_cash_usd"),
        ),
        "orders_today": int(
            state.get("orders_today")
            if state.get("orders_today") is not None
            else (last_cycle or {}).get("orders_today") or 0
        ),
        "orders_today_by_symbol": dict(
            state.get("orders_today_by_symbol")
            if isinstance(state.get("orders_today_by_symbol"), dict)
            else (last_cycle or {}).get("orders_today_by_symbol") or {}
        ),
        "daily_order_cap": int(
            config.get("daily_order_cap")
            if config.get("daily_order_cap") is not None
            else (last_cycle or {}).get("daily_order_cap") or 5
        ),
        "positions": _positions_from_assets(state.get("assets") or {}),
        "allocation_target_set": state.get("allocation_target_set")
        if isinstance(state.get("allocation_target_set"), dict)
        else None,
        "allocation_target_error": state.get("allocation_target_error"),
        "capital_allocation_gate_preview": state.get("capital_allocation_gate_preview")
        if isinstance(state.get("capital_allocation_gate_preview"), dict)
        else None,
        "positions_synced_at_utc": state.get("positions_synced_at_utc"),
        "positions_snapshot_age_minutes": _snapshot_age_minutes(state.get("positions_synced_at_utc")),
        "last_cycle": last_cycle,
        "total_cash": config.get("total_cash"),
        "use_account_cash": bool(config.get("use_account_cash", True)),
        "capital_plan": capital_plan,
    }


def account_budget_display(account: dict[str, Any]) -> tuple[str, str | None]:
    """Operator-facing budget wording that never labels setup metadata as active."""
    setup_budget = float(account.get("setup_budget_usd") or 0.0)
    setup_text = (
        f"Registry setup budget ${setup_budget:,.2f} USD "
        "(setup metadata only; not the active hard cap)"
    )
    if account.get("budget_source") == "live_config" and isinstance(
        account.get("budget_usd"), (int, float)
    ):
        primary = f"Active live hard budget ${float(account['budget_usd']):,.2f} USD"
        if account.get("budget_matches_setup"):
            return primary, None
        return primary, setup_text
    return "Live hard budget not configured", setup_text


def load_bot_accounts_status(project_root: Path) -> dict[str, Any]:
    """Registry summary used by dashboard navigation and first-run messaging."""
    from app.accounts import AccountRegistry

    accounts = AccountRegistry(Path(project_root) / "bot_accounts.json").load()
    rows = []
    for account in sorted(accounts.values(), key=lambda item: item.account_id):
        live_dir = Path(project_root) / "accounts" / account.account_id / "live"
        picker_dir = Path(project_root) / "accounts" / account.account_id / "picker"
        config = _read_json(live_dir / "config.json") or {}
        capital_plan = _read_json(live_dir / "capital_plan.json")
        live_budget = config.get("trading_budget_usd")
        has_live_budget = isinstance(live_budget, (int, float)) and not isinstance(live_budget, bool)
        setup_budget = float(account.budget_usd)
        current_budget = float(live_budget) if has_live_budget else None
        budget_source = "live_config" if has_live_budget else "missing_live_config"
        budget_matches_setup = (
            has_live_budget and abs(float(current_budget) - setup_budget) < 0.01
        )
        pending_allocation = None
        if (
            isinstance(capital_plan, dict)
            and capital_plan.get("status") in {"scheduled", "running", "partial", "deferred"}
            and capital_plan.get("amount") is not None
            and capital_plan.get("currency")
        ):
            pending_allocation = {
                "amount": float(capital_plan["amount"]),
                "currency": str(capital_plan["currency"]).upper(),
                "status": str(capital_plan["status"]),
                "note": capital_plan.get("note"),
            }
        manual = _read_json(picker_dir / "manual_list.json") or {}
        simulation = _read_json(picker_dir / "manual_simulation.json") or {}
        combined = simulation.get("combined") if isinstance(simulation, dict) else None
        rows.append({
            "account_id": account.account_id,
            "alias": account.alias,
            "budget_usd": current_budget,
            "setup_budget_usd": setup_budget,
            "budget_source": budget_source,
            "budget_matches_setup": budget_matches_setup,
            "pending_allocation": pending_allocation,
            "stock_source": account.stock_source,
            "setup_status": account.setup_status,
            "manual_symbols": [
                row.get("symbol") for row in manual.get("symbols", []) if isinstance(row, dict)
            ],
            "manual_simulation_status": simulation.get("reason") or manual.get("simulation_status"),
            "manual_combined_return": (
                combined.get("return_pct") if isinstance(combined, dict) else None
            ),
            "manual_settings": [
                {"symbol": row.get("symbol"), "buy_rise": row.get("buy_rise"),
                 "sell_drop": row.get("sell_drop"), "priority": row.get("priority")}
                for row in manual.get("symbols", []) if isinstance(row, dict)
            ],
        })
    return {
        "configured": bool(accounts),
        "message": None if accounts else "No bot accounts configured",
        "accounts": rows,
    }


def _latest_ranking_meta(runs_dir: Path) -> dict[str, Any] | None:
    if not runs_dir.is_dir():
        return None
    newest: Path | None = None
    newest_mtime = 0.0
    for path in ranking_report_paths(runs_dir):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= newest_mtime:
            newest_mtime = mtime
            newest = path
    if newest is None:
        return None
    try:
        raw = read_json_or_gzip(newest) if newest.name.endswith(".gz") else (_read_json(newest) or {})
    except (OSError, EOFError):
        raw = {}
    selected = raw.get("selected") or raw.get("symbols") or []
    names: list[str] = []
    selected_rows: list[dict[str, Any]] = []
    if isinstance(selected, list):
        for item in selected:
            if isinstance(item, str):
                names.append(item)
                selected_rows.append({"symbol": item})
            elif isinstance(item, dict) and item.get("symbol"):
                sym = str(item["symbol"])
                names.append(sym)
                selected_rows.append(
                    {
                        "symbol": sym,
                        "name": str(item.get("name") or ""),
                        "sector": str(item.get("sector") or ""),
                        "edge": item.get("edge"),
                        "strategy_return": item.get("strategy_return"),
                        "bh_return": item.get("bh_return"),
                        "buy_rise": item.get("buy_rise"),
                        "sell_drop": item.get("sell_drop"),
                    }
                )
    return {
        "run_id": str(raw.get("run_id") or newest.stem),
        "path": str(newest.name),
        "aborted": bool(raw.get("aborted", False)),
        "dry_run": bool(raw.get("dry_run", False)),
        "selected": names,
        "selected_rows": selected_rows,
        "ok": raw.get("ok"),
    }


def load_picker_status(state_picker_dir: Path) -> dict[str, Any]:
    """Active / pending / latest ranking meta from ``state_picker/``."""
    root = Path(state_picker_dir)
    active = _read_json(root / "active_selection.json")
    pending = _read_json(root / "pending_selection.json")
    active_symbols: list[dict[str, Any]] = []
    if active and isinstance(active.get("symbols"), list):
        for row in active["symbols"]:
            if not isinstance(row, dict):
                continue
            active_symbols.append(
                {
                    "symbol": str(row.get("symbol", "")),
                    "buy_rise": row.get("buy_rise"),
                    "sell_drop": row.get("sell_drop"),
                    "exit_only": bool(row.get("exit_only", False)),
                    "entry_pending": bool(row.get("entry_pending", row.get("awaiting_first_buy", False))),
                }
            )
    pending_symbols: list[str] = []
    pending_rows: list[dict[str, Any]] = []
    apply_after = None
    if pending:
        apply_after = pending.get("apply_after")
        for row in pending.get("symbols") or []:
            if isinstance(row, dict) and row.get("symbol"):
                sym = str(row["symbol"])
                pending_symbols.append(sym)
                pending_rows.append(
                    {
                        "symbol": sym,
                        "name": str(row.get("name") or ""),
                        "sector": str(row.get("sector") or ""),
                        "edge": row.get("edge"),
                        "strategy_return": row.get("strategy_return"),
                        "bh_return": row.get("bh_return"),
                        "buy_rise": row.get("buy_rise"),
                        "sell_drop": row.get("sell_drop"),
                    }
                )
            elif isinstance(row, str):
                pending_symbols.append(row)
                pending_rows.append({"symbol": row})
    latest = _latest_ranking_meta(root / "ranking_runs")
    # Backfill name/sector from S&P cache when older pending/report rows omit them.
    try:
        from app.picker.sp500 import load_sp500_profiles

        profiles = load_sp500_profiles(root / "sp500_cache.json")
    except Exception:  # noqa: BLE001
        profiles = {}
    if profiles:
        for row in pending_rows:
            info = profiles.get(str(row.get("symbol", "")))
            if info is None:
                continue
            if not row.get("name") and info.name:
                row["name"] = info.name
            if not row.get("sector") and info.sector:
                row["sector"] = info.sector
        if latest:
            for row in latest.get("selected_rows") or []:
                info = profiles.get(str(row.get("symbol", "")))
                if info is None:
                    continue
                if not row.get("name") and info.name:
                    row["name"] = info.name
                if not row.get("sector") and info.sector:
                    row["sector"] = info.sector
    next_rank = next_picker_rank_at()
    last_rank_status = _read_json(root / "last_rank_status.json")
    return {
        "active": active_symbols,
        "active_run_id": (active or {}).get("run_id") if active else None,
        "active_applied_at": (active or {}).get("applied_at") if active else None,
        "pending_present": pending is not None,
        "pending_symbols": pending_symbols,
        "pending_rows": pending_rows,
        "pending_apply_after": apply_after,
        "latest_run": latest,
        "next_rank_at_utc": next_rank.isoformat(),
        "last_rank_status": last_rank_status,
    }


def last_cycle_age_minutes(last_cycle: dict[str, Any] | None, *, now: datetime | None = None) -> float | None:
    if not last_cycle:
        return None
    raw = last_cycle.get("at_utc") or last_cycle.get("at")
    if not raw:
        return None
    try:
        at = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    now_utc = now or datetime.now(timezone.utc)
    return max(0.0, (now_utc - at).total_seconds() / 60.0)
