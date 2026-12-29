from pathlib import Path
import json

from app.picker.active import (
    ActiveSelection,
    ActiveSymbol,
    clear_awaiting_first_buy,
    clear_exit_only_if_flat,
    load_active,
    prune_exit_only_if_flat,
    prune_flat_exit_only,
    reconcile_awaiting_first_buy,
    save_active,
)


def test_active_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "active_selection.json"
    data = ActiveSelection(
        applied_at="2026-10-13T13:35:00+00:00",
        run_id="run1",
        symbols=[
            ActiveSymbol(
                symbol="MSFT",
                buy_rise=0.02,
                sell_drop=0.03,
                exit_only=False,
                entry_pending=True,
                joined_at="2026-10-13T13:35:00+00:00",
            )
        ],
    )
    save_active(path, data)
    loaded = load_active(path)
    assert loaded is not None
    assert loaded.symbols[0].symbol == "MSFT"
    assert loaded.symbols[0].entry_pending is True
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["symbols"][0]["entry_pending"] is True
    assert "awaiting_first_buy" not in saved["symbols"][0]


def test_old_active_file_migrates_to_entry_pending(tmp_path: Path) -> None:
    path = tmp_path / "active_selection.json"
    path.write_text(
        json.dumps({
            "applied_at": "t",
            "run_id": "r",
            "symbols": [{
                "symbol": "OLD",
                "buy_rise": 0.02,
                "sell_drop": 0.03,
                "awaiting_first_buy": True,
            }],
        }),
        encoding="utf-8",
    )
    loaded = load_active(path)
    assert loaded is not None and loaded.symbols[0].entry_pending is True
    save_active(path, loaded)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["symbols"][0]["entry_pending"] is True
    assert "awaiting_first_buy" not in saved["symbols"][0]


def test_clear_flags() -> None:
    active = ActiveSelection(
        applied_at="t",
        run_id="r",
        symbols=[
            ActiveSymbol("A", 0.02, 0.03, exit_only=True),
            ActiveSymbol("B", 0.02, 0.03, awaiting_first_buy=True),
        ],
    )
    assert clear_exit_only_if_flat(active, "A", shares=1.0) is False
    assert prune_exit_only_if_flat(active, "A", shares=0.0) is True
    assert active.get("A") is None
    assert clear_awaiting_first_buy(active, "B") is True
    assert active.get("B").awaiting_first_buy is False  # type: ignore[union-attr]


def test_reconcile_awaiting_clears_when_long() -> None:
    active = ActiveSelection(
        applied_at="t",
        run_id="r",
        symbols=[
            ActiveSymbol("P", 0.01, 0.06, awaiting_first_buy=True),
            ActiveSymbol("HUM", 0.015, 0.01, awaiting_first_buy=True),
        ],
    )
    assert reconcile_awaiting_first_buy(active, {"P": 10.0, "HUM": 0.0}) is True
    assert active.get("P").awaiting_first_buy is False  # type: ignore[union-attr]
    assert active.get("HUM").awaiting_first_buy is True  # type: ignore[union-attr]


def test_prune_flat_exit_only_treats_missing_as_zero() -> None:
    """IBKR omits flat positions — orphans must still be removed."""
    active = ActiveSelection(
        applied_at="t",
        run_id="r",
        symbols=[
            ActiveSymbol("P", 0.01, 0.05, exit_only=True),
            ActiveSymbol("HUM", 0.01, 0.05, exit_only=True),
            ActiveSymbol("AMGN", 0.01, 0.05, exit_only=True),
            ActiveSymbol("VLO", 0.01, 0.05, exit_only=True),
            ActiveSymbol("FICO", 0.01, 0.01, exit_only=False),
        ],
    )
    # Broker map has only the still-long exit_only name (and the keeper).
    removed = prune_flat_exit_only(active, {"VLO": 293.0, "FICO": 127.0})
    assert set(removed) == {"P", "HUM", "AMGN"}
    assert {s.symbol for s in active.symbols} == {"VLO", "FICO"}
    assert active.get("VLO").exit_only is True  # type: ignore[union-attr]


def test_prune_flat_exit_only_empty_map_clears_all_exit_only() -> None:
    active = ActiveSelection(
        applied_at="t",
        run_id="r",
        symbols=[
            ActiveSymbol("P", 0.01, 0.05, exit_only=True),
            ActiveSymbol("FICO", 0.01, 0.01),
        ],
    )
    removed = prune_flat_exit_only(active, {})
    assert removed == ["P"]
    assert [s.symbol for s in active.symbols] == ["FICO"]
