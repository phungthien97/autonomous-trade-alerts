from app.audit import AuditLog
from app.broker import InMemoryBroker
from app.live import PendingIntentStore
from app.live.executor import execute_intent
from app.live.idempotency import IdempotencyStore
from app.live.modes import TradingMode
from app.live.planner import OrderIntent


def _intent() -> OrderIntent:
    return OrderIntent("AAPL", "BUY", 1.0, 0.4, "bar-1", "test", limit_price=101.0)


def test_dry_run_does_not_change_positions(tmp_path) -> None:
    broker = InMemoryBroker(1000.0, last_prices={"AAPL": 100.0})
    result = execute_intent(
        _intent(),
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "a.jsonl"),
        TradingMode.live_dry_run,
        True,
        PendingIntentStore(tmp_path / "q.json"),
    )
    assert result.status == "dry_run"
    assert broker.get_positions() == {}


def test_live_mode_changes_positions(tmp_path) -> None:
    broker = InMemoryBroker(1000.0, last_prices={"AAPL": 100.0})
    result = execute_intent(
        _intent(),
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "a.jsonl"),
        TradingMode.live,
        True,
        PendingIntentStore(tmp_path / "q.json"),
    )
    assert result.status == "filled"
    assert broker.get_positions()["AAPL"] == 1.0


def test_fill_history_has_expected_price_source_and_sleeve(tmp_path) -> None:
    intent = OrderIntent("AAPL", "BUY", 1.0, 0.4, "hourly-bar-1", "bounce",
                         expected_price=100.0, source="Manual", sleeve="Base", limit_price=102.0,
                         price_source="ibkr_confirmed_minute_trade_close",
                         price_bar_start="minute-bar-1", price_bar_end="minute-bar-1-end",
                         price_captured_at="captured", price_age_after_end_seconds=960.0,
                         price_confirmation="later_bar_present",
                         price_data_delay_class="delayed_accepted")
    audit = AuditLog(tmp_path / "accounts" / "U1" / "live" / "audit" / "events.jsonl")
    execute_intent(intent, InMemoryBroker(1000.0, last_prices={"AAPL": 101.0}),
                   IdempotencyStore(tmp_path / "id.json"), audit, TradingMode.live, True,
                   PendingIntentStore(tmp_path / "q.json"))
    fill = next(row for row in audit.read_all() if row["event_type"] == "fill")
    assert fill["account_id"] == "U1"
    assert fill["payload"]["expected_price"] == 100.0
    assert fill["payload"]["avg_price"] == 101.0
    assert fill["payload"]["source"] == "Manual"
    assert fill["payload"]["sleeve"] == "Base"
    assert fill["payload"]["price_source"] == "ibkr_confirmed_minute_trade_close"
    assert fill["payload"]["price_bar_ts"] == "minute-bar-1"
    assert fill["payload"]["price_bar_end"] == "minute-bar-1-end"
    assert fill["payload"]["price_data_delay_class"] == "delayed_accepted"


def test_outside_rth_queues(tmp_path) -> None:
    broker = InMemoryBroker(1000.0, last_prices={"AAPL": 100.0})
    queue = PendingIntentStore(tmp_path / "q.json")
    audit = AuditLog(tmp_path / "a.jsonl")
    result = execute_intent(
        _intent(),
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        audit,
        TradingMode.live,
        False,
        queue,
    )
    assert result.status == "queued"
    assert broker.get_positions() == {}
    assert len(queue.list_pending()) == 1
    assert queue.list_pending()[0].quantity == 1.0
    # Second park of the same intent must not spam another audit row.
    second = execute_intent(
        _intent(),
        broker,
        IdempotencyStore(tmp_path / "id2.json"),
        audit,
        TradingMode.live,
        False,
        queue,
    )
    assert second.status == "queued"
    assert len(queue.list_pending()) == 1
    queued_events = [e for e in audit.read_all() if e["event_type"] == "queued"]
    assert len(queued_events) == 1


def test_expire_pending_queue_does_not_execute(tmp_path) -> None:
    from app.live.executor import expire_pending_queue

    broker = InMemoryBroker(1000.0, last_prices={"AAPL": 100.0})
    queue = PendingIntentStore(tmp_path / "q.json")
    idem = IdempotencyStore(tmp_path / "id.json")
    audit = AuditLog(tmp_path / "a.jsonl")
    execute_intent(_intent(), broker, idem, audit, TradingMode.live, False, queue)
    assert len(queue.list_pending()) == 1
    results = expire_pending_queue(queue, audit=audit)
    assert results[0]["status"] == "expired"
    assert results[0]["reason"] == "stale_outside_rth_intent"
    assert broker.get_positions() == {}
    assert queue.list_pending() == []
    assert not [row for row in audit.read_all() if row["event_type"] in {"order_submitted", "fill"}]
    dropped = next(row for row in audit.read_all() if row["event_type"] == "queue_dropped")
    assert dropped["cause"] == "stale_outside_rth_queue"
    assert dropped["payload"]["reason"] == "stale_outside_rth_intent"


