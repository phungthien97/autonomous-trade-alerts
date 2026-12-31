"""Persisted retry limits and temporary settings for manual-list simulations."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo

from app.atomic import replace_with_retry
from app.accounts import AccountRegistry
from app.live.session import is_us_equity_rth, next_rth_open
from app.paths import LivePaths, PickerPaths
from app.picker.pending import PendingSelection, PendingSymbol, save_pending
from app.picker.schedule import weekly_cycle_id

ET = ZoneInfo("America/New_York")
MARKET_ATTEMPT_LIMIT = 3
AFTER_HOURS_ATTEMPT_LIMIT = 10


def _read(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    replace_with_retry(temp, path)


def _fingerprint(symbols: list[dict]) -> str:
    ordered = [(str(row.get("symbol", "")), int(row.get("priority", i + 1)))
               for i, row in enumerate(symbols)]
    return hashlib.sha256(json.dumps(ordered).encode("utf-8")).hexdigest()


def manual_retry_bucket(now: datetime) -> str:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(ET)
    if local.weekday() in (5, 6):
        return "weekend"
    if local.weekday() == 0 and local.time() < time(9, 0):
        return "weekend"
    if local.weekday() == 0 and local.time() >= time(9, 0):
        return "cutoff"
    if is_us_equity_rth(local):
        return "market"
    return "after_hours"


def manual_attempt_due(
    paths: PickerPaths,
    *,
    now: datetime,
    is_new_account: bool,
) -> bool:
    """Read-only scheduler check; does not consume an attempt."""
    manual = _read(paths.state_dir / "manual_list.json")
    symbols = list(manual.get("symbols") or [])
    if not symbols:
        return False
    state = _read(paths.state_dir / "manual_workflow.json")
    if state.get("fingerprint") != _fingerprint(symbols) or state.get("cycle_id") != weekly_cycle_id(now):
        return True
    if state.get("status") in {"ready", "temporary_ready"}:
        return False
    bucket = manual_retry_bucket(now)
    if not is_new_account and bucket == "cutoff":
        state["status"] = "needs_temporary_settings"
        _write(paths.state_dir / "manual_workflow.json", state)
        return False
    last_attempt = state.get("last_attempt_at")
    if last_attempt:
        try:
            last = datetime.fromisoformat(str(last_attempt))
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            if (now.astimezone(timezone.utc) - last.astimezone(timezone.utc)).total_seconds() < 15 * 60:
                return False
        except ValueError:
            pass
    if is_new_account or bucket == "weekend":
        return True
    if bucket == "market":
        return int(state.get("market_attempts", 0)) < MARKET_ATTEMPT_LIMIT
    if bucket == "after_hours":
        return int(state.get("after_hours_attempts", 0)) < AFTER_HOURS_ATTEMPT_LIMIT
    return False


def begin_manual_attempt(
    paths: PickerPaths,
    *,
    now: datetime,
    is_new_account: bool,
    immediate: bool = False,
) -> tuple[bool, str, dict]:
    """Claim one attempt; callers inject ``now`` for deterministic retry tests."""
    manual = _read(paths.state_dir / "manual_list.json")
    symbols = list(manual.get("symbols") or [])
    if not symbols:
        return False, "manual_list_missing", {}
    state_path = paths.state_dir / "manual_workflow.json"
    state = _read(state_path)
    fingerprint = _fingerprint(symbols)
    cycle = weekly_cycle_id(now)
    if state.get("fingerprint") != fingerprint or state.get("cycle_id") != cycle:
        state = {
            "fingerprint": fingerprint,
            "cycle_id": cycle,
            "market_attempts": 0,
            "after_hours_attempts": 0,
            "weekend_attempts": 0,
            "status": "pending",
            "unresolved_symbols": [],
        }
    if state.get("status") in {"ready", "temporary_ready"}:
        _write(state_path, state)
        return False, "already_ready", state
    local = now.astimezone(ET)
    if not is_new_account and manual_retry_bucket(local) == "cutoff":
        state["status"] = "needs_temporary_settings"
        _write(state_path, state)
        return False, "cutoff", state
    last_attempt = state.get("last_attempt_at")
    if not immediate and last_attempt:
        try:
            last = datetime.fromisoformat(str(last_attempt))
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            elapsed = (now.astimezone(timezone.utc) - last.astimezone(timezone.utc)).total_seconds()
            if elapsed < 15 * 60:
                return False, "retry_interval_not_elapsed", state
        except ValueError:
            pass
    bucket = "new" if is_new_account else manual_retry_bucket(local)
    if bucket == "market" and int(state.get("market_attempts", 0)) >= MARKET_ATTEMPT_LIMIT:
        if not is_new_account:
            state["status"] = "needs_temporary_settings"
            _write(state_path, state)
        return False, "market_attempt_limit", state
    if bucket == "after_hours" and int(state.get("after_hours_attempts", 0)) >= AFTER_HOURS_ATTEMPT_LIMIT:
        if not is_new_account:
            state["status"] = "needs_temporary_settings"
            _write(state_path, state)
        return False, "after_hours_attempt_limit", state
    if bucket == "cutoff":
        return False, "cutoff", state
    if bucket == "market":
        state["market_attempts"] = int(state.get("market_attempts", 0)) + 1
    elif bucket == "after_hours":
        state["after_hours_attempts"] = int(state.get("after_hours_attempts", 0)) + 1
    elif bucket == "weekend":
        state["weekend_attempts"] = int(state.get("weekend_attempts", 0)) + 1
    else:
        state["new_account_attempts"] = int(state.get("new_account_attempts", 0)) + 1
    state["status"] = "running"
    state["last_attempt_at"] = now.astimezone(timezone.utc).isoformat()
    _write(state_path, state)
    return True, bucket, state


def finish_manual_attempt(
    paths: PickerPaths,
    *,
    state: dict,
    ready: bool,
    unresolved_symbols: list[str] | tuple[str, ...] = (),
    error: str = "",
) -> dict:
    updated = dict(state)
    updated["status"] = "ready" if ready else "failed"
    updated["unresolved_symbols"] = list(dict.fromkeys(str(s) for s in unresolved_symbols))
    updated["last_error"] = str(error)
    updated["finished_at"] = datetime.now(timezone.utc).isoformat()
    _write(paths.state_dir / "manual_workflow.json", updated)
    return updated


def run_scheduled_manual_attempt(
    project_root: Path,
    account,
    *,
    now: datetime,
    provider,
    budget_usd: float | None = None,
) -> tuple[str, object | None]:
    """Run one due manual simulation and persist complete results atomically."""
    from app.picker.manual_simulation import persist_manual_simulation, run_manual_simulation

    paths = PickerPaths(Path(project_root), account.account_id)
    is_new = account.setup_status != "ready"
    allowed, bucket_or_reason, state = begin_manual_attempt(
        paths, now=now, is_new_account=is_new
    )
    if not allowed:
        return bucket_or_reason, None
    manual = _read(paths.state_dir / "manual_list.json")
    symbols = [str(row.get("symbol", "")) for row in manual.get("symbols", []) if row.get("symbol")]
    if not symbols:
        finish_manual_attempt(paths, state=state, ready=False, error="manual_list_missing")
        return "manual_list_missing", None
    budget = float(budget_usd if budget_usd is not None else manual.get("effective_budget_usd", account.budget_usd))
    try:
        report = run_manual_simulation(
            symbols, provider=provider, budget_usd=budget, as_of=now
        )
        persist_manual_simulation(paths, report, queue_pending=report.ready)
        finish_manual_attempt(
            paths,
            state=state,
            ready=report.ready,
            unresolved_symbols=list(report.unresolved_symbols),
            error="" if report.ready else report.reason,
        )
        if report.ready and is_new:
            registry = AccountRegistry(Path(project_root) / "bot_accounts.json")
            accounts = registry.load()
            current = accounts.get(account.account_id)
            if current is not None:
                accounts[account.account_id] = type(current)(
                    account_id=current.account_id,
                    alias=current.alias,
                    budget_usd=current.budget_usd,
                    stock_source="manual",
                    setup_status="ready",
                )
                registry.save(accounts)
        status = "ready" if report.ready else "failed"
        from app.audit import AuditLog
        AuditLog(LivePaths(Path(project_root), account.account_id).audit_log_path).append(
                "manual_simulation", {
                    "source": "Manual", "symbols": symbols, "status": status,
                    "decision": "Manual list simulation " + status,
                    "reason": report.reason if not report.ready else "Latest-month settings and portfolio result are ready.",
                },
                actor="scheduler",
                cause="manual_simulation",
            )
        return status, report
    except Exception as exc:
        finish_manual_attempt(
            paths, state=state, ready=False, unresolved_symbols=symbols,
            error=f"{type(exc).__name__}: {exc}",
        )
        from app.audit import AuditLog
        AuditLog(LivePaths(Path(project_root), account.account_id).audit_log_path).append(
            "manual_simulation", {"source": "Manual", "symbols": symbols,
                                  "status": "failed", "decision": "Manual list simulation failed",
                                  "reason": f"{type(exc).__name__}: {exc}"},
            actor="scheduler", cause="manual_simulation")
        return "failed", None


def _validate_percent(value: float) -> float:
    number = float(value)
    percent = number * 100.0
    if percent < 1.0 - 1e-9 or percent > 15.0 + 1e-9:
        raise ValueError("temporary settings must be between 1% and 15%")
    if abs(percent * 2 - round(percent * 2)) > 1e-8:
        raise ValueError("temporary settings must use 0.5% steps")
    return number


def save_temporary_settings(
    project_root: Path,
    account_id: str,
    values: Mapping[str, tuple[float, float]],
    *,
    now: datetime,
    is_new_account: bool,
) -> PendingSelection:
    """Save temporary settings for every unresolved symbol, then queue as a unit."""
    if is_new_account:
        raise ValueError("temporary settings are not allowed during initial account setup")
    paths = PickerPaths(Path(project_root), account_id)
    workflow_path = paths.state_dir / "manual_workflow.json"
    workflow = _read(workflow_path)
    if workflow.get("status") != "needs_temporary_settings":
        raise ValueError("manual workflow is not waiting for temporary settings")
    unresolved = set(str(s) for s in workflow.get("unresolved_symbols", []))
    if not unresolved or set(values) != unresolved:
        raise ValueError("provide settings for every unresolved symbol only")
    checked = {
        symbol: (_validate_percent(pair[0]), _validate_percent(pair[1]))
        for symbol, pair in values.items()
    }
    manual_path = paths.state_dir / "manual_list.json"
    manual = _read(manual_path)
    rows = list(manual.get("symbols") or [])
    for row in rows:
        symbol = str(row.get("symbol", ""))
        if symbol in checked:
            buy, sell = checked[symbol]
            row["buy_rise"] = buy
            row["sell_drop"] = sell
            row["settings_source"] = "temporary"
    if any(row.get("buy_rise") is None or row.get("sell_drop") is None for row in rows):
        raise ValueError("all manual symbols must have settings before application")
    manual["symbols"] = rows
    manual["simulation_status"] = "temporary_ready"
    _write(manual_path, manual)
    apply_after = now if is_us_equity_rth(now) else next_rth_open(now)
    pending = _queue_manual_pending(
        paths, rows, manual, now, notes="temporary manual settings", apply_after=apply_after
    )
    workflow["status"] = "temporary_ready"
    workflow["temporary_symbols"] = sorted(unresolved)
    workflow["last_error"] = ""
    _write(workflow_path, workflow)
    return pending


def _queue_manual_pending(
    paths, rows: list[dict], manual: dict, now: datetime, *, notes: str,
    apply_after: datetime | None = None,
) -> PendingSelection:
    from app.picker.run import next_monday_rth_open_utc

    budget = float(manual.get("effective_budget_usd") or 0.0)
    slot = budget / len(rows) if rows else 0.0
    results = {
        str(row.get("symbol")): row
        for row in manual.get("simulation_results", [])
        if isinstance(row, dict)
    }
    symbols = [
        PendingSymbol(
            symbol=str(row["symbol"]),
            buy_rise=float(row["buy_rise"]),
            sell_drop=float(row["sell_drop"]),
            edge=(float(results.get(str(row["symbol"]), {}).get("individual_return", 0.0) or 0.0)
                  - float(results.get(str(row["symbol"]), {}).get("buy_and_hold_return", 0.0) or 0.0)),
            strategy_return=float(results.get(str(row["symbol"]), {}).get("individual_return", 0.0) or 0.0),
            bh_return=results.get(str(row["symbol"]), {}).get("buy_and_hold_return"),
            name=str(row.get("name") or ""),
            allocated_cash=slot,
            last_price=results.get(str(row["symbol"]), {}).get("last_price"),
        )
        for row in rows
    ]
    pending = PendingSelection(
        run_id=f"manual_{now.astimezone(timezone.utc).strftime('%Y%m%d_%H%M%S')}",
        computed_at=now.astimezone(timezone.utc).isoformat(),
        apply_after=(apply_after or next_monday_rth_open_utc(now)).astimezone(timezone.utc).isoformat(),
        symbols=symbols,
        status="pending",
        notes=notes,
    )
    save_pending(paths.pending_selection_path, pending)
    return pending
