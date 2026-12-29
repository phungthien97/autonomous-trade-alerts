import json

import pytest

from app.live.first_entry_repair import reconstruct_first_entries, repair_first_entry_state
from app.paths import LivePaths


def _append_fill(path, *, ts, symbol, side, qty, price, order_id, filled_at=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "symbol": symbol,
        "side": side,
        "filled_qty": qty,
        "avg_price": price,
        "order_id": order_id,
    }
    if filled_at is not None:
        payload["filled_at"] = filled_at
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"ts": ts, "event_type": "fill", "payload": payload}) + "\n")


def _paths(tmp_path):
    paths = LivePaths(project_root=tmp_path, account_id="DUR123")
    paths.state_dir.mkdir(parents=True)
    return paths


def test_reconstruct_first_entries_tracks_flat_to_long_round_trips(tmp_path):
    paths = _paths(tmp_path)
    audit = paths.audit_log_path
    _append_fill(audit, ts="2026-12-07T14:38:14+00:00", symbol="PANW", side="BUY", qty=271, price=473.23, order_id="2572")
    _append_fill(audit, ts="2026-12-07T16:16:29+00:00", symbol="PANW", side="SELL", qty=271, price=446.0, order_id="2600")
    _append_fill(
        audit,
        ts="2026-12-29T16:18:22+00:00",
        symbol="PANW",
        side="BUY",
        qty=217,
        price=511.7,
        order_id="2758",
        filled_at="2026-12-29T16:18:20+00:00",
    )

    entries = reconstruct_first_entries(audit, ["PANW"])

    assert entries["PANW"].quantity == pytest.approx(217.0)
    assert entries["PANW"].filled_at == "2026-12-29T16:18:20+00:00"
    assert entries["PANW"].order_id == "2758"
    assert entries["PANW"].avg_price == pytest.approx(511.7)


def test_repair_first_entry_state_is_dry_run_then_applies(tmp_path):
    paths = _paths(tmp_path)
    _append_fill(paths.audit_log_path, ts="2026-12-29T17:09:09+00:00", symbol="FTNT", side="BUY", qty=533, price=208.12, order_id="2772")
    paths.state_path.write_text(json.dumps({"assets": {"FTNT": {
        "shares": 533.0,
        "peak": 208.02,
        "first_entry_filled_at": None,
        "first_entry_order_id": None,
    }}}), encoding="utf-8")

    dry = repair_first_entry_state(paths, symbols=["FTNT"], dry_run=True)
    before = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert dry["changed"][0]["order_id"] == "2772"
    assert before["assets"]["FTNT"]["first_entry_filled_at"] is None

    applied = repair_first_entry_state(paths, symbols=["FTNT"], dry_run=False)
    after = json.loads(paths.state_path.read_text(encoding="utf-8"))
    row = after["assets"]["FTNT"]
    assert applied["changed"][0]["symbol"] == "FTNT"
    assert row["first_entry_filled_at"] == "2026-12-29T17:09:09+00:00"
    assert row["first_entry_order_id"] == "2772"
    assert row["peak"] == pytest.approx(208.12)


def test_repair_refuses_quantity_mismatch(tmp_path):
    paths = _paths(tmp_path)
    _append_fill(paths.audit_log_path, ts="2026-12-29T17:09:09+00:00", symbol="FTNT", side="BUY", qty=533, price=208.12, order_id="2772")
    paths.state_path.write_text(json.dumps({"assets": {"FTNT": {
        "shares": 500.0,
        "peak": 208.02,
        "first_entry_filled_at": None,
        "first_entry_order_id": None,
    }}}), encoding="utf-8")

    result = repair_first_entry_state(paths, symbols=["FTNT"], dry_run=False)

    assert result["changed"] == []
    assert result["skipped"] == [{"symbol": "FTNT", "reason": "reconstructed_quantity_mismatch"}]
    row = json.loads(paths.state_path.read_text(encoding="utf-8"))["assets"]["FTNT"]
    assert row["first_entry_filled_at"] is None
