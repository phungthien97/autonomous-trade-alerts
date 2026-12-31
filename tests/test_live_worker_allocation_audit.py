from app.live_worker import _audit_allocation_target_error_once


class MemoryAudit:
    def __init__(self):
        self.rows = []

    def append(self, event_type, payload, **metadata):
        self.rows.append({"event_type": event_type, "payload": payload, **metadata})


def test_allocation_target_error_is_audited_once_per_message():
    audit = MemoryAudit()
    raw = {}
    error = ValueError("missing valid reference prices for allocation targets: AAA")

    assert _audit_allocation_target_error_once(
        audit, raw, error, symbols=["AAA"], budget_usd=10_000, source="worker_allocation"
    ) is True
    raw["allocation_target_error"] = str(error)
    assert _audit_allocation_target_error_once(
        audit, raw, error, symbols=["AAA"], budget_usd=10_000, source="worker_allocation"
    ) is False

    assert len(audit.rows) == 1
    assert audit.rows[0]["event_type"] == "allocation_target_error"
    assert audit.rows[0]["payload"]["budget_usd"] == 10_000
