"""Simulate IBKR submitted-then-disconnect race that stranded NCLH.

Root cause (Nov 3): place_market_order returned on first Submitted snapshot;
oneshot live-worker then ib.disconnect(), which cancels unfilled DAY orders.
Liquid names often filled in that window; NCLH (large lot) repeatedly did not.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.broker.ibkr import IbkrBroker


@pytest.fixture(autouse=True)
def _stub_market_order(monkeypatch):
    """Avoid importing real ib_insync.MarketOrder (event-loop side effects)."""

    def factory(symbol, side, quantity):
        return (
            SimpleNamespace(symbol=symbol),
            SimpleNamespace(action=side, totalQuantity=quantity, tif="DAY", outsideRth=False),
        )

    monkeypatch.setattr("app.broker.ibkr._market_order", factory)


class _SlowFillIB:
    """Order stays Submitted for N polls, then Fills (or never)."""

    def __init__(self, *, fill_after_polls: int | None = 3) -> None:
        self.fill_after = fill_after_polls
        self.polls = 0
        self.placed = []
        self.cancelled = []
        self._trade = None

    def qualifyContracts(self, contract):
        return [contract]

    def placeOrder(self, contract, order):
        self.placed.append((contract, order))
        self._trade = SimpleNamespace(
            order=SimpleNamespace(orderId=77),
            orderStatus=SimpleNamespace(
                status="Submitted",
                filled=0.0,
                remaining=float(order.totalQuantity),
                avgFillPrice=0.0,
            ),
        )
        return self._trade

    def sleep(self, _seconds: float) -> None:
        self.polls += 1
        if self._trade is None:
            return
        if self.fill_after is not None and self.polls >= self.fill_after:
            qty = float(self._trade.orderStatus.remaining or 0.0) + float(
                self._trade.orderStatus.filled or 0.0
            )
            self._trade.orderStatus.status = "Filled"
            self._trade.orderStatus.filled = qty
            self._trade.orderStatus.remaining = 0.0
            self._trade.orderStatus.avgFillPrice = 17.5

    def openTrades(self):
        if self._trade is None:
            return []
        return [self._trade]

    def cancelOrder(self, order):
        self.cancelled.append(order)
        if self._trade is not None:
            self._trade.orderStatus.status = "Cancelled"


def test_place_market_order_waits_until_filled() -> None:
    ib = _SlowFillIB(fill_after_polls=3)
    broker = IbkrBroker(ib=ib)
    result = broker.place_market_order("NCLH", "SELL", 3228)
    assert result.status == "filled"
    assert result.filled_qty == 3228
    assert ib.polls >= 3
    assert ib.cancelled == []


def test_place_market_order_timeout_cancels_unfilled() -> None:
    ib = _SlowFillIB(fill_after_polls=None)  # never fills
    broker = IbkrBroker(ib=ib)
    result = broker.place_market_order(
        "NCLH",
        "SELL",
        3228,
        wait_timeout_sec=0.35,
        poll_sec=0.05,
    )
    assert result.status == "cancelled"
    assert result.filled_qty == 0.0
    assert ib.cancelled  # must cancel before disconnect would


def test_cancel_timeout_is_not_reported_cancelled_without_broker_confirmation() -> None:
    class _UnconfirmedCancelIB(_SlowFillIB):
        def openTrades(self):
            # Simulate transient open-order visibility lag after submission.
            return []

        def cancelOrder(self, order):
            self.cancelled.append(order)
            # Leave status Submitted: the broker has not confirmed cancellation.

    ib = _UnconfirmedCancelIB(fill_after_polls=None)
    broker = IbkrBroker(ib=ib)
    result = broker.place_market_order(
        "NCLH",
        "SELL",
        3228,
        wait_timeout_sec=0.2,
        poll_sec=0.05,
    )

    assert result.status == "submitted"
    assert ib.cancelled == [ib.placed[0][1]]


def test_partial_cancel_preserves_broker_reported_unfilled_quantity() -> None:
    class _PartialThenCancelIB(_SlowFillIB):
        def placeOrder(self, contract, order):
            self.placed.append((contract, order))
            self._trade = SimpleNamespace(
                order=order,
                orderStatus=SimpleNamespace(
                    status="Submitted",
                    filled=2.0,
                    remaining=3.0,
                    avgFillPrice=17.5,
                ),
            )
            return self._trade

        def cancelOrder(self, order):
            self.cancelled.append(order)
            self._trade.orderStatus.status = "Cancelled"
            # IBKR can continue to report the unfilled quantity on a canceled
            # partial; do not rewrite that evidence to zero locally.

    ib = _PartialThenCancelIB(fill_after_polls=None)
    broker = IbkrBroker(ib=ib)
    result = broker.place_market_order(
        "NCLH",
        "SELL",
        5,
        wait_timeout_sec=0.2,
        poll_sec=0.05,
    )

    assert result.status == "partial"
    assert result.filled_qty == 2.0
    assert result.remaining_qty == 3.0


def test_place_market_order_rejects_unqualified_contract() -> None:
    class _NoQualify(_SlowFillIB):
        def qualifyContracts(self, contract):
            return []

    broker = IbkrBroker(ib=_NoQualify())
    result = broker.place_market_order("NCLH", "SELL", 1)
    assert result.status == "rejected"
    assert result.filled_qty == 0.0
