import json
from datetime import datetime, timezone

from app.audit.log import AuditLog
from app.broker import InMemoryBroker
from app.live.config import LiveConfig, SymbolParams, load_live_config, save_live_config
from app.live.modes import TradingMode
from app.live_worker import run_live_once
from app.paths import LivePaths, PickerPaths
from app.picker.active import ActiveSelection, ActiveSymbol, load_active, save_active
from app.risk import RiskController
from tests.allocation_fixtures import seed_fixed_target_set


def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_TRADING_CONFIRM", "YES")
    paths = LivePaths(project_root=tmp_path)
    paths.state_dir.mkdir(parents=True)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.live,
            symbols=["AAA"],
            total_cash=1000.0,
            trading_budget_usd=1000.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=50.0)],
            allow_fractional_default=True,
        ),
    )
    return paths


def test_flat_exit_only_is_pruned(tmp_path, monkeypatch) -> None:
    """Already-flat drops must leave the book (IBKR omits zero positions)."""
    from app.live.config import load_live_config
    from app.picker.active import load_active

    paths = _setup(tmp_path, monkeypatch)
    picker = PickerPaths(project_root=tmp_path)
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="t",
            run_id="r",
            symbols=[ActiveSymbol("AAA", 0.01, 0.5, exit_only=True)],
        ),
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    out = run_live_once(paths, broker, risk, audit, t1, {"AAA": 100.0}, {"AAA": "b1"})
    assert broker.get_positions().get("AAA", 0) == 0
    assert all(d.get("symbol") != "AAA" for d in out["decisions"])
    active = load_active(picker.active_selection_path)
    assert active is not None
    assert active.get("AAA") is None
    cfg = load_live_config(paths.config_path)
    assert "AAA" not in [str(s).upper() for s in cfg.symbols]


def test_exit_only_long_can_sell_then_prunes(tmp_path, monkeypatch) -> None:
    """Still-long exit_only may SELL; once flat it is removed from the book."""
    from app.live.config import load_live_config
    from app.picker.active import load_active

    paths = _setup(tmp_path, monkeypatch)
    picker = PickerPaths(project_root=tmp_path)
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="t",
            run_id="r",
            symbols=[ActiveSymbol("AAA", 0.01, 0.5, exit_only=True)],
        ),
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    broker.positions["AAA"] = 10.0
    # Persist peak so a drop can sell.
    paths.state_path.write_text(
        json.dumps(
            {
                "cash_usd": 0.0,
                "assets": {
                    "AAA": {
                        "cash": 0.0,
                        "shares": 10.0,
                        "peak": 100.0,
                        "trough": 90.0,
                        "last_price": 100.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    # 50% sell_drop from peak 100 → sell at/under 50; use 49 to force SELL.
    out = run_live_once(paths, broker, risk, audit, t1, {"AAA": 49.0}, {"AAA": "b1"})
    assert out["decisions"][0]["symbol"] == "AAA"
    assert out["decisions"][0]["signal"] == "SELL"
    assert out["decisions"][0]["action"] in {"submitted", "filled", "partial"}
    # Memory broker fills immediately → flat → pruned this cycle.
    active = load_active(picker.active_selection_path)
    assert active is not None
    assert active.get("AAA") is None
    cfg = load_live_config(paths.config_path)
    assert "AAA" not in [str(s).upper() for s in cfg.symbols]
    assert float(broker.get_positions().get("AAA", 0) or 0) == 0.0


def test_seeded_bounce_entry_buys_once_price_clears_low_plus_threshold(tmp_path, monkeypatch) -> None:
    paths = _setup(tmp_path, monkeypatch)
    picker = PickerPaths(project_root=tmp_path)
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="t",
            run_id="r",
            symbols=[ActiveSymbol("AAA", 0.01, 0.5, awaiting_first_buy=True)],
        ),
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)
    # The lowest of 20 completed bars is $100; a 1% bounce qualifies at $101.
    history = [110.0] * 19 + [100.0]
    run_live_once(paths, broker, risk, audit, t1, {"AAA": 100.0}, {"AAA": "b1"}, closes_by_symbol={"AAA": history})
    out = run_live_once(
        paths,
        broker,
        risk,
        audit,
        t2,
        {"AAA": 101.5},
        {"AAA": "b2"},
        closes_by_symbol={"AAA": history + [101.5]},
    )
    assert broker.get_positions().get("AAA", 0) > 0
    assert out["decisions"][0]["signal"] == "BUY"
    reason = out["decisions"][0]["signal_reason"]
    assert "bounce reached" in reason
    assert "$100.00" in reason


def test_entry_bounce_fails_closed_without_close_history(tmp_path, monkeypatch) -> None:
    """Empty closes_by_symbol must block first buy (production used to omit history)."""
    paths = _setup(tmp_path, monkeypatch)
    picker = PickerPaths(project_root=tmp_path)
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="t",
            run_id="r",
            symbols=[ActiveSymbol("AAA", 0.01, 0.5, awaiting_first_buy=True)],
        ),
    )
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)
    run_live_once(paths, broker, risk, audit, t1, {"AAA": 100.0}, {"AAA": "b1"})
    out = run_live_once(paths, broker, risk, audit, t2, {"AAA": 102.0}, {"AAA": "b2"})
    assert broker.get_positions().get("AAA", 0) == 0
    assert out["decisions"][0]["gate"] == "entry_history_pending"
    assert "need 20 regular-hours hourly closes" in out["decisions"][0]["signal_reason"]


