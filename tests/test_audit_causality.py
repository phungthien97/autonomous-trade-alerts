import json
from datetime import datetime, timedelta, timezone

from app.audit import AuditLog
from app.audit.history import load_decision_history
from app.audit.outages import classify_worker_outage
from app.live.capital_plan_audit import append_capital_plan_result_transition
from app.live.config import LiveConfig, SymbolParams, save_live_config
from app.live.control import set_trading_budget_usd
from app.paths import LivePaths


def _audit_path(root, account="U123"):
    return root / "accounts" / account / "live" / "audit" / "events.jsonl"


def test_audit_metadata_round_trip(tmp_path):
    path = _audit_path(tmp_path)
    log = AuditLog(path)

    log.append(
        "budget_change",
        {"previous_usd": 100.0, "current_usd": 200.0},
        actor="worker",
        cause="capital_plan_execution",
        initiated_by="user",
    )

    row = log.read_all()[0]
    assert row["actor"] == "worker"
    assert row["cause"] == "capital_plan_execution"
    assert row["initiated_by"] == "user"


def test_identical_capital_plan_rows_are_grouped_read_side(tmp_path):
    path = _audit_path(tmp_path)
    log = AuditLog(path)
    payload = {"status": "partial", "budget_usd": 100.0, "error": None}

    log.append("capital_plan_result", dict(payload))
    log.append("capital_plan_result", dict(payload))
    log.append("capital_plan_result", dict(payload))

    rows = load_decision_history(tmp_path, account_id="U123")

    assert len(rows) == 1
    assert rows[0]["Occurrences"] == 3
    assert rows[0]["First occurrence (Eastern)"]
    assert rows[0]["Actor"] == "Worker (inferred)"
    assert rows[0]["Cause"] == "Capital plan status"


def test_meaningful_events_are_not_grouped_even_when_payloads_match(tmp_path):
    path = _audit_path(tmp_path)
    log = AuditLog(path)
    payload = {"symbol": "AAPL", "side": "BUY", "quantity": 1}

    log.append("fill", dict(payload))
    log.append("fill", dict(payload))

    rows = load_decision_history(tmp_path, account_id="U123")

    assert len(rows) == 2
    assert all(row["Occurrences"] == "" for row in rows)


def test_legacy_budget_change_infers_worker_when_capital_plan_follows(tmp_path):
    path = _audit_path(tmp_path)
    log = AuditLog(path)

    log.append("budget_change", {"previous_usd": 90.0, "current_usd": 100.0})
    log.append("capital_plan_result", {"status": "partial", "budget_usd": 100.0, "error": None})

    rows = load_decision_history(tmp_path, account_id="U123")
    budget = next(row for row in rows if row["_event"] == "budget_change")

    assert budget["Actor"] == "Worker (inferred)"
    assert budget["Cause"] == "Capital plan execution"


def test_explicit_budget_causality_is_not_marked_as_inferred(tmp_path):
    path = _audit_path(tmp_path)
    log = AuditLog(path)

    log.append(
        "budget_change",
        {"previous_usd": 90.0, "current_usd": 100.0},
        actor="worker",
        cause="capital_plan_execution",
        initiated_by="user",
    )

    row = load_decision_history(tmp_path, account_id="U123")[0]

    assert row["Actor"] == "Worker"
    assert row["Cause"] == "Capital plan execution"
    assert row["Initiated by"] == "User"


