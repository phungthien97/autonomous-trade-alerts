import json
from datetime import datetime, timezone

from app.live.config import LiveConfig, SymbolParams, load_live_config, save_live_config
from app.paths import LivePaths, PickerPaths
from app.picker.active import (
    ROTATION_IDLE,
    ActiveSelection,
    ActiveSymbol,
    load_active,
    save_active,
)
from app.picker.apply import apply_pending_selection
from app.picker.pending import PendingSelection, PendingSymbol, save_pending


def _pending(paths: PickerPaths, symbols: list[PendingSymbol]) -> None:
    save_pending(
        paths.pending_selection_path,
        PendingSelection(
            run_id="next",
            computed_at="2026-10-17T16:00:00+00:00",
            apply_after="2026-10-19T13:30:00+00:00",
            symbols=symbols,
        ),
    )


def test_soft_apply_keeps_shared_holdings_adds_new_and_marks_removed(tmp_path):
    picker = PickerPaths(project_root=tmp_path)
    live = LivePaths(project_root=tmp_path)
    save_live_config(
        live.config_path,
        LiveConfig(
            symbols=["KEEP", "DROP"],
            total_cash=1000,
            trading_budget_usd=1000,
            assets=[SymbolParams("KEEP", buy_rise_pct=1), SymbolParams("DROP")],
        ),
    )
    live.state_path.parent.mkdir(parents=True, exist_ok=True)
    live.state_path.write_text(
        json.dumps({"assets": {"KEEP": {"cash": 0, "shares": 3, "peak": 20, "trough": 15}}}),
        encoding="utf-8",
    )
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="old",
            run_id="old",
            symbols=[
                ActiveSymbol("KEEP", 0.01, 0.04, entry_pending=False),
                ActiveSymbol("DROP", 0.01, 0.04, entry_pending=False),
            ],
        ),
    )
    _pending(
        picker,
        [
            PendingSymbol("KEEP", 0.02, 0.03, 0.1, 0.2),
            PendingSymbol("ADD", 0.015, 0.04, 0.1, 0.2),
        ],
    )

    result = apply_pending_selection(picker, live, datetime(2026, 10, 19, 13, 30, tzinfo=timezone.utc))

    assert result.reason == "applied_soft_change"
    cfg = load_live_config(live.config_path)
    assert cfg.symbols == ["KEEP", "ADD", "DROP"]
    assert next(a for a in cfg.assets if a.symbol == "KEEP").buy_rise_pct == 2
    state = json.loads(live.state_path.read_text(encoding="utf-8"))
    assert state["assets"]["KEEP"]["shares"] == 3
    active = load_active(picker.active_selection_path)
    assert active is not None and active.rotation_phase == ROTATION_IDLE
    assert [row.symbol for row in active.symbols] == ["KEEP", "ADD", "DROP"]
    assert active.get("KEEP").entry_pending is False
    assert active.get("ADD").entry_pending is True
    assert active.get("DROP").exit_only is True


def test_settings_only_apply_keeps_shared_symbols_active(tmp_path):
    picker = PickerPaths(project_root=tmp_path)
    live = LivePaths(project_root=tmp_path)
    save_live_config(
        live.config_path,
        LiveConfig(
            symbols=["AAA"],
            assets=[SymbolParams("AAA", buy_rise_pct=1, sell_drop_pct=4)],
        ),
    )
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="old",
            run_id="old",
            symbols=[ActiveSymbol("AAA", 0.01, 0.04, entry_pending=False)],
        ),
    )
    live.state_path.parent.mkdir(parents=True, exist_ok=True)
    live.state_path.write_text(
        json.dumps({"assets": {"AAA": {
            "cash": 0, "shares": 3, "peak": 125, "trough": None,
            "last_price": 120,
        }}}),
        encoding="utf-8",
    )
    _pending(picker, [PendingSymbol("AAA", 0.02, 0.03, 0.1, 0.2)])

    result = apply_pending_selection(picker, live, datetime(2026, 10, 19, 13, 30, tzinfo=timezone.utc))

    assert result.reason == "applied_settings_only"
    active = load_active(picker.active_selection_path)
    assert active is not None and active.rotation_phase == ROTATION_IDLE
    assert active.get("AAA").entry_pending is False
    assert active.get("AAA").exit_only is False
    state = json.loads(live.state_path.read_text(encoding="utf-8"))
    assert state["assets"]["AAA"]["peak"] == 125
    assert state["assets"]["AAA"]["trough"] is None


def test_readding_exit_only_symbol_does_not_duplicate_active_row(tmp_path):
    picker = PickerPaths(project_root=tmp_path)
    live = LivePaths(project_root=tmp_path)
    save_live_config(
        live.config_path,
        LiveConfig(symbols=["AAA"], assets=[SymbolParams("AAA")]),
    )
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="old",
            run_id="old",
            symbols=[ActiveSymbol("AAA", 0.01, 0.04, exit_only=True)],
        ),
    )
    _pending(picker, [PendingSymbol("AAA", 0.02, 0.03, 0.1, 0.2)])

    apply_pending_selection(picker, live, datetime(2026, 10, 19, 13, 30, tzinfo=timezone.utc))

    active = load_active(picker.active_selection_path)
    assert active is not None
    assert [row.symbol for row in active.symbols] == ["AAA"]
    assert active.get("AAA").exit_only is False
    assert active.get("AAA").entry_pending is True