def test_deferred_allocation_blocks_qualified_seeded_entry(tmp_path, monkeypatch) -> None:
    from app.live.capital_plan import DEFERRED, CapitalPlan, save_capital_plan

    paths = _setup(tmp_path, monkeypatch)
    picker = PickerPaths(project_root=tmp_path)
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="t", run_id="r",
            symbols=[ActiveSymbol("AAA", 0.01, 0.5, entry_pending=True)],
        ),
    )
    save_capital_plan(paths.capital_plan_path, CapitalPlan(
        amount=1000, currency="CAD", status=DEFERRED, symbols=["AAA"],
    ))
    broker = InMemoryBroker(1000.0, last_prices={"AAA": 101.5})
    history = [110.0] * 19 + [100.0]
    out = run_live_once(
        paths, broker, RiskController(paths.risk_path), AuditLog(paths.audit_log_path),
        datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc),
        {"AAA": 101.5}, {"AAA": "2026-09-23T14:00:00+00:00"},
        closes_by_symbol={"AAA": history + [101.5]},
    )
    assert broker.get_positions().get("AAA", 0) == 0
    assert out["decisions"][0]["gate"] == "capital_plan_pending"


def test_retained_topup_uses_fresh_trough_and_does_not_need_seed_history(tmp_path, monkeypatch):
    paths = _setup(tmp_path, monkeypatch)
    cfg = load_live_config(paths.config_path)
    cfg.trading_budget_usd = 1500.0
    save_live_config(paths.config_path, cfg)
    paths.state_path.write_text(
        json.dumps({
            "cash_usd": 1300.0,
            "trading_budget_usd": 1500.0,
            "allocation_signature": {"symbols": ["AAA"], "budget_usd": 900.0},
            "assets": {"AAA": {"cash": 0.0, "shares": 2.0, "peak": 110.0, "trough": 90.0}},
        }),
        encoding="utf-8",
    )
    broker = InMemoryBroker(1300.0, positions={"AAA": 2.0}, last_prices={"AAA": 100.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    at = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    first = run_live_once(paths, broker, risk, audit, at, {"AAA": 100.0}, {"AAA": "b1"})
    assert broker.get_positions()["AAA"] == 2.0
    assert first["decisions"][0]["gate"] == "base_topup_bounce_waiting"
    second = run_live_once(paths, broker, risk, audit, at.replace(minute=5), {"AAA": 95.0}, {"AAA": "b2"})
    assert broker.get_positions()["AAA"] == 2.0
    assert second["decisions"][0]["gate"] == "base_topup_bounce_waiting"
    third = run_live_once(paths, broker, risk, audit, at.replace(minute=10), {"AAA": 96.0}, {"AAA": "b3"})
    assert broker.get_positions()["AAA"] > 2.0
    assert third["decisions"][0]["signal"] == "BUY"


def test_new_entry_partial_fill_waits_for_normal_bounce_before_each_topup(tmp_path, monkeypatch):
    paths = _setup(tmp_path, monkeypatch)
    cfg = load_live_config(paths.config_path)
    cfg.total_cash = 20_000.0
    cfg.trading_budget_usd = 20_000.0
    cfg.use_account_cash = True
    cfg.allow_fractional_default = False
    save_live_config(paths.config_path, cfg)

    picker = PickerPaths(project_root=tmp_path)
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="t",
            run_id="r",
            symbols=[ActiveSymbol("AAA", 0.01, 0.5, entry_pending=True)],
        ),
    )
    checkpoint = datetime.now(timezone.utc).isoformat()
    state = seed_fixed_target_set(
        {
            "cash_usd": 20_000.0,
            "trading_budget_usd": 20_000.0,
            "positions_synced_at_utc": checkpoint,
            "assets": {
                "AAA": {
                    "cash": 0.0, "shares": 0.0, "peak": None, "trough": None,
                    "last_price": 100.0, "base_target_shares": 100,
                    "topup_pending": False,
                }
            },
        },
        symbols=["AAA"],
        budget_usd=20_000.0,
        target_shares={"AAA": 100},
    )
    paths.state_path.write_text(json.dumps(state), encoding="utf-8")

    broker = InMemoryBroker(
        20_000.0, last_prices={"AAA": 101.0}, fractional=False, partial_fill_ratio=0.5
    )
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    history = [100.0] * 20
    now = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)

    first = run_live_once(
        paths, broker, risk, audit, now, {"AAA": 101.0}, {"AAA": "bar-1"},
        closes_by_symbol={"AAA": history},
    )
    first_state = json.loads(paths.state_path.read_text(encoding="utf-8"))
    first_active = load_active(picker.active_selection_path)
    assert first["decisions"][0]["action"] == "partial"
    assert broker.get_positions()["AAA"] == 50.0
    assert first_state["assets"]["AAA"]["topup_pending"] is True
    assert first_state["assets"]["AAA"]["topup_trough"] == 101.0
    assert first_active is not None and first_active.get("AAA").entry_pending is False

    # A partial first fill does not immediately resend the remaining shares.
    waiting = run_live_once(
        paths, broker, risk, audit, now.replace(minute=5),
        {"AAA": 101.0}, {"AAA": "bar-2"}, closes_by_symbol={"AAA": history},
    )
    assert broker.get_positions()["AAA"] == 50.0
    assert waiting["decisions"][0]["gate"] == "base_topup_bounce_waiting"
    assert len(broker.orders) == 1

    # A normal 1% bounce from the post-fill low retries only the target gap.
    retried = run_live_once(
        paths, broker, risk, audit, now.replace(minute=10),
        {"AAA": 102.1}, {"AAA": "bar-3"}, closes_by_symbol={"AAA": history},
    )
    after_retry = json.loads(paths.state_path.read_text(encoding="utf-8"))
    assert retried["decisions"][0]["signal"] == "BUY"
    assert retried["decisions"][0]["action"] == "partial"
    assert broker.get_positions()["AAA"] == 75.0
    assert after_retry["assets"]["AAA"]["topup_pending"] is True
    assert after_retry["assets"]["AAA"]["topup_trough"] == 102.1

    # After another partial fill, require a fresh bounce from that fill price.
    waiting_again = run_live_once(
        paths, broker, risk, audit, now.replace(minute=15),
        {"AAA": 102.1}, {"AAA": "bar-4"}, closes_by_symbol={"AAA": history},
    )
    assert broker.get_positions()["AAA"] == 75.0
    assert waiting_again["decisions"][0]["gate"] == "base_topup_bounce_waiting"
    assert len(broker.orders) == 2


