"""Per-account weekly picker runs with shared read-only market data."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from app.accounts import AccountRegistry, BotAccount
from app.audit import AuditLog
from app.live.config import load_live_config
from app.paths import LivePaths, PickerPaths
from app.picker.active import load_active
from app.picker.bars import HourlyBarProvider
from app.picker.manual_retry import manual_attempt_due, run_scheduled_manual_attempt
from app.picker.run import RankingRunResult, run_ranking
from app.picker.schedule import should_run_account, weekly_cycle_id
from app.picker.sp500 import Sp500Constituent


@dataclass(frozen=True)
class AccountRankingOutcome:
    account_id: str
    alias: str
    status: str
    result: RankingRunResult | None = None
    error: str = ""


def _read_status(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_status(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def notify_manual_settings_required(
    project_root: Path,
    *,
    now: datetime,
    sender: Callable[[Path, str, str, str], bool] | None = None,
) -> list[str]:
    """Email once when a ready Manual account needs values after its cutoff."""
    from app.picker.notify import send_account_event_email

    root = Path(project_root)
    registry = AccountRegistry(root / "bot_accounts.json")
    cycle_id = weekly_cycle_id(now)
    deliver = sender or send_account_event_email
    sent_accounts = []
    for account in registry.load().values():
        if account.stock_source != "manual" or account.setup_status != "ready":
            continue
        workflow_path = PickerPaths(root, account.account_id).state_dir / "manual_workflow.json"
        workflow = _read_status(workflow_path)
        if workflow.get("status") != "needs_temporary_settings":
            continue
        if workflow.get("blocked_email_cycle") == cycle_id:
            continue
        unresolved = ", ".join(workflow.get("unresolved_symbols") or []) or "unknown stock"
        try:
            sent = deliver(
                root, account.account_id, "Manual settings need your input",
                f"The latest simulation did not find settings for {unresolved}. "
                "Enter settings from 1% to 15% in 0.5% steps. Suggested starting values: 2% buy / 4% sell.",
            )
        except Exception:  # noqa: BLE001 - failed delivery remains retryable
            sent = False
        if sent:
            workflow["blocked_email_cycle"] = cycle_id
            workflow["blocked_email_at_utc"] = now.astimezone(timezone.utc).isoformat()
            _write_status(workflow_path, workflow)
            sent_accounts.append(account.account_id)
    return sent_accounts


def run_configured_account_rankings(
    project_root: Path,
    *,
    now: datetime,
    sp500_loader: Callable[[], list[str]],
    bar_provider: HourlyBarProvider,
    send_email: bool = False,
    dry_run: bool = False,
    force: bool = False,
    profiles: Mapping[str, Sp500Constituent] | None = None,
    run_one: Callable[..., RankingRunResult] = run_ranking,
) -> list[AccountRankingOutcome]:
    """Run accounts independently; a bad account does not stop the others."""
    root = Path(project_root)
    registry = AccountRegistry(root / "bot_accounts.json")
    accounts = registry.load()
    outcomes: list[AccountRankingOutcome] = []
    cycle_id = weekly_cycle_id(now)
    for account_id, account in sorted(accounts.items()):
        picker_paths = PickerPaths(root, account_id)
        status = _read_status(picker_paths.last_rank_status_path)
        is_new = account.setup_status != "ready"
        picker_is_new = is_new and account.stock_source == "automatic"
        automatic_due = force or should_run_account(
            now, is_new=picker_is_new, last_status=status
        )
        manual_due = account.stock_source == "manual" and manual_attempt_due(
            picker_paths, now=now, is_new_account=is_new
        )
        if not automatic_due and not manual_due:
            outcomes.append(AccountRankingOutcome(account_id, account.alias, "not_due"))
            continue
        try:
            config_path = LivePaths(root, account_id).config_path
            configured_budget = account.budget_usd
            if config_path.is_file():
                config = load_live_config(config_path)
                if config.trading_budget_usd is not None:
                    configured_budget = config.trading_budget_usd
                elif config.total_cash > 0:
                    configured_budget = config.total_cash
            active = load_active(picker_paths.active_selection_path)
            active_symbols = [
                row.symbol for row in (active.symbols if active else []) if not row.exit_only
            ]
            result = None
            final_status = "not_due"
            if automatic_due:
                try:
                    result = run_one(
                        as_of=now,
                        sp500_loader=sp500_loader,
                        bar_provider=bar_provider,
                        picker_paths=picker_paths,
                        active_symbols=active_symbols,
                        send_email=False,
                        dry_run=dry_run,
                        book_cash=float(configured_budget),
                        profiles=profiles,
                        queue_pending=(account.stock_source == "automatic"),
                    )
                    complete = bool(result.ok and not result.aborted)
                    final_status = (
                        "review_ready" if complete and account.stock_source == "manual"
                        else "success" if complete and account.stock_source == "automatic"
                        else "failed"
                    )
                    _write_status(
                        picker_paths.last_rank_status_path,
                        {
                            "status": final_status,
                            "reason": "manual_review_only" if account.stock_source == "manual" else "",
                            "cycle_id": cycle_id,
                            "run_id": result.run_id,
                            "selected": [row.symbol for row in result.selected],
                            "pending_written": result.pending_written,
                            "at_utc": datetime.now(timezone.utc).isoformat(),
                        },
                    )
                    if is_new and complete and account.stock_source == "automatic" and not dry_run:
                        updated = dict(accounts)
                        updated[account_id] = BotAccount(
                            account_id=account.account_id,
                            alias=account.alias,
                            budget_usd=account.budget_usd,
                            stock_source=account.stock_source,
                            setup_status="ready",
                        )
                        registry.save(updated)
                        accounts = updated
                except Exception as exc:  # one research failure must not block manual work
                    final_status = "failed"
                    _write_status(
                        picker_paths.last_rank_status_path,
                        {"status": "failed", "reason": f"{type(exc).__name__}: {exc}",
                         "cycle_id": cycle_id, "at_utc": datetime.now(timezone.utc).isoformat()},
                    )

            if account.stock_source == "manual":
                manual_status, _manual_report = run_scheduled_manual_attempt(
                    root, account, now=now, provider=bar_provider,
                    budget_usd=float(configured_budget),
                )
                if result is None and manual_status not in {
                    "retry_interval_not_elapsed", "already_ready", "cutoff",
                    "market_attempt_limit", "after_hours_attempt_limit", "manual_list_missing",
                }:
                    final_status = f"manual_{manual_status}"
            AuditLog(LivePaths(root, account_id).audit_log_path).append(
                "picker_run", {
                    "source": "Manual" if account.stock_source == "manual" else "Automatic",
                    "status": final_status,
                    "symbols": [row.symbol for row in result.selected] if result else [],
                    "run_id": result.run_id if result else None,
                    "fallback": _read_status(Path(result.report_path)) .get("fallback") if result and result.report_path else None,
                    "decision": "Weekly picker review completed" if final_status in {"success", "review_ready"}
                    else "Weekly picker needs another attempt",
                    "reason": "; ".join(filter(None, [result.email_subject if result and not result.ok else "",
                                                            result.email_body if result and result.aborted else ""])),
                },
                actor="scheduler",
                cause="picker_review",
            )
            outcomes.append(AccountRankingOutcome(account_id, account.alias, final_status, result))
        except Exception as exc:  # account failures are isolated
            _write_status(
                picker_paths.last_rank_status_path,
                {
                    "status": "failed",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "cycle_id": cycle_id,
                    "at_utc": datetime.now(timezone.utc).isoformat(),
                },
            )
            AuditLog(LivePaths(root, account_id).audit_log_path).append(
                "picker_run", {"source": "Manual" if account.stock_source == "manual" else "Automatic",
                               "status": "failed", "decision": "Weekly picker failed",
                               "reason": f"{type(exc).__name__}: {exc}"},
                actor="scheduler", cause="picker_review")
            outcomes.append(
                AccountRankingOutcome(account_id, account.alias, "failed", error=f"{type(exc).__name__}: {exc}")
            )

    # The compatibility parameter remains for old callers, but retry/ranking
    # attempts never send mail. The dedicated Monday report owns picker email.
    return outcomes
