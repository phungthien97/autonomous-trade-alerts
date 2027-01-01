"""Regression coverage for cost-capped BUY order submission."""

from __future__ import annotations

import pytest

from app.account_snapshot import AccountSnapshot
from app.audit import AuditLog
from app.broker import InMemoryBroker
from app.broker.gateway import BrokerGateway
from app.broker.ibkr import IbkrBroker, _limit_order
from app.fees import default_ibkr_us_stock_schedule
from app.live import PendingIntentStore
from app.live.executor import execute_intent
from app.live.idempotency import IdempotencyStore
from app.live.modes import TradingMode
from app.live.order_protection import (
    buy_quantity_within_cost_cap,
    max_buy_limit_price,
    modeled_buy_cost_without_slippage,
    reference_buy_cost_cap,
)
from app.live.planner import OrderIntent, plan_from_signal
from app.live.sizing import buy_share_quantity
from app.strategy import StrategyState


def test_fractional_buy_quantity_reserves_modeled_costs() -> None:
    schedule = default_ibkr_us_stock_schedule()
    qty = buy_quantity_within_cost_cap(1000.0, 100.0, True, schedule)
    assert 0.0 < qty < buy_share_quantity(1000.0, 100.0, True)
    assert reference_buy_cost_cap(qty, 100.0, schedule) <= 1000.0


def test_limit_price_uses_slippage_budget_without_exceeding_cost_cap() -> None:
    schedule = default_ibkr_us_stock_schedule()
    qty = 3.0
    reference = 100.0
    cap = reference_buy_cost_cap(qty, reference, schedule)
    limit = max_buy_limit_price(qty, cap, schedule)
    assert limit is not None
    assert limit > reference
    assert modeled_buy_cost_without_slippage(qty, limit, schedule) <= cap


def test_planner_emits_limit_and_cost_provenance() -> None:
    schedule = default_ibkr_us_stock_schedule()
    snap = AccountSnapshot(1000.0, 1000.0, 1000.0, available_funds_usd=1000.0)
    state = StrategyState(cash=1000.0, shares=0.0, peak=None, trough=90.0)
    intent, reason = plan_from_signal(
        "AAPL", "BUY", state, 100.0, True, snap, schedule, "bar-1", buy_cash_cap=1000.0
    )
    assert reason == "planned"
    assert intent is not None
    assert intent.limit_price is not None and intent.limit_price >= 100.0
    context = intent.sizing_context or {}
    assert context["approved_cost_cap_usd"] == pytest.approx(
        reference_buy_cost_cap(intent.quantity, 100.0, schedule)
    )
    assert context["limit_price_usd"] == pytest.approx(intent.limit_price)


def test_buy_without_limit_fails_closed_before_broker_submit(tmp_path) -> None:
    class ExplodingBroker(InMemoryBroker):
        def place_market_order(self, symbol: str, side: str, quantity: float):  # pragma: no cover
            raise AssertionError("unprotected market BUY must not be submitted")

    broker = ExplodingBroker(1000.0, last_prices={"AAPL": 100.0})
    result = execute_intent(
        OrderIntent("AAPL", "BUY", 1.0, 0.4, "bar-1", "test"),
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "audit.jsonl"),
        TradingMode.broker_paper,
        True,
        PendingIntentStore(tmp_path / "queue.json"),
    )
    assert result.status == "rejected"
    assert result.order_id == "blocked"
    assert broker.get_positions() == {}


def test_adverse_price_cancels_instead_of_exceeding_limit(tmp_path) -> None:
    broker = InMemoryBroker(1000.0, last_prices={"AAPL": 101.0})
    result = execute_intent(
        OrderIntent("AAPL", "BUY", 1.0, 0.4, "bar-1", "test", limit_price=100.5),
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "audit.jsonl"),
        TradingMode.broker_paper,
        True,
        PendingIntentStore(tmp_path / "queue.json"),
    )
    assert result.status == "cancelled"
    assert broker.get_positions() == {}
    assert broker.get_account_snapshot().cash_usd == pytest.approx(1000.0)


def test_favorable_price_fills_within_limit(tmp_path) -> None:
    broker = InMemoryBroker(1000.0, last_prices={"AAPL": 100.0})
    result = execute_intent(
        OrderIntent("AAPL", "BUY", 1.0, 0.4, "bar-1", "test", limit_price=100.5),
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "audit.jsonl"),
        TradingMode.broker_paper,
        True,
        PendingIntentStore(tmp_path / "queue.json"),
    )
    assert result.status == "filled"
    assert broker.get_positions()["AAPL"] == pytest.approx(1.0)


def test_sell_does_not_require_buy_limit(tmp_path) -> None:
    broker = InMemoryBroker(0.0, positions={"AAPL": 1.0}, last_prices={"AAPL": 100.0})
    result = execute_intent(
        OrderIntent("AAPL", "SELL", 1.0, 0.4, "bar-1", "test"),
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "audit.jsonl"),
        TradingMode.broker_paper,
        True,
        PendingIntentStore(tmp_path / "queue.json"),
    )
    assert result.status == "filled"
    assert broker.get_positions()["AAPL"] == pytest.approx(0.0)


