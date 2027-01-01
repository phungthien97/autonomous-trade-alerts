import gzip
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from app.accounts import AccountRegistry, BotAccount
from app.remote.status import (
    account_budget_display,
    last_cycle_age_minutes,
    load_live_status,
    load_picker_status,
    load_bot_accounts_status,
    next_picker_rank_at,
)


def test_load_live_status(tmp_path: Path) -> None:
    live = tmp_path / "state_live"
    live.mkdir()
    (live / "config.json").write_text(
        json.dumps(
            {
                "mode": "broker_paper",
                "symbols": ["AAPL", "MSFT"],
                "trading_enabled": True,
                "total_cash": 3000,
            }
        ),
        encoding="utf-8",
    )
    (live / "state.json").write_text(
        json.dumps(
            {
                "cash_usd": 2000.0,
                "assets": {
                    "AAPL": {
                        "shares": 2.0,
                        "cash": 0.0,
                        "last_price": 100.0,
                        "peak": 110,
                        "trough": None,
                        "exit_pending": True,
                        "required_sell_qty": 1.0,
                        "required_sell_order_id": "abc",
                        "first_entry_filled_at": "2026-10-17T14:00:00+00:00",
                        "topup_pending": True,
                    },
                    "MSFT": {"shares": 0.0, "cash": 1000.0, "last_price": 400.0, "peak": None, "trough": 390},
                },
            }
        ),
        encoding="utf-8",
    )
    (live / "risk.json").write_text(
        json.dumps({"trading_enabled": True, "open_incident": None}),
        encoding="utf-8",
    )
    (live / "last_cycle.json").write_text(
        json.dumps(
            {
                "ok": True,
                "at_utc": "2026-10-17T20:00:00+00:00",
                "mode": "broker_paper",
                "price_source": "ibkr_rth_hourly",
                "rth_ok": False,
                "decisions": [{"symbol": "AAPL", "signal": "BUY"}],
            }
        ),
        encoding="utf-8",
    )
    status = load_live_status(live)
    assert status["mode"] == "broker_paper"
    assert status["trading_enabled"] is True
    assert status["cash_usd"] == 2000.0
    assert status["cash_native"] == 2000.0
    assert {p["symbol"] for p in status["positions"]} == {"AAPL", "MSFT"}
    aapl = next(p for p in status["positions"] if p["symbol"] == "AAPL")
    assert aapl["exit_pending"] is True
    assert aapl["required_sell_qty"] == 1.0
    assert aapl["required_sell_order_id"] == "abc"
    assert aapl["first_entry_filled_at"] == "2026-10-17T14:00:00+00:00"
    assert aapl["topup_pending"] is True
    assert status["last_cycle"]["price_source"] == "ibkr_rth_hourly"


def test_load_live_status_reads_account_registry_from_project_root(tmp_path: Path) -> None:
    from app.paths import LivePaths

    account_id = "DUR123"
    live = LivePaths(project_root=tmp_path, account_id=account_id)
    live.state_dir.mkdir(parents=True)
    AccountRegistry(tmp_path / "bot_accounts.json").save(
        {account_id: BotAccount(account_id, budget_usd=1000, setup_status="ready")}
    )

    status = load_live_status(live.state_dir, project_root=tmp_path)

    assert status["bot_accounts"]["configured"] is True
    assert [row["account_id"] for row in status["bot_accounts"]["accounts"]] == [account_id]


