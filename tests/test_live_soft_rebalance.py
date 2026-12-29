import json
from datetime import datetime, timezone
from types import SimpleNamespace

from app.audit.log import AuditLog
from app.broker import InMemoryBroker
from app.broker.base import OrderResult
from app.live.config import LiveConfig, SymbolParams, save_live_config
from app.live.modes import TradingMode
from app.live_worker import run_live_once
from app.paths import LivePaths, PickerPaths
from app.picker.active import ActiveSelection, ActiveSymbol, load_active, save_active
from app.picker.apply import apply_pending_selection
from app.picker.pending import PendingSelection, PendingSymbol, save_pending
from app.risk import RiskController


def test_soft_rebalance_sells_removed_and_overweight_before_topups(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    live = LivePaths(project_root=tmp_path)
    picker = PickerPaths(project_root=tmp_path)
    live.state_dir.mkdir(parents=True)
    save_live_config(
        live.config_path,
        LiveConfig(
            mode=TradingMode.live,
            symbols=["AAA", "BBB", "DROP"],
            total_cash=1000,
            trading_budget_usd=1000,
            use_account_cash=True,
            allow_fractional_default=False,
            assets=[
                SymbolParams("AAA", buy_rise_pct=1, sell_drop_pct=90),
                SymbolParams("BBB", buy_rise_pct=1, sell_drop_pct=90),
                SymbolParams("DROP", buy_rise_pct=1, sell_drop_pct=90),
            ],
        ),
    )
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="old",
            run_id="old",
            symbols=[
                ActiveSymbol("AAA", 0.01, 0.9),
                ActiveSymbol("BBB", 0.01, 0.9),
                ActiveSymbol("DROP", 0.01, 0.9),
            ],
        ),
    )
    live.state_path.write_text(
        json.dumps({
            "cash_usd": 1000,
            "trading_budget_usd": 1000,
            "allocation_signature": {"symbols": ["AAA", "BBB", "DROP"], "budget_usd": 1000},
            "assets": {
                "AAA": {"cash": 0, "shares": 12, "peak": 100, "trough": 45},
                "BBB": {"cash": 0, "shares": 2, "peak": 100, "trough": 90},
                "DROP": {"cash": 0, "shares": 5, "peak": 100, "trough": 90},
            },
        }),
        encoding="utf-8",
    )
    save_pending(
        picker.pending_selection_path,
        PendingSelection(
            run_id="new",
            computed_at="2026-10-17T16:00:00+00:00",
            apply_after="2026-10-19T13:30:00+00:00",
            symbols=[
                PendingSymbol("BBB", 0.01, 0.9, 0.1, 0.2),
                PendingSymbol("AAA", 0.01, 0.9, 0.1, 0.2),
            ],
        ),
    )
    apply_pending_selection(picker, live, datetime(2026, 10, 19, 13, 30, tzinfo=timezone.utc))
    broker = InMemoryBroker(
        1000,
        positions={"AAA": 12, "BBB": 2, "DROP": 5},
        last_prices={"AAA": 50, "BBB": 100, "DROP": 100},
    )
    real_place = broker.place_market_order
    drop_attempts = []

    def reject_then_partially_fill_then_complete(symbol, side, quantity):
        if symbol == "DROP" and side == "SELL":
            drop_attempts.append(quantity)
            if len(drop_attempts) == 1:
                return OrderResult("reject-drop", "rejected", 0, 100, quantity)
            if len(drop_attempts) == 2:
                assert quantity == 5
                broker.positions["DROP"] -= 2
                broker.cash_usd += 200
                return OrderResult("partial-drop", "partial", 2, 100, 3)
        return real_place(symbol, side, quantity)

    broker.place_market_order = reject_then_partially_fill_then_complete
    risk = RiskController(live.risk_path)
    audit = AuditLog(live.audit_log_path)
    first = run_live_once(
        live, broker, risk, audit,
        datetime(2026, 10, 19, 14, 0, tzinfo=timezone.utc),
        {"AAA": 50, "BBB": 100, "DROP": 100},
        {"AAA": "a1", "BBB": "b1", "DROP": "d1"},
    )

    positions = broker.get_positions()
    assert positions["AAA"] == 9  # fee-aware whole-share base target
    assert positions["BBB"] == 2  # retained underweight waits for its fresh bounce
    assert positions["DROP"] == 5  # rejection is retried on the next 5-minute cycle
    assert all(decision["signal"] != "BUY" for decision in first["decisions"])
    # Keep the fake-clock test checkpoint aligned with AuditLog's wall-clock
    # timestamps before the next simulated worker cycle.
    saved_state = json.loads(live.state_path.read_text(encoding="utf-8"))
    saved_state["positions_synced_at_utc"] = datetime.now(timezone.utc).isoformat()
    live.state_path.write_text(json.dumps(saved_state), encoding="utf-8")
    second = run_live_once(
        live, broker, risk, audit,
        datetime(2026, 10, 19, 14, 5, tzinfo=timezone.utc),
        {"AAA": 50, "BBB": 100, "DROP": 100},
        {"AAA": "a2", "BBB": "b2", "DROP": "d2"},
    )
    assert broker.get_positions()["DROP"] == 3
    assert all(decision["signal"] != "BUY" for decision in second["decisions"])
    saved_state = json.loads(live.state_path.read_text(encoding="utf-8"))
    saved_state["positions_synced_at_utc"] = datetime.now(timezone.utc).isoformat()
    live.state_path.write_text(json.dumps(saved_state), encoding="utf-8")
    third = run_live_once(
        live, broker, risk, audit,
        datetime(2026, 10, 19, 14, 10, tzinfo=timezone.utc),
        {"AAA": 50, "BBB": 100, "DROP": 100},
        {"AAA": "a3", "BBB": "b3", "DROP": "d3"},
    )
    assert broker.get_positions().get("DROP", 0) == 0
    assert drop_attempts == [5.0, 5.0, 3.0]
    assert all(decision["signal"] != "BUY" for decision in third["decisions"])
    active = load_active(picker.active_selection_path)
    assert active is not None
    assert active.get("DROP") is None