def test_executor_audit_records_limit_and_approved_cost_cap(tmp_path) -> None:
    broker = InMemoryBroker(1000.0, last_prices={"AAPL": 100.0})
    audit = AuditLog(tmp_path / "audit.jsonl")
    result = execute_intent(
        OrderIntent(
            "AAPL", "BUY", 1.0, 0.4, "bar-1", "test",
            limit_price=100.5,
            sizing_context={"approved_cost_cap_usd": 100.4},
        ),
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        audit,
        TradingMode.broker_paper,
        True,
        PendingIntentStore(tmp_path / "queue.json"),
    )
    assert result.status == "filled"
    submitted = next(row for row in audit.read_all() if row["event_type"] == "order_submitted")
    fill = next(row for row in audit.read_all() if row["event_type"] == "fill")
    assert submitted["payload"]["limit_price"] == pytest.approx(100.5)
    assert submitted["payload"]["approved_cost_cap_usd"] == pytest.approx(100.4)
    assert fill["payload"]["limit_price"] == pytest.approx(100.5)
    assert fill["payload"]["avg_price"] == pytest.approx(100.0)


def test_planned_cost_cap_end_to_end_adverse_move_cancels(tmp_path) -> None:
    schedule = default_ibkr_us_stock_schedule()
    snap = AccountSnapshot(1000.0, 1000.0, 1000.0, available_funds_usd=1000.0)
    state = StrategyState(cash=1000.0, shares=0.0, peak=None, trough=90.0)
    intent, reason = plan_from_signal(
        "AAPL", "BUY", state, 100.0, True, snap, schedule, "bar-1", buy_cash_cap=1000.0
    )
    assert reason == "planned"
    assert intent is not None and intent.limit_price is not None
    adverse_price = intent.limit_price + 0.01
    broker = InMemoryBroker(1000.0, last_prices={"AAPL": adverse_price})
    result = execute_intent(
        intent,
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "audit.jsonl"),
        TradingMode.broker_paper,
        True,
        PendingIntentStore(tmp_path / "queue.json"),
    )
    assert result.status == "cancelled"
    assert broker.get_positions() == {}
    assert broker.get_account_snapshot().cash_usd == pytest.approx(1000.0)


def test_planned_cost_cap_end_to_end_fill_stays_within_limit(tmp_path) -> None:
    schedule = default_ibkr_us_stock_schedule()
    snap = AccountSnapshot(1000.0, 1000.0, 1000.0, available_funds_usd=1000.0)
    state = StrategyState(cash=1000.0, shares=0.0, peak=None, trough=90.0)
    intent, reason = plan_from_signal(
        "AAPL", "BUY", state, 100.0, True, snap, schedule, "bar-1", buy_cash_cap=1000.0
    )
    assert reason == "planned"
    assert intent is not None and intent.limit_price is not None
    broker = InMemoryBroker(1000.0, last_prices={"AAPL": min(100.0, intent.limit_price)})
    result = execute_intent(
        intent,
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "audit.jsonl"),
        TradingMode.broker_paper,
        True,
        PendingIntentStore(tmp_path / "queue.json"),
    )
    assert result.status == "filled"
    assert result.avg_price <= intent.limit_price + 1e-9
    assert result.filled_qty * result.avg_price <= intent.quantity * intent.limit_price + 1e-9


def test_ibkr_limit_constructor_is_day_rth_only() -> None:
    contract, order = _limit_order("AAPL", "BUY", 2.0, 101.23)
    assert contract.symbol == "AAPL"
    assert type(order).__name__ == "LimitOrder"
    assert order.lmtPrice == pytest.approx(101.23)
    assert order.tif == "DAY"
    assert order.outsideRth is False


def test_ibkr_place_limit_order_uses_shared_terminal_path() -> None:
    class FakeIB:
        def qualifyContracts(self, contract):
            return [contract]

        def placeOrder(self, contract, order):
            self.order = order
            from types import SimpleNamespace

            return SimpleNamespace(
                order=SimpleNamespace(orderId=42),
                orderStatus=SimpleNamespace(
                    status="Filled", filled=order.totalQuantity, remaining=0.0, avgFillPrice=100.0
                ),
                fills=[],
                log=[],
            )

        def openTrades(self):
            return []

        def cancelOrder(self, order):  # pragma: no cover - should not be needed
            raise AssertionError("filled order must not be cancelled")

    fake = FakeIB()
    result = IbkrBroker(ib=fake).place_limit_order("AAPL", "BUY", 1.0, 100.5)
    assert result.status == "filled"
    assert type(fake.order).__name__ == "LimitOrder"
    assert fake.order.lmtPrice == pytest.approx(100.5)


def test_gateway_passes_limit_orders_only_in_ordering_modes(monkeypatch) -> None:
    inner = InMemoryBroker(1000.0, last_prices={"AAPL": 10.0})
    paper = BrokerGateway(inner, TradingMode.broker_paper)
    result = paper.place_limit_order("AAPL", "BUY", 1.0, 10.5)
    assert result.status == "filled"
    assert paper.submit_count == 1

    monkeypatch.delenv("LIVE_TRADING_CONFIRM", raising=False)
    live = BrokerGateway(InMemoryBroker(1000.0, last_prices={"AAPL": 10.0}), TradingMode.live)
    assert live.place_limit_order("AAPL", "BUY", 1.0, 10.5).status == "rejected"
    assert live.submit_count == 0
