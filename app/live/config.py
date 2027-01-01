from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, TypeVar

from app.atomic import write_json_atomic
from app.live.control_plane import control_plane_lock
from app.live.modes import TradingMode, parse_mode

# Bootstrap only: empty until picker apply (or last active_selection).
# Do not hard-code MSFT/AAPL/SMH as the permanent universe.
_BOOTSTRAP_SYMBOLS: list[str] = []


@dataclass
class SymbolParams:
    symbol: str
    buy_rise_pct: float = 2.0
    sell_drop_pct: float = 4.0
    enabled: bool = True


@dataclass
class LiveConfig:
    mode: TradingMode = TradingMode.live_dry_run
    symbols: list[str] = field(default_factory=list)
    total_cash: float = 1000.0
    # Max USD the bot may keep invested (wallet). None means the operator has
    # not configured an explicit hard budget; order-enabled broker modes must
    # fail closed rather than inferring one from whole-account cash.
    trading_budget_usd: float | None = None
    assets: list[SymbolParams] = field(default_factory=list)
    trading_enabled: bool = True
    # When True, size buys from IBKR never-borrow cash (clamped by trading
    # budget), not a fixed per-sleeve paper cash book.
    use_account_cash: bool = True
    # Max broker order submits per symbol per Eastern calendar day
    # (hard block for that symbol + one alert). Adjustable from the dashboard.
    daily_order_cap: int = 5
    # IBKR API cannot place US equity fractionals (Error 10243 / R3).
    allow_fractional_default: bool = False
    fee_schedule_name: str = "default_ibkr_us_stock"
    alerts: dict = field(default_factory=lambda: {
        "fill": True,
        "reject": True,
        "disconnect": True,
        "risk_alert": True,
        "trading_stopped": True,
        "weekly_2fa": True,
        "picker_applied": True,
        "picker_stale": True,
    })

    def __post_init__(self) -> None:
        if not self.assets:
            self.assets = [SymbolParams(symbol=symbol) for symbol in self.symbols]


def explicit_trading_budget_required(config: LiveConfig) -> bool:
    """Whether this config can reach an order-enabled broker mode."""
    return config.mode in {
        TradingMode.broker_paper,
        TradingMode.live,
    }


def trading_budget_or_total_cash(config: LiveConfig) -> float:
    """Return the explicit USD budget, preserving zero as a real value.

    ``total_cash`` is only the legacy fallback for non-ordering simulation
    configurations. It must never be substituted when an operator has
    intentionally set ``trading_budget_usd`` to zero.
    """
    if config.trading_budget_usd is not None:
        return float(config.trading_budget_usd)
    return float(config.total_cash)


def symbols_from_active_selection(project_root: Path) -> list[str]:
    """Prefer last applied picker list (non-exit_only) when bootstrapping."""
    try:
        from app.picker.active import load_active
    except Exception:  # noqa: BLE001
        return list(_BOOTSTRAP_SYMBOLS)
    path = project_root / "state_picker" / "active_selection.json"
    active = load_active(path)
    if active is None or not active.symbols:
        return list(_BOOTSTRAP_SYMBOLS)
    live = [s.symbol for s in active.symbols if not s.exit_only]
    return live if live else [s.symbol for s in active.symbols]


def _default_payload(project_root: Path | None = None) -> dict:
    if project_root is None:
        from app.paths import ROOT
        root = ROOT
    else:
        root = project_root
    symbols = symbols_from_active_selection(root)
    cfg = LiveConfig(symbols=symbols)
    return {
        "mode": cfg.mode.value,
        "symbols": cfg.symbols,
        "total_cash": cfg.total_cash,
        "trading_budget_usd": cfg.trading_budget_usd,
        "assets": [asdict(asset) for asset in cfg.assets],
        "trading_enabled": cfg.trading_enabled,
        "use_account_cash": cfg.use_account_cash,
        "daily_order_cap": int(cfg.daily_order_cap),
        "allow_fractional_default": cfg.allow_fractional_default,
        "fee_schedule_name": cfg.fee_schedule_name,
        "alerts": dict(cfg.alerts),
    }


def save_live_config(path: Path, config: LiveConfig | None = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cfg = config or LiveConfig()
    payload = {
        "mode": cfg.mode.value if isinstance(cfg.mode, TradingMode) else str(cfg.mode),
        "symbols": list(cfg.symbols),
        "total_cash": cfg.total_cash,
        "trading_budget_usd": cfg.trading_budget_usd,
        "assets": [asdict(asset) for asset in cfg.assets],
        "trading_enabled": cfg.trading_enabled,
        "use_account_cash": cfg.use_account_cash,
        "daily_order_cap": int(cfg.daily_order_cap),
        "allow_fractional_default": cfg.allow_fractional_default,
        "fee_schedule_name": cfg.fee_schedule_name,
        "alerts": dict(cfg.alerts),
    }
    write_json_atomic(path, payload, backup=True)


T = TypeVar("T")


def update_live_config(path: Path, update: Callable[[LiveConfig], T]) -> LiveConfig | T:
    """Load, mutate, validate, and durably write config under the account lock.

    Unlike whole-object callers that save a previously loaded ``LiveConfig``,
    this helper rereads the current file inside the lock. Operator edits made
    while a worker cycle is running are therefore not overwritten merely
    because the worker needs to patch one worker-owned field.
    """
    path = Path(path)
    with control_plane_lock(path):
        config = load_live_config(path) if path.exists() else LiveConfig()
        result = update(config)
        save_live_config(path, config)
    return config if result is None else result


def load_live_config(path: Path) -> LiveConfig:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    assets = [SymbolParams(**row) for row in raw.get("assets", [])]
    symbols = list(raw.get("symbols") or [asset.symbol for asset in assets] or [])
    budget_raw = raw.get("trading_budget_usd", None)
    budget = float(budget_raw) if budget_raw is not None else None
    return LiveConfig(
        mode=parse_mode(raw.get("mode", TradingMode.live_dry_run.value)),
        symbols=symbols,
        total_cash=float(raw.get("total_cash", 1000.0)),
        trading_budget_usd=budget,
        assets=assets,
        trading_enabled=bool(raw.get("trading_enabled", True)),
        use_account_cash=bool(raw.get("use_account_cash", True)),
        daily_order_cap=int(raw.get("daily_order_cap", 5)),
        allow_fractional_default=bool(raw.get("allow_fractional_default", False)),
        fee_schedule_name=str(raw.get("fee_schedule_name", "default_ibkr_us_stock")),
        alerts=dict(raw.get("alerts") or LiveConfig().alerts),
    )


def bootstrap_live_state(state_dir: Path) -> None:
    """Create default live files if missing."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    config_path = state_dir / "config.json"
    if not config_path.exists():
        write_json_atomic(config_path, _default_payload(state_dir.parent))
    state_path = state_dir / "state.json"
    if not state_path.exists():
        write_json_atomic(state_path, {"assets": {}, "cash_usd": 1000.0})
    audit_dir = state_dir / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)