def test_budget_reduction_triggers_required_whole_share_sell(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    live = LivePaths(project_root=tmp_path)
    picker = PickerPaths(project_root=tmp_path)
    live.state_dir.mkdir(parents=True)
    save_live_config(
        live.config_path,
        LiveConfig(
            mode=TradingMode.live,
            symbols=["AAA"],
            total_cash=300,
            trading_budget_usd=300,
            use_account_cash=True,
            allow_fractional_default=False,
            assets=[SymbolParams("AAA", buy_rise_pct=1, sell_drop_pct=90)],
        ),
    )
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="old",
            run_id="old",
            symbols=[ActiveSymbol("AAA", 0.01, 0.9)],
        ),
    )
    live.state_path.write_text(
        json.dumps({
            "cash_usd": 200,
            "trading_budget_usd": 500,
            "allocation_signature": {"symbols": ["AAA"], "budget_usd": 500},
            "assets": {"AAA": {"cash": 0, "shares": 8, "peak": 100, "trough": 45}},
        }),
        encoding="utf-8",
    )
    broker = InMemoryBroker(200, positions={"AAA": 8}, last_prices={"AAA": 50})

    run_live_once(
        live,
        broker,
        RiskController(live.risk_path),
        AuditLog(live.audit_log_path),
        datetime(2026, 10, 19, 14, 0, tzinfo=timezone.utc),
        {"AAA": 50},
        {"AAA": "budget1"},
    )

    assert broker.get_positions()["AAA"] == 5


def test_open_required_sell_waits_without_duplicate_then_retries_remaining(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    live = LivePaths(project_root=tmp_path)
    picker = PickerPaths(project_root=tmp_path)
    live.state_dir.mkdir(parents=True)
    save_live_config(
        live.config_path,
        LiveConfig(
            mode=TradingMode.live,
            symbols=["AAA"],
            total_cash=300,
            trading_budget_usd=300,
            use_account_cash=True,
            allow_fractional_default=False,
            assets=[SymbolParams("AAA", buy_rise_pct=1, sell_drop_pct=90)],
        ),
    )
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="old",
            run_id="old",
            symbols=[ActiveSymbol("AAA", 0.01, 0.9)],
        ),
    )
    live.state_path.write_text(
        json.dumps({
            "cash_usd": 200,
            "trading_budget_usd": 500,
            "allocation_signature": {"symbols": ["AAA"], "budget_usd": 500},
            "assets": {"AAA": {"cash": 0, "shares": 8, "peak": 100, "trough": 45}},
        }),
        encoding="utf-8",
    )

    class OpenOrderBroker(InMemoryBroker):
        def __init__(self):
            super().__init__(200, positions={"AAA": 8}, last_prices={"AAA": 50})
            self.open_orders = []
            self.submit_calls = 0

        def get_open_orders(self, account_id=None):
            return list(self.open_orders)

        def place_market_order(self, symbol, side, quantity):
            self.submit_calls += 1
            if self.submit_calls == 1:
                self.open_orders = [SimpleNamespace(order=SimpleNamespace(orderId=71))]
                return OrderResult("71", "submitted", 0, 50, quantity)
            return super().place_market_order(symbol, side, quantity)

    broker = OpenOrderBroker()
    risk = RiskController(live.risk_path)
    audit = AuditLog(live.audit_log_path)
    run_live_once(
        live, broker, risk, audit,
        datetime(2026, 10, 19, 14, 0, tzinfo=timezone.utc),
        {"AAA": 50}, {"AAA": "open1"},
    )
    run_live_once(
        live, broker, risk, audit,
        datetime(2026, 10, 19, 14, 5, tzinfo=timezone.utc),
        {"AAA": 50}, {"AAA": "open2"},
    )
    assert broker.submit_calls == 1
    assert broker.get_positions()["AAA"] == 8

    broker.open_orders.clear()
    run_live_once(
        live, broker, risk, audit,
        datetime(2026, 10, 19, 14, 10, tzinfo=timezone.utc),
        {"AAA": 50}, {"AAA": "open3"},
    )
    assert broker.submit_calls == 2
    assert broker.get_positions()["AAA"] == 5