def test_outage_classification_distinguishes_expected_extended_and_abnormal():
    start = datetime(2026, 12, 29, 5, 0, tzinfo=timezone.utc)  # midnight ET, outside RTH

    expected = classify_worker_outage(
        "Market prices unavailable (ibkr_unavailable)",
        start,
        recovered_at=datetime(2026, 12, 29, 15, 30, tzinfo=timezone.utc),
    )
    assert expected["outage_class"] == "expected_non_rth_data_unavailable"
    assert expected["outage_severity"] == "expected"

    extended = classify_worker_outage(
        "Market prices unavailable (ibkr_unavailable)",
        start,
        recovered_at=datetime(2026, 12, 29, 16, 0, tzinfo=timezone.utc),
    )
    assert extended["outage_class"] == "abnormal_extended_price_outage"
    assert extended["outage_severity"] == "abnormal"

    warmup = classify_worker_outage(
        "Market prices unavailable (ibkr_unavailable)",
        datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc),
        recovered_at=datetime(2026, 12, 29, 15, 35, tzinfo=timezone.utc),
    )
    assert warmup["outage_class"] == "expected_market_data_warmup"

    rth = classify_worker_outage(
        "Market prices unavailable (ibkr_unavailable)",
        datetime(2026, 12, 29, 16, 0, tzinfo=timezone.utc),
    )
    assert rth["outage_class"] == "abnormal_price_outage"

    missing_time = classify_worker_outage(
        "Market prices unavailable (ibkr_unavailable)",
        None,
    )
    assert missing_time["outage_class"] == "unclassified_price_outage"
    assert missing_time["outage_severity"] == "needs_review"

    drift = classify_worker_outage(
        "IBKR position change has no matching bot fill: AAA",
        start,
    )
    assert drift["outage_class"] == "abnormal_position_drift"

    restart = classify_worker_outage(
        "IBKR connection failed: ConnectionRefusedError",
        datetime(2026, 12, 29, 23, 45, tzinfo=timezone.utc),
    )
    assert restart["outage_class"] == "expected_gateway_restart"


def test_decision_history_pairs_outage_recovery_with_expected_class(tmp_path):
    path = _audit_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "ts": "2026-12-29T05:00:00+00:00",
            "event_type": "worker_outage",
            "account_id": "U123",
            "payload": {"reason": "Market prices unavailable (ibkr_unavailable)"},
        },
        {
            "ts": "2026-12-29T15:30:00+00:00",
            "event_type": "outage_recovered",
            "account_id": "U123",
            "payload": {"reason": "Old orders and queued decisions were cleared; the worker will decide again."},
        },
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    history = load_decision_history(tmp_path, account_id="U123")

    assert len(history) == 2
    assert all(row["Outage class"].startswith("Expected") for row in history)


def test_capital_plan_transition_logging_suppresses_repeats_and_heartbeats():
    class MemoryAudit:
        def __init__(self):
            self.rows = []

        def append(self, event_type, payload, **metadata):
            self.rows.append({"event_type": event_type, "payload": payload, **metadata})

    audit = MemoryAudit()
    raw = {}
    start = datetime(2026, 12, 31, 15, 0, tzinfo=timezone.utc)
    summary = {
        "status": "partial",
        "budget_usd": 100.0,
        "execution_cause": "capital_plan_execution",
    }

    assert append_capital_plan_result_transition(audit, raw, dict(summary), now=start) is True
    assert append_capital_plan_result_transition(
        audit, raw, dict(summary), now=start + timedelta(minutes=5)
    ) is False
    assert len(audit.rows) == 1
    assert audit.rows[0]["cause"] == "capital_plan_execution"

    assert append_capital_plan_result_transition(
        audit, raw, dict(summary), now=start + timedelta(hours=2, minutes=1)
    ) is True
    assert audit.rows[-1]["cause"] == "capital_plan_heartbeat"

    changed = dict(summary, budget_usd=101.0)
    assert append_capital_plan_result_transition(
        audit, raw, changed, now=start + timedelta(hours=2, minutes=2)
    ) is True
    assert audit.rows[-1]["cause"] == "capital_plan_execution"
    assert len(audit.rows) == 3


def test_worker_budget_write_records_capital_plan_causality(tmp_path):
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            symbols=["AAA"],
            total_cash=1000.0,
            trading_budget_usd=500.0,
            assets=[SymbolParams(symbol="AAA")],
        ),
    )

    set_trading_budget_usd(
        paths,
        750.0,
        audit_actor="worker",
        audit_cause="capital_plan_execution",
        audit_initiated_by="user",
        allocation_id="plan-1",
    )

    row = AuditLog(paths.audit_log_path).read_all()[0]
    assert row["actor"] == "worker"
    assert row["cause"] == "capital_plan_execution"
    assert row["initiated_by"] == "user"
    assert row["payload"]["allocation_id"] == "plan-1"
    assert "Worker updated the execution budget" in row["payload"]["reason"]
    assert "User changed the account budget" not in row["payload"]["reason"]
