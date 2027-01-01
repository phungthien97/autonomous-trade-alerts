"""Apply picker selection into state_live config.json (+ sleeve cash)."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from app.live.config import LiveConfig, SymbolParams, update_live_config
from app.live.control_plane import update_json_object
from app.picker.pending import PendingSymbol


def apply_to_live_config(
    config_path: Path,
    symbols: Sequence[PendingSymbol | dict],
    *,
    extra_symbols: Sequence[str] | None = None,
) -> LiveConfig:
    """Update live symbols + thresholds; preserve mode/trading_enabled/etc.

    ``symbols`` are the pending (target) names with buy_rise/sell_drop as fractions.
    ``extra_symbols`` (e.g. exit_only drops) are appended to ``config.symbols`` so the
    live worker can still process sells; they keep prior asset params when present.
    """
    path = Path(config_path)

    def mutate(cfg: LiveConfig) -> None:
        prior_by_symbol = {a.symbol: a for a in cfg.assets}
        new_assets: list[SymbolParams] = []
        target_symbols: list[str] = []

        for row in symbols:
            if isinstance(row, PendingSymbol):
                symbol = row.symbol
                buy_rise = row.buy_rise
                sell_drop = row.sell_drop
            else:
                symbol = str(row["symbol"])
                buy_rise = float(row["buy_rise"])
                sell_drop = float(row["sell_drop"])
            target_symbols.append(symbol)
            new_assets.append(
                SymbolParams(
                    symbol=symbol,
                    buy_rise_pct=round(float(buy_rise) * 100.0, 6),
                    sell_drop_pct=round(float(sell_drop) * 100.0, 6),
                    enabled=True,
                )
            )

        for symbol in extra_symbols or []:
            if symbol in target_symbols:
                continue
            target_symbols.append(symbol)
            prior = prior_by_symbol.get(symbol)
            if prior is not None:
                new_assets.append(prior)
            else:
                new_assets.append(SymbolParams(symbol=symbol))

        cfg.symbols = target_symbols
        cfg.assets = new_assets

    updated = update_live_config(path, mutate)
    assert isinstance(updated, LiveConfig)
    return updated


def remove_symbol_from_live_config(config_path: Path, symbol: str) -> LiveConfig | None:
    """Drop a pruned exit-only name from live ``symbols`` / ``assets``."""
    sym = str(symbol).upper()
    cfg_path = Path(config_path)
    if not cfg_path.is_file():
        return None
    changed = False

    def mutate(cfg: LiveConfig) -> None:
        nonlocal changed
        new_symbols = [s for s in cfg.symbols if str(s).upper() != sym]
        new_assets = [a for a in cfg.assets if str(a.symbol).upper() != sym]
        changed = not (new_symbols == list(cfg.symbols) and len(new_assets) == len(cfg.assets))
        cfg.symbols = new_symbols
        cfg.assets = new_assets

    updated = update_live_config(cfg_path, mutate)
    assert isinstance(updated, LiveConfig)
    return updated if changed else updated


def remove_symbol_from_live_book(config_path: Path, state_path: Path, symbol: str) -> bool:
    """Drop a pruned exit-only name from live config + flat state row."""
    sym = str(symbol).upper()
    changed = remove_symbol_from_live_config(config_path, symbol) is not None
    st_path = Path(state_path)
    if not st_path.is_file():
        return bool(changed)
    wrote = False

    def mutate_state(raw: dict) -> None:
        nonlocal wrote
        assets = raw.get("assets")
        if not isinstance(assets, dict):
            return
        drop_keys = [k for k in assets if str(k).upper() == sym]
        for k in drop_keys:
            entry = assets.get(k) or {}
            if float(entry.get("shares") or 0.0) > 1e-9:
                continue
            assets.pop(k, None)
            wrote = True

    update_json_object(st_path, mutate_state)
    return bool(changed or wrote)


def apply_allocated_cash_to_live_state(
    state_path: Path,
    symbols: Sequence[PendingSymbol | dict],
    *,
    equal_fallback_total: float | None = None,
) -> None:
    """Set flat-sleeve cash from picker ``allocated_cash`` (priority whole-share split).

    Does not change sleeves that already hold shares. Missing allocation falls back
    to equal split of ``equal_fallback_total`` when provided.
    """
    path = Path(state_path)

    def mutate_state(raw: dict) -> None:
        assets = raw.setdefault("assets", {})
        if not isinstance(assets, dict):
            assets = {}
            raw["assets"] = assets

        n = max(1, len(list(symbols)))
        equal = (
            float(equal_fallback_total) / float(n)
            if equal_fallback_total is not None and equal_fallback_total > 0
            else None
        )

        for row in symbols:
            if isinstance(row, PendingSymbol):
                symbol = row.symbol
                allocated = row.allocated_cash
            else:
                symbol = str(row["symbol"])
                allocated = row.get("allocated_cash")
            if not symbol:
                continue
            entry = assets.get(symbol)
            if not isinstance(entry, dict):
                entry = {
                    "cash": 0.0,
                    "shares": 0.0,
                    "peak": None,
                    "trough": None,
                    "last_price": None,
                }
                assets[symbol] = entry
            if float(entry.get("shares") or 0.0) > 0:
                continue
            if allocated is not None:
                entry["cash"] = float(allocated)
            elif equal is not None:
                entry["cash"] = float(equal)

    update_json_object(
        path,
        mutate_state,
        default={"assets": {}, "cash_usd": 0.0, "orders_today": 0, "reject_streak": 0},
    )