def test_load_picker_status_ranking_meta(tmp_path: Path) -> None:
    picker = tmp_path / "state_picker"
    runs = picker / "ranking_runs"
    runs.mkdir(parents=True)
    (picker / "active_selection.json").write_text(
        json.dumps(
            {
                "applied_at": "t",
                "run_id": "r1",
                "symbols": [
                    {
                        "symbol": "AAPL",
                        "buy_rise": 0.02,
                        "sell_drop": 0.04,
                        "exit_only": False,
                        "awaiting_first_buy": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (picker / "pending_selection.json").write_text(
        json.dumps(
            {
                "apply_after": "2026-10-20T13:30:00+00:00",
                "symbols": [{"symbol": "MSFT", "buy_rise": 0.01, "sell_drop": 0.03}],
            }
        ),
        encoding="utf-8",
    )
    payload = {
        "run_id": "20261018_002339",
        "ok": True,
        "aborted": False,
        "dry_run": True,
        "selected": [{"symbol": "FICO"}, {"symbol": "COHR"}],
    }
    (runs / "20261018_002339.json").write_text(json.dumps(payload), encoding="utf-8")
    compressed = runs / "20261018_002339.json.gz"
    compressed.write_bytes(gzip.compress(json.dumps(payload).encode("utf-8")))
    newest_mtime = 2_000_000_000
    os.utime(compressed, (newest_mtime, newest_mtime))
    status = load_picker_status(picker)
    assert status["active"][0]["symbol"] == "AAPL"
    assert status["active"][0]["entry_pending"] is True
    assert status["pending_present"] is True
    assert status["pending_symbols"] == ["MSFT"]
    assert status["latest_run"]["run_id"] == "20261018_002339"
    assert status["latest_run"]["selected"] == ["FICO", "COHR"]
    assert status["latest_run"]["dry_run"] is True
    assert status["latest_run"]["path"] == "20261018_002339.json.gz"
    assert status.get("next_rank_at_utc")


def test_next_picker_rank_at_saturday_midnight_et() -> None:
    # Wednesday 2026-10-28 20:00 ET → next Sat 2026-10-31 00:00 ET
    now = datetime(2026, 10, 29, 0, 0, tzinfo=timezone.utc)  # Wed 20:00 EDT
    nxt = next_picker_rank_at(now)
    assert nxt.astimezone(timezone.utc).isoformat().startswith("2026-10-31T04:00:00")


def test_last_cycle_age_minutes() -> None:
    now = datetime(2026, 10, 17, 20, 10, tzinfo=timezone.utc)
    age = last_cycle_age_minutes({"at_utc": "2026-10-17T20:00:00+00:00"}, now=now)
    assert age == 10.0


def test_bot_account_status_includes_manual_settings_and_combined_result(tmp_path: Path):
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        "A1": BotAccount("A1", "TFSA Bot", 1000, "manual", "ready")
    })
    picker = tmp_path / "accounts" / "A1" / "picker"
    picker.mkdir(parents=True)
    (picker / "manual_list.json").write_text(json.dumps({
        "simulation_status": "ready",
        "symbols": [{"symbol": "VOO", "priority": 1, "buy_rise": .025, "sell_drop": .04}],
    }), encoding="utf-8")
    (picker / "manual_simulation.json").write_text(json.dumps({
        "ready": True, "reason": "ready", "combined": {"return_pct": -.03},
    }), encoding="utf-8")
    status = load_bot_accounts_status(tmp_path)
    account = status["accounts"][0]
    assert account["manual_symbols"] == ["VOO"]
    assert account["manual_combined_return"] == -.03
    assert account["manual_settings"][0]["buy_rise"] == .025


def test_bot_account_status_uses_live_budget_and_shows_pending_allocation(tmp_path: Path):
    account_id = "A123"
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        account_id: BotAccount(account_id, budget_usd=500, setup_status="ready")
    })
    live = tmp_path / "accounts" / account_id / "live"
    live.mkdir(parents=True)
    (live / "config.json").write_text(
        json.dumps({"trading_budget_usd": 1200}), encoding="utf-8"
    )
    (live / "capital_plan.json").write_text(
        json.dumps({"amount": 900_000, "currency": "CAD", "status": "scheduled"}),
        encoding="utf-8",
    )

    account = load_bot_accounts_status(tmp_path)["accounts"][0]

    assert account["budget_usd"] == 1200
    assert account["setup_budget_usd"] == 500
    assert account["budget_source"] == "live_config"
    assert account["budget_matches_setup"] is False
    primary, secondary = account_budget_display(account)
    assert primary == "Active live hard budget $1,200.00 USD"
    assert "Registry setup budget $500.00 USD" in secondary
    assert "not the active hard cap" in secondary
    assert account["pending_allocation"] == {
        "amount": 900_000.0,
        "currency": "CAD",
        "status": "scheduled",
        "note": None,
    }


def test_missing_live_budget_is_not_presented_as_active(tmp_path: Path):
    account_id = "A124"
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        account_id: BotAccount(account_id, budget_usd=500, setup_status="ready")
    })

    account = load_bot_accounts_status(tmp_path)["accounts"][0]

    assert account["budget_usd"] is None
    assert account["setup_budget_usd"] == 500
    assert account["budget_source"] == "missing_live_config"
    assert account["budget_matches_setup"] is False
    primary, secondary = account_budget_display(account)
    assert primary == "Live hard budget not configured"
    assert "Registry setup budget $500.00 USD" in secondary
    assert "not the active hard cap" in secondary