def test_expired_queue_row_preserves_price_provenance_in_audit(tmp_path) -> None:
    from app.live.executor import expire_pending_queue

    intent = OrderIntent(
        "AAPL", "BUY", 1.0, 0.4, "hourly-bar-1", "bounce",
        expected_price=100.0, source="Automatic", sleeve="Base",
        sizing_budget_usd=2000.0,
        sizing_context={"slot": 1},
        price_source="ibkr_confirmed_minute_trade_close",
        price_bar_start="minute-start", price_bar_end="minute-end",
        price_captured_at="captured", price_age_after_end_seconds=61.0,
        price_confirmation="later_bar_present",
        price_data_delay_class="realtime_like",
        decision_price=99.5,
        decision_price_source="ibkr_confirmed_hourly_trade_close",
        decision_price_bar_ts="hour-start",
        decision_price_bar_end="hour-end",
        decision_price_captured_at="hour-captured",
        decision_price_age_after_end_seconds=301.0,
        decision_price_confirmation="later_bar_present",
        decision_price_data_delay_class="delayed_accepted",
        signal_reason="Bounce reached after confirmed close",
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAPL": 100.0})
    queue = PendingIntentStore(tmp_path / "q.json")
    audit = AuditLog(tmp_path / "a.jsonl")
    idem = IdempotencyStore(tmp_path / "id.json")
    assert execute_intent(intent, broker, idem, audit, TradingMode.live, False, queue).status == "queued"
    queued = queue.list_pending()[0]
    assert queued.price_source == "ibkr_confirmed_minute_trade_close"
    assert queued.price_bar_start == "minute-start"
    assert queued.sizing_budget_usd == 2000.0

    results = expire_pending_queue(queue, audit=audit)
    assert results[0]["status"] == "expired"
    assert broker.get_positions() == {}
    dropped = next(row for row in audit.read_all() if row["event_type"] == "queue_dropped")
    payload = dropped["payload"]
    assert payload["price_source"] == "ibkr_confirmed_minute_trade_close"
    assert payload["price_bar_start"] == "minute-start"
    assert payload["price_bar_end"] == "minute-end"
    assert payload["price_captured_at"] == "captured"
    assert payload["price_age_after_end_seconds"] == 61.0
    assert payload["price_confirmation"] == "later_bar_present"
    assert payload["price_data_delay_class"] == "realtime_like"
    assert payload["sizing_budget_usd"] == 2000.0
    assert payload["sizing_context"] == {"slot": 1}
    assert payload["decision_price"] == 99.5
    assert payload["decision_price_source"] == "ibkr_confirmed_hourly_trade_close"
    assert payload["decision_price_bar_ts"] == "hour-start"
    assert payload["decision_price_bar_end"] == "hour-end"
    assert payload["decision_price_age_after_end_seconds"] == 301.0
    assert payload["decision_price_data_delay_class"] == "delayed_accepted"
    assert payload["signal_reason"] == "Bounce reached after confirmed close"


def test_expire_pending_queue_expires_every_row_without_orders(tmp_path) -> None:
    from app.live.executor import expire_pending_queue

    broker = InMemoryBroker(1000.0, last_prices={"AAPL": 100.0, "MSFT": 100.0})
    queue = PendingIntentStore(tmp_path / "q.json")
    idem = IdempotencyStore(tmp_path / "id.json")
    audit = AuditLog(tmp_path / "a.jsonl")
    execute_intent(_intent(), broker, idem, audit, TradingMode.live, False, queue)
    execute_intent(
        OrderIntent("MSFT", "SELL", 5.0, 0.4, "bar-2", "test"),
        broker,
        idem,
        audit,
        TradingMode.live,
        False,
        queue,
    )
    results = expire_pending_queue(queue, audit=audit)
    assert [row["status"] for row in results] == ["expired", "expired"]
    assert broker.get_positions() == {}
    assert queue.list_pending() == []
    assert len([row for row in audit.read_all() if row["event_type"] == "queue_dropped"]) == 2


def test_duplicate_skipped(tmp_path) -> None:
    broker = InMemoryBroker(1000.0, last_prices={"AAPL": 100.0})
    idem = IdempotencyStore(tmp_path / "id.json")
    audit = AuditLog(tmp_path / "a.jsonl")
    queue = PendingIntentStore(tmp_path / "q.json")
    execute_intent(_intent(), broker, idem, audit, TradingMode.live, True, queue)
    cash_after = broker.get_account_snapshot().cash_usd
    second = execute_intent(_intent(), broker, idem, audit, TradingMode.live, True, queue)
    assert second.status == "skipped"
    assert broker.get_account_snapshot().cash_usd == cash_after


def test_sell_skipped_when_broker_flat(tmp_path) -> None:
    broker = InMemoryBroker(1000.0, last_prices={"AMGN": 440.0})
    intent = OrderIntent("AMGN", "SELL", 504.0, 1.0, "bar-sell", "test")
    result = execute_intent(
        intent,
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "a.jsonl"),
        TradingMode.broker_paper,
        True,
        PendingIntentStore(tmp_path / "q.json"),
    )
    assert result.status == "skipped"
    assert broker.get_positions() == {}


