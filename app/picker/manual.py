"""Validation and account-scoped persistence for user-picked stock lists."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

from app.accounts import AccountRegistry, BotAccount
from app.audit import AuditLog
from app.fees import FeeSchedule
from app.live.session import is_us_equity_rth, next_rth_open
from app.paths import LivePaths, PickerPaths
from app.picker.pending import PendingSelection, PendingSymbol, load_pending, save_pending
from app.picker.active import load_active
from app.picker.six_month import can_buy_one_share_after_costs
from app.picker.tickers import normalize_wikipedia_ticker


@dataclass(frozen=True)
class BrokerSymbol:
    symbol: str
    name: str
    exchange: str
    security_type: str = "STK"
    currency: str = "USD"
    last_price: float | None = None


@dataclass(frozen=True)
class ManualListValidation:
    valid: bool
    symbols: tuple[BrokerSymbol, ...] = ()
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class ManualSaveResult:
    saved: bool
    reason: str
    reorder_only: bool = False
    simulation_required: bool = True
    symbols: tuple[str, ...] = ()


def validate_manual_list(
    symbols: Sequence[str],
    *,
    search_exact: Callable[[str], BrokerSymbol | None],
    budget_usd: float,
    schedule: FeeSchedule | None = None,
) -> ManualListValidation:
    """Validate every entry; any problem rejects the complete proposed list."""
    normalized = [normalize_wikipedia_ticker(raw) for raw in symbols]
    errors: list[str] = []
    if not 1 <= len(normalized) <= 5:
        errors.append("choose_between_one_and_five_symbols")
    if any(not symbol for symbol in normalized):
        errors.append("empty_symbol")
    if len(set(normalized)) != len(normalized):
        errors.append("duplicate_symbols")
    if errors:
        return ManualListValidation(False, errors=tuple(errors))

    found: list[BrokerSymbol] = []
    for symbol in normalized:
        result = search_exact(symbol)
        if result is None:
            errors.append(f"unsupported_symbol:{symbol}")
            continue
        if (
            result.symbol != symbol
            or result.security_type != "STK"
            or result.currency != "USD"
            or result.exchange.upper() not in {
                "NYSE", "NASDAQ", "NASDAQOM", "NASDAQGS", "NASDAQGM", "NASDAQCM",
                "NYSEARCA", "ARCA", "AMEX", "BATS", "CBOE", "IEX", "EDGX", "MEMX",
            }
        ):
            errors.append(f"unsupported_security:{symbol}")
            continue
        if result.last_price is None or float(result.last_price) <= 0:
            errors.append(f"price_unavailable:{symbol}")
            continue
        found.append(result)

    slice_budget = max(0.0, float(budget_usd)) / len(normalized)
    for result in found:
        if not can_buy_one_share_after_costs(float(result.last_price), slice_budget, schedule):
            errors.append(f"cannot_afford_base_share:{result.symbol}")
    if errors:
        return ManualListValidation(False, errors=tuple(errors))
    return ManualListValidation(True, symbols=tuple(found))


def save_confirmed_manual_list(
    project_root: Path,
    account_id: str,
    proposed_symbols: Sequence[str],
    *,
    search_exact: Callable[[str], BrokerSymbol | None],
    confirmed: bool,
    budget_usd: float,
    schedule: FeeSchedule | None = None,
) -> ManualSaveResult:
    """Save a fully valid list only after confirmation; isolate state by account."""
    validation = validate_manual_list(
        proposed_symbols,
        search_exact=search_exact,
        budget_usd=budget_usd,
        schedule=schedule,
    )
    if not validation.valid:
        return ManualSaveResult(False, ";".join(validation.errors))
    if not confirmed:
        return ManualSaveResult(False, "confirmation_required")

    from app.paths import PickerPaths

    registry = AccountRegistry(Path(project_root) / "bot_accounts.json")
    accounts = registry.load()
    account = accounts.get(account_id)
    if account is None:
        return ManualSaveResult(False, "account_not_configured")

    paths = PickerPaths(Path(project_root), account_id)
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    manual_path = paths.state_dir / "manual_list.json"
    prior: dict[str, dict] = {}
    try:
        raw = json.loads(manual_path.read_text(encoding="utf-8"))
        prior = {row["symbol"]: row for row in raw.get("symbols", [])}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    validated = list(validation.symbols)
    prior_order = [str(row.get("symbol")) for row in prior.values()]
    current_order = [row.symbol for row in validated]
    reorder_only = set(prior_order) == set(current_order) and prior_order != current_order

    rows = []
    for priority, item in enumerate(validated, start=1):
        row = {
            "symbol": item.symbol,
            "name": item.name,
            "exchange": item.exchange,
            "priority": priority,
        }
        old = prior.get(item.symbol, {})
        for key in ("buy_rise", "sell_drop", "settings_source", "last_simulation"):
            if key in old:
                row[key] = old[key]
        rows.append(row)

    membership_unchanged = set(prior_order) == set(current_order)
    payload = {
        "symbols": rows,
        "effective_budget_usd": float(budget_usd),
        "simulation_status": "preserved" if membership_unchanged else "pending",
    }
    temp = manual_path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temp.replace(manual_path)

    pending = load_pending(paths.pending_selection_path)
    if pending is not None and pending.status == "pending":
        pending.status = "aborted"
        pending.notes = "cancelled by confirmed manual list"
        save_pending(paths.pending_selection_path, pending)

    accounts[account_id] = BotAccount(
        account_id=account.account_id,
        alias=account.alias,
        budget_usd=account.budget_usd,
        stock_source="manual",
        setup_status=account.setup_status,
    )
    registry.save(accounts)
    AuditLog(LivePaths(Path(project_root), account_id).audit_log_path).append(
        "stock_list_change", {
            "source": "Manual", "previous_source": account.stock_source,
            "symbols": [row["symbol"] for row in rows],
            "previous_symbols": prior_order,
            "added": sorted(set(current_order) - set(prior_order)),
            "removed": sorted(set(prior_order) - set(current_order)),
            "decision": "Manual stock list saved", "reason": "User confirmed the ordered stock list.",
        },
        actor="user",
        cause="manual_stock_list_change",
    )
    return ManualSaveResult(
        True, "saved", reorder_only, not membership_unchanged, tuple(current_order)
    )


def use_picker_recommendation(
    project_root: Path,
    account_id: str,
    selected_rows: Sequence[Mapping[str, object]],
    *,
    run_id: str,
    now,
    confirmed: bool,
) -> bool:
    """Switch one account to a reviewed automatic result and queue its list."""
    if not confirmed:
        return False
    if not 1 <= len(selected_rows) <= 5:
        raise ValueError("picker result must contain one to five selected symbols")
    symbols = []
    for row in selected_rows:
        symbol = normalize_wikipedia_ticker(str(row.get("symbol", "")))
        buy = row.get("buy_rise")
        sell = row.get("sell_drop")
        if not symbol or buy is None or sell is None:
            raise ValueError("picker result is missing a symbol or trading settings")
        symbols.append(
            PendingSymbol(
                symbol=symbol,
                buy_rise=float(buy),
                sell_drop=float(sell),
                edge=float(row.get("edge") or 0.0),
                strategy_return=float(row.get("strategy_return") or 0.0),
                bh_return=None if row.get("bh_return") is None else float(row["bh_return"]),
                name=str(row.get("name") or ""),
                sector=str(row.get("sector") or ""),
                allocated_cash=None if row.get("allocated_cash") is None else float(row["allocated_cash"]),
                last_price=None if row.get("last_price") is None else float(row["last_price"]),
                shares_budget=None if row.get("shares_budget") is None else int(row["shares_budget"]),
            )
        )
    if len({row.symbol for row in symbols}) != len(symbols):
        raise ValueError("picker result contains duplicate symbols")
    registry = AccountRegistry(Path(project_root) / "bot_accounts.json")
    accounts = registry.load()
    account = accounts.get(account_id)
    if account is None:
        raise ValueError("account_not_configured")
    was_manual = account.stock_source
    accounts[account_id] = BotAccount(
        account_id=account.account_id,
        alias=account.alias,
        budget_usd=account.budget_usd,
        stock_source="automatic",
        setup_status="ready",
    )
    registry.save(accounts)
    apply_after = now.astimezone(timezone.utc)
    if not is_us_equity_rth(now):
        apply_after = next_rth_open(now)
    pending = PendingSelection(
        run_id=f"use_picker_{run_id}",
        computed_at=now.astimezone(timezone.utc).isoformat(),
        apply_after=apply_after.isoformat(),
        symbols=symbols,
        status="pending",
        notes="user confirmed Use this picker list",
    )
    try:
        save_pending(PickerPaths(Path(project_root), account_id).pending_selection_path, pending)
    except Exception:
        accounts[account_id] = BotAccount(
            account_id=account.account_id, alias=account.alias, budget_usd=account.budget_usd,
            stock_source=was_manual, setup_status=account.setup_status,
        )
        registry.save(accounts)
        raise
    prior = load_active(PickerPaths(Path(project_root), account_id).active_selection_path)
    previous_symbols = [row.symbol for row in (prior.symbols if prior else []) if not row.exit_only]
    AuditLog(LivePaths(Path(project_root), account_id).audit_log_path).append(
        "source_change", {
            "previous_source": was_manual.title(), "source": "Automatic",
            "previous_symbols": previous_symbols, "symbols": [row.symbol for row in symbols],
            "decision": "Automatic picker list selected", "reason": "User confirmed the latest picker recommendation.",
        },
        actor="user",
        cause="picker_selection_confirmation",
    )
    return True
