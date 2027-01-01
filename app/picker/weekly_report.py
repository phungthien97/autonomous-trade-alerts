"""Account-aware Monday picker email assembled from saved account results."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from app.atomic import write_json_atomic
from app.accounts import AccountRegistry
from app.live.allocation import AllocationStore
from app.live.config import load_live_config
from app.paths import LivePaths, PickerPaths
from app.audit import AuditLog
from app.fees.calibration import current_slippage_bps
from app.picker.active import load_active
from app.picker.artifact_retention import ranking_report_paths, read_json_or_gzip
from app.picker.pending import load_pending
from app.picker.schedule import weekly_cycle_id

ET = ZoneInfo("America/New_York")
FX_MAX_AGE = timedelta(days=5)
FX_STALE_AFTER = timedelta(days=1)


def _read_json(path: Path) -> dict:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _latest_rank_report(paths: PickerPaths) -> dict:
    try:
        candidates = sorted(
            ranking_report_paths(paths.ranking_runs_dir),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return {}
    for path in candidates:
        try:
            report = read_json_or_gzip(path)
        except (OSError, EOFError):
            report = {}
        if report and not report.get("dry_run"):
            return report
    return {}


def _recent_fill_costs(live_paths: LivePaths, now: datetime) -> tuple[float | None, int]:
    """Return known USD commission total and number of fills with fee data."""
    start = now.astimezone(timezone.utc) - timedelta(days=7)
    total = 0.0
    count = 0
    for row in AuditLog(live_paths.audit_log_path).read_all():
        if row.get("event_type") not in {"fill", "partial"}:
            continue
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        try:
            stamp = datetime.fromisoformat(str(row.get("ts", "")).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            commission = float(payload["commission"])
        except (TypeError, ValueError, KeyError):
            continue
        if not start <= stamp.astimezone(timezone.utc) <= now.astimezone(timezone.utc):
            continue
        currency = str(payload.get("commission_currency") or "USD").upper()
        if currency != "USD":
            continue
        total += commission
        count += 1
    return (total if count else None), count


def _report_fx_rate(state: dict) -> tuple[float | None, datetime | None]:
    stamp = state.get("fx_rate_at_utc")
    try:
        at = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        at = None
    rates = state.get("fx_rates") if isinstance(state.get("fx_rates"), dict) else {}
    rates = {str(k).upper(): v for k, v in rates.items()}
    try:
        if "USD" in rates and "CAD" in rates:
            rate = float(rates["USD"]) / float(rates["CAD"])
        elif str(state.get("account_currency", "")).upper() == "CAD" and "USD" in rates:
            rate = float(rates["USD"])
        elif str(state.get("account_currency", "")).upper() == "USD" and "CAD" in rates:
            rate = 1.0 / float(rates["CAD"])
        elif str(state.get("account_currency", "")).upper() == "CAD":
            rate = float(state.get("usd_cad_rate") or 0.0)
        else:
            rate = 0.0
    except (TypeError, ValueError, ZeroDivisionError):
        rate = 0.0
    return (rate if rate > 0 else None), at


def _format_pct(value) -> str:
    try:
        return f"{float(value) * 100:+.2f}%"
    except (TypeError, ValueError):
        return "not available"


def _account_report(root: Path, account, now: datetime) -> tuple[list[str], float | None, tuple[float, datetime] | None]:
    live_paths = LivePaths(root, account.account_id)
    picker_paths = PickerPaths(root, account.account_id)
    live_state = _read_json(live_paths.state_path)
    config = {}
    if live_paths.config_path.is_file():
        try:
            config = load_live_config(live_paths.config_path)
        except (OSError, ValueError, TypeError, KeyError):
            config = {}
    config_budget = getattr(config, "trading_budget_usd", None)
    configured_budget = float(config_budget) if config_budget is not None else float(account.budget_usd)
    effective_budget = float(live_state.get("effective_budget_usd") or 0.0)
    unallocated = float(live_state.get("unallocated_profit_usd") or 0.0)
    cash = live_state.get("spendable_usd")
    if cash is None:
        cash = live_state.get("cash_usd")
    invested = live_state.get("invested_usd")
    account_value = None
    if isinstance(cash, (int, float)) and isinstance(invested, (int, float)):
        account_value = max(0.0, float(cash) + float(invested))
    elif isinstance(live_state.get("available_bot_usd"), (int, float)):
        account_value = max(0.0, float(live_state["available_bot_usd"]))

    active = load_active(picker_paths.active_selection_path)
    active_rows = [row for row in (active.symbols if active else []) if not row.exit_only]
    active_order = [row.symbol for row in active_rows]
    current_settings = {
        row.symbol: (row.buy_rise, row.sell_drop) for row in active_rows
    }
    pending = load_pending(picker_paths.pending_selection_path)
    manual = _read_json(picker_paths.state_dir / "manual_list.json")
    manual_symbols = [str(row.get("symbol")) for row in manual.get("symbols", []) if row.get("symbol")]
    workflow = _read_json(picker_paths.state_dir / "manual_workflow.json")
    manual_sim = _read_json(picker_paths.state_dir / "manual_simulation.json")
    rank_status = _read_json(picker_paths.last_rank_status_path)
    rank_report = _latest_rank_report(picker_paths)
    proposed = list(rank_report.get("selected") or [])
    ranked_by_symbol = {
        str(row.get("symbol")): row
        for row in (rank_report.get("ranked") or [])
        if isinstance(row, dict) and row.get("symbol")
    }

    label = account.alias or account.account_id
    lines = [
        f"{label} ({account.account_id})",
        f"  Source: {account.stock_source.title()} · setup: {account.setup_status}",
        f"  Configured USD budget: ${configured_budget:,.2f}; effective: "
        f"${effective_budget:,.2f}; unallocated profit above cap: ${unallocated:,.2f}",
        f"  Current active list: {', '.join(active_order) or '(none)'}",
    ]
    if account.setup_status != "ready":
        lines.append("  Status: waiting for a valid first simulation; account remains inactive.")
    if pending is not None and pending.status == "pending":
        lines.append(
            f"  Queued for {pending.apply_after}: "
            + ", ".join(
                f"{row.symbol} ({row.buy_rise * 100:g}% buy / {row.sell_drop * 100:g}% sell)"
                for row in pending.symbols
            )
        )
    else:
        lines.append("  9:30 AM change: no valid change is currently queued.")
    if proposed:
        lines.append("  Own-buy-and-hold edge is diagnostic only, not a selection gate.")

    if account.stock_source == "manual":
        lines.append(f"  Manual list and priority: {' → '.join(manual_symbols) or '(not saved)'}")
        if workflow.get("status") == "needs_temporary_settings":
            lines.append(
                "  User input needed for: "
                + ", ".join(workflow.get("unresolved_symbols") or [])
                + "; suggested defaults are 2% buy / 4% sell."
            )
        if manual_sim:
            lines.append(
                f"  Manual simulation: {manual_sim.get('reason', 'not available')} · "
                f"optimize {manual_sim.get('optimize_window', 'n/a')} · "
                f"score {manual_sim.get('score_window', 'n/a')}"
            )
            combined = manual_sim.get("combined") or {}
            if combined:
                lines.append(
                    f"  Combined latest-month result: {_format_pct(combined.get('return_pct'))}; "
                    f"fees ${float(combined.get('fees_paid_usd') or 0):,.2f}; "
                    f"slippage ${float(combined.get('slippage_paid_usd') or 0):,.2f}; "
                    f"shared extra cash ${float(combined.get('shared_extra_cash_usd') or 0):,.2f}."
                )
                for symbol in manual_symbols:
                    lines.append(
                        f"  Simulated {symbol}: {int((combined.get('base_shares') or {}).get(symbol, 0))} "
                        f"base + {int((combined.get('extra_shares') or {}).get(symbol, 0))} extra shares."
                    )
            previous = manual_sim.get("previous_settings") or {}
            for row in manual_sim.get("per_symbol") or []:
                old = previous.get(str(row.get("symbol")), {})
                lines.append(
                    f"    {row.get('symbol')}: buy "
                    f"{float(old['buy_rise']) * 100:g}% → "
                    f"{float(row.get('buy_rise') or 0) * 100:g}%" if old.get("buy_rise") is not None else
                    f"    {row.get('symbol')}: buy {float(row.get('buy_rise') or 0) * 100:g}%"
                )
                lines[-1] += (
                    f", sell {float(old['sell_drop']) * 100:g}% → "
                    f"{float(row.get('sell_drop') or 0) * 100:g}%"
                    if old.get("sell_drop") is not None else
                    f", sell {float(row.get('sell_drop') or 0) * 100:g}%"
                )
                lines[-1] += (
                    f", latest-month result {_format_pct(row.get('individual_return'))}; "
                    f"fees ${float(row.get('fees_paid') or 0):,.2f}; "
                    f"slippage ${float(row.get('slippage_paid') or 0):,.2f}."
                )
        if proposed:
            lines.append("  Automatic picker recommendations (review only):")
            for index, row in enumerate(proposed[:5], start=1):
                lines.append(
                    f"    {index}. {row.get('symbol')}: buy {float(row.get('buy_rise') or 0) * 100:g}%, "
                    f"sell {float(row.get('sell_drop') or 0) * 100:g}%, "
                    f"strategy {_format_pct(row.get('strategy_return'))}, "
                    f"edge {_format_pct(row.get('edge'))}."
                )
    else:
        if proposed:
            selected_symbols = [str(row.get("symbol")) for row in proposed[:5]]
            lines.append(
                "  Automatic list changes: "
                f"kept {', '.join(x for x in selected_symbols if x in active_order) or 'none'}; "
                f"added {', '.join(x for x in selected_symbols if x not in active_order) or 'none'}; "
                f"removed {', '.join(x for x in active_order if x not in selected_symbols) or 'none'}."
            )
            lines.append("  Proposed automatic list and priority:")
            for index, row in enumerate(proposed[:5], start=1):
                ranked = ranked_by_symbol.get(str(row.get("symbol")), {})
                months = row.get("monthly_results") or ranked.get("monthly_results") or []
                latest = months[-1] if months else {}
                lines.append(
                    f"    {index}. {row.get('symbol')}: {int(row.get('shares_budget') or 0)} estimated shares"
                    f"{' (VOO fallback)' if row.get('fallback') else ''}; "
                    f"buy {float(row.get('buy_rise') or 0) * 100:g}%, "
                    f"sell {float(row.get('sell_drop') or 0) * 100:g}%, "
                    f"strategy {_format_pct(row.get('strategy_return'))}, "
                    f"compounded {_format_pct(row.get('compounded_return'))}, "
                    f"edge {_format_pct(row.get('edge'))} vs B&H, "
                    f"latest-month fees ${float(latest.get('fees_paid') or 0):,.2f}, "
                    f"slippage ${float(latest.get('slippage_paid') or 0):,.2f}."
                )
        elif rank_report.get("fallback"):
            fallback = rank_report["fallback"]
            lines.append(f"  VOO fallback: {fallback.get('reason', 'evaluated')}; {fallback.get('symbol', 'VOO')}.")
        if rank_report.get("months"):
            lines.append("  Six score months: " + ", ".join(str(item) for item in rank_report["months"]))
            if rank_report["months"]:
                lines.append("  Optimization windows: " + "; ".join(
                    f"{item.get('month')}: {item.get('optimize')}" for item in rank_report["months"]
                ))
        if rank_report.get("apply_after"):
            lines.append(f"  Proposed apply time: {rank_report['apply_after']}")

    if active_rows:
        allocation = AllocationStore(live_paths.allocation_path).load()
        if allocation is not None:
            for symbol in allocation.priority:
                sleeve = allocation.sleeves.get(symbol)
                if sleeve:
                    lines.append(
                        f"  Active allocation {symbol}: {sleeve.base_shares} base + "
                        f"{sleeve.extra_shares} extra shares; reserved ${sleeve.reserved_cash:,.2f}."
                    )
            lines.append(
                "  Extra-share pool inside bot budget, after base-share reserves: "
                f"${allocation.extra_cash_pool_usd:,.2f} USD."
            )
    if current_settings:
        lines.append("  Active buy/sell settings: " + "; ".join(
            f"{symbol} {buy * 100:g}% / {sell * 100:g}%" for symbol, (buy, sell) in current_settings.items()
        ))
    calibration_path = root / "state_picker" / "slippage_calibration.json"
    calibration = _read_json(calibration_path)
    commission_plan = str(calibration.get("commission_plan") or "fixed")
    commission_source = str(calibration.get("commission_plan_source") or "conservative_fixed_default").replace("_", " ")
    if active_rows:
        lines.append(
            f"  Simulation fee model: IBKR US stocks ({commission_plan} commission plan, "
            f"{commission_source}); separate buy and sell slippage assumptions."
        )
    if rank_status.get("status") == "failed" or workflow.get("status") == "failed":
        lines.append(
            "  Latest issue: " + str(workflow.get("last_error") or rank_status.get("reason") or "simulation failed")
        )
    known_fees, fee_fill_count = _recent_fill_costs(live_paths, now)
    if known_fees is None:
        lines.append("  Actual IBKR commissions from fills: not available yet.")
    else:
        lines.append(f"  Actual IBKR commissions from {fee_fill_count} fills (USD): ${known_fees:,.2f}.")
    lines.append(
        f"  Slippage assumptions: buy {current_slippage_bps(root, 'BUY'):g} bps, "
        f"sell {current_slippage_bps(root, 'SELL'):g} bps. "
        f"Measured medians: buy {calibration.get('measured_buy_median_bps') if calibration.get('measured_buy_median_bps') is not None else 'not enough fills'} bps "
        f"({calibration.get('buy_fill_count', 0)} fills); sell "
        f"{calibration.get('measured_sell_median_bps') if calibration.get('measured_sell_median_bps') is not None else 'not enough fills'} bps "
        f"({calibration.get('sell_fill_count', 0)} fills)."
    )

    fx, fx_at = _report_fx_rate(live_state)
    usable_fx = None
    if fx is not None and fx_at is not None:
        age = now.astimezone(timezone.utc) - fx_at.astimezone(timezone.utc)
        if timedelta(0) <= age <= FX_MAX_AGE:
            usable_fx = (fx, fx_at, age > FX_STALE_AFTER)
    return lines, account_value, usable_fx


def build_monday_summary(project_root: Path, *, now: datetime) -> dict:
    """Create the one plain-text report that states what is ready for 9:30."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    root = Path(project_root)
    accounts = AccountRegistry(root / "bot_accounts.json").load()
    cycle = weekly_cycle_id(now)
    account_lines = []
    totals_usd = 0.0
    all_values_known = bool(accounts)
    usable_rates = []
    for account in sorted(accounts.values(), key=lambda item: item.account_id):
        try:
            lines, value, fx = _account_report(root, account, now)
        except Exception as exc:  # one broken account must not hide other account status
            label = account.alias or account.account_id
            lines = [
                f"{label} ({account.account_id})",
                f"  Report could not read this account's saved state: {type(exc).__name__}: {exc}",
                "  No account value or conversion was added to combined totals.",
            ]
            value, fx = None, None
        account_lines.extend([*lines, ""])
        if value is None:
            all_values_known = False
        else:
            totals_usd += value
        if fx is not None:
            usable_rates.append(fx)

    lines = [f"Weekend picker report · Monday {cycle}", "", "All bot accounts"]
    lines.append(
        f"  Combined bot value (USD): ${totals_usd:,.2f}"
        if all_values_known else
        f"  Combined bot value (USD): at least ${totals_usd:,.2f}; one or more accounts have no saved value yet."
    )
    if usable_rates:
        rate, at, stale = max(usable_rates, key=lambda item: item[1])
        age = now.astimezone(timezone.utc) - at.astimezone(timezone.utc)
        cad_total = totals_usd * rate
        stale_label = " (stale last-known rate)" if stale else ""
        lines.append(f"  Combined bot value (CAD): ${cad_total:,.2f}{stale_label}")
        lines.append(
            f"  FX used: 1 USD = {rate:.5f} CAD; timestamp {at.astimezone(ET):%Y-%m-%d %H:%M %Z}; "
            f"age {age.total_seconds() / 3600:.1f} hours."
        )
    else:
        lines.extend([
            "  Combined bot value (CAD): omitted; no USD/CAD rate is available from the last five days.",
            "  FX used: none.",
        ])
    lines.extend([
        "",
        "This is the final weekend status before the 9:30 AM US market open.",
        "Changes apply only when a valid account-specific pending update is queued.",
        "",
        *account_lines,
    ])
    return {"cycle_id": cycle, "body": "\n".join(lines).rstrip() + "\n"}


