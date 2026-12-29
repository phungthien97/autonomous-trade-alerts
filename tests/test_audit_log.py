from app.audit import AuditLog
from app.audit.history import load_decision_history
from datetime import date, datetime, timezone, timedelta


def test_append_two_events_and_grow(tmp_path) -> None:
    path = tmp_path / "nested" / "events.jsonl"
    log = AuditLog(path)
    log.append("intent", {"symbol": "AAPL"})
    log.append("fill", {"symbol": "AAPL", "qty": 1})
    rows = log.read_all()
    assert [row["event_type"] for row in rows] == ["intent", "fill"]
    assert rows[0]["payload"]["symbol"] == "AAPL"
    assert "ts" in rows[1]
    size_after_two = path.stat().st_size
    log.append("fee", {"total": 0.35})
    assert path.stat().st_size > size_after_two
    assert len(log.read_all()) == 3


def test_account_history_filters_and_two_year_retention(tmp_path) -> None:
    path = tmp_path / "accounts" / "U123" / "live" / "audit" / "events.jsonl"
    log = AuditLog(path)
    log.append("fill", {"symbol": "AAPL", "source": "Manual", "side": "BUY"})
    rows = log.read_all()
    assert rows[0]["account_id"] == "U123"
    today = datetime.now(timezone.utc).date()
    filtered = load_decision_history(tmp_path, account_id="U123", start_date=today,
                                     end_date=today, symbol="aapl", source="Manual",
                                     decision_type="fill")
    assert filtered[0]["Stock"] == "AAPL"
    other = AuditLog(tmp_path / "accounts" / "U456" / "live" / "audit" / "events.jsonl")
    other.append("fill", {"symbol": "MSFT", "source": "Automatic"})
    assert len(load_decision_history(tmp_path, account_id="U123")) == 1
    old = datetime.now(timezone.utc) - timedelta(days=800)
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"ts":"' + old.isoformat() + '","event_type":"old","payload":{}}\n')
    assert log.prune() == 1
    assert [row["event_type"] for row in log.read_all()] == ["fill"]