def test_matching_registry_budget_does_not_need_mismatch_caption(tmp_path: Path):
    account_id = "A125"
    AccountRegistry(tmp_path / "bot_accounts.json").save({
        account_id: BotAccount(account_id, budget_usd=500, setup_status="ready")
    })
    live = tmp_path / "accounts" / account_id / "live"
    live.mkdir(parents=True)
    (live / "config.json").write_text(
        json.dumps({"trading_budget_usd": 500}), encoding="utf-8"
    )

    account = load_bot_accounts_status(tmp_path)["accounts"][0]

    assert account["budget_matches_setup"] is True
    assert account_budget_display(account) == (
        "Active live hard budget $500.00 USD",
        None,
    )


def test_load_live_status_exposes_capital_gate_preview(tmp_path: Path) -> None:
    live = tmp_path / "state_live"
    live.mkdir()
    (live / "state.json").write_text(
        json.dumps({
            "assets": {},
            "capital_allocation_gate_preview": {
                "plan_id": "plan-1",
                "details": {"AAA": {"gate": "first_entry_20h"}},
            },
        }),
        encoding="utf-8",
    )

    status = load_live_status(live)

    assert status["capital_allocation_gate_preview"]["plan_id"] == "plan-1"
    assert status["capital_allocation_gate_preview"]["details"]["AAA"]["gate"] == "first_entry_20h"


def test_load_live_status_preserves_explicit_currency_labels(tmp_path: Path) -> None:
    live = tmp_path / "state_live"
    live.mkdir()
    semantics = {
        "account_currency": "CAD",
        "native_amount_fields": ["cash_native"],
        "usd_amount_fields": ["spendable_usd", "trading_budget_usd"],
        "legacy_usd_suffixed_native_fields": ["cash_usd"],
        "artifact_semantics": {"equity.csv": "legacy per-sleeve diagnostic artifact"},
    }
    (live / "config.json").write_text(json.dumps({"mode": "broker_paper", "symbols": []}), encoding="utf-8")
    (live / "state.json").write_text(json.dumps({
        "cash_usd": 1400.0,
        "cash_native": 1400.0,
        "available_funds_usd": 1400.0,
        "available_funds_native": 1400.0,
        "spendable_usd": 1000.0,
        "spendable_native": 1400.0,
        "broker_equity_usd": 2100.0,
        "broker_equity_native": 2100.0,
        "gross_position_value_usd": 700.0,
        "gross_position_value_native": 700.0,
        "accrued_cash_usd": 1.4,
        "accrued_cash_native": 1.4,
        "account_currency": "CAD",
        "usd_cad_rate": 1.4,
        "currency_field_semantics": semantics,
        "assets": {},
    }), encoding="utf-8")

    status = load_live_status(live)

    assert status["account_currency"] == "CAD"
    assert status["cash_native"] == 1400.0
    assert status["available_funds_native"] == 1400.0
    assert status["spendable_native"] == 1400.0
    assert status["spendable_usd"] == 1000.0
    assert status["broker_equity_native"] == 2100.0
    assert status["gross_position_value_native"] == 700.0
    assert status["accrued_cash_native"] == 1.4
    assert status["currency_field_semantics"]["legacy_usd_suffixed_native_fields"] == ["cash_usd"]
