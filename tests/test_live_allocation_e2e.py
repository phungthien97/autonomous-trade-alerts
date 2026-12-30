"""Worker-level checks for shared extra cash and base proceeds."""

import json
from datetime import datetime, timezone

from app.audit.log import AuditLog
from app.broker import InMemoryBroker
from app.live.allocation import AllocationStore
from app.live.config import LiveConfig, SymbolParams, save_live_config
from app.live.modes import TradingMode
from app.live_worker import run_live_once
from app.paths import LivePaths
from app.risk import RiskController
from tests.allocation_fixtures import seed_fixed_target_set


def _worker(paths, broker, now, price, bar):
    return run_live_once(
        paths, broker, RiskController(paths.risk_path), AuditLog(paths.audit_log_path),
        now, {"AAA": price}, {"AAA": bar},
    )


def _signature(budget):
    return {"symbols": ["AAA", "BBB", "CCC", "DDD", "EEE"], "budget_usd": budget}


def test_extra_pool_bounce_buys_one_share_and_persists_final_position(tmp_path):
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(paths.config_path, LiveConfig(
        mode=TradingMode.broker_paper, symbols=["AAA", "BBB", "CCC", "DDD", "EEE"], total_cash=100,
        trading_budget_usd=100,
        assets=[SymbolParams(s, buy_rise_pct=2, sell_drop_pct=4) for s in ["AAA", "BBB", "CCC", "DDD", "EEE"]],
        allow_fractional_default=False,
    ))
    rows = {
        "AAA": {"cash": 0, "shares": 4, "peak": 5, "trough": None, "last_price": 5,
                "base_target_shares": 4, "extra_trough": 4.8},
        **{s: {"cash": 0, "shares": 1, "peak": p, "trough": None, "last_price": p,
               "base_target_shares": 1} for s, p in [("BBB", 18), ("CCC", 18), ("DDD", 18), ("EEE", 18)]},
    }
    for row in rows.values():
        row["rebalance_signature"] = _signature(100)
    state = seed_fixed_target_set(
        {"assets": rows},
        symbols=["AAA", "BBB", "CCC", "DDD", "EEE"],
        budget_usd=100,
        target_shares={"AAA": 4, "BBB": 1, "CCC": 1, "DDD": 1, "EEE": 1},
    )
    paths.state_path.write_text(json.dumps(state), encoding="utf-8")
    positions = {s: row["shares"] for s, row in rows.items()}
    prices = {"AAA": 5, "BBB": 18, "CCC": 18, "DDD": 18, "EEE": 18}
    broker = InMemoryBroker(8, positions=positions, last_prices=prices, fractional=False)

    result = run_live_once(
        paths, broker, RiskController(paths.risk_path), AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 15, tzinfo=timezone.utc), prices,
        {s: "extra-buy" for s in prices},
    )

    assert broker.get_positions()["AAA"] == 5, result
    allocation = AllocationStore(paths.allocation_path).load()
    assert allocation is not None
    assert allocation.sleeves["AAA"].base_shares == 4
    assert allocation.sleeves["AAA"].extra_shares == 1


def test_extra_pool_waits_until_all_base_targets_are_filled(tmp_path):
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    symbols = ["AAA", "BBB"]
    save_live_config(paths.config_path, LiveConfig(
        mode=TradingMode.broker_paper,
        symbols=symbols,
        total_cash=100,
        trading_budget_usd=100,
        assets=[SymbolParams(s, buy_rise_pct=2, sell_drop_pct=4) for s in symbols],
        allow_fractional_default=False,
    ))
    signature = {"symbols": symbols, "budget_usd": 100}
    state = seed_fixed_target_set(
        {
            "assets": {
                "AAA": {
                    "cash": 0, "shares": 4, "peak": 5, "trough": 4.8,
                    "last_price": 5, "base_target_shares": 4, "extra_trough": 4.8,
                },
                "BBB": {
                    "cash": 50, "shares": 0, "peak": None, "trough": 18,
                    "last_price": 18, "base_target_shares": 1,
                },
            },
        },
        symbols=symbols,
        budget_usd=100,
        target_shares={"AAA": 4, "BBB": 1},
    )
    paths.state_path.write_text(json.dumps(state), encoding="utf-8")
    broker = InMemoryBroker(
        80, positions={"AAA": 4}, last_prices={"AAA": 5, "BBB": 18}, fractional=False,
    )

    result = run_live_once(
        paths, broker, RiskController(paths.risk_path), AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 15, tzinfo=timezone.utc),
        {"AAA": 5, "BBB": 18}, {"AAA": "extra", "BBB": "base"},
    )

    assert broker.get_positions()["AAA"] == 4, result
    assert not any(action.startswith("AAA:") and action.endswith("filled") for action in result["actions"])


def test_normal_sell_keeps_base_cash_reserved_and_updates_shared_pool(tmp_path):
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(paths.config_path, LiveConfig(
        mode=TradingMode.broker_paper, symbols=["AAA"], total_cash=200,
        trading_budget_usd=200, assets=[SymbolParams("AAA", buy_rise_pct=2, sell_drop_pct=5)],
        allow_fractional_default=False,
    ))
    state = seed_fixed_target_set(
        {"assets": {"AAA": {
            "cash": 0, "shares": 2, "peak": 60, "trough": None,
            "last_price": 60, "base_target_shares": 1,
        }}},
        symbols=["AAA"],
        budget_usd=200,
        target_shares={"AAA": 1},
    )
    paths.state_path.write_text(json.dumps(state), encoding="utf-8")
    broker = InMemoryBroker(0, positions={"AAA": 2}, last_prices={"AAA": 50}, fractional=False)

    _worker(paths, broker, datetime(2026, 9, 23, 15, tzinfo=timezone.utc), 50, "base-sell")

    assert broker.get_positions().get("AAA", 0) == 0
    allocation = AllocationStore(paths.allocation_path).load()
    assert allocation is not None
    assert 49 <= allocation.sleeves["AAA"].reserved_cash <= 50
    assert 49 <= allocation.extra_cash_pool_usd <= 50
