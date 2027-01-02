"""One-time paper flatten + whole-account sleeve redistrib (ops helper).

Keeps current live symbols.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from app.live.config import LiveConfig, load_live_config, update_live_config
from app.live.control_plane import update_json_object
from app.live.queue import PendingIntentStore
from app.live.order_time import broker_requires_order_time_recheck, order_session_open_now
from app.live.session import is_us_equity_rth, next_rth_open
from app.paths import LivePaths
@dataclass(frozen=True)
class ResetPlan:
    symbols: list[str]
    positions_to_sell: dict[str, float]
    total_cash: float
    available_funds: float
    sleeve_cash: dict[str, float]
    backup_dir: Path | None = None


def backup_live_files(paths: LivePaths, backup_root: Path) -> Path:
    """Copy config/state/last_cycle/queue into a timestamped backup dir."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = Path(backup_root) / f"ovh-reset-bak-{stamp}"
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("config.json", "state.json", "last_cycle.json", "queue.json"):
        src = paths.state_dir / name
        if src.is_file():
            shutil.copy2(src, dest / name)
    return dest


def build_flat_assets(
    symbols: Sequence[str],
    sleeve_cash: Mapping[str, float],
    *,
    existing: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Zero shares/peaks/troughs; assign redistributed cash per sleeve."""
    out: dict[str, dict[str, Any]] = {}
    prev = existing or {}
    for sym in symbols:
        prior = dict(prev.get(sym) or {})
        out[sym] = {
            "cash": float(sleeve_cash.get(sym, 0.0)),
            "shares": 0.0,
            "peak": None,
            "trough": None,
            "last_price": prior.get("last_price"),
        }
    return out


def redistribute_sleeve_cash(
    symbols: Sequence[str],
    prices: Mapping[str, float],
    available_funds: float,
) -> dict[str, float]:
    """Equal cash labels across the live book (account-cash mode ignores these for sizing).

    ``prices`` is accepted for API compat with older callers; equal split does not
    use priority whole-share stretch (that path oversized some sleeves vs others).
    """
    del prices  # equal split; kept in signature for callers/tests
    syms = [str(s).strip() for s in symbols if str(s).strip()]
    if not syms:
        return {}
    pool = max(0.0, float(available_funds))
    each = pool / float(len(syms))
    return {s: each for s in syms}


def apply_state_reset(
    paths: LivePaths,
    *,
    symbols: Sequence[str],
    total_cash: float,
    sleeve_cash: Mapping[str, float],
    use_account_cash: bool = True,
    trading_budget_usd: float | None = None,
) -> LiveConfig:
    """Rewrite live config + flat state; clear order queue."""
    config = load_live_config(paths.config_path)
    config.symbols = list(symbols)
    config.total_cash = float(total_cash)
    config.use_account_cash = bool(use_account_cash)
    if trading_budget_usd is not None:
        config.trading_budget_usd = float(trading_budget_usd)
    # Keep SymbolParams entries aligned with symbols.
    by_sym = {a.symbol: a for a in config.assets}
    from app.live.config import SymbolParams

    config.assets = [by_sym.get(s) or SymbolParams(symbol=s) for s in config.symbols]
    desired_symbols = list(config.symbols)
    desired_assets = list(config.assets)

    def mutate_config(current):
        current.symbols = list(desired_symbols)
        current.total_cash = float(total_cash)
        current.use_account_cash = bool(use_account_cash)
        if trading_budget_usd is not None:
            current.trading_budget_usd = float(trading_budget_usd)
        current.assets = list(desired_assets)

    config = update_live_config(paths.config_path, mutate_config)

    def mutate_state(raw: dict[str, Any]) -> None:
        assets = build_flat_assets(config.symbols, sleeve_cash, existing=raw.get("assets") or {})
        raw["assets"] = assets
        raw["cash_usd"] = float(total_cash)

    update_json_object(paths.state_path, mutate_state, default={})

    PendingIntentStore(paths.queue_path).clear()
    return config


def longs_to_sell(
    positions: Mapping[str, float],
    symbols: Sequence[str] | None = None,
) -> dict[str, float]:
    """Positive broker qty to flatten.

    When ``symbols`` is provided, only those names; otherwise every long
    (full account flatten).
    """
    want = {str(s) for s in symbols} if symbols is not None else None
    out: dict[str, float] = {}
    for sym, qty in positions.items():
        q = float(qty)
        if q <= 1e-9:
            continue
        if want is not None and sym not in want:
            continue
        out[str(sym)] = q
    return out


def wait_until_rth(*, now_fn: Callable[[], datetime] | None = None, sleep_fn=time.sleep) -> datetime:
    """Block until US equity regular hours (poll every 30s)."""
    now = now_fn or (lambda: datetime.now(timezone.utc))
    while True:
        ts = now()
        if is_us_equity_rth(ts):
            return ts
        nxt = next_rth_open(ts)
        # Sleep until open, but wake every 30s so clock skew / early open is fine.
        delay = min(30.0, max(1.0, (nxt - ts).total_seconds()))
        sleep_fn(delay)


def systemctl(args: Sequence[str], *, dry_run: bool) -> None:
    cmd = ["systemctl", *args]
    print("systemctl:", " ".join(cmd), "(dry_run)" if dry_run else "")
    if dry_run:
        return
    subprocess.check_call(cmd)


def flatten_longs(
    broker: Any,
    to_sell: Mapping[str, float],
    *,
    dry_run: bool,
    timeout_sec: float = 180.0,
    sleep_fn=time.sleep,
    audit=None,
    order_submitter=None,
    audit_actor: str = "user",
    audit_cause: str = "manual_full_exit",
    audit_reason: str = "User requested full exit",
) -> None:
    """Market-sell each long and poll until those symbols are flat."""
    if not to_sell:
        print("flatten: nothing to sell")
        return
    submit_order = order_submitter or broker.place_market_order
    for sym, qty in to_sell.items():
        q = float(qty)
        print(f"flatten: SELL {sym} x {q}")
        if dry_run:
            continue
        if broker_requires_order_time_recheck(broker) and not order_session_open_now():
            raise RuntimeError("Refusing to flatten because the regular session closed before order submission")
        result = submit_order(sym, "SELL", q)
        if audit is not None:
            from app.audit.fills import record_broker_order
            from app.fees import default_ibkr_us_stock_schedule, estimate_equity_order_fees
            get_price = getattr(broker, "get_last_price", None)
            price = float(get_price(sym) or 0.0) if callable(get_price) else 0.0
            record_broker_order(audit, result, symbol=sym, side="SELL", quantity=q,
                                expected_price=price if price > 0 else None,
                                reason=audit_reason, sleeve="Both",
                                estimated_fees=estimate_equity_order_fees(
                                    "SELL", q, price, default_ibkr_us_stock_schedule())["total"] if price > 0 else None,
                                actor=audit_actor, cause=audit_cause)
        print(f"  order {result.order_id} status={result.status}")
        ib = getattr(broker, "ib", None)
        if ib is not None and hasattr(ib, "sleep"):
            ib.sleep(1)

    if dry_run:
        return

    deadline = time.time() + float(timeout_sec)
    symbols = list(to_sell)
    while time.time() < deadline:
        ib = getattr(broker, "ib", None)
        if ib is not None and hasattr(ib, "sleep"):
            ib.sleep(1)
        else:
            sleep_fn(1)
        pos = broker.get_positions()
        left = longs_to_sell(pos, symbols)
        if not left:
            print("flatten: all flat")
            return
        print(f"flatten: waiting on {left}")
    raise RuntimeError(f"flatten timeout; still long: {longs_to_sell(broker.get_positions(), symbols)}")


def cancel_open_orders(broker: Any, *, dry_run: bool) -> None:
    ib = getattr(broker, "ib", None)
    if ib is None or not hasattr(ib, "openTrades"):
        return
    trades = list(ib.openTrades())
    print(f"cancel_open_orders: n={len(trades)}")
    if dry_run:
        return
    for trade in trades:
        try:
            ib.cancelOrder(trade.order)
        except Exception as exc:  # noqa: BLE001
            print(f"  cancel failed: {exc}")
    if hasattr(ib, "sleep"):
        ib.sleep(1)


def plan_reset(
    *,
    symbols: Sequence[str],
    positions: Mapping[str, float],
    prices: Mapping[str, float],
    equity: float,
    available_funds: float,
    flatten_all: bool = True,
) -> ResetPlan:
    # Sell every broker long by default so leftover names outside the book
    # cannot leave the account uneven after reset.
    sells = longs_to_sell(positions, None if flatten_all else symbols)
    # Sleeve labels use native equity (equal). Live buys size from spendable_usd.
    pool = max(0.0, float(equity))
    sleeve = redistribute_sleeve_cash(symbols, prices, pool)
    return ResetPlan(
        symbols=list(symbols),
        positions_to_sell=sells,
        total_cash=float(equity),
        available_funds=float(available_funds),
        sleeve_cash=sleeve,
    )