def test_sell_capped_to_broker_long(tmp_path) -> None:
    broker = InMemoryBroker(0.0, positions={"AMGN": 100.0}, last_prices={"AMGN": 440.0})
    intent = OrderIntent("AMGN", "SELL", 504.0, 1.0, "bar-sell-2", "test")
    result = execute_intent(
        intent,
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "a.jsonl"),
        TradingMode.broker_paper,
        True,
        PendingIntentStore(tmp_path / "q.json"),
    )
    assert result.status == "filled"
    assert broker.get_positions().get("AMGN", 0.0) == 0.0


def test_execute_result_and_audit_preserve_broker_fill_timestamp(tmp_path) -> None:
    class TimestampedBroker(InMemoryBroker):
        def place_market_order(self, symbol: str, side: str, quantity: float):
            result = super().place_market_order(symbol, side, quantity)
            result.filled_at = "2026-09-23T13:37:11+00:00"
            return result

    audit = AuditLog(tmp_path / "a.jsonl")
    result = execute_intent(
        _intent(),
        TimestampedBroker(1000.0, last_prices={"AAPL": 100.0}),
        IdempotencyStore(tmp_path / "id.json"),
        audit,
        TradingMode.live,
        True,
        PendingIntentStore(tmp_path / "q.json"),
    )

    assert result.filled_at == "2026-09-23T13:37:11+00:00"
    fill = next(row for row in audit.read_all() if row["event_type"] == "fill")
    assert fill["payload"]["filled_at"] == "2026-09-23T13:37:11+00:00"


class _SessionBoundaryMemoryBroker(InMemoryBroker):
    enforce_regular_session_order_boundary = True


def test_real_broker_wrapper_chain_is_detected_for_order_time_recheck() -> None:
    from app.live.order_time import broker_requires_order_time_recheck

    class Wrapper:
        def __init__(self, inner):
            self.inner = inner

    assert broker_requires_order_time_recheck(Wrapper(_SessionBoundaryMemoryBroker(100.0))) is True
    assert broker_requires_order_time_recheck(InMemoryBroker(100.0)) is False


def test_crossing_session_close_before_order_queues_instead_of_submitting(tmp_path, monkeypatch) -> None:
    import app.live.executor as executor_module

    broker = _SessionBoundaryMemoryBroker(1000.0, last_prices={"AAPL": 100.0})
    monkeypatch.setattr(executor_module, "order_session_open_now", lambda: False)
    queue = PendingIntentStore(tmp_path / "q.json")
    result = execute_intent(
        _intent(),
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "a.jsonl"),
        TradingMode.broker_paper,
        True,
        queue,
    )
    assert result.status == "queued"
    assert broker.get_positions() == {}
    assert len(queue.list_pending()) == 1


def test_order_time_recheck_allows_submission_while_session_remains_open(tmp_path, monkeypatch) -> None:
    import app.live.executor as executor_module

    broker = _SessionBoundaryMemoryBroker(1000.0, last_prices={"AAPL": 100.0})
    monkeypatch.setattr(executor_module, "order_session_open_now", lambda: True)
    result = execute_intent(
        _intent(),
        broker,
        IdempotencyStore(tmp_path / "id.json"),
        AuditLog(tmp_path / "a.jsonl"),
        TradingMode.broker_paper,
        True,
        PendingIntentStore(tmp_path / "q.json"),
    )
    assert result.status == "filled"
    assert broker.get_positions()["AAPL"] == 1.0