def test_zero_quantity_reason_explains_cash(tmp_path, monkeypatch) -> None:
    paths = _setup(tmp_path, monkeypatch)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.live,
            symbols=["AAA"],
            total_cash=500.0,
            trading_budget_usd=500.0,
            assets=[SymbolParams("AAA", buy_rise_pct=1.0, sell_drop_pct=50.0)],
            allow_fractional_default=False,
        ),
    )
    picker = PickerPaths(project_root=tmp_path)
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="t",
            run_id="r",
            symbols=[ActiveSymbol("AAA", 0.01, 0.5, awaiting_first_buy=False)],
        ),
    )
    # Seed trough so BUY fires; cash too small for 1 whole share at ~$800.
    paths.state_path.write_text(
        '{"assets":{"AAA":{"cash":500.0,"shares":0.0,"peak":null,"trough":700.0}},'
        '"cash_usd":500.0,"orders_today":0,"reject_streak":0}',
        encoding="utf-8",
    )
    broker = InMemoryBroker(500.0, last_prices={"AAA": 800.0})
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    t1 = datetime(2026, 9, 23, 14, 0, tzinfo=timezone.utc)
    history = [700.0] * 20 + [800.0]
    out = run_live_once(
        paths,
        broker,
        risk,
        audit,
        t1,
        {"AAA": 800.0},
        {"AAA": "b1"},
        closes_by_symbol={"AAA": history},
    )
    d0 = out["decisions"][0]
    assert d0["signal"] == "BUY"
    assert d0["plan"] == "can't afford 1 share"
    assert "can't buy 1 share" in d0["signal_reason"]
    assert "$800.00" in d0["signal_reason"]


