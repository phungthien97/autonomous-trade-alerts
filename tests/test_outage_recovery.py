from app.account_snapshot import AccountSnapshot
from app.audit import AuditLog
from app.live.outage import mark_outage, recover_from_outage
from app.live.queue import PendingIntent, PendingIntentStore
from app.paths import LivePaths


class _Broker:
    def __init__(self, *, leave_open=False):
        self.open = [{"order_id": "old-1"}]
        self.cancelled = []
        self.leave_open = leave_open
        self.positions = {"AAPL": 2}

    def get_open_orders(self):
        return list(self.open)

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        if not self.leave_open:
            self.open = [row for row in self.open if row["order_id"] != order_id]

    def get_positions(self):
        return dict(self.positions)

    def get_account_snapshot(self):
        return AccountSnapshot(cash_usd=800, buying_power_usd=800, equity_usd=1000,
                               available_funds_usd=800, gross_position_value_usd=200)


def _queue(paths):
    store = PendingIntentStore(paths.queue_path)
    store.enqueue(PendingIntent("MSFT", "BUY", "old-bar", "old-bar", "stale signal",
                                quantity=1, expected_price=400, source="Automatic", sleeve="Base"))
    return store


def test_recovery_cancels_old_orders_drops_old_queue_and_reads_fresh_account(tmp_path):
    paths = LivePaths(tmp_path, "U1")
    paths.state_dir.mkdir(parents=True)
    audit = AuditLog(paths.audit_log_path)
    queue = _queue(paths)
    mark_outage(paths, reason="Gateway went away")
    broker = _Broker()

    result = recover_from_outage(paths, broker, audit=audit)

    assert result["recovered"] is True
    assert broker.cancelled == ["old-1"]
    assert queue.list_pending() == []
    assert not paths.outage_path.exists()
    rows = audit.read_all()
    assert "cancel" in [row["event_type"] for row in rows]
    recovered = next(row for row in rows if row["event_type"] == "outage_recovered")
    assert recovered["payload"]["positions"] == {"AAPL": 2}
    assert recovered["payload"]["cash_usd"] == 800
    assert recovered["actor"] == "system_recovery"
    assert recovered["cause"] == "outage_recovery"
    assert recovered["payload"]["outage_reason"] == "Gateway went away"
    assert recovered["payload"]["outage_class"] == "unclassified_outage"
    outage = next(row for row in rows if row["event_type"] == "worker_outage")
    assert outage["actor"] == "worker"
    assert outage["cause"] == "broker_data_outage"
    assert outage["payload"]["outage_class"] == "unclassified_outage"


def test_recovery_keeps_trading_blocked_when_ibkr_does_not_cancel_order(tmp_path):
    paths = LivePaths(tmp_path, "U1")
    paths.state_dir.mkdir(parents=True)
    queue = _queue(paths)
    mark_outage(paths, reason="Gateway went away")

    result = recover_from_outage(paths, _Broker(leave_open=True))

    assert result["recovered"] is False
    assert result["reason"] == "orders still open"
    assert paths.outage_path.exists()
    assert len(queue.list_pending()) == 1


def test_repeated_outage_marks_preserve_original_start_and_audit_once(tmp_path):
    from datetime import datetime, timezone

    paths = LivePaths(tmp_path, "U1")
    paths.state_dir.mkdir(parents=True)
    audit = AuditLog(paths.audit_log_path)
    first = datetime(2027, 1, 1, 20, 0, tzinfo=timezone.utc)
    second = datetime(2027, 1, 1, 20, 5, tzinfo=timezone.utc)

    mark_outage(paths, reason="Market prices unavailable (ibkr_unavailable)", now=first)
    mark_outage(paths, reason="Market prices unavailable (ibkr_unavailable)", now=second)

    import json
    payload = json.loads(paths.outage_path.read_text(encoding="utf-8"))
    assert payload["started_at_utc"] == first.isoformat()
    assert payload["last_seen_at_utc"] == second.isoformat()
    rows = audit.read_all()
    assert [row["event_type"] for row in rows].count("worker_outage") == 1


def test_outage_recovery_fails_closed_on_unidentifiable_open_order_rows(tmp_path):
    paths = LivePaths(tmp_path, "U1")
    paths.state_dir.mkdir(parents=True)
    mark_outage(paths, reason="Gateway went away")

    class MalformedRows(_Broker):
        def get_open_orders(self):
            return [{"unexpected": "row"}]

    result = recover_from_outage(paths, MalformedRows())

    assert result["recovered"] is False
    assert "unidentifiable" in result["reason"]
    assert paths.outage_path.exists()


def test_outage_recovery_only_clears_the_selected_account_queue(tmp_path):
    first, second = LivePaths(tmp_path, "U1"), LivePaths(tmp_path, "U2")
    first.state_dir.mkdir(parents=True)
    second.state_dir.mkdir(parents=True)
    first_queue, second_queue = _queue(first), _queue(second)
    mark_outage(first, reason="U1 failure")

    recover_from_outage(first, _Broker())

    assert first_queue.list_pending() == []
    assert len(second_queue.list_pending()) == 1
