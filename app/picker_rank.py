"""CLI: weekend S&P 500 ranking job.

Usage:
  python -m app.picker_rank --dry-run
  python -m app.picker_rank --as-of 2026-10-11 --no-email
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.request import urlopen

from app.live.config import load_live_config
from app.accounts import AccountRegistry
from app.paths import LivePaths, PickerPaths, ROOT
from app.picker.active import load_active
from app.picker.account_runs import run_configured_account_rankings
from app.picker.bars import CachingHourlyBarProvider
from app.picker.ibkr_bars import IbkrHourlyBarProvider
from app.picker.run import run_ranking
from app.picker.manual_retry import manual_attempt_due
from app.picker.schedule import should_run_account, weekly_cycle_id
from app.picker.sp500 import load_sp500_constituents, profiles_by_symbol

ET = ZoneInfo("America/New_York")
WIKI_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
# Never share live-worker (1) / dashboard (9). .env often sets IB_CLIENT_ID=1 —
# picker must force its own id (and fall back if that slot is busy).
PICKER_CLIENT_ID_DEFAULT = 7
PICKER_CLIENT_ID_FALLBACKS = (7, 17, 27, 37)
PICKER_CONNECT_ATTEMPTS = 4
PICKER_CONNECT_SLEEP_SEC = 15
PICKER_RUN_ATTEMPTS = 3
PICKER_RUN_SLEEP_SEC = 60


def _parse_as_of(raw: str | None) -> date:
    if not raw:
        return datetime.now(tz=ET).date()
    return date.fromisoformat(raw)


def _wiki_fetcher() -> str:
    # Wikipedia blocks bare urllib user-agents with HTTP 403.
    from urllib.request import Request

    req = Request(
        WIKI_URL,
        headers={
            "User-Agent": (
                "autonomous-trade-alerts/1.0 "
                "(S&P constituent cache; local trading bot)"
            ),
            "Accept": "text/html",
        },
    )
    with urlopen(req, timeout=60) as resp:  # noqa: S310 — public Wikipedia
        return resp.read().decode("utf-8", errors="replace")


def _fixture_provider_from_env():
    """CI escape hatch: PICKER_FIXTURE_BARS=path.json mapping symbol -> [[iso, close], ...]."""
    path = os.environ.get("PICKER_FIXTURE_BARS")
    if not path:
        return None
    import json
    from datetime import datetime as dt

    from app.picker.bars import FixtureBarProvider

    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    series = {}
    for symbol, rows in raw.items():
        series[symbol] = [
            (dt.fromisoformat(ts.replace("Z", "+00:00")), float(px)) for ts, px in rows
        ]
    return FixtureBarProvider(series=series)


# The timer calls this every 15 minutes; account policy decides which work is due.
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Weekly S&P 500 picker ranking")
    parser.add_argument("--dry-run", action="store_true", help="Write report only; no pending")
    parser.add_argument("--as-of", default=None, help="YYYY-MM-DD (Eastern calendar date)")
    parser.add_argument("--no-email", action="store_true", help="Skip SMTP send")
    parser.add_argument("--force", action="store_true", help="Deprecated compatibility option")
    parser.add_argument(
        "--project-root",
        default=None,
        help="Override project root (default: repo root)",
    )
    args = parser.parse_args(argv)

    root = Path(args.project_root) if args.project_root else ROOT
    picker_paths = PickerPaths(project_root=root)
    as_of = _parse_as_of(args.as_of)

    now_et = datetime.now(tz=ET)
    force_requested = (
        args.force or args.dry_run or args.as_of is not None
        or os.environ.get("PICKER_FORCE") == "1"
    )
    configured_accounts = AccountRegistry(root / "bot_accounts.json").load()
    if not force_requested:
        if configured_accounts:
            due = False
            for account_id, account in configured_accounts.items():
                account_status_path = PickerPaths(root, account_id).last_rank_status_path
                try:
                    account_status = json.loads(account_status_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    account_status = {}
                automatic_due = should_run_account(
                    now_et,
                    is_new=(account.setup_status != "ready" and account.stock_source == "automatic"),
                    last_status=account_status if isinstance(account_status, dict) else {},
                )
                manual_due = account.stock_source == "manual" and manual_attempt_due(
                    PickerPaths(root, account_id),
                    now=now_et,
                    is_new_account=account.setup_status != "ready",
                )
                if automatic_due or manual_due:
                    due = True
                    break
        else:
            try:
                legacy_status = json.loads(picker_paths.last_rank_status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                legacy_status = {}
            due = should_run_account(
                now_et,
                is_new=False,
                last_status=legacy_status if isinstance(legacy_status, dict) else {},
            )
        if configured_accounts and not args.no_email and not args.dry_run:
            from app.picker.account_runs import notify_manual_settings_required

            notify_manual_settings_required(root, now=now_et)
        if not due:
            print("picker_not_due; next check in 15 minutes")
            return 0

    active = load_active(picker_paths.active_selection_path)
    active_symbols = [s.symbol for s in active.symbols if not s.exit_only] if active else []

    book_cash = 1000.0
    live_cfg_path = LivePaths(project_root=root).config_path
    if live_cfg_path.is_file():
        try:
            live_cfg = load_live_config(live_cfg_path)
            if live_cfg.trading_budget_usd is not None:
                book_cash = float(live_cfg.trading_budget_usd)
            else:
                book_cash = float(live_cfg.total_cash)
        except (OSError, TypeError, ValueError, KeyError):
            book_cash = 1000.0

    last_error: str | None = None
    for attempt in range(1, PICKER_RUN_ATTEMPTS + 1):
        broker = None
        try:
            fixture = _fixture_provider_from_env()
            if fixture is not None:
                provider = fixture
                print("bar_provider=fixture_env")
            else:
                broker, client_id, port = _connect_picker_broker()
                provider = IbkrHourlyBarProvider(broker)
                print(f"bar_provider=ibkr port={port} client_id={client_id} attempt={attempt}")

            constituents = load_sp500_constituents(picker_paths.sp500_cache_path, _wiki_fetcher)
            profiles = profiles_by_symbol(constituents)

            def sp500_loader() -> list[str]:
                return [c.symbol for c in constituents]

            configured_accounts = AccountRegistry(root / "bot_accounts.json").load()
            if configured_accounts:
                now = datetime.now(tz=ET) if args.as_of is None else datetime.combine(as_of, datetime.min.time(), tzinfo=ET)
                outcomes = run_configured_account_rankings(
                    root,
                    now=now,
                    sp500_loader=sp500_loader,
                    bar_provider=CachingHourlyBarProvider(provider),
                    # Ranking attempts never send their own email. The separate
                    # Monday summary timer sends one combined report.
                    send_email=False,
                    dry_run=args.dry_run,
                    force=force_requested,
                    profiles=profiles,
                )
                for outcome in outcomes:
                    if outcome.result is not None:
                        print(
                            f"account={outcome.account_id} status={outcome.status} "
                            f"selected={[row.symbol for row in outcome.result.selected]} "
                            f"report={outcome.result.report_path}"
                        )
                    else:
                        print(f"account={outcome.account_id} status={outcome.status} error={outcome.error}")
                if not args.no_email and not args.dry_run:
                    from app.picker.account_runs import notify_manual_settings_required

                    notify_manual_settings_required(root, now=now)
                # Per-account failures are retried on the next 15-minute timer tick.
                return 0

            result = run_ranking(
                as_of=as_of,
                sp500_loader=sp500_loader,
                bar_provider=provider,
                picker_paths=picker_paths,
                active_symbols=active_symbols,
                send_email=False,
                dry_run=args.dry_run,
                book_cash=book_cash,
                profiles=profiles,
            )
            print(f"ok={result.ok} aborted={result.aborted} dry_run={result.dry_run}")
            print(f"run_id={result.run_id} pending_written={result.pending_written}")
            print(f"selected={[s.symbol for s in result.selected]}")
            if result.report_path:
                print(f"report={result.report_path}")
            _write_rank_status(
                picker_paths,
                {
                    "status": "dry_run" if result.dry_run else ("success" if result.ok and not result.aborted else "failed"),
                    "ok": bool(result.ok),
                    "run_id": result.run_id,
                    "cycle_id": weekly_cycle_id(datetime.now(ET)),
                    "pending_written": bool(result.pending_written),
                    "selected": [s.symbol for s in result.selected],
                    "attempt": attempt,
                    "at_utc": datetime.now(tz=timezone.utc).isoformat(),
                },
            )
            return 0 if result.ok or result.aborted else 1
        except Exception as exc:  # noqa: BLE001 — retry connect / ranking crashes
            last_error = f"{type(exc).__name__}: {exc}"
            print(f"picker_rank attempt {attempt}/{PICKER_RUN_ATTEMPTS} failed: {last_error}", file=sys.stderr)
            if attempt < PICKER_RUN_ATTEMPTS:
                time.sleep(PICKER_RUN_SLEEP_SEC)
        finally:
            if broker is not None and hasattr(broker, "ib") and hasattr(broker.ib, "disconnect"):
                try:
                    broker.ib.disconnect()
                except Exception:  # noqa: BLE001
                    pass

    _write_rank_status(
        picker_paths,
        {
            "status": "failed",
            "ok": False,
            "reason": "retries_exhausted",
            "error": last_error,
            "attempts": PICKER_RUN_ATTEMPTS,
            "at_utc": datetime.now(tz=timezone.utc).isoformat(),
        },
    )
    return 1


def _picker_client_ids() -> list[int]:
    """Primary picker id + fallbacks (never live-worker 1 / dashboard 9)."""
    primary = int(os.environ.get("PICKER_IB_CLIENT_ID", str(PICKER_CLIENT_ID_DEFAULT)))
    ordered = [primary, *[c for c in PICKER_CLIENT_ID_FALLBACKS if c != primary]]
    # Drop reserved ids if someone misconfigured env.
    return [c for c in ordered if c not in {1, 9}]


def _connect_picker_broker():
    """Connect with retries; rotate client ids on 'already in use' collisions."""
    from app.broker.ibkr import IbkrBroker

    port = int(os.environ.get("IB_PORT", "4002"))
    last_exc: Exception | None = None
    for client_id in _picker_client_ids():
        for attempt in range(1, PICKER_CONNECT_ATTEMPTS + 1):
            # Always overwrite — systemd EnvironmentFile often sets IB_CLIENT_ID=1.
            os.environ["IB_CLIENT_ID"] = str(client_id)
            try:
                broker = IbkrBroker(dry_run=True, port=port)
                return broker, client_id, port
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                msg = str(exc).lower()
                print(
                    f"picker IB connect failed client_id={client_id} "
                    f"attempt={attempt}/{PICKER_CONNECT_ATTEMPTS}: {exc}",
                    file=sys.stderr,
                )
                busy = "already in use" in msg or "client id" in msg or "clientid" in msg
                if busy:
                    break  # try next client id
                if attempt < PICKER_CONNECT_ATTEMPTS:
                    time.sleep(PICKER_CONNECT_SLEEP_SEC)
    raise RuntimeError(f"picker IB connect failed after retries: {last_exc}") from last_exc


def _write_rank_status(picker_paths: PickerPaths, status: dict) -> None:
    try:
        picker_paths.state_dir.mkdir(parents=True, exist_ok=True)
        picker_paths.last_rank_status_path.write_text(
            json.dumps(status, indent=2) + "\n", encoding="utf-8"
        )
    except OSError as exc:
        print(f"warn: could not write last_rank_status: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