def test_buy_uses_sleeve_cash_not_broker_million(tmp_path, monkeypatch) -> None:
    """Sleeve cash ~$520 must not buy 11 shares just because IBKR paper is rich."""
    paths = _setup(tmp_path, monkeypatch)
    save_live_config(
        paths.config_path,
        LiveConfig(
            mode=TradingMode.live,
            symbols=["P", "FICO"],
            total_cash=3000.0,
            trading_budget_usd=3000.0,
            use_account_cash=False,
            assets=[
                SymbolParams("P", buy_rise_pct=1.0, sell_drop_pct=50.0),
                SymbolParams("FICO", buy_rise_pct=1.0, sell_drop_pct=50.0),
            ],
            allow_fractional_default=False,
        ),
    )
    picker = PickerPaths(project_root=tmp_path)
    save_active(
        picker.active_selection_path,
        ActiveSelection(
            applied_at="t",
            run_id="r",
            symbols=[
                ActiveSymbol("P", 0.01, 0.5, awaiting_first_buy=False),
                ActiveSymbol("FICO", 0.01, 0.5, awaiting_first_buy=False),
            ],
        ),
    )
    paths.state_path.write_text(
        json.dumps(
            {
                "assets": {
                    "P": {"cash": 520.0, "shares": 0.0, "peak": None, "trough": 100.0},
                    "FICO": {"cash": 0.0, "shares": 1.0, "peak": 800.0, "trough": None},
                },
                "cash_usd": 1_000_000.0,
                "orders_today": 0,
                "reject_streak": 0,
            }
        ),
        encoding="utf-8",
    )
    broker = InMemoryBroker(
        1_000_000.0,
        positions={"FICO": 1.0},
        last_prices={"P": 130.0, "FICO": 800.0},
        fractional=False,
    )
    risk = RiskController(paths.risk_path)
    audit = AuditLog(paths.audit_log_path)
    # Wednesday 15:00 UTC = 11:00 ET — inside regular session
    t1 = datetime(2026, 10, 21, 15, 0, tzinfo=timezone.utc)
    run_live_once(
        paths,
        broker,
        risk,
        audit,
        t1,
        {"P": 130.0, "FICO": 800.0},
        {"P": "b1", "FICO": "b2"},
    )
    p_shares = float(broker.get_positions().get("P", 0) or 0)
    # $520 / $130 = 4 whole shares max — never ~11 from equal re-split of $3000.
    assert p_shares <= 4.0 + 1e-9
    assert p_shares >= 1.0


def test_latest_prices_forwards_close_series() -> None:
    from app.live_worker import _latest_prices

    class _Broker:
        def latest_hourly_closes(self, symbols, *, use_rth=True):
            assert symbols == ["AAA"]
            assert use_rth is True
            return (
                {"AAA": 101.5},
                {"AAA": "2026-10-07T19:00:00+00:00"},
                {"AAA": [100.0] * 19 + [101.5]},
            )

    prices, bars, closes, source = _latest_prices(["AAA"], broker_inner=_Broker())
    assert source == "ibkr_rth_hourly"
    assert prices["AAA"] == 101.5
    assert bars["AAA"].startswith("2026-10-07")
    assert len(closes["AAA"]) == 20
    assert closes["AAA"][-1] == 101.5


def test_latest_prices_fail_closed_without_yahoo_on_ibkr_empty() -> None:
    from app.live_worker import _latest_prices

    class _Empty:
        def latest_hourly_closes(self, symbols, *, use_rth=True):
            return {}, {}, {}

    prices, bars, closes, source = _latest_prices(
        ["AAA"], broker_inner=_Empty(), allow_yahoo_fallback=False
    )
    assert source == "ibkr_unavailable"
    assert prices == {}
    assert bars == {}
    assert closes == {}