def send_monday_summary_if_due(
    project_root: Path,
    *,
    now: datetime,
    sender: Callable[[str, str], bool],
) -> str:
    """Send once per Monday cycle, recording success so restarts cannot duplicate it."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(ET)
    if local.weekday() != 0 or not (local.hour == 9 and local.minute < 30):
        return "not_due"
    root = Path(project_root)
    status_path = root / "picker_monday_summary_status.json"
    old = _read_json(status_path)
    cycle = weekly_cycle_id(now)
    if old.get("cycle_id") == cycle and old.get("status") == "sent":
        return "already_sent"
    report = build_monday_summary(root, now=now)
    try:
        sent = bool(sender(f"[PICKER] Monday account summary · {cycle}", report["body"]))
        status = {"cycle_id": cycle, "status": "sent" if sent else "send_failed",
                  "attempted_at_utc": now.astimezone(timezone.utc).isoformat()}
        if not sent:
            status["error"] = "email sender did not confirm delivery"
    except Exception as exc:  # noqa: BLE001 - leave this cycle retryable
        status = {"cycle_id": cycle, "status": "send_failed",
                  "attempted_at_utc": now.astimezone(timezone.utc).isoformat(),
                  "error": f"{type(exc).__name__}: {exc}"}
        _write_json(status_path, status)
        return "send_failed"
    _write_json(status_path, status)
    return status["status"]


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, payload)
