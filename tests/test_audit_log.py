from app.audit import AuditLog
from app.audit.history import load_decision_history
from datetime import date, datetime, timezone, timedelta
from zoneinfo import ZoneInfo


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
    today = datetime.now(ZoneInfo("America/New_York")).date()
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


def test_decision_history_displays_and_filters_eastern_calendar_day(tmp_path) -> None:
    path = tmp_path / "accounts" / "U123" / "live" / "audit" / "events.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        '{"ts":"2026-01-05T01:30:00+00:00","event_type":"fill","payload":{"symbol":"AAPL"}}\n',
        encoding="utf-8",
    )

    rows = load_decision_history(
        tmp_path,
        account_id="U123",
        start_date=date(2026, 1, 4),
        end_date=date(2026, 1, 4),
    )

    assert len(rows) == 1
    assert rows[0]["Time (Eastern)"] == "2026-01-04 08:30:00 PM EST"
    assert "Time (UTC)" not in rows[0]
    assert load_decision_history(
        tmp_path,
        account_id="U123",
        start_date=date(2026, 1, 5),
        end_date=date(2026, 1, 5),
    ) == []


def test_capital_plan_history_rows_explain_waiting_symbols(tmp_path) -> None:
    from app.live.capital_plan_audit import capital_plan_summary

    path = tmp_path / "accounts" / "U123" / "live" / "audit" / "events.jsonl"
    log = AuditLog(path)
    log.append(
        "capital_plan_result",
        capital_plan_summary({
            "status": "partial",
            "budget_usd": 1000.0,
            "symbols": ["SN", "CRWD"],
            "orders": [],
            "skipped": [
                {"symbol": "SN", "reason": "bounce_gate"},
                {"symbol": "CRWD", "reason": "bounce_gate"},
            ],
        }),
    )

    rows = load_decision_history(tmp_path, account_id="U123")

    assert rows[0]["Stock"] == "SN, CRWD"
    assert rows[0]["Source"] == "Capital Plan"
    assert rows[0]["Sleeve"] == "Portfolio"
    assert "waiting for a top-up price bounce: SN, CRWD" in rows[0]["Reason"]
    assert "Budget: $1,000.00 USD" in rows[0]["Reason"]
    assert len(load_decision_history(tmp_path, account_id="U123", symbol="crwd")) == 1


def test_legacy_capital_plan_history_rows_are_labeled_without_inventing_detail(tmp_path) -> None:
    path = tmp_path / "accounts" / "U123" / "live" / "audit" / "events.jsonl"
    log = AuditLog(path)
    log.append("capital_plan_result", {"status": "partial", "budget_usd": 100.0, "error": None})

    rows = load_decision_history(tmp_path, account_id="U123")

    assert rows[0]["Stock"] == "Portfolio"
    assert rows[0]["Source"] == "Capital Plan"
    assert rows[0]["Sleeve"] == "Portfolio"
    assert "no per-symbol detail was recorded" in rows[0]["Reason"]
