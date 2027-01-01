"""Streamlit render helpers for the remote portfolio tabs (§13)."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.broker.connection_policy import deployment_from_env
from app.live.account_nav import load_daily_nav
from app.live.control import (
    DAILY_ORDER_CAP_MAX,
    DAILY_ORDER_CAP_MIN,
    TRADING_BUDGET_USD_MAX,
    ack_risk,
    approve_allocation_target_drift,
    bot_book_symbols,
    cancel_scheduled_allocation,
    disable_trading,
    enable_trading,
    execute_rebalance_to_equal,
    execute_reduce_to_budget,
    preview_rebalance_from_broker,
    retry_deferred_allocation,
    schedule_allocation,
    set_daily_order_cap,
    set_trading_budget_usd,
)
from app.live.session import is_us_equity_rth, next_rth_open
from app.account_setup import add_bot_account, discover_accounts
from app.accounts import AccountRegistry, display_account_name
from app.picker.active import load_active
from app.picker.artifact_retention import ranking_report_paths, read_json_or_gzip
from app.paths import LivePaths, PickerPaths, ROOT
from app.remote.health import build_health_strip
from app.remote.marks import dashboard_ib_client_id, overlay_ibkr_marks
from app.remote.money import live_money_snapshot
from app.remote.status import (
    account_budget_display,
    load_bot_accounts_status,
    load_live_status,
    load_picker_status,
)

_ET = ZoneInfo("America/New_York")


def _setting_transition(previous: Any, current: Any) -> str:
    if current is None:
        return "waiting"
    new_text = f"{float(current) * 100:g}%"
    return f"{float(previous) * 100:g}% → {new_text}" if previous is not None else new_text


def _gateway_health_log() -> Path | None:
    for candidate in (
        Path.home() / "ibc" / "logs" / "gateway-health.log",
        Path("/home/ubuntu/ibc/logs/gateway-health.log"),
    ):
        if candidate.is_file():
            return candidate
    env = os.environ.get("GATEWAY_HEALTH_LOG")
    if env:
        path = Path(env)
        if path.is_file():
            return path
    return None


def _try_ibkr_marks(status: dict[str, Any], account_id: str | None = None) -> dict[str, Any]:
    def _factory():
        from app.broker.ibkr import IbkrBroker

        os.environ["IB_CLIENT_ID"] = str(dashboard_ib_client_id())
        return IbkrBroker(dry_run=True, account_id=account_id)

    return overlay_ibkr_marks(status, broker_factory=_factory)


def _render_manual_source_controls(st: Any, project_root: Path, account: Any) -> None:
    """Render one account's manual stock/ETF list editor."""
    import json

    from app.live.config import load_live_config
    from app.paths import PickerPaths
    from app.picker.manual import BrokerSymbol, save_confirmed_manual_list, validate_manual_list

    account_id = str(account.account_id)
    paths = PickerPaths(project_root, account_id)
    manual_path = paths.state_dir / "manual_list.json"
    try:
        saved = json.loads(manual_path.read_text(encoding="utf-8"))
        saved_rows = list(saved.get("symbols") or [])
    except (OSError, ValueError):
        saved_rows = []
        saved = {}

    report_path = paths.state_dir / "manual_simulation.json"
    try:
        simulation = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        simulation = None
    if simulation:
        st.write("**Latest manual simulation**")
        if simulation.get("ready") and isinstance(simulation.get("combined"), dict):
            combined = simulation["combined"]
            st.metric("Combined result", f"{float(combined.get('return_pct', 0)) * 100:+.2f}%")
            st.dataframe(simulation.get("per_symbol", []), hide_index=True, use_container_width=True)
        else:
            st.warning(
                "Manual list is waiting for complete price history for: "
                + ", ".join(simulation.get("unresolved_symbols") or [])
            )

    budget = float(account.budget_usd)
    config_path = LivePaths(project_root, account_id).config_path
    if config_path.is_file():
        try:
            config = load_live_config(config_path)
            if config.trading_budget_usd is not None:
                budget = float(config.trading_budget_usd)
        except (OSError, ValueError, TypeError):
            pass

    workflow_path = paths.state_dir / "manual_workflow.json"
    try:
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        workflow = {}
    unresolved = list(workflow.get("unresolved_symbols") or [])
    if (
        workflow.get("status") == "needs_temporary_settings"
        and account.setup_status == "ready"
        and unresolved
    ):
        from app.picker.manual_retry import save_temporary_settings

        st.warning(
            "The latest manual simulation could not finish for these symbols: "
            + ", ".join(unresolved)
            + ". Keep their normal 2% buy / 4% sell values or choose another allowed value."
        )
        with st.form(f"manual_temporary_settings_{account_id}"):
            temporary = {}
            for symbol in unresolved:
                buy_pct, sell_pct = st.columns(2)
                buy = buy_pct.number_input(
                    f"{symbol} buy bounce (%)", min_value=1.0, max_value=15.0,
                    value=2.0, step=.5, key=f"temp_buy_{account_id}_{symbol}",
                )
                sell = sell_pct.number_input(
                    f"{symbol} sell drop (%)", min_value=1.0, max_value=15.0,
                    value=4.0, step=.5, key=f"temp_sell_{account_id}_{symbol}",
                )
                temporary[symbol] = (float(buy) / 100.0, float(sell) / 100.0)
            if st.form_submit_button("Save temporary settings"):
                try:
                    save_temporary_settings(
                        project_root, account_id, temporary,
                        now=datetime.now(_ET), is_new_account=False,
                    )
                    st.success("Temporary settings saved for the unresolved symbols and queued together.")
                    from app.picker.notify import send_account_event_email

                    send_account_event_email(
                        project_root, account_id, "Manual settings queued",
                        "The complete manual list was queued with temporary settings for every unresolved stock.",
                    )
                    st.rerun()
                except Exception as exc:  # noqa: BLE001
                    st.error(f"Temporary settings were not saved: {exc}")

    if account.stock_source == "manual":
        reports = sorted(
            ranking_report_paths(paths.ranking_runs_dir),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        recommendation = None
        for report_file in reports:
            try:
                candidate = read_json_or_gzip(report_file)
            except (OSError, EOFError):
                continue
            if not candidate.get("aborted"):
                recommendation = candidate
                break
        if recommendation:
            st.write("**Automatic picker recommendation · review only**")
            recommendation_rows = list(recommendation.get("selected") or [])
            if recommendation_rows:
                st.dataframe(recommendation_rows, hide_index=True, use_container_width=True)
            else:
                st.info("No automatic list is ready from the latest run.")
            confirmation_key = f"use_picker_confirm_{account_id}"
            if recommendation_rows and st.button(
                "Use this picker list", key=f"use_picker_{account_id}"
            ):
                st.session_state[confirmation_key] = True
                held_positions = {}
                current_active = load_active(paths.active_selection_path)
                old_symbols = [
                    row.symbol for row in (current_active.symbols if current_active else [])
                    if not row.exit_only
                ]
                broker = None
                try:
                    from app.broker.ibkr import IbkrBroker

                    os.environ["IB_CLIENT_ID"] = str(dashboard_ib_client_id())
                    broker = IbkrBroker(dry_run=True, account_id=account_id)
                    try:
                        positions = broker.get_positions(account_id=account_id)
                    except TypeError:
                        positions = broker.get_positions(account_id)
                    for symbol in old_symbols:
                        shares = float(positions.get(symbol, 0.0))
                        if shares > 0:
                            held_positions[symbol] = {
                                "shares": shares,
                                "price": float(broker.get_last_price(symbol) or 0.0),
                            }
                except Exception as exc:  # noqa: BLE001 - summary still works without live marks
                    st.session_state[f"picker_summary_quote_error_{account_id}"] = str(exc)
                finally:
                    if broker is not None and hasattr(broker.ib, "disconnect"):
                        broker.ib.disconnect()
                st.session_state[f"picker_summary_holdings_{account_id}"] = held_positions
                st.session_state[f"picker_summary_old_symbols_{account_id}"] = old_symbols
            if recommendation_rows and st.session_state.get(confirmation_key):
                from app.picker.confirmation import build_manual_change_summary

                summary_rows = [
                    {**row, "price": row.get("last_price")}
                    for row in recommendation_rows
                ]
                current_active_for_summary = load_active(paths.active_selection_path)
                previous_settings = {
                    row.symbol: {"buy_rise": row.buy_rise, "sell_drop": row.sell_drop}
                    for row in (current_active_for_summary.symbols if current_active_for_summary else [])
                    if not row.exit_only
                }
                picker_summary = build_manual_change_summary(
                    current_symbols=st.session_state.get(f"picker_summary_old_symbols_{account_id}", []),
                    proposed_rows=summary_rows,
                    budget_usd=budget,
                    held_positions=st.session_state.get(f"picker_summary_holdings_{account_id}", {}),
                    previous_settings=previous_settings,
                    apply_timing=(
                        "During regular US market hours after confirmation."
                        if is_us_equity_rth(datetime.now(_ET))
                        else f"Next regular US market session ({next_rth_open(datetime.now(_ET)).astimezone(_ET):%a %b %d at %I:%M %p ET})."
                    ),
                )
                st.write("**Picker list change summary**")
                st.write(
                    f"Kept: {', '.join(picker_summary['kept']) or 'none'} · "
                    f"Added: {', '.join(picker_summary['added']) or 'none'} · "
                    f"Removed: {', '.join(picker_summary['removed']) or 'none'}"
                )
                st.write("Priority: " + " → ".join(picker_summary["priority"]))
                if picker_summary["planned_sells"]:
                    st.caption("Planned sells when this change applies; no order is sent until you confirm:")
                    st.dataframe([
                        {"Stock": row["symbol"], "Shares": row["shares"],
                         "Approx. value (USD)": row["value_usd"]}
                        for row in picker_summary["planned_sells"]
                    ], hide_index=True, use_container_width=True)
                st.dataframe([
                    {"Priority": index, "Stock": row["symbol"],
                     "Estimated shares": row["base_shares"],
                     "Buy bounce": _setting_transition(row["previous_buy_rise"], row["buy_rise"]),
                     "Sell drop": _setting_transition(row["previous_sell_drop"], row["sell_drop"])}
                    for index, row in enumerate(picker_summary["settings"], start=1)
                ], hide_index=True, use_container_width=True)
                st.write(
                    "Extra-share pool inside bot budget after estimated base shares: "
                    f"${picker_summary['shared_extra_cash_usd']:,.2f} USD"
                )
                st.caption(picker_summary["extra_share_rule"])
                st.caption("Application: " + picker_summary["apply_timing"])
                st.caption(picker_summary["order_note"])
                confirm_col, cancel_col = st.columns(2)
                if confirm_col.button("Confirm picker list", key=f"use_picker_yes_{account_id}"):
                    try:
                        from app.picker.manual import use_picker_recommendation

                        use_picker_recommendation(
                            project_root, account_id, recommendation_rows,
                            run_id=str(recommendation.get("run_id") or "latest"),
                            now=datetime.now(_ET), confirmed=True,
                        )
                        st.session_state.pop(confirmation_key, None)
                        st.success("Automatic source selected. The list is queued for application.")
                        st.rerun()
                    except Exception as exc:  # noqa: BLE001
                        st.error(f"Picker list was not applied: {exc}")
                if cancel_col.button("Keep manual list", key=f"use_picker_no_{account_id}"):
                    st.session_state.pop(confirmation_key, None)
                    st.rerun()

    st.caption(f"Account {account_id} · USD budget ${budget:,.2f}")
    symbol_key = f"manual_symbols_{account_id}"
    st.session_state.setdefault(symbol_key, [str(row.get("symbol", "")) for row in saved_rows])
    detail_by_symbol = {
        str(row.get("symbol")): row for row in saved_rows if row.get("symbol")
    }

    query = st.text_input("Search US stocks and ETFs", key=f"manual_search_{account_id}")
    if st.button("Search IBKR", key=f"manual_search_button_{account_id}"):
        broker = None
        try:
            from app.broker.ibkr import IbkrBroker

            os.environ["IB_CLIENT_ID"] = str(dashboard_ib_client_id())
            broker = IbkrBroker(dry_run=True, account_id=account_id)
            matches = broker.search_us_symbols(query)
            st.session_state[f"manual_search_results_{account_id}"] = matches
            if not matches:
                st.warning("IBKR did not find a supported US-listed stock or ETF.")
        except Exception as exc:  # noqa: BLE001 - report broker search failures in UI
            st.error(f"IBKR symbol search failed: {exc}")
        finally:
            if broker is not None and hasattr(broker.ib, "disconnect"):
                broker.ib.disconnect()

    matches = st.session_state.get(f"manual_search_results_{account_id}", [])
    labels = {
        f"{row['symbol']} — {row['name']} ({row['exchange']})": row
        for row in matches
    }
    for row in matches:
        detail_by_symbol.setdefault(row["symbol"], row)
    if labels:
        chosen_label = st.selectbox(
            "Search result", list(labels), key=f"manual_result_{account_id}"
        )
        if st.button("Add to list", key=f"manual_add_{account_id}"):
            symbol = labels[chosen_label]["symbol"]
            current = list(st.session_state[symbol_key])
            if symbol in current:
                st.error(f"{symbol} is already in this list.")
            elif len(current) >= 5:
                st.error("A manual list can contain up to five stocks or ETFs.")
            else:
                st.session_state[symbol_key] = [*current, symbol]
                detail_by_symbol[symbol] = labels[chosen_label]
                st.rerun()

    current_for_remove = list(st.session_state[symbol_key])
    remove_symbols = st.multiselect(
        "Remove from list", current_for_remove, key=f"manual_remove_{account_id}"
    )
    if remove_symbols and st.button("Remove selected", key=f"manual_remove_button_{account_id}"):
        st.session_state[symbol_key] = [
            symbol for symbol in current_for_remove if symbol not in set(remove_symbols)
        ]
        st.session_state.pop(f"manual_review_result_{account_id}", None)
        st.rerun()

    st.write("**Manual priority** — drag rows to change which stock gets first use of shared cash.")
    current_symbols = list(st.session_state[symbol_key])
    sortable_labels = [
        f"{symbol} — {detail_by_symbol.get(symbol, {}).get('name', symbol)} "
        f"({detail_by_symbol.get(symbol, {}).get('exchange', 'US listing')})"
        for symbol in current_symbols
    ]
    try:
        from streamlit_sortables import sort_items

        ordered_labels = sort_items(sortable_labels, key=f"manual_order_{account_id}")
        ordered_symbols = [str(label).split(" — ", 1)[0] for label in ordered_labels]
        st.session_state[symbol_key] = ordered_symbols
    except ImportError:
        st.warning("Drag-and-drop ordering is unavailable until streamlit-sortables is installed.")
        ordered_symbols = current_symbols
    for priority, symbol in enumerate(ordered_symbols, start=1):
        st.write(f"{priority}. {symbol}")

    if st.button("Review manual list", key=f"manual_review_{account_id}"):
        broker = None
        try:
            from app.broker.ibkr import IbkrBroker

            os.environ["IB_CLIENT_ID"] = str(dashboard_ib_client_id())
            broker = IbkrBroker(dry_run=True, account_id=account_id)

            def exact(symbol: str):
                result = next(
                    (row for row in broker.search_us_symbols(symbol) if row["symbol"] == symbol),
                    None,
                )
                if result is None:
                    return None
                price = broker.get_last_price(symbol)
                return BrokerSymbol(
                    symbol=result["symbol"], name=result["name"], exchange=result["exchange"],
                    security_type=result["security_type"], currency=result["currency"],
                    last_price=price,
                )

            checked = validate_manual_list(ordered_symbols, search_exact=exact, budget_usd=budget)
            preview_report = None
            held_positions = {}
            current_active = load_active(paths.active_selection_path)
            active_symbols = [
                row.symbol for row in (current_active.symbols if current_active else [])
                if not row.exit_only
            ]
            current_symbols = (
                [str(row.get("symbol", "")) for row in saved_rows]
                if account.stock_source == "manual" and saved_rows
                else active_symbols
            )
            if checked.valid:
                try:
                    positions = broker.get_positions(account_id=account_id)
                except TypeError:
                    positions = broker.get_positions(account_id)
                for symbol in current_symbols:
                    shares = float(positions.get(symbol, 0.0))
                    if shares <= 0:
                        continue
                    price = broker.get_last_price(symbol)
                    held_positions[symbol] = {"shares": shares, "price": float(price or 0.0)}

                # Reordering an unchanged list preserves its existing settings and
                # does not trigger a fresh optimization.
                membership_changed = set(current_symbols) != set(ordered_symbols)
                if membership_changed:
                    from app.picker.ibkr_bars import IbkrHourlyBarProvider
                    from app.picker.manual_simulation import run_manual_simulation

                    preview_report = run_manual_simulation(
                        ordered_symbols, provider=IbkrHourlyBarProvider(broker),
                        budget_usd=budget, as_of=datetime.now(_ET),
                    )
            st.session_state[f"manual_review_result_{account_id}"] = {
                "valid": checked.valid,
                "errors": list(checked.errors),
                "symbols": [
                    {"symbol": row.symbol, "name": row.name, "exchange": row.exchange,
                     "price": row.last_price}
                    for row in checked.symbols
                ],
                "current_symbols": current_symbols,
                "held_positions": held_positions,
                "simulation_report": preview_report,
            }
        except Exception as exc:  # noqa: BLE001
            st.session_state[f"manual_review_result_{account_id}"] = {
                "valid": False, "errors": [f"broker_validation_failed:{exc}"], "symbols": []
            }
        finally:
            if broker is not None and hasattr(broker.ib, "disconnect"):
                broker.ib.disconnect()

    review = st.session_state.get(f"manual_review_result_{account_id}")
    if review:
        if review["valid"]:
            st.success("Every symbol is supported and can receive at least one base share after fees.")
            from app.picker.confirmation import build_manual_change_summary

            simulation_report = review.get("simulation_report")
            simulation_rows = {
                str(row.get("symbol")): row
                for row in (simulation_report.per_symbol if simulation_report else [])
            }
            saved_settings = {str(row.get("symbol")): row for row in saved_rows}
            proposed_rows = []
            for row in review["symbols"]:
                symbol = str(row["symbol"])
                values = simulation_rows.get(symbol) or saved_settings.get(symbol, {})
                proposed_rows.append({
                    **row,
                    "buy_rise": values.get("buy_rise"),
                    "sell_drop": values.get("sell_drop"),
                })
            now_for_summary = datetime.now(_ET)
            if is_us_equity_rth(now_for_summary):
                apply_timing = "During regular US market hours after confirmation."
            else:
                next_open = next_rth_open(now_for_summary).astimezone(_ET)
                apply_timing = f"Next regular US market session ({next_open:%a %b %d at %I:%M %p ET})."
            summary = build_manual_change_summary(
                current_symbols=review.get("current_symbols", []),
                proposed_rows=proposed_rows,
                budget_usd=budget,
                held_positions=review.get("held_positions", {}),
                previous_settings={
                    str(symbol): {
                        "buy_rise": row.get("buy_rise"),
                        "sell_drop": row.get("sell_drop"),
                    }
                    for symbol, row in saved_settings.items()
                },
                apply_timing=apply_timing,
            )
            st.write("**Change summary**")
            st.write(
                f"Kept: {', '.join(summary['kept']) or 'none'} · "
                f"Added: {', '.join(summary['added']) or 'none'} · "
                f"Removed: {', '.join(summary['removed']) or 'none'}"
            )
            st.write("Priority: " + " → ".join(summary["priority"]))
            if summary["planned_sells"]:
                st.caption("Planned sells when this change applies; no order is sent until you confirm:")
                st.dataframe([
                    {"Stock": row["symbol"], "Shares": row["shares"],
                     "Latest price (USD)": row["price"],
                     "Approx. value (USD)": row["value_usd"]}
                    for row in summary["planned_sells"]
                ], hide_index=True, use_container_width=True)
            st.write("**Estimated shares and settings**")
            st.dataframe([
                {"Priority": index, "Stock": row["symbol"], "Estimated shares": row["base_shares"],
                 "Buy bounce": _setting_transition(row["previous_buy_rise"], row["buy_rise"]),
                 "Sell drop": _setting_transition(row["previous_sell_drop"], row["sell_drop"])}
                for index, row in enumerate(summary["settings"], start=1)
            ], hide_index=True, use_container_width=True)
            st.write(
                "Extra-share pool inside bot budget after estimated base shares: "
                f"${summary['shared_extra_cash_usd']:,.2f} USD"
            )
            st.caption(summary["extra_share_rule"])
            st.caption("Settings apply: " + summary["apply_timing"])
            st.caption(summary["order_note"])
            if simulation_report is not None:
                if simulation_report.ready and simulation_report.combined is not None:
                    st.metric("Combined latest-month simulation", f"{simulation_report.combined.return_pct * 100:+.2f}%")
                else:
                    st.warning(
                        "Some settings are not ready yet. The saved active list stays in place "
                        "until a complete simulation succeeds. Unresolved: "
                        + ", ".join(simulation_report.unresolved_symbols)
                    )
            st.caption("Confirming saves this entire ordered list, switches this account to Manual, and clears its queued automatic change. Cancelling leaves account settings and orders untouched.")
            if st.button("Confirm and save", key=f"manual_confirm_{account_id}"):
                broker = None
                try:
                    from app.broker.ibkr import IbkrBroker

                    os.environ["IB_CLIENT_ID"] = str(dashboard_ib_client_id())
                    broker = IbkrBroker(dry_run=True, account_id=account_id)

                    def exact_for_save(symbol: str):
                        result = next(
                            (row for row in broker.search_us_symbols(symbol) if row["symbol"] == symbol),
                            None,
                        )
                        if result is None:
                            return None
                        return BrokerSymbol(
                            symbol=result["symbol"], name=result["name"], exchange=result["exchange"],
                            security_type=result["security_type"], currency=result["currency"],
                            last_price=broker.get_last_price(symbol),
                        )

                    outcome = save_confirmed_manual_list(
                        project_root, account_id, ordered_symbols, search_exact=exact_for_save,
                        confirmed=True, budget_usd=budget,
                    )
                    if outcome.saved and not outcome.simulation_required:
                        st.success("Priority order saved. Existing settings were kept; no simulation was run.")
                        st.session_state.pop(f"manual_review_result_{account_id}", None)
                        st.rerun()
                    elif outcome.saved:
                        from app.picker.ibkr_bars import IbkrHourlyBarProvider
                        from app.picker.manual_simulation import persist_manual_simulation, run_manual_simulation
                        from app.picker.manual_retry import begin_manual_attempt, finish_manual_attempt

                        try:
                            attempt_now = datetime.now(_ET)
                            allowed, bucket, workflow_state = begin_manual_attempt(
                                paths, now=attempt_now,
                                is_new_account=account.setup_status != "ready",
                                immediate=True,
                            )
                            if not allowed:
                                st.warning(f"Manual list saved; simulation will retry later ({bucket}).")
                            else:
                                report = review.get("simulation_report")
                                if report is None:
                                    report = run_manual_simulation(
                                        ordered_symbols,
                                        provider=IbkrHourlyBarProvider(broker),
                                        budget_usd=budget,
                                        as_of=attempt_now,
                                    )
                                apply_after = (
                                    attempt_now if is_us_equity_rth(attempt_now)
                                    else next_rth_open(attempt_now)
                                )
                                persist_manual_simulation(
                                    paths, report, queue_pending=report.ready,
                                    apply_after=apply_after,
                                    pending_notes="confirmed manual list",
                                )
                                finish_manual_attempt(
                                    paths, state=workflow_state, ready=report.ready,
                                    unresolved_symbols=report.unresolved_symbols,
                                    error="" if report.ready else report.reason,
                                )
                                if report.ready:
                                    st.success(
                                        f"Manual list saved. Combined result: "
                                        f"{report.combined.return_pct * 100:+.2f}%. Settings are saved with the list."
                                    )
                                    from app.picker.notify import send_account_event_email

                                    send_account_event_email(
                                        project_root, account_id, "Manual stock list queued",
                                        f"Stocks: {', '.join(ordered_symbols)}\n"
                                        f"Combined latest-month result: {report.combined.return_pct * 100:+.2f}%. "
                                        "It will apply during the next regular US market session.",
                                    )
                                    from app.accounts import AccountRegistry, BotAccount

                                    registry = AccountRegistry(project_root / "bot_accounts.json")
                                    configured = registry.load()
                                    current = configured.get(account_id)
                                    if current is not None and current.setup_status != "ready":
                                        configured[account_id] = BotAccount(
                                            account_id=current.account_id, alias=current.alias,
                                            budget_usd=current.budget_usd, stock_source="manual",
                                            setup_status="ready",
                                        )
                                        registry.save(configured)
                                else:
                                    st.warning(
                                        "Manual list saved, but its settings are not ready yet. "
                                        "The current active list remains in place."
                                    )
                        except Exception as exc:  # noqa: BLE001 - retain list and retry on later schedule
                            st.warning(f"Manual list saved; its simulation needs a retry: {exc}")
                        st.session_state.pop(f"manual_review_result_{account_id}", None)
                        st.rerun()
                    else:
                        st.error(f"Manual list was not saved: {outcome.reason}")
                except Exception as exc:  # noqa: BLE001
                    st.error(f"Manual list save failed: {exc}")
                finally:
                    if broker is not None and hasattr(broker.ib, "disconnect"):
                        broker.ib.disconnect()
        else:
            st.error("The entire manual list was rejected: " + "; ".join(review["errors"]))
        if st.button("Cancel review", key=f"manual_cancel_review_{account_id}"):
            st.session_state.pop(f"manual_review_result_{account_id}", None)
            st.rerun()


def _fmt_num(value: Any, digits: int = 2) -> Any:
    if value is None or value == "":
        return "—"
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return value


def _fmt_money(value: Any, *, currency: str | None = None) -> str:
    if value is None:
        return "—"
    try:
        text = f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"
    if currency:
        return f"{text} {currency}"
    return text


def _fx_rates_from_status(
    *,
    fx_rates: dict[str, float] | None = None,
    usd_cad_rate: float | None = None,
    account_currency: str | None = None,
) -> dict[str, float] | None:
    """Build a ledger FX map for display conversion."""
    if isinstance(fx_rates, dict) and fx_rates:
        return {str(k).upper(): float(v) for k, v in fx_rates.items() if float(v) > 0}
    acct = str(account_currency or "").upper()
    if usd_cad_rate is not None and float(usd_cad_rate) > 0 and acct in {"CAD", "BASE", ""}:
        return {"USD": float(usd_cad_rate), "BASE": 1.0, "CAD": 1.0}
    return None


def _fx_convert(
    value: Any,
    *,
    from_currency: str,
    to_currency: str,
    usd_cad_rate: float | None = None,
    fx_rates: dict[str, float] | None = None,
    account_currency: str | None = None,
) -> float | None:
    """Convert amount using IBKR ledger FX map (BASE units per currency)."""
    if value is None:
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    src = str(from_currency or "").upper()
    dst = str(to_currency or "").upper()
    if not src or not dst or src == dst:
        return amount
    from app.account_snapshot import convert_amount

    rates = _fx_rates_from_status(
        fx_rates=fx_rates,
        usd_cad_rate=usd_cad_rate,
        account_currency=account_currency or from_currency,
    )
    if not rates:
        return None
    converted = convert_amount(
        amount,
        from_currency=src,
        to_currency=dst,
        fx_rates=rates,
        account_currency=account_currency or src,
    )
    # convert_amount returns 0 on missing rate; treat that as failed conversion
    # only when the source amount was non-zero.
    if converted == 0.0 and amount != 0.0 and src != dst:
        return None
    return converted


def _fmt_fx(
    value: Any,
    *,
    from_currency: str,
    display_currency: str,
    usd_cad_rate: float | None = None,
    fx_rates: dict[str, float] | None = None,
    account_currency: str | None = None,
) -> str:
    """Format ``value`` in ``display_currency``, converting via IBKR FX when needed."""
    src = str(from_currency or "USD").upper()
    dst = str(display_currency or src).upper()
    converted = _fx_convert(
        value,
        from_currency=src,
        to_currency=dst,
        usd_cad_rate=usd_cad_rate,
        fx_rates=fx_rates,
        account_currency=account_currency or src,
    )
    if converted is None:
        return _fmt_money(value, currency=src)
    return _fmt_money(converted, currency=dst)


def _allocation_target_usd(
    status: dict[str, Any],
    fx_rates: dict[str, float] | None,
    account_currency: str,
) -> float | None:
    """Pending allocation target in USD sizing units, if safely convertible."""
    plan = status.get("capital_plan")
    if not isinstance(plan, dict) or plan.get("status") not in {"scheduled", "running", "partial", "deferred"}:
        return None
    try:
        amount = float(plan["amount"])
        currency = str(plan["currency"]).upper()
    except (KeyError, TypeError, ValueError):
        return None
    return _fx_convert(
        amount,
        from_currency=currency,
        to_currency="USD",
        usd_cad_rate=status.get("usd_cad_rate"),
        fx_rates=fx_rates,
        account_currency=account_currency,
    )


def _display_currency_toggle(
    st: Any,
    *,
    account_currency: str,
    usd_cad_rate: float | None,
    fx_rates: dict[str, float] | None = None,
    key: str = "live_display_currency",
) -> str:
    """Account-currency / USD switch for money displays. Defaults to account ccy."""
    acct = str(account_currency or "USD").upper()
    if acct in {"BASE", ""}:
        acct = "CAD"
    rates = _fx_rates_from_status(
        fx_rates=fx_rates,
        usd_cad_rate=usd_cad_rate,
        account_currency=acct,
    )
    can_toggle = bool(rates and rates.get("USD") and acct != "USD")
    if not can_toggle:
        return acct
    options = [acct, "USD"]
    if key not in st.session_state:
        st.session_state[key] = acct
    elif st.session_state[key] not in options:
        st.session_state[key] = acct
    usd_rate = float(rates["USD"])
    choice = st.radio(
        "Show amounts in",
        options,
        horizontal=True,
        key=key,
        help=f"Convert with IBKR FX ({usd_rate:.4f} {acct} per 1 USD).",
    )
    return str(choice)


def _fmt_pct(value: Any, *, signed: bool = True) -> str:
    if value is None:
        return "—"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "—"
    if signed:
        return f"{num:+.2f}%"
    return f"{num:.1f}%"


def _fmt_frac_pct(value: Any, *, digits: int = 1) -> str:
    """Format a unit fraction (0.289 → +28.9%)."""
    if value is None or value == "":
        return "—"
    try:
        return f"{float(value) * 100.0:+.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


def _fmt_trigger_pct(value: Any) -> str:
    if value is None or value == "":
        return "—"
    try:
        return f"{float(value) * 100.0:.1f}%"
    except (TypeError, ValueError):
        return "—"


def _parse_display_instant(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        moment = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo("UTC"))
    return moment.astimezone(_ET)


def _fmt_eastern(iso: str | None) -> str:
    if not iso:
        return "—"
    local = _parse_display_instant(iso)
    if local is None:
        return str(iso)
    return local.strftime("%a %b %d · %I:%M %p %Z").replace(" 0", " ")


def _fmt_eastern_exact(iso: str | None) -> str:
    """Precise dashboard instant in US market-local time; state remains UTC internally."""
    if not iso:
        return "—"
    local = _parse_display_instant(iso)
    if local is None:
        return str(iso)
    return local.strftime("%Y-%m-%d %I:%M:%S %p %Z")


def _tab_chrome(st: Any, caption: str, *, refresh_key: str) -> bool:
    """Shared caption + secondary Refresh row used by every tab."""
    clicked = False
    with st.container():
        top_l, top_r = st.columns([4, 1])
        with top_l:
            st.caption(caption)
        with top_r:
            clicked = bool(st.button("Refresh", type="secondary", key=refresh_key))
    return clicked


def _html_escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _wrap_cell_html(text: str) -> str:
    """Turn plan/reason clauses into HTML line breaks (dataframe cannot wrap)."""
    raw = str(text or "").strip()
    if not raw or raw == "—":
        return _html_escape(raw or "—")
    parts = [p.strip() for p in raw.replace(" · ", "\n").split("\n") if p.strip()]
    return "<br/>".join(_html_escape(p) for p in parts)


def _show_html_table(
    st: Any,
    rows: list[dict[str, Any]],
    *,
    wrap_cols: tuple[str, ...] = (),
) -> None:
    """HTML table so long Next buy/sell / Status text actually wraps."""
    cols = list(rows[0].keys())
    wrap_set = {c for c in wrap_cols if c in cols}
    # Compact numeric-ish cols stay narrow; wrap cols get the remaining width.
    narrow = {
        "Symbol",
        "Shares",
        "Price",
        "Value",
        "Orders today",
        "Low",
        "High",
        "Side",
    }
    head_cells: list[str] = []
    for c in cols:
        style = "text-align:left;padding:0.45rem 0.55rem;border-bottom:1px solid #ddd;"
        if c in wrap_set:
            style += "min-width:14rem;width:28%;"
        elif c in narrow:
            style += "white-space:nowrap;"
        head_cells.append(f'<th style="{style}">{_html_escape(c)}</th>')
    body_rows: list[str] = []
    for row in rows:
        tds: list[str] = []
        for c in cols:
            val = "" if row.get(c) is None else str(row.get(c))
            if c in wrap_set:
                inner = _wrap_cell_html(val)
                cell_style = (
                    "text-align:left;padding:0.45rem 0.55rem;border-bottom:1px solid #eee;"
                    "white-space:normal;word-break:break-word;line-height:1.35;vertical-align:top;"
                )
            else:
                inner = _html_escape(val)
                cell_style = (
                    "text-align:left;padding:0.45rem 0.55rem;border-bottom:1px solid #eee;"
                    "white-space:nowrap;vertical-align:top;"
                )
            tds.append(f'<td style="{cell_style}">{inner}</td>')
        body_rows.append("<tr>" + "".join(tds) + "</tr>")
    html = (
        '<div style="width:100%;overflow-x:auto;">'
        '<table style="width:100%;border-collapse:collapse;font-size:0.92rem;">'
        "<thead><tr>"
        + "".join(head_cells)
        + "</tr></thead><tbody>"
        + "".join(body_rows)
        + "</tbody></table></div>"
    )
    st.markdown(html, unsafe_allow_html=True)


def _show_table(
    st: Any,
    rows: list[dict[str, Any]],
    empty: str,
    *,
    wrap_cols: tuple[str, ...] = (),
) -> None:
    if not rows:
        st.info(empty)
        return
    # Streamlit st.dataframe truncates long cells and will not wrap — use HTML
    # whenever the caller asks for wrap columns (positions Next buy/sell / Status).
    if wrap_cols:
        _show_html_table(st, rows, wrap_cols=wrap_cols)
        return
    cols = list(rows[0].keys())
    safe = [{k: ("" if row.get(k) is None else str(row.get(k))) for k in cols} for row in rows]
    try:
        import pandas as pd

        frame = pd.DataFrame(safe, columns=cols)
        st.dataframe(frame, use_container_width=True, hide_index=True)
    except Exception:  # noqa: BLE001
        st.dataframe(safe, use_container_width=True, hide_index=True)


def _fmt_shares(value: Any) -> str:
    if value is None or value == "":
        return "—"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if num == int(num):
        return f"{int(num)}"
    return f"{num:.4f}".rstrip("0").rstrip(".")


def _fmt_whole_shares(n: Any) -> str:
    try:
        return f"{int(n):,}"
    except (TypeError, ValueError):
        return "—"


def _positions_global_blocker(status: dict[str, Any]) -> str | None:
    """Account-wide blocker that applies to every position row."""
    drift = status.get("position_drift")
    if isinstance(drift, list) and drift:
        return "trading paused; manual review required"
    if status.get("trading_enabled") is False:
        return "trading disabled or paused"
    if status.get("incident"):
        return "risk incident active; review required"
    return None


def _account_next_plan(
    row: dict[str, Any],
    *,
    native_currency: str = "USD",
    display_currency: str = "USD",
    usd_cad_rate: float | None = None,
    fx_rates: dict[str, float] | None = None,
    account_currency: str | None = None,
) -> str:
    """Dollar trigger + planned whole-share size for the next action."""
    shares = float(row.get("shares") or 0.0)

    def _money(val: Any) -> str:
        return _fmt_fx(
            val,
            from_currency=native_currency,
            display_currency=display_currency,
            usd_cad_rate=usd_cad_rate,
            fx_rates=fx_rates,
            account_currency=account_currency,
        )

    def _capital_gate_text() -> str:
        gate = row.get("capital_gate")
        if not isinstance(gate, dict):
            return "capital allocation gate recalculating"
        gate_type = str(gate.get("gate") or "")
        if gate_type == "first_entry_20h":
            label = "Capital entry"
        elif gate_type == "held_topup_fresh":
            label = "Capital top-up"
        else:
            label = "Capital gate"
        reason = str(gate.get("reason") or "")
        if gate_type == "held_topup_fresh" and bool(gate.get("fresh_start")):
            return f"{label}: trough starts at next allocation execution"
        if reason == "entry_history_pending":
            return f"{label}: waiting for 20 hourly closes"
        if reason == "missing_price":
            return f"{label}: waiting for a price"
        if reason == "order_cap":
            return f"{label}: blocked by daily order cap"
        if reason == "hard_budget_drift":
            return f"{label}: blocked because target cost exceeds the hard budget"
        trigger = gate.get("trigger")
        if trigger is not None:
            try:
                gate_price = float(gate.get("price") or 0.0)
                ready = gate_price >= float(trigger)
            except (TypeError, ValueError):
                ready = bool(gate.get("allowed"))
            if ready:
                if row.get("market_open") is False:
                    return f"{label}: gate passed; waits for regular-hours execution (trigger ≥ {_money(trigger)})"
                if row.get("market_open") is True:
                    return f"{label}: gate passed; eligible at next worker cycle (trigger ≥ {_money(trigger)})"
                return f"{label}: gate passed (trigger ≥ {_money(trigger)})"
            return f"{label}: waiting for ≥ {_money(trigger)}"
        if reason:
            return f"{label}: {reason.replace('_', ' ')}"
        return f"{label}: recalculating"

    if shares > 0:
        bits: list[str] = []
        if row.get("sell_trigger") is not None:
            bits.append(f"Sell if ≤ {_money(row.get('sell_trigger'))}")
        bits.append(f"all {_fmt_whole_shares(shares)} sh")
        try:
            target_qty = float(row.get("base_target_shares") or 0.0)
        except (TypeError, ValueError):
            target_qty = 0.0
        share_gap = target_qty - shares
        if target_qty > 0:
            bits.append(f"target {_fmt_whole_shares(target_qty)} sh")
        if share_gap > 0.999:
            bits.append(f"under target by {_fmt_whole_shares(share_gap)} sh")
            if row.get("allocation_pending"):
                bits.append(_capital_gate_text())
            else:
                bits.append("top-up after the configured bounce")
        elif share_gap < -0.999:
            bits.append(f"over target by {_fmt_whole_shares(-share_gap)} sh")
        elif row.get("allocation_pending"):
            bits.append("capital allocation active; position already matches target")
        return " · ".join(bits)

    planned = row.get("planned_shares")
    budget = row.get("buy_budget")
    bits = []
    try:
        budget_f = float(budget) if budget is not None else None
    except (TypeError, ValueError):
        budget_f = None
    target_qty = row.get("base_target_shares")
    if row.get("allocation_pending") and isinstance(target_qty, int) and target_qty > 0:
        bits.append(f"Capital target {_fmt_whole_shares(target_qty)} sh")
    elif isinstance(planned, int) and planned > 0:
        bits.append(f"Buy ~{_fmt_whole_shares(planned)} sh")
        if budget_f is not None:
            bits.append(_money(budget_f))
    elif budget_f is not None and budget_f <= 1e-6:
        # Buy pool is 0 (over-invested / unused=0) — not "broke at IBKR".
        bits.append("no buy-pool room (over budget)")
    elif budget_f is not None:
        bits.append(f"can't afford 1 sh (pool {_money(budget_f)})")
    if row.get("allocation_pending"):
        bits.append(_capital_gate_text())
    elif row.get("buy_trigger") is not None:
        bits.append(f"ordinary re-entry when ≥ {_money(row.get('buy_trigger'))}")
    return " · ".join(bits) if bits else "—"


def _account_row_status(row: dict[str, Any]) -> str:
    """User-facing position controller/phase/blocker, never raw worker jargon."""
    blocker = str(row.get("global_blocker") or "").strip()
    if blocker:
        return f"Safety · {blocker}"

    reason = str(row.get("reason") or "").strip()
    reason_l = reason.lower()
    flag = str(row.get("flag") or "").strip().lower()
    try:
        shares = float(row.get("shares") or 0.0)
    except (TypeError, ValueError):
        shares = 0.0
    try:
        required_sell_qty = float(row.get("required_sell_qty") or 0.0)
    except (TypeError, ValueError):
        required_sell_qty = 0.0

    if row.get("required_sell_order_id") or "required rebalance sell is still open" in reason_l:
        return "Broker · required sell order in flight"
    if bool(row.get("exit_pending")) or "exit pending — selling" in reason_l:
        return "Exit/rotation · selling remaining broker shares"
    if "hard rotate" in reason_l:
        return "Exit/rotation · hard rotate in progress"
    if flag == "exit only" or "dropped from picker" in reason_l:
        return "Exit/rotation · sells only; buys blocked"
    if required_sell_qty > 1e-9 or "required sell to reach" in reason_l:
        return "Exit/rotation · rebalance sell required"

    if "capital allocation plan controls orders this cycle" in reason_l and not row.get("allocation_pending"):
        return "Capital allocation · orders controlled this cycle"

    if row.get("allocation_pending"):
        gate = row.get("capital_gate") if isinstance(row.get("capital_gate"), dict) else {}
        gate_type = str(gate.get("gate") or "")
        if gate_type == "first_entry_20h":
            phase = "first entry"
        elif gate_type == "held_topup_fresh":
            phase = "top-up"
        else:
            phase = "active"
        gate_reason = str(gate.get("reason") or "")
        if gate_reason == "missing_price":
            blocker_text = "waiting for valid price"
        elif gate_reason == "entry_history_pending":
            blocker_text = "waiting for hourly history"
        elif gate_reason == "order_cap":
            blocker_text = "blocked by daily order cap"
        else:
            blocker_text = "ordinary buys paused"
        return f"Capital allocation · {phase} · {blocker_text}"

    if "first-entry trailing sell waits" in reason_l:
        return "Ordinary strategy · new entry; protection starts after first completed post-entry bar"
    if "need 20 regular-hours hourly closes" in reason_l:
        return "Ordinary strategy · building hourly history"
    if "can't afford" in reason_l or "no buy-pool room" in reason_l:
        return "Ordinary strategy · blocked by available cash"
    if "order cap" in reason_l or "daily cap" in reason_l:
        return "Ordinary strategy · blocked by order cap"
    if "base top-up" in reason_l or bool(row.get("topup_pending")):
        return "Ordinary strategy · base top-up watch"
    if "extra-pool" in reason_l:
        return "Ordinary strategy · extra-share watch"
    if shares > 0:
        return "Ordinary strategy · holding; trailing protection active"
    if flag == "awaiting buy":
        return "Ordinary strategy · first-entry watch"
    if shares <= 0:
        return "Ordinary strategy · flat; re-entry watch"
    return "—"


def _account_holdings_table(
    rows: list[dict[str, Any]],
    *,
    stock_currency: str = "USD",
    display_currency: str = "USD",
    usd_cad_rate: float | None = None,
    fx_rates: dict[str, float] | None = None,
    account_currency: str | None = None,
) -> list[dict[str, Any]]:
    """One easy table for whole-account mode: position + levels + why.

    Native figures are in the stock trading currency (USD). Display may
    convert to the selected view currency via IBKR FX.
    """
    native = str(stock_currency or "USD").upper()
    display = str(display_currency or native).upper()

    def _cell(val: Any) -> str:
        return _fmt_fx(
            val,
            from_currency=native,
            display_currency=display,
            usd_cad_rate=usd_cad_rate,
            fx_rates=fx_rates,
            account_currency=account_currency,
        )

    out: list[dict[str, Any]] = []
    for row in rows:
        orders = row.get("orders_today")
        try:
            orders_txt = str(int(orders)) if orders is not None else "0"
        except (TypeError, ValueError):
            orders_txt = "0"
        out.append(
            {
                "Symbol": row.get("symbol") or "—",
                "Shares": _fmt_shares(row.get("shares")),
                "Target shares": _fmt_shares(row.get("base_target_shares")),
                "Price": _cell(row.get("price")),
                "Value": _cell(
                    row.get("stock_value") if row.get("stock_value") is not None else row.get("mkt_value")
                ),
                "Orders today": orders_txt,
                "Strategy low": _cell(row.get("trough")) if row.get("trough") is not None else "—",
                "Strategy high": _cell(row.get("peak")) if row.get("peak") is not None else "—",
                "Next buy/sell": _account_next_plan(
                    row,
                    native_currency=native,
                    display_currency=display,
                    usd_cad_rate=usd_cad_rate,
                    fx_rates=fx_rates,
                    account_currency=account_currency,
                ),
                "Status": _account_row_status(row),
            }
        )
    return out


def _holdings_table(
    rows: list[dict[str, Any]],
    *,
    live_book: bool = False,
    use_account_cash: bool = False,
    account_currency: str = "USD",
    stock_currency: str = "USD",
    display_currency: str | None = None,
    usd_cad_rate: float | None = None,
    fx_rates: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Title-case holdings rows. Account mode hides misleading sleeve cash."""
    if live_book and use_account_cash:
        return _account_holdings_table(
            rows,
            stock_currency=stock_currency,
            display_currency=display_currency or stock_currency,
            usd_cad_rate=usd_cad_rate,
            fx_rates=fx_rates,
            account_currency=account_currency,
        )
    out: list[dict[str, Any]] = []
    for row in rows:
        if live_book:
            item = {
                "Symbol": row.get("symbol") or "—",
                "Shares": _fmt_shares(row.get("shares")),
                "Price": _fmt_money(row.get("price")),
                "Stock value": _fmt_money(row.get("stock_value") if row.get("stock_value") is not None else row.get("mkt_value")),
                "Sleeve cash": _fmt_money(
                    row.get("sleeve_cash") if row.get("sleeve_cash") is not None else row.get("cash")
                ),
                "Sleeve total": _fmt_money(
                    row.get("sleeve_total") if row.get("sleeve_total") is not None else row.get("value")
                ),
            }
            if row.get("flag"):
                item["Status"] = str(row.get("flag"))
            if row.get("to_sell_pct") is not None:
                item["To sell"] = _fmt_pct(row.get("to_sell_pct"))
            if row.get("to_buy_pct") is not None:
                item["To buy"] = _fmt_pct(row.get("to_buy_pct"))
        else:
            item = {
                "Symbol": row.get("symbol") or "—",
                "Shares": _fmt_shares(row.get("shares")),
                "Price": _fmt_money(row.get("price")),
                "Value": _fmt_money(row.get("value")),
                "Weight": _fmt_pct(row.get("weight_pct"), signed=False)
                if row.get("weight_pct") is not None
                else "—",
            }
            if row.get("flag"):
                item["Status"] = str(row.get("flag"))
            if row.get("last_action"):
                item["Last action"] = str(row.get("last_action"))
            if row.get("to_sell_pct") is not None:
                item["To sell"] = _fmt_pct(row.get("to_sell_pct"))
            if row.get("to_buy_pct") is not None:
                item["To buy"] = _fmt_pct(row.get("to_buy_pct"))
        out.append(item)
    if not out:
        return out
    keep = [k for k in out[0] if any(r.get(k) not in (None, "", "—") for r in out)]
    return [{k: r.get(k, "—") for k in keep} for r in out]


def _picker_sleeve_table(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Human-readable sleeve rows for the Picker tab."""
    out: list[dict[str, Any]] = []
    for i, row in enumerate(rows, start=1):
        out.append(
            {
                "#": i,
                "Symbol": row.get("symbol") or "—",
                "Company": row.get("name") or "—",
                "Sector": row.get("sector") or "—",
                "Strategy profit": _fmt_frac_pct(row.get("strategy_return")),
                "Beat B&H by": _fmt_frac_pct(row.get("edge")),
                "Buy trigger": f"+{_fmt_trigger_pct(row.get('buy_rise'))} off trough"
                if row.get("buy_rise") is not None
                else "—",
                "Sell trigger": f"−{_fmt_trigger_pct(row.get('sell_drop'))} off peak"
                if row.get("sell_drop") is not None
                else "—",
            }
        )
    return out


def _mode_label(mode: str) -> str:
    labels = {
        "broker_paper": "Paper (IBKR)",
        "broker_live": "Live (IBKR)",
        "live_dry_run": "Dry run",
        "memory": "Memory sim",
    }
    return labels.get(str(mode), str(mode))


def _price_source_label(
    source: str | None,
    *,
    allocation_delay_class: str | None = None,
    allocation_price_status: str | None = None,
    allocation_price_bar: str | None = None,
    allocation_price_age_seconds: float | None = None,
) -> str | None:
    if not source:
        return None
    labels = {
        "ibkr_rth_hourly": "Prices: IBKR hourly (regular hours)",
        "ibkr": "Prices: IBKR",
        "files": "Prices: saved files",
    }
    label = labels.get(str(source), f"Prices: {source}")
    if allocation_price_status == "unavailable":
        label += " - allocation prices unavailable"
    age_text = ""
    if allocation_price_age_seconds is not None:
        age_text = f" (~{max(0.0, float(allocation_price_age_seconds)) / 60.0:.1f}m old)"
    if allocation_delay_class == "delayed_accepted":
        label += " - allocation uses delayed Paper minute bars" + age_text
    elif allocation_delay_class == "realtime_like":
        label += " - allocation minute bars near real-time" + age_text
    if allocation_price_bar:
        label += f" - allocation snapshot {_fmt_eastern(allocation_price_bar)}"
    return label


def render_health_strip(
    st: Any,
    strip: dict[str, Any],
    *,
    marks_source: str | None = None,
) -> None:
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(
        "Bot run",
        "Up to date" if strip["worker_fresh"] else "Stale",
        help=(
            "Whether the trading bot finished a cycle recently. "
            "Up to date = last run within ~15 minutes. "
            "Stale = no recent cycle — check the host or broker gateway."
        ),
    )
    c2.metric(
        "Account mode",
        _mode_label(str(strip.get("mode") or "unknown")),
        help=(
            "Where orders go. "
            "Paper (IBKR) = simulated money, no real fills. "
            "Live (IBKR) = real money. "
            "Dry run / Memory = local simulation only."
        ),
    )
    c3.metric(
        "Orders",
        "Enabled" if strip["trading_on"] else "Paused",
        help=(
            "Master switch for placing buys/sells. "
            "Enabled = bot may send orders when signals fire in market hours. "
            "Paused = bot still runs and shows plans, but will not send orders."
        ),
    )
    c4.metric(
        "Risk stop",
        "Needs ack" if strip["risk_open"] else "OK",
        help=(
            "Safety latch after alerts (disconnects, caps, manual stops). "
            "OK = no open incident. "
            "Needs ack = trading may be blocked until you acknowledge risk."
        ),
    )
    bits = []
    if strip.get("stale_minutes") is not None:
        bits.append(f"Last cycle {strip['stale_minutes']}m ago")
    if strip.get("gateway_ok") is True:
        bits.append("Broker link OK")
    elif strip.get("gateway_ok") is False:
        bits.append("Broker link FAIL")
    if strip.get("rth_ok") is False:
        bits.append("Outside market hours (no new fills)")
    elif strip.get("rth_ok") is True:
        bits.append("Regular market hours")
    if marks_source and marks_source != "files":
        bits.append("Live balances from IBKR")
    elif marks_source == "files":
        bits.append("Balances from saved files")
    price_bit = _price_source_label(
        strip.get("price_source"),
        allocation_delay_class=strip.get("allocation_price_data_delay_class"),
        allocation_price_status=strip.get("allocation_price_status"),
        allocation_price_bar=strip.get("allocation_price_bar"),
        allocation_price_age_seconds=strip.get("allocation_price_age_seconds"),
    )
    if price_bit:
        bits.append(price_bit)
    if bits:
        st.caption(" · ".join(bits))
    if strip.get("incident"):
        st.warning(f"Risk incident: {strip['incident']}")


def _render_money_hero(
    st: Any,
    money: dict[str, Any],
    status: dict[str, Any],
    *,
    display_currency: str | None = None,
) -> None:
    book = money.get("book_capital")
    if book is None:
        book = money.get("starting_cash")
    invested = money.get("invested")
    cash = money.get("cash")
    nav = money.get("nav")
    ret = money.get("bot_return_pct")
    day_delta = money.get("day_delta")
    day_pct = money.get("day_delta_pct")

    if money.get("status_line"):
        st.caption(str(money["status_line"]))

    # Portfolio figures are native account currency (CAD on Canada paper).
    native = str(money.get("account_currency") or status.get("account_currency") or "CAD").upper()
    if native in {"BASE", ""}:
        native = "CAD"
    fx_raw = status.get("usd_cad_rate")
    fx_rate: float | None = float(fx_raw) if isinstance(fx_raw, (int, float)) and float(fx_raw) > 0 else None
    fx_map = status.get("fx_rates") if isinstance(status.get("fx_rates"), dict) else None
    # Stale file marks sometimes label CAD paper as USD when only the FX tag is present.
    if fx_rate is not None and native == "USD":
        native = "CAD"
    display = str(display_currency or native).upper()

    def _port(val: Any) -> str:
        return _fmt_fx(
            val,
            from_currency=native,
            display_currency=display,
            usd_cad_rate=fx_rate,
            fx_rates=fx_map,
            account_currency=native,
        )

    use_account = bool(status.get("use_account_cash", True)) or bool(money.get("use_account_cash"))
    if use_account:
        c1, c2, c3 = st.columns(3)
        c1.metric(
            "Account total",
            _port(nav if nav is not None else book),
            help=(
                f"Full broker account value from IBKR (native {native}, shown as {display}). "
                "Includes cash, stock positions, and accrued interest. "
                "Can be higher than Cash even with nothing in stock."
            ),
        )
        c2.metric(
            "In stocks",
            _port(invested),
            help=(
                f"Broker GrossPositionValue (native {native}). "
                "Not the same as summing share marks in the positions table."
            ),
        )
        c3.metric(
            "Cash",
            _port(cash),
            help=(
                f"Broker TotalCashValue (native {native}). "
                "Does not include accrued interest or stock positions."
            ),
        )
        st.caption(
            f"Broker reconciliation: Account total ≈ Cash + In stocks + Accrued interest; "
            f"broker amounts are native {native}, displayed as {display}."
        )
        accrued = money.get("accrued_cash")
        if isinstance(accrued, (int, float)) and abs(float(accrued)) >= 0.01:
            st.caption(
                f"Accrued interest {_port(float(accrued))} "
                f"(part of account total; not stock holdings)"
            )
    else:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric(
            "Book capital",
            _port(book),
            help="Starting cash allocated to this bot book.",
        )
        c2.metric(
            "In stocks",
            _port(invested),
            help="Mark-to-market value of shares held in the bot book.",
        )
        c3.metric(
            "In cash",
            _port(cash),
            help="Cash left in the bot book (not yet in shares).",
        )
        c4.metric(
            "Book total",
            _port(nav),
            help="In stocks + In cash for this bot book.",
        )

    if use_account:
        day_help = (
            "Change in full account value vs the prior Eastern calendar day "
            "(from the daily equity log). Includes open positions, cash, "
            "realized trades today, and accrued interest — not share marks alone."
        )
        if day_delta is not None:
            delta_label = _port(day_delta)
            if day_pct is not None:
                st.metric("Day P&L", delta_label, delta=_fmt_pct(day_pct), help=day_help)
            else:
                st.metric("Day P&L", delta_label, help=day_help)
        else:
            st.metric("Day P&L", "—", help=day_help)
    else:
        r1, r2 = st.columns(2)
        r1.metric(
            "Since start",
            _fmt_pct(ret) if ret is not None else "—",
            help="Bot book return versus starting capital.",
        )
        if day_delta is not None:
            delta_label = _port(day_delta)
            if day_pct is not None:
                r2.metric(
                    "Day P&L",
                    delta_label,
                    delta=_fmt_pct(day_pct),
                    help="Change in book value since the prior trading day.",
                )
            else:
                r2.metric(
                    "Day P&L",
                    delta_label,
                    help="Change in book value since the prior trading day.",
                )
        else:
            r2.metric(
                "Day P&L",
                "—",
                help="Change in book value since the prior trading day.",
            )

    bits: list[str] = []
    broker_cash = status.get("cash_native")
    broker_eq = status.get("broker_equity_native")
    if use_account:
        if display != native and fx_rate is not None:
            bits.append(f"showing {display} (IBKR native {native}, FX {fx_rate:.4f})")
        else:
            bits.append(f"IBKR account in {native}")
        bits.append("bot wallet is Trading budget (below)")
    elif isinstance(broker_cash, (int, float)) and book is not None:
        if abs(float(broker_cash) - float(book)) > 1:
            bits.append(
                f"IBKR paper account cash {_port(broker_cash)} (not bot book)"
            )
    if isinstance(broker_eq, (int, float)) and not use_account:
        bits.append(f"IBKR equity {_port(broker_eq)}")
    last = status.get("last_cycle") or {}
    if isinstance(last, dict):
        if last.get("at_eastern"):
            bits.append(f"cycle {last['at_eastern']}")
        elif last.get("at_utc"):
            bits.append(f"cycle {_fmt_eastern(str(last['at_utc']))}")
        if last.get("price_source"):
            bits.append(str(last["price_source"]))
    dropped = money.get("orphan_dropped") or 0
    if dropped:
        bits.append(f"hid {dropped} orphan sleeve(s)")
    if bits:
        st.caption(" · ".join(bits))


def _reduce_sell_rows(
    plan: list[dict[str, Any]],
    *,
    show_money,
) -> list[dict[str, Any]]:
    """Human table rows for a reduce preview/execute plan."""
    rows: list[dict[str, Any]] = []
    for p in plan:
        if not isinstance(p, dict):
            continue
        shares = p.get("shares")
        try:
            shares_txt = f"{float(shares):g}"
        except (TypeError, ValueError):
            shares_txt = "—"
        price = p.get("price")
        try:
            price_txt = f"{float(price):,.2f} USD"
        except (TypeError, ValueError):
            price_txt = "—"
        rows.append(
            {
                "Symbol": p.get("symbol") or "—",
                "Shares to sell": shares_txt,
                "Price": price_txt,
                "Notional": show_money(p.get("notional")),
            }
        )
    return rows


def _rebalance_order_rows(
    orders: list[dict[str, Any]],
    *,
    show_money,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in orders:
        if not isinstance(p, dict):
            continue
        shares = p.get("shares")
        try:
            shares_txt = f"{float(shares):g}"
        except (TypeError, ValueError):
            shares_txt = "—"
        price = p.get("price")
        try:
            price_txt = f"{float(price):,.2f} USD"
        except (TypeError, ValueError):
            price_txt = "—"
        rows.append(
            {
                "Side": p.get("side") or "—",
                "Symbol": p.get("symbol") or "—",
                "Shares": shares_txt,
                "Price": price_txt,
                "Notional": show_money(p.get("notional")),
                "Target shares": p.get("target_shares") if p.get("target_shares") is not None else "—",
            }
        )
    return rows


def _rebalance_symbols(
    money: dict[str, Any], status: dict[str, Any], live_paths: LivePaths
) -> list[str]:
    """Active non-exit_only bot symbols only (never orphan broker holdings)."""
    del money  # holdings must not expand the rebalance universe
    exit_only: set[str] = set()
    picker_paths = PickerPaths(
        project_root=live_paths.project_root,
        account_id=live_paths.account_id,
    )
    active = load_active(picker_paths.active_selection_path)
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(raw: object) -> None:
        if not raw:
            return
        sym = str(raw).upper()
        if sym in seen or sym in exit_only:
            return
        seen.add(sym)
        ordered.append(sym)

    if active is not None:
        for row in active.symbols:
            sym = str(row.symbol).upper()
            if row.exit_only:
                exit_only.add(sym)
                continue
            _add(sym)
    assets = status.get("assets")
    if isinstance(assets, dict):
        for sym, row in assets.items():
            if isinstance(row, dict) and row.get("exit_only"):
                exit_only.add(str(sym).upper())
    elif isinstance(assets, list):
        for a in assets:
            if isinstance(a, dict) and a.get("exit_only") and a.get("symbol"):
                exit_only.add(str(a["symbol"]).upper())
    # Config/live status symbols (flats included); still never pull holdings orphans.
    for raw in status.get("symbols") or []:
        _add(raw)
    return ordered


def _render_allocation_section(
    st: Any,
    money: dict[str, Any],
    live_paths: LivePaths,
    *,
    status: dict[str, Any],
    display_currency: str,
    account_currency: str,
    usd_cad_rate: float | None,
    fx_rates: dict[str, float] | None,
) -> None:
    """The only everyday capital control: set and schedule an equal allocation."""
    display = str(display_currency or "USD").upper()
    native = str(account_currency or "CAD").upper()
    if native in {"", "BASE"}:
        native = "CAD"

    def shown(value: Any, from_currency: str = "USD") -> str:
        return _fmt_fx(
            value,
            from_currency=from_currency,
            display_currency=display,
            usd_cad_rate=usd_cad_rate,
            fx_rates=fx_rates,
            account_currency=native,
        )

    def convert(value: float, source: str, target: str) -> float | None:
        return _fx_convert(
            value,
            from_currency=source,
            to_currency=target,
            usd_cad_rate=usd_cad_rate,
            fx_rates=fx_rates,
            account_currency=native,
        )

    plan = status.get("capital_plan") if isinstance(status.get("capital_plan"), dict) else None
    widget_scope = live_paths.account_id or "legacy"

    def widget_key(name: str) -> str:
        return f"{name}_{widget_scope}"

    legacy_usd = money.get("trading_budget_usd")
    target_display: float = 0.0
    target_label = "No allocation set"
    if (
        plan
        and plan.get("status") in {"scheduled", "running", "deferred", "completed", "partial"}
        and plan.get("amount") is not None
        and plan.get("currency")
    ):
        source = str(plan.get("currency") or "USD").upper()
        raw = float(plan.get("amount") or 0.0)
        target_display = float(convert(raw, source, display) or raw)
        if plan.get("status") in {"scheduled", "partial", "deferred"}:
            target_label = f"Scheduled budget: {raw:,.2f} {source}"
        else:
            target_label = f"Current budget: {raw:,.2f} {source}"
    elif isinstance(legacy_usd, (int, float)):
        target_display = float(convert(float(legacy_usd), "USD", display) or float(legacy_usd))
        target_label = f"Current budget: {shown(legacy_usd)}"

    invested = money.get("invested_usd")
    symbols = _rebalance_symbols(money, status, live_paths)
    n = len(symbols)
    per_sleeve = (target_display / n) if n else 0.0
    st.subheader("Bot allocation")
    st.caption(
        "Set the hard budget and approximate initial allocation. At the next US market "
        "session, the bot converts it once into fixed whole-share targets using fresh "
        "prices and FX. Later price movement does not retarget shares."
    )
    with st.expander("How order cost protection works", expanded=False):
        from app.fees import default_ibkr_us_stock_schedule

        commission_plan = default_ibkr_us_stock_schedule().plan
        st.caption(
            "Buy orders use regular-hours marketable limit orders rather than uncapped "
            "market orders. Each limit is derived from the approved per-order modeled "
            "cost, including published-fee and slippage assumptions. The active "
            f"commission model is IBKR Pro {commission_plan}; weekly billed-fill evidence "
            "can confirm or revise that classification. If the price moves beyond the "
            "approved cost cap, the order can cancel and retry later instead of chasing "
            "the move. The limit strictly caps gross share cost; fee-inclusive cost is "
            "still model-based because venue fees/rebates and billed commissions can "
            "differ from estimates. Actual fills remain audited against their reference "
            "prices and billed costs for weekly cost calibration."
        )
    a, b, c = st.columns(3)
    a.metric("Budget", f"{target_display:,.2f} {display}")
    b.metric("In stocks", shown(invested))
    c.metric("Indicative slot", f"{per_sleeve:,.2f} {display}" if n else "—")
    st.caption(f"{target_label} · active holdings: {', '.join(symbols) or '—'}")

    target_set_for_review = status.get("allocation_target_set")
    if (
        isinstance(target_set_for_review, dict)
        and target_set_for_review.get("drift_status") == "over_budget_pending_review"
    ):
        drift = target_set_for_review.get("latest_budget_drift") or {}
        st.warning(
            "Fixed allocation targets are currently estimated above the hard budget "
            f"(${float(drift.get('estimated_cost_usd') or 0):,.2f} vs "
            f"${float(target_set_for_review.get('budget_usd') or 0):,.2f}). "
            "Allocation buys are paused until prices fall or you approve this estimate."
        )
        review_key = widget_key("allocation_drift_ack")
        acknowledged = st.checkbox(
            "I understand this may exceed the entered budget and approve the current estimate.",
            key=review_key,
        )
        if st.button(
            "Approve current allocation cost",
            key=widget_key("allocation_drift_approve"),
            disabled=not acknowledged,
        ):
            try:
                approve_allocation_target_drift(live_paths)
                st.success("Current allocation cost approved.")
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error(str(exc))

    if plan and plan.get("status") == "running":
        st.info(
            "Allocation execution is marked running. If the worker was interrupted, "
            "the next worker cycle quarantines it for review instead of retrying blindly."
        )
        return

    if plan and plan.get("status") in {"scheduled", "partial", "deferred"}:
        note = str(plan.get("note") or "Will use fresh broker positions and prices at the next open.")
        if plan.get("status") == "deferred":
            st.warning(f"Allocation needs review: {note}")
        elif plan.get("status") == "partial":
            st.info(f"Allocation is still working: {note}")
            st.caption("It retries every five minutes during US market hours. Protective sells remain active.")
        else:
            st.info(note)

        if plan.get("status") == "deferred":
            result = plan.get("result") if isinstance(plan.get("result"), dict) else {}
            recovery = result.get("recovery") if isinstance(result.get("recovery"), dict) else {}
            if recovery:
                st.caption(
                    "Recovery classification: "
                    f"{recovery.get('classification') or 'unknown'}; "
                    f"recorded order events: {int(recovery.get('recorded_order_event_count') or 0)}."
                )
                order_ids = [str(x) for x in (recovery.get("recorded_order_ids") or []) if str(x)]
                if order_ids:
                    st.caption("Recorded order IDs: " + ", ".join(order_ids[:8]))
            st.caption(
                "Retry does not replay stale orders. It first verifies that no broker orders are open, "
                "then lets the worker calculate a fresh plan from current positions and prices. "
                "Cancelling the allocation does not cancel broker orders that may already exist."
            )
            reviewed = st.checkbox(
                "I reviewed current broker positions/open orders and approve one fresh allocation replan.",
                key=widget_key("allocation_retry_reviewed"),
            )
            retry_col, cancel_col = st.columns(2)
            if retry_col.button(
                "Retry allocation after review",
                key=widget_key("retry_capital_plan"),
                disabled=not reviewed,
            ):
                broker = None
                try:
                    os.environ.setdefault("IB_CLIENT_ID", str(dashboard_ib_client_id()))
                    from app.broker.ibkr import IbkrBroker

                    broker = IbkrBroker(
                        dry_run=True,
                        account_id=live_paths.account_id,
                        required_deployment=deployment_from_env(),
                    )
                    retry_deferred_allocation(
                        live_paths,
                        broker=broker,
                        operator_reviewed=True,
                    )
                    st.success("Allocation approved for one fresh worker replan.")
                    st.rerun()
                except Exception as exc:  # noqa: BLE001
                    st.error(str(exc))
                finally:
                    ib = getattr(broker, "ib", None) if broker is not None else None
                    if ib is not None and getattr(ib, "isConnected", lambda: False)():
                        ib.disconnect()
            if cancel_col.button("Cancel allocation", key=widget_key("cancel_capital_plan")):
                cancel_scheduled_allocation(live_paths)
                st.rerun()
        elif st.button("Cancel allocation", key=widget_key("cancel_capital_plan")):
            cancel_scheduled_allocation(live_paths)
            st.rerun()
        return

    st.markdown("**Change bot allocation**")
    amount = st.number_input(
        f"Desired invested amount ({display})",
        min_value=0.0,
        max_value=50_000_000.0,
        value=float(target_display),
        step=1000.0,
        format="%.2f",
        key=widget_key(f"allocation_target_{display}"),
        help="Zero exits the bot book. A changed amount creates a new fixed-share target set at the next market session.",
    )
    preview_key = widget_key(f"allocation_preview_{display}")
    left, right = st.columns(2)
    if left.button("Preview allocation", use_container_width=True, key=widget_key("allocation_preview_button")):
        try:
            usd_value = convert(float(amount), display, "USD")
            if usd_value is None or usd_value <= 0 and amount > 0:
                raise ValueError(f"Cannot convert {display} to USD using current broker FX")
            os.environ.setdefault("IB_CLIENT_ID", str(dashboard_ib_client_id()))
            from app.broker.ibkr import IbkrBroker

            broker = IbkrBroker(dry_run=True, account_id=live_paths.account_id)
            try:
                st.session_state[preview_key] = preview_rebalance_from_broker(
                    broker,
                    symbols=symbols,
                    budget_usd=float(usd_value or 0.0),
                    paths=live_paths,
                )
                st.session_state[f"{preview_key}_budget"] = float(usd_value or 0.0)
            finally:
                ib = getattr(broker, "ib", None)
                if ib is not None and getattr(ib, "isConnected", lambda: False)():
                    ib.disconnect()
        except Exception as exc:
            st.error(f"Preview failed: {exc}")
    if right.button("Schedule allocation", use_container_width=True, key=widget_key("schedule_allocation_button")):
        try:
            usd_value = convert(float(amount), display, "USD")
            if usd_value is None or usd_value <= 0 and amount > 0:
                raise ValueError(f"Cannot convert {display} to USD using current broker FX")
            st.session_state[widget_key("allocation_confirmation")] = {
                "amount": float(amount), "currency": display, "budget_usd": float(usd_value or 0.0),
            }
        except (ValueError, FileNotFoundError) as exc:
            st.error(str(exc))

    preview = st.session_state.get(preview_key)
    if isinstance(preview, dict):
        target_bits = ", ".join(f"{sym} {qty} sh" for sym, qty in (preview.get("target_shares") or {}).items())
        st.caption(f"Indicative slot: {shown(preview.get('target_per_sleeve'))}; estimated targets: {target_bits or '—'}")
        orders = list(preview.get("orders") or [])
        if orders:
            _show_table(st, _rebalance_order_rows(orders, show_money=shown), "Already at target.")
        else:
            st.info("Already at target, or an entry gate currently blocks the required buys.")
        skipped = list(preview.get("skipped") or [])
        if skipped:
            st.caption("Waiting: " + ", ".join(f"{x.get('symbol')} ({x.get('reason')})" for x in skipped))

    confirmation_key = widget_key("allocation_confirmation")
    allocation_confirmation = st.session_state.get(confirmation_key)
    if isinstance(allocation_confirmation, dict):
        proposed_usd = float(allocation_confirmation.get("budget_usd", 0.0))
        matching = abs(float(st.session_state.get(f"{preview_key}_budget", -1.0)) - proposed_usd) < .01
        st.warning(
            f"Confirm changing the bot budget from {target_display:,.2f} {display} "
            f"to {float(allocation_confirmation['amount']):,.2f} "
            f"{allocation_confirmation['currency']} (about ${proposed_usd:,.2f} USD). "
            "This change is queued for the next US market session."
        )
        if matching and isinstance(preview, dict):
            orders = list(preview.get("orders") or [])
            st.caption(
                f"Preview: {sum(1 for row in orders if str(row.get('side')).upper() == 'SELL')} sell(s), "
                f"{sum(1 for row in orders if str(row.get('side')).upper() == 'BUY')} buy(s)."
            )
        else:
            st.info("Preview this exact amount before confirming the allocation.")
        yes, no = st.columns(2)
        if yes.button("Confirm and schedule", key=widget_key("allocation_confirm_yes"), disabled=not matching):
            try:
                result = schedule_allocation(
                    live_paths, amount=float(allocation_confirmation["amount"]),
                    currency=str(allocation_confirmation["currency"]),
                )
                st.session_state.pop(confirmation_key, None)
                st.success(f"Scheduled {result['amount']:,.2f} {result['currency']} for the next US market session.")
                st.rerun()
            except (ValueError, FileNotFoundError) as exc:
                st.error(str(exc))
        if no.button("Cancel allocation change", key=widget_key("allocation_confirm_no")):
            st.session_state.pop(confirmation_key, None)
            st.rerun()


def _render_trading_budget_section(
    st: Any,
    money: dict[str, Any],
    live_paths: LivePaths,
    *,
    status: dict[str, Any] | None = None,
    display_currency: str = "USD",
    account_currency: str = "CAD",
    usd_cad_rate: float | None = None,
    fx_rates: dict[str, float] | None = None,
) -> None:
    """Single user-facing allocation workflow; legacy controls remain below unreachable."""
    _render_allocation_section(
        st,
        money,
        live_paths,
        status=status or {},
        display_currency=display_currency,
        account_currency=account_currency,
        usd_cad_rate=usd_cad_rate,
        fx_rates=fx_rates,
    )
    return

    # Legacy budget controls retained below temporarily for migration context.
    display = str(display_currency or "USD").upper()
    status = status or {}
    # IBKR ledger rates treat account_currency as 1.0 BASE. Wallet amounts are
    # stored in USD — always convert with the real account book (usually CAD),
    # never account_currency="USD", or USD→CAD becomes a no-op and Save looks broken.
    native = str(account_currency or money.get("account_currency") or "CAD").upper()
    if native in {"BASE", ""}:
        native = "CAD"
    st.subheader("Trading budget")
    st.caption(
        f"Bot wallet (stored in USD for share sizing; amounts shown in **{display}**). "
        "**Save & rebalance** equalizes each *active* (non-exit-only) sleeve to "
        "**(budget − exit-only invested) ÷ N** "
        "(sell overweight · buy underweight after a fresh bounce · US RTH). "
        "During hard-rotate flatten, buys are blocked until the book is flat; "
        "any leftover exit-only mark still shrinks deployable targets. "
        "Picker Mondays **force-sell the whole bot book** before buying the new slate. "
        "To change the wallet **without** trading, use **Save wallet only**. "
        "Cash-out (sells only, no equal buys) → **Reduce** below."
    )
    flash = st.session_state.pop("remote_rebalance_flash", None)
    if isinstance(flash, dict):
        level = str(flash.get("level") or "info")
        msg = str(flash.get("message") or "")
        if level == "success":
            st.success(msg)
        elif level == "warning":
            st.warning(msg)
        elif level == "error":
            st.error(msg)
        else:
            st.info(msg)
        orders_flash = flash.get("orders")
        if isinstance(orders_flash, list) and orders_flash:
            _show_table(
                st,
                _rebalance_order_rows(orders_flash, show_money=lambda v: _fmt_fx(
                    v,
                    from_currency="USD",
                    display_currency=display,
                    usd_cad_rate=usd_cad_rate,
                    fx_rates=fx_rates,
                    account_currency=native,
                )),
                "No orders.",
            )
        skipped_flash = flash.get("skipped")
        if isinstance(skipped_flash, list) and skipped_flash:
            st.caption(
                "Skipped: "
                + ", ".join(
                    f"{s.get('symbol')} ({s.get('reason')})"
                    for s in skipped_flash
                    if isinstance(s, dict)
                )
            )
    bud = money.get("trading_budget_usd")
    inv_u = money.get("invested_usd")
    unused = money.get("unused_budget_usd")
    pool = money.get("buy_pool_usd")
    spend_u = money.get("spendable_usd")
    wdraw = money.get("withdrawable_usd")
    symbols_live = _rebalance_symbols(money, status, live_paths)
    n_sleeves = len(symbols_live)
    # Exit-only longs (rare during hard-rotate flatten) still haircut deployable.
    exit_only_inv = 0.0
    picker_paths = PickerPaths(
        project_root=live_paths.project_root,
        account_id=live_paths.account_id,
    )
    active_sel = load_active(picker_paths.active_selection_path)
    exit_syms: set[str] = set()
    if active_sel is not None:
        exit_syms = {str(row.symbol).upper() for row in active_sel.symbols if row.exit_only}
    for h in money.get("holdings") or []:
        if not isinstance(h, dict):
            continue
        sym = str(h.get("symbol") or "").upper()
        if sym not in exit_syms:
            continue
        try:
            mv = h.get("stock_value")
            if mv is None:
                mv = h.get("mkt_value")
            if mv is None:
                mv = float(h.get("shares") or 0.0) * float(h.get("price") or 0.0)
            exit_only_inv += max(0.0, float(mv or 0.0))
        except (TypeError, ValueError):
            continue
    deployable = (
        max(0.0, float(bud) - exit_only_inv)
        if isinstance(bud, (int, float))
        else None
    )
    target_sleeve = (
        float(deployable) / float(n_sleeves)
        if deployable is not None and n_sleeves > 0
        else None
    )

    def _show(val: Any) -> str:
        return _fmt_fx(
            val,
            from_currency="USD",
            display_currency=display,
            usd_cad_rate=usd_cad_rate,
            fx_rates=fx_rates,
            account_currency=native,
        )

    def _to_display(usd_val: float) -> float:
        converted = _fx_convert(
            usd_val,
            from_currency="USD",
            to_currency=display,
            usd_cad_rate=usd_cad_rate,
            fx_rates=fx_rates,
            account_currency=native,
        )
        return float(converted) if converted is not None else float(usd_val)

    def _from_display(amount: float) -> float:
        if display == "USD":
            return float(amount)
        converted = _fx_convert(
            amount,
            from_currency=display,
            to_currency="USD",
            usd_cad_rate=usd_cad_rate,
            fx_rates=fx_rates,
            account_currency=native,
        )
        if converted is None:
            raise ValueError(f"Cannot convert {display}→USD (missing FX rate).")
        return float(converted)

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Budget", _show(bud), help="Max the bot may keep in stocks (wallet).")
    m2.metric(
        "Per sleeve",
        _show(target_sleeve) if target_sleeve is not None else "—",
        help=(
            f"Equal target = (budget − exit-only) ÷ {n_sleeves or 'N'} active sleeves "
            f"(exit-only invested {_show(exit_only_inv)} if any remain)."
        ),
    )
    m3.metric(
        "In stocks",
        _show(inv_u),
        help="Sum of share × USD last price (converted for display).",
    )
    m4.metric(
        "Unused",
        _show(unused),
        help="Budget minus invested. Room left for signal-driven flat buys between rebalances.",
    )
    m5.metric(
        "Buy pool",
        _show(pool),
        help="Signal BUY sizing: min(unused, IBKR spendable). Rebalance ignores this and aims at per-sleeve.",
    )
    st.caption(
        f"IBKR spendable {_show(spend_u)} · withdrawable est. {_show(wdraw)} "
        f"· active sleeves: {', '.join(symbols_live) if symbols_live else '—'}"
    )
    if isinstance(bud, (int, float)) and isinstance(spend_u, (int, float)) and float(bud) > float(spend_u) + 1:
        st.warning("Budget is above IBKR spendable — rebalance/signal buys clamp to cash (never borrow).")
    if (
        isinstance(bud, (int, float))
        and isinstance(inv_u, (int, float))
        and float(inv_u) > float(bud) + 1
    ):
        st.warning(
            "Over-invested vs budget — **Save & rebalance** sells overweight sleeves down; "
            "or use **Reduce** below for pro-rata cash-out (no buys)."
        )

    trading_on = bool(status.get("trading_enabled", True))
    rth_now = is_us_equity_rth(datetime.now(ZoneInfo("UTC")))
    if not trading_on:
        st.warning("Trading is disabled — enable under Safety before Save & rebalance.")
    if not rth_now:
        try:
            nxt = next_rth_open(datetime.now(ZoneInfo("UTC")))
            st.info(
                f"Outside US RTH — **Save & rebalance** is locked. "
                f"Use **Save wallet only**, then rebalance after open "
                f"(~{nxt.astimezone(_ET).strftime('%a %H:%M %Z')})."
            )
        except Exception:  # noqa: BLE001
            st.info(
                "Outside US RTH — **Save & rebalance** is locked. "
                "Use **Save wallet only**, then rebalance during regular hours."
            )

    default_usd = float(bud) if isinstance(bud, (int, float)) else float(pool or spend_u or 0)
    default_display = _to_display(default_usd)
    # Generous display max so CAD/USD conversion never paints the field red and
    # blocks Save (Streamlit ignores out-of-range edits and keeps the old value).
    max_display = max(_to_display(float(TRADING_BUDGET_USD_MAX)), default_display * 2, 1_000_000.0)
    input_key = f"remote_trading_budget_{display}"
    if input_key not in st.session_state:
        st.session_state[input_key] = float(default_display)
    new_bud_display = st.number_input(
        f"Set budget ({display})",
        min_value=0.0,
        max_value=float(max_display),
        step=1000.0,
        format="%.2f",
        key=input_key,
        help=(
            f"Enter amount in {display}. Stored as USD. "
            "Save & rebalance converts the budget into fixed whole-share targets and places orders toward them; Save wallet only does not."
        ),
    )
    rebalance_confirm = st.text_input(
        "Type REBALANCE to unlock Save & rebalance",
        value="",
        key="remote_rebalance_confirm",
        help="Required only for placing allocation rebalance orders. Not needed for Save wallet only.",
    )
    unlocked = rebalance_confirm.strip().upper() == "REBALANCE"
    can_rebalance = unlocked and trading_on and rth_now and bool(symbols_live)

    pcol, rcol, scol = st.columns(3)
    if pcol.button("Preview rebalance", use_container_width=True, key="remote_rebalance_preview"):
        try:
            usd_val = _from_display(float(new_bud_display))
            os.environ.setdefault("IB_CLIENT_ID", str(dashboard_ib_client_id()))
            from app.broker.ibkr import IbkrBroker

            broker = IbkrBroker(dry_run=True)
            try:
                plan = preview_rebalance_from_broker(
                    broker,
                    symbols=symbols_live,
                    budget_usd=usd_val,
                    spendable_usd=float(spend_u or 0),
                    paths=live_paths,
                )
            finally:
                ib = getattr(broker, "ib", None)
                if ib is not None and getattr(ib, "isConnected", lambda: False)():
                    ib.disconnect()
            st.session_state["remote_rebalance_preview_plan"] = {
                "budget_usd": usd_val,
                "plan": plan,
            }
            target_bits = ", ".join(
                f"{sym} {qty} sh" for sym, qty in (plan.get("target_shares") or {}).items()
            )
            st.caption(
                f"Dry-run indicative slot {_show(plan.get('target_per_sleeve'))}; "
                f"fixed-share targets: {target_bits or '—'}. "
                "Targets are frozen once the real execution creates them."
            )
            orders = list(plan.get("orders") or [])
            if orders:
                _show_table(
                    st,
                    _rebalance_order_rows(orders, show_money=_show),
                    "No orders.",
                )
            else:
                st.info("No orders in preview (already at target, gated, or missing prices).")
            skipped = list(plan.get("skipped") or [])
            if skipped:
                st.caption(
                    "Skipped: "
                    + ", ".join(
                        f"{s.get('symbol')} ({s.get('reason')})"
                        for s in skipped
                        if isinstance(s, dict)
                    )
                )
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            st.error(str(exc))
        except Exception as exc:  # noqa: BLE001
            st.error(f"Preview failed: {exc}")

    if rcol.button(
        "Save & rebalance",
        use_container_width=True,
        key="remote_save_budget",
        disabled=not can_rebalance,
    ):
        try:
            usd_val = _from_display(float(new_bud_display))
            st.session_state["remote_budget_confirmation"] = {
                "action": "rebalance", "budget_usd": usd_val,
            }
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            st.error(str(exc))

    if scol.button(
        "Save wallet only",
        use_container_width=True,
        key="remote_save_wallet_only",
        help="Persist trading_budget_usd with no orders.",
    ):
        try:
            usd_val = _from_display(float(new_bud_display))
            st.session_state["remote_budget_confirmation"] = {
                "action": "wallet", "budget_usd": usd_val,
            }
        except (ValueError, FileNotFoundError) as exc:
            st.error(str(exc))

    budget_confirmation = st.session_state.get("remote_budget_confirmation")
    if isinstance(budget_confirmation, dict):
        action = str(budget_confirmation.get("action"))
        proposed_budget = float(budget_confirmation.get("budget_usd", 0.0))
        st.warning(
            f"Confirm changing the bot budget from {_show(bud)} to {_show(proposed_budget)} "
            f"({proposed_budget:,.2f} USD)."
        )
        if action == "wallet":
            st.caption("This saves the budget only. It places no orders.")
        elif action == "rebalance":
            preview = st.session_state.get("remote_rebalance_preview_plan")
            matching_preview = (
                isinstance(preview, dict)
                and abs(float(preview.get("budget_usd", -1)) - proposed_budget) < 0.01
            )
            if matching_preview:
                plan = preview.get("plan") or {}
                orders = list(plan.get("orders") or [])
                st.caption(
                    f"Preview indicative slot: {_show(plan.get('target_per_sleeve'))}; "
                    f"targets: {', '.join(f'{sym} {qty} sh' for sym, qty in (plan.get('target_shares') or {}).items()) or '—'}. "
                    f"Confirming may place {sum(1 for row in orders if str(row.get('side')).upper() == 'SELL')} sell(s) "
                    f"and {sum(1 for row in orders if str(row.get('side')).upper() == 'BUY')} buy(s), during US market hours."
                )
                if orders:
                    _show_table(st, _rebalance_order_rows(orders, show_money=_show), "No orders.")
            else:
                st.info("Preview this exact budget first. If you change the amount, preview it again.")
        confirm_col, cancel_col = st.columns(2)
        can_confirm = action == "wallet" or (
            action == "rebalance" and matching_preview and can_rebalance
        )
        confirm_label = "Confirm and save budget" if action == "wallet" else "Confirm budget and rebalance"
        if confirm_col.button(confirm_label, key="remote_budget_confirm_yes", disabled=not can_confirm):
            try:
                written = set_trading_budget_usd(
                    live_paths,
                    proposed_budget,
                    audit_cause=(
                        "manual_budget_edit" if action == "wallet" else "manual_rebalance"
                    ),
                )
                if action == "wallet":
                    st.session_state["remote_rebalance_flash"] = {
                        "level": "success",
                        "message": f"Wallet saved: {_show(written)} (stored {written:,.2f} USD). No orders placed.",
                    }
                else:
                    os.environ.setdefault("IB_CLIENT_ID", str(dashboard_ib_client_id()))
                    from app.broker.ibkr import IbkrBroker

                    broker = IbkrBroker(
                        dry_run=False,
                        account_id=live_paths.account_id,
                        required_deployment=deployment_from_env(),
                    )
                    try:
                        result = execute_rebalance_to_equal(
                            broker, symbols=symbols_live, budget_usd=written,
                            dry_run=False, paths=live_paths,
                        )
                        st.session_state["remote_rebalance_flash"] = {
                            "level": "success",
                            "message": (
                                f"Budget {_show(written)} · fixed targets saved · "
                                f"{len(result.get('sells') or [])} sell(s), "
                                f"{len(result.get('buys') or [])} buy(s)."
                            ),
                            "orders": list(result.get("orders") or []),
                            "skipped": list(result.get("skipped") or []),
                        }
                    finally:
                        ib = getattr(broker, "ib", None)
                        if ib is not None and getattr(ib, "isConnected", lambda: False)():
                            ib.disconnect()
                st.session_state.pop("remote_budget_confirmation", None)
                st.session_state.pop(input_key, None)
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error(f"Budget change failed: {exc}")
        if cancel_col.button("Cancel budget change", key="remote_budget_confirm_no"):
            st.session_state.pop("remote_budget_confirmation", None)
            st.rerun()

    with st.expander("Cash out / Reduce to budget", expanded=False):
        book_syms = bot_book_symbols(live_paths)
        st.caption(
            "Pro-rata **sells only** of **bot-book** longs (live config ∪ active, incl. exit-only) "
            "down to the **saved** budget — never unmanaged IBKR positions. "
            "budget **0** = flatten bot book. Requires trading enabled + US RTH; pauses the worker. "
            "Withdraw freed cash in IBKR yourself. For fixed-share targets use **Save & rebalance** above."
        )
        st.caption(
            f"Bot book: {', '.join(book_syms) if book_syms else '— (empty → Reduce refused)'}"
        )
        confirm = st.text_input(
            "Type REDUCE to unlock execute",
            value="",
            key="remote_reduce_confirm",
        )
        can_reduce = (
            confirm.strip().upper() == "REDUCE"
            and trading_on
            and rth_now
            and bool(book_syms)
        )
        if not trading_on:
            st.warning("Trading is disabled — enable under Safety before Reduce.")
        elif not rth_now:
            st.warning("Outside US RTH — Reduce is locked (same gate as Save & rebalance).")
        r1, r2 = st.columns(2)
        if r1.button("Preview sells", use_container_width=True, key="remote_reduce_preview"):
            try:
                saved = (
                    float(bud)
                    if isinstance(bud, (int, float))
                    else _from_display(float(new_bud_display))
                )
            except ValueError as exc:
                st.error(str(exc))
                saved = None
            if saved is not None:
                os.environ.setdefault("IB_CLIENT_ID", str(dashboard_ib_client_id()))
                from app.broker.ibkr import IbkrBroker

                broker = IbkrBroker(dry_run=True)
                try:
                    result = execute_reduce_to_budget(
                        broker,
                        budget_usd=saved,
                        dry_run=True,
                        paths=live_paths,
                    )
                finally:
                    ib = getattr(broker, "ib", None)
                    if ib is not None and getattr(ib, "isConnected", lambda: False)():
                        ib.disconnect()
                if result.get("target_generation_pending"):
                    st.warning(
                        "Reduce preview waiting for a complete confirmed minute-bar "
                        f"price snapshot: {result.get('target_generation_error')}"
                    )
                    plan = []
                else:
                    plan = result.get("sells") or []
                if not plan and not result.get("target_generation_pending"):
                    st.info("Nothing to sell — already at or under budget (bot book).")
                elif plan:
                    _show_table(
                        st,
                        _reduce_sell_rows(plan, show_money=_show),
                        "Nothing to sell.",
                    )
                    notion = sum(float(p.get("notional") or 0) for p in plan)
                    snapshot = result.get("price_snapshot") or {}
                    st.caption(
                        f"Total notional ≈ {_show(notion)} (bot book only) - "
                        f"price snapshot {_fmt_eastern_exact(snapshot.get('common_bar_start_at'))} - "
                        f"{str(snapshot.get('data_delay_class') or 'unknown').replace('_', ' ')}"
                    )
        if r2.button(
            "Execute reduce",
            use_container_width=True,
            key="remote_reduce_exec",
            disabled=not can_reduce,
        ):
            try:
                saved = (
                    float(bud)
                    if isinstance(bud, (int, float))
                    else _from_display(float(new_bud_display))
                )
            except ValueError as exc:
                st.error(str(exc))
                saved = None
            if saved is not None:
                try:
                    set_trading_budget_usd(
                        live_paths,
                        saved,
                        audit_cause="manual_reduce",
                    )
                    os.environ.setdefault("IB_CLIENT_ID", str(dashboard_ib_client_id()))
                    from app.broker.ibkr import IbkrBroker

                    broker = IbkrBroker(
                        dry_run=False,
                        account_id=live_paths.account_id,
                        required_deployment=deployment_from_env(),
                    )
                    try:
                        result = execute_reduce_to_budget(
                            broker,
                            budget_usd=saved,
                            dry_run=False,
                            paths=live_paths,
                        )
                        sells = result.get("sells") or []
                        st.success(
                            f"Reduce done: {len(sells)} sell(s), "
                            f"≈ {_show(result.get('notional', 0))}"
                        )
                        skipped = result.get("skipped") or []
                        if skipped:
                            details = ", ".join(
                                f"{row.get('symbol', 'unknown')} ({str(row.get('reason', 'skipped')).replace('_', ' ')})"
                                for row in skipped
                            )
                            st.warning(f"Some reduce orders were skipped: {details}")
                        if sells:
                            _show_table(
                                st,
                                _reduce_sell_rows(sells, show_money=_show),
                                "No sells.",
                            )
                    finally:
                        ib = getattr(broker, "ib", None)
                        if ib is not None and getattr(ib, "isConnected", lambda: False)():
                            ib.disconnect()
                except Exception as exc:  # noqa: BLE001
                    st.error(f"Reduce failed: {exc}")


def _render_live_safety_controls(st: Any, live_paths: LivePaths, status: dict[str, Any]) -> None:
    """Pause/resume, risk ack, and order-cap — not capital sizing."""
    st.subheader("Safety & limits")
    st.caption("Pause trading, acknowledge risk incidents, and per-symbol daily order caps.")
    widget_scope = live_paths.account_id or "legacy"

    def widget_key(name: str) -> str:
        return f"{name}_{widget_scope}"

    b1, b2, b3 = st.columns(3)
    if b1.button("Disable trading", use_container_width=True, key=widget_key("remote_disable")):
        disable_trading(live_paths)
        st.rerun()
    if b2.button("Enable trading", use_container_width=True, key=widget_key("remote_enable")):
        enable_trading(live_paths)
        st.rerun()
    if b3.button("Ack risk", use_container_width=True, key=widget_key("remote_ack")):
        ack_risk(live_paths)
        st.rerun()

    current_cap = int(status.get("daily_order_cap") or 5)
    by_sym = (
        status.get("orders_today_by_symbol")
        if isinstance(status.get("orders_today_by_symbol"), dict)
        else {}
    )
    busiest = 0
    for v in by_sym.values():
        try:
            busiest = max(busiest, int(v or 0))
        except (TypeError, ValueError):
            continue
    left = max(0, current_cap - busiest)
    with st.expander("Daily order limit (per symbol)", expanded=False):
        st.caption(
            f"Each ticker may submit up to **{current_cap}** broker orders per Eastern day. "
            f"Busiest today: **{busiest}** used · **{left}** left. "
            "Does not clear a risk stop — use Ack risk if blocked."
        )
        cap_col, btn_col = st.columns([2, 1])
        new_cap = cap_col.number_input(
            "Per-symbol limit",
            min_value=DAILY_ORDER_CAP_MIN,
            max_value=DAILY_ORDER_CAP_MAX,
            value=min(max(current_cap, DAILY_ORDER_CAP_MIN), DAILY_ORDER_CAP_MAX),
            step=1,
            key=widget_key("remote_daily_order_cap"),
        )
        if btn_col.button("Save limit", use_container_width=True, key=widget_key("remote_save_order_cap")):
            try:
                written = set_daily_order_cap(live_paths, int(new_cap))
                st.success(f"Per-symbol daily order cap set to {written}.")
                st.rerun()
            except (ValueError, FileNotFoundError) as exc:
                st.error(str(exc))


def _render_edge_strip(st: Any, edge: dict[str, Any], bot_return_pct: float | None) -> None:
    if edge.get("ok"):
        st.caption(
            f"Bot {_fmt_pct(edge.get('bot_return_pct'))} · "
            f"B&H {_fmt_pct(edge.get('bh_return_pct'))} · "
            f"edge {_fmt_pct(edge.get('edge_pct'))}"
        )
    elif bot_return_pct is not None:
        reason = edge.get("reason") or "B&H when prices available"
        st.caption(f"Bot {_fmt_pct(bot_return_pct)} · {reason}")


def _render_performance_chart(
    st: Any,
    nav_path: Path,
    *,
    native_currency: str = "CAD",
    display_currency: str | None = None,
    usd_cad_rate: float | None = None,
    fx_rates: dict[str, float] | None = None,
) -> None:
    """Day-to-day account equity under the positions table."""
    st.subheader("Performance")
    points = load_daily_nav(nav_path)
    if not points:
        st.caption("Day-to-day equity chart appears after the worker logs account value.")
        return
    native = str(native_currency or "CAD").upper()
    display = str(display_currency or native).upper()

    def _eq(val: Any) -> str:
        return _fmt_fx(
            val,
            from_currency=native,
            display_currency=display,
            usd_cad_rate=usd_cad_rate,
            fx_rates=fx_rates,
            account_currency=native,
        )

    def _as_display(val: Any) -> float | None:
        return _fx_convert(
            val,
            from_currency=native,
            to_currency=display,
            usd_cad_rate=usd_cad_rate,
            fx_rates=fx_rates,
            account_currency=native,
        )

    first = points[0]
    last = points[-1]
    since = None
    if first["equity"] and first["equity"] > 0:
        since = ((float(last["equity"]) - float(first["equity"])) / float(first["equity"])) * 100.0
    bits = [
        f"{len(points)} day(s)",
        f"{first['date']} → {last['date']}",
        f"latest {_eq(last['equity'])}",
    ]
    if since is not None and len(points) >= 2:
        bits.append(f"since first log {_fmt_pct(since)}")
    st.caption(" · ".join(bits) + " · one point per Eastern calendar day (IBKR account equity)")

    if len(points) == 1:
        st.info(f"Logged {_eq(points[0]['equity'])} on {points[0]['date']}. Chart needs 2+ days.")
        return

    try:
        import pandas as pd
    except ImportError:
        st.caption("pandas required for chart")
        return

    chart_points = []
    for p in points:
        eq = _as_display(p["equity"])
        chart_points.append({"date": p["date"], "equity": eq if eq is not None else p["equity"]})
    frame = pd.DataFrame(chart_points)
    chart = frame.set_index("date")[["equity"]].rename(
        columns={"equity": f"Account equity ({display})"}
    )
    st.line_chart(chart, height=280)

    recent = list(reversed(points[-14:]))
    rows = []
    for row in recent:
        ch = row.get("day_change")
        pct = row.get("day_change_pct")
        rows.append(
            {
                "Date": row["date"],
                "Equity": _eq(row["equity"]),
                "Day change": _eq(ch) if ch is not None else "—",
                "Day %": _fmt_pct(pct) if pct is not None else "—",
            }
        )
    _show_table(st, rows, "No daily points yet.")


def render_all_accounts_tab(st: Any, project_root: Path | None = None) -> None:
    """Show current budgets and setup controls for every managed account."""
    root = project_root or ROOT
    accounts_status = load_bot_accounts_status(root)
    st.subheader("All Accounts")
    if not accounts_status.get("configured"):
        st.info(accounts_status.get("message") or "No bot accounts configured")
    else:
        for account in accounts_status.get("accounts", []):
            account_id = str(account["account_id"])
            label = display_account_name(account.get("alias"), account_id)
            budget_primary, budget_secondary = account_budget_display(account)
            st.write(
                f"{label} · {account.get('stock_source', 'automatic')} · "
                f"{budget_primary} · {account.get('setup_status')}"
            )
            if budget_secondary:
                st.caption(budget_secondary)
            pending = account.get("pending_allocation")
            if isinstance(pending, dict):
                st.caption(
                    f"Allocation {pending.get('status')}: "
                    f"{float(pending.get('amount', 0)):,.2f} {pending.get('currency', 'USD')}"
                )
            if account.get("stock_source") == "manual":
                sim_return = account.get("manual_combined_return")
                result_text = (
                    f" · combined simulation {float(sim_return) * 100:+.2f}%"
                    if sim_return is not None
                    else f" · simulation {account.get('manual_simulation_status') or 'waiting'}"
                )
                st.caption(
                    f"Manual list: {', '.join(account.get('manual_symbols') or []) or '(not saved)'}"
                    f"{result_text}"
                )

    with st.expander("Add Bot Account", expanded=False):
        st.caption("New accounts stay inactive until their first simulation is ready.")
        if st.button("Find IBKR accounts", key="add_bot_discover"):
            try:
                from app.broker.ibkr import IbkrBroker

                discovered = discover_accounts(IbkrBroker(dry_run=True))
                st.session_state["add_bot_discovered"] = [
                    {"account_id": row.account_id, "alias": row.alias, "label": row.label}
                    for row in discovered
                ]
            except Exception as exc:  # noqa: BLE001 - show connection failure in UI
                st.error(f"Could not read IBKR accounts: {exc}")
        found = st.session_state.get("add_bot_discovered", [])
        if found:
            choices = {row["label"]: row for row in found}
            selected_label = st.selectbox("IBKR account", list(choices), key="add_bot_account")
            selected = choices[selected_label]
            dedicated = st.checkbox("This account is dedicated to the bot", key="add_bot_dedicated")
            budget = st.number_input("USD bot budget", min_value=0.01, step=100.0, key="add_bot_budget")
            source = st.selectbox("Initial stock source", ["automatic", "manual"], key="add_bot_source")
            if st.button("Add account", key="add_bot_submit"):
                try:
                    from app.broker.ibkr import IbkrBroker

                    result = add_bot_account(
                        root,
                        IbkrBroker(dry_run=True, account_id=selected["account_id"]),
                        account_id=selected["account_id"],
                        alias=selected["alias"],
                        dedicated_confirmed=dedicated,
                        budget_usd=float(budget),
                        stock_source=source,
                    )
                    if result.ok:
                        st.success(f"Added {selected_label}. Account is inactive until setup finishes.")
                        st.rerun()
                    elif result.reason == "account_must_be_empty":
                        st.error("Clear these positions and cancel these orders first. "
                                 f"Positions: {', '.join(result.blocking_positions) or 'none'}; "
                                 f"orders: {', '.join(result.blocking_orders) or 'none'}.")
                    elif result.reason == "budget_exceeds_available_usd":
                        st.error(f"Convert or add ${result.additional_usd_required:,.2f} USD, then try again.")
                    else:
                        st.error(f"Account setup was rejected: {result.reason}")
                except Exception as exc:  # noqa: BLE001 - prevent partial UI crash
                    st.error(f"Account setup failed: {exc}")
                    from app.picker.notify import send_account_event_email

                    send_account_event_email(
                        root, selected["account_id"], "IBKR account access safety check failed",
                        f"The bot could not verify account access or its clean starting state: {exc}",
                        account_alias=selected.get("alias"),
                    )


def render_live_tab(
    st: Any,
    project_root: Path | None = None,
    *,
    account_id: str | None = None,
) -> None:
    root = project_root or ROOT
    configured_accounts = AccountRegistry(root / "bot_accounts.json").load()
    if account_id is None and configured_accounts:
        account_id = sorted(configured_accounts)[0]
    if account_id is not None and account_id not in configured_accounts:
        st.error(f"Bot account {account_id} is not configured.")
        return
    live_paths = LivePaths(project_root=root, account_id=account_id)
    picker_paths = PickerPaths(project_root=root, account_id=account_id)

    refresh = _tab_chrome(
        st,
        "IBKR paper / live · account → budget → positions → safety",
        refresh_key=f"remote_live_refresh_{account_id or 'legacy'}",
    )
    status = load_live_status(live_paths.state_dir, project_root=root)
    if account_id is not None:
        account = configured_accounts[account_id]
        st.subheader("Stock list")
        with st.expander(
            f"{display_account_name(account.alias, account.account_id)} · "
            f"{account.stock_source.title()} source",
            expanded=False,
        ):
            _render_manual_source_controls(st, root, account)
    # Always overlay IBKR marks so portfolio currency comes from the broker
    # (CAD on Canada paper), not a stale file default of USD.
    status = _try_ibkr_marks(status, account_id)
    if not refresh and status.get("marks_source") == "files":
        pass  # gateway down — fall back to last saved state
    picker = load_picker_status(picker_paths.state_dir)

    allocation = status.get("allocation")
    target_set = status.get("allocation_target_set")
    target_error = status.get("allocation_target_error")
    if target_error:
        st.warning(f"Allocation target generation is waiting for a complete fresh price snapshot: {target_error}")
    if isinstance(target_set, dict):
        with st.expander("Fixed allocation targets", expanded=False):
            st.caption(
                "These whole-share targets are the authoritative allocation contract. "
                "They were calculated once from the recorded price snapshot; later price "
                "movement does not retarget shares."
            )
            m1, m2, m3 = st.columns(3)
            m1.metric("Budget", f"${float(target_set.get('budget_usd') or 0):,.2f}")
            m2.metric("Estimated cost at creation", f"${float(target_set.get('estimated_cost_usd') or 0):,.2f}")
            m3.metric("Unallocated estimate", f"${float(target_set.get('estimated_unallocated_usd') or 0):,.2f}")
            st.caption(
                f"Created {_fmt_eastern_exact(target_set.get('created_at_utc'))} · source {target_set.get('source') or '—'} · "
                f"target set {str(target_set.get('target_set_id') or '—')[:12]}"
            )
            price_snapshot = target_set.get("price_snapshot")
            if isinstance(price_snapshot, dict):
                delay_class = str(price_snapshot.get("data_delay_class") or "unknown").replace("_", " ")
                st.caption(
                    "Decision price snapshot: "
                    f"{price_snapshot.get('source') or 'unknown'} - "
                    f"bar {_fmt_eastern_exact(price_snapshot.get('common_bar_start_at'))} - "
                    f"captured {_fmt_eastern_exact(price_snapshot.get('captured_at_utc'))} - "
                    f"{delay_class} - confirmation {price_snapshot.get('confirmation_method') or '-'}"
                )
            target_rows = []
            symbol_meta = target_set.get("symbols") or {}
            for symbol in target_set.get("active_symbols") or []:
                meta = symbol_meta.get(symbol) if isinstance(symbol_meta, dict) else {}
                if not isinstance(meta, dict):
                    meta = {}
                target_rows.append(
                    {
                        "Symbol": symbol,
                        "Target shares": (target_set.get("target_shares") or {}).get(symbol, 0),
                        "Reference price": meta.get("reference_price"),
                        "Estimated cost": meta.get("estimated_cost_usd"),
                        "Price source": meta.get("price_source") or "—",
                        "Price bar (Eastern)": _fmt_eastern_exact(meta.get("price_bar_timestamp")),
                    }
                )
            if target_rows:
                _show_table(st, target_rows, "No target rows.")
            drift = target_set.get("latest_budget_drift")
            if isinstance(drift, dict):
                diff = float(drift.get("difference_usd") or 0.0)
                drift_status = str(target_set.get("drift_status") or "within_budget")
                st.caption(
                    f"Current estimated full-target cost: ${float(drift.get('estimated_cost_usd') or 0):,.2f} "
                    f"({diff:+,.2f} vs budget) · status: {drift_status.replace('_', ' ')}"
                )
                if drift_status == "over_budget_pending_review":
                    st.warning(
                        "The fixed targets now exceed the hard budget at current prices. "
                        "Allocation buys are blocked until prices fall or you explicitly approve "
                        "the current estimated cost."
                    )
                    approve_key = f"approve_target_drift_{account_id or 'legacy'}"
                    acknowledged = st.checkbox(
                        "I understand this may exceed the entered budget and approve the current estimate.",
                        key=approve_key,
                    )
                    if st.button(
                        "Approve current target cost",
                        key=f"approve_target_drift_button_{account_id or 'legacy'}",
                        disabled=not acknowledged,
                    ):
                        try:
                            approve_allocation_target_drift(live_paths)
                            st.success("Current target cost approved.")
                            st.rerun()
                        except Exception as exc:  # noqa: BLE001
                            st.error(str(exc))

    if isinstance(allocation, dict):
        with st.expander("Base shares and extra-share pool", expanded=False):
            st.write(
                "Extra-share pool inside bot budget: "
                f"${float(allocation.get('extra_cash_pool_usd', 0)):,.2f} USD"
            )
            st.caption(
                "This uses the bot budget currently in effect and updates when a "
                "scheduled allocation is applied. It is what remains after reserving "
                "for all base shares and fees. The bot can use it for extra shares only "
                "after every active stock reaches its base-share target; it does not "
                "include account cash outside the bot budget."
            )
            sleeve_rows = allocation.get("sleeves") or {}
            for symbol in allocation.get("priority") or sorted(sleeve_rows):
                sleeve = sleeve_rows.get(symbol) or {}
                st.write(
                    f"{symbol}: {int(sleeve.get('base_shares', 0))} base shares, "
                    f"{int(sleeve.get('extra_shares', 0))} extra shares, "
                    f"${float(sleeve.get('reserved_cash', 0)):,.2f} reserved"
                )

    st.subheader("Health")
    strip = build_health_strip(
        live_status=status,
        gateway_health_log=_gateway_health_log(),
    )
    render_health_strip(
        st,
        strip,
        marks_source=status.get("marks_source"),
    )
    position_drift = status.get("position_drift")
    if isinstance(position_drift, list) and position_drift:
        st.error(
            "Trading is paused because the IBKR share count changed without a matching bot fill. "
            "Review this difference before acknowledging the risk alert and resuming."
        )
        drift_rows = []
        for row in position_drift:
            if not isinstance(row, dict):
                continue
            drift_rows.append({
                "Symbol": row.get("symbol"),
                "Saved shares": f"{float(row.get('saved_shares', 0)):,.6f}",
                "IBKR reported": f"{float(row.get('broker_shares', 0)):,.6f}",
                "Bot fills": f"{float(row.get('recorded_fill_change', 0)):+,.6f}",
                "Expected": f"{float(row.get('expected_shares', 0)):,.6f}",
                "Difference": f"{float(row.get('unexplained_change', 0)):+,.6f}",
            })
        if drift_rows:
            _show_html_table(st, drift_rows)

    use_account = bool(status.get("use_account_cash", True))
    last_preview = status.get("last_cycle") or {}
    cycle_reasons: dict[str, str] = {}
    if isinstance(last_preview, dict):
        for d in last_preview.get("decisions") or []:
            if not isinstance(d, dict) or not d.get("symbol"):
                continue
            sym = str(d["symbol"]).upper()
            if d.get("signal_reason"):
                cycle_reasons[sym] = str(d["signal_reason"])
    acct_ccy = str(status.get("account_currency") or "CAD").upper()
    if acct_ccy in {"BASE", ""}:
        acct_ccy = "CAD"
    fx = status.get("usd_cad_rate")
    fx_rate = float(fx) if isinstance(fx, (int, float)) and float(fx) > 0 else None
    fx_map = status.get("fx_rates") if isinstance(status.get("fx_rates"), dict) else None
    market_open = (
        last_preview.get("rth_ok")
        if isinstance(last_preview, dict) and isinstance(last_preview.get("rth_ok"), bool)
        else None
    )
    money = live_money_snapshot(
        positions=status.get("positions") or [],
        total_cash=status.get("total_cash"),
        equity_path=live_paths.equity_path,
        account_nav_path=live_paths.account_nav_path,
        symbols=list(status.get("symbols") or []),
        picker_active=picker.get("active") or [],
        use_account_cash=use_account,
        broker_cash=status.get("cash_native") if isinstance(status.get("cash_native"), (int, float)) else None,
        broker_equity=status.get("broker_equity_native")
        if isinstance(status.get("broker_equity_native"), (int, float))
        else status.get("total_cash"),
        available_funds=status.get("available_funds_native")
        if isinstance(status.get("available_funds_native"), (int, float))
        else None,
        broker_stock_value=status.get("gross_position_value_native")
        if isinstance(status.get("gross_position_value_native"), (int, float))
        else None,
        broker_accrued_cash=status.get("accrued_cash_native")
        if isinstance(status.get("accrued_cash_native"), (int, float))
        else None,
        account_currency=str(status.get("account_currency") or "")
        if status.get("account_currency")
        else None,
        usd_cad_rate=float(status["usd_cad_rate"])
        if isinstance(status.get("usd_cad_rate"), (int, float))
        else None,
        fx_rates=status.get("fx_rates") if isinstance(status.get("fx_rates"), dict) else None,
        trading_budget_usd=float(status["trading_budget_usd"])
        if isinstance(status.get("trading_budget_usd"), (int, float))
        else None,
        cycle_reasons=cycle_reasons,
        orders_today_by_symbol=status.get("orders_today_by_symbol")
        if isinstance(status.get("orders_today_by_symbol"), dict)
        else None,
        allocation_target_usd=_allocation_target_usd(status, fx_map, acct_ccy),
        allocation_pending=bool(
            isinstance(status.get("capital_plan"), dict)
            and status["capital_plan"].get("status") in {"scheduled", "running", "partial", "deferred"}
        ),
        capital_gate_preview=status.get("capital_allocation_gate_preview")
        if isinstance(status.get("capital_allocation_gate_preview"), dict)
        else None,
        market_open=market_open,
        global_blocker=_positions_global_blocker(status),
    )
    acct_ccy = str(money.get("account_currency") or acct_ccy).upper()

    # --- Account (IBKR bank) ---
    head_l, head_r = st.columns([2, 1])
    with head_l:
        st.subheader("Account")
        st.caption("Full IBKR balances (can be larger than what the bot trades).")
    with head_r:
        display_ccy = _display_currency_toggle(
            st,
            account_currency=acct_ccy,
            usd_cad_rate=fx_rate,
            fx_rates=fx_map,
            key=f"live_display_currency_{account_id or 'legacy'}",
        )

    _render_money_hero(st, money, status, display_currency=display_ccy)
    _render_edge_strip(st, money.get("edge") or {}, money.get("bot_return_pct"))

    last = status.get("last_cycle") or {}
    decisions = last.get("decisions") if isinstance(last, dict) else None
    when = None
    if isinstance(last, dict):
        when = last.get("at_eastern") or (
            _fmt_eastern(str(last["at_utc"])) if last.get("at_utc") else None
        )

    # --- Bot wallet ---
    if use_account:
        st.divider()
        _render_trading_budget_section(
            st,
            money,
            live_paths,
            status=status,
            display_currency=display_ccy,
            account_currency=acct_ccy,
            usd_cad_rate=fx_rate,
            fx_rates=fx_map,
        )

    # --- Positions ---
    st.divider()
    if use_account:
        st.subheader("Positions")
        position_stamp = status.get("positions_synced_at_utc")
        age_minutes = status.get("positions_snapshot_age_minutes")
        if position_stamp and age_minutes is not None and age_minutes <= 15:
            st.caption(f"Broker position snapshot: {_fmt_eastern(str(position_stamp))}")
        elif position_stamp:
            st.warning(f"Broker position snapshot is stale ({age_minutes:.0f} minutes old; {_fmt_eastern(str(position_stamp))}).")
        else:
            st.warning("No broker position snapshot time is available; displayed shares may be stale.")
        cap = int(status.get("daily_order_cap") or 5)
        stock_ccy = "USD"
        if fx_rate is not None and display_ccy != stock_ccy:
            fx_note = (
                f"Marks shown in {display_ccy} "
                f"(stocks trade in {stock_ccy}; FX {fx_rate:.4f}). "
            )
        elif fx_rate is not None:
            fx_note = f"Amounts in {display_ccy}. "
        else:
            fx_note = f"Amounts in {stock_ccy}. "
        st.caption(
            fx_note
            + f"Orders today are capped at **{cap}/symbol** (Safety & limits). "
            "The shared counter includes ordinary strategy and capital-allocation/reduce orders "
            "that reach the broker. Signal buys use **buy pool**; allocation targets are fixed "
            "whole-share targets once generated."
        )
        if status.get("marks_source") == "ibkr":
            st.caption(
                "Price is the latest IBKR mark available to the dashboard. Trading gates use "
                "the worker's completed hourly closes from regular market hours, so the displayed price can "
                "differ from the price used for the latest decision."
            )
        else:
            st.caption(
                "Price is the last saved worker/file price because live IBKR marks are unavailable. "
                "Trading gates use completed hourly closes from regular market hours."
            )
        plan = status.get("capital_plan")
        if isinstance(plan, dict) and plan.get("status") in {"scheduled", "running", "partial", "deferred"}:
            st.caption(
                "Buy sizes below are estimates using the current bot budget. "
                "While an allocation is active, Next buy/sell uses the capital-plan gate; "
                "ordinary re-entry triggers are paused. Strategy low/high are the separate "
                "trailing-strategy memory. The allocation converts the budget once into fixed "
                "whole-share targets from a fresh market-hours price snapshot; later price moves "
                "do not retarget shares."
            )
        _show_table(
            st,
            _holdings_table(
                money.get("holdings") or [],
                live_book=True,
                use_account_cash=True,
                account_currency=acct_ccy,
                stock_currency=stock_ccy,
                display_currency=display_ccy,
                usd_cad_rate=fx_rate,
                fx_rates=fx_map,
            ),
            "No active sleeves in the book.",
            wrap_cols=("Status", "Next buy/sell"),
        )
        actions = last.get("actions") if isinstance(last, dict) else None
        action_txt = ", ".join(str(a) for a in actions) if actions else "no orders"
        if when:
            st.caption(f"Last worker run · {when} · {action_txt}")
        elif not decisions:
            st.caption("No cycle decisions recorded yet.")
        _render_performance_chart(
            st,
            live_paths.account_nav_path,
            native_currency=acct_ccy,
            display_currency=display_ccy,
            usd_cad_rate=fx_rate,
            fx_rates=fx_map,
        )
    else:
        st.subheader("Portfolio holdings")
        _show_table(
            st,
            _holdings_table(
                money.get("holdings") or [],
                live_book=True,
                use_account_cash=False,
            ),
            "No active sleeves in the book.",
        )
        st.subheader("Last cycle")
        if when:
            st.caption(f"Worker ran · {when}")
        if isinstance(decisions, list) and decisions:
            rows = []
            for d in decisions:
                if not isinstance(d, dict):
                    continue
                reason = d.get("signal_reason") or ""
                rows.append(
                    {
                        "Symbol": d.get("symbol") or "—",
                        "Signal": d.get("signal") or "—",
                        "Plan": d.get("plan") or "—",
                        "Action": d.get("action") or "—",
                        "Reason": reason or "—",
                    }
                )
            _show_table(st, rows, "No decisions this cycle.", wrap_cols=("Reason", "Plan"))
        else:
            st.caption("No cycle decisions recorded yet.")
        _render_performance_chart(st, live_paths.account_nav_path)

    # --- Safety (bottom) ---
    st.divider()
    _render_live_safety_controls(st, live_paths, status)


def render_picker_tab(st: Any, project_root: Path | None = None) -> None:
    root = project_root or ROOT
    from app.accounts import AccountRegistry

    accounts = AccountRegistry(root / "bot_accounts.json").load()
    account_ids = sorted(accounts)
    selected_account_id = None
    if account_ids:
        labels = {
            display_account_name(accounts[item].alias, item): item
            for item in account_ids
        }
        selected_label = st.selectbox("Picker account", list(labels), key="picker_control_account")
        selected_account_id = labels[selected_label]
    picker_paths = PickerPaths(project_root=root, account_id=selected_account_id)
    if _tab_chrome(
        st,
        "Automatic picker · six-month results, fees, and whole-share budgets",
        refresh_key="remote_picker_refresh",
    ):
        st.rerun()

    status = load_picker_status(picker_paths.state_dir)
    latest = status.get("latest_run") or {}
    pending_rows = list(status.get("pending_rows") or [])
    apply_label = _fmt_eastern(status.get("pending_apply_after"))

    st.subheader("Schedule")
    next_rank_label = _fmt_eastern(status.get("next_rank_at_utc"))
    st.info(
        f"**Next weekly research start:** {next_rank_label}  \n"
        "The service checks every 15 minutes, retries existing-account work through "
        "Monday 9:00 AM Eastern, and keeps retrying inactive new accounts until ready."
    )

    st.subheader("Queued for Monday")
    if status.get("pending_present") and pending_rows:
        st.success(f"Applies **{apply_label}** · first live-worker cycle after the open")
        _show_table(st, _picker_sleeve_table(pending_rows), "(none)")
        st.caption(
            "Strategy profit = after-fee return on the score window. "
            "Beat B&H = how much better than buy-and-hold. "
            "No action needed unless you want to cancel before apply."
        )
    elif status.get("pending_present"):
        syms = status.get("pending_symbols") or []
        st.success(f"Applies **{apply_label}**")
        st.write(", ".join(syms) if syms else "(empty — all cash)")
    else:
        st.info("Nothing queued. Weekend ranking will write pending when it next runs.")

    st.subheader("Live sleeves now")
    active = status.get("active") or []
    if active:
        st.caption(
            f"Run `{status.get('active_run_id')}` · applied "
            f"{_fmt_eastern(status.get('active_applied_at'))}"
        )
        _show_table(
            st,
            [
                {
                    "Symbol": a.get("symbol") or "—",
                    "Buy trigger": f"+{_fmt_trigger_pct(a.get('buy_rise'))} off trough"
                    if a.get("buy_rise") is not None
                    else "—",
                    "Sell trigger": f"−{_fmt_trigger_pct(a.get('sell_drop'))} off peak"
                    if a.get("sell_drop") is not None
                    else "—",
                    "Status": (
                        "Exit only"
                        if a.get("exit_only")
                        else ("Entry bounce pending" if a.get("entry_pending") else "Active")
                    ),
                }
                for a in active
            ],
            "No active sleeves.",
        )
    else:
        st.info("No active sleeves yet — waiting for the first Monday apply.")

    last_status = status.get("last_rank_status") if isinstance(status.get("last_rank_status"), dict) else None
    if last_status:
        st.subheader("Last timer outcome")
        st.caption(
            f"`{last_status.get('status')}` · "
            f"{_fmt_eastern(last_status.get('at_utc'))} · "
            f"{last_status.get('reason') or last_status.get('run_id') or '—'}"
        )
        if last_status.get("status") == "not_due":
            st.info("No research was due for this account on this timer check.")

    st.subheader("Last ranking run")
    if latest:
        mode = "dry run" if latest.get("dry_run") else "live write"
        outcome = "aborted" if latest.get("aborted") else "ok"
        st.write(f"**{latest.get('run_id')}** · {mode} · {outcome}")
        latest_syms = [str(s) for s in (latest.get("selected") or [])]
        pending_syms = [str(r.get("symbol")) for r in pending_rows if r.get("symbol")]
        if latest_syms and latest_syms != pending_syms:
            rows = latest.get("selected_rows") or [{"symbol": s} for s in latest_syms]
            _show_table(st, _picker_sleeve_table(rows), "(none)")
        elif latest_syms:
            st.caption("Same sleeve list as queued above.")
        else:
            st.caption("No symbols selected in that run.")
    else:
        st.caption("No ranking reports on disk yet.")


def render_decision_history_tab(st: Any, project_root: Path | None = None) -> None:
    """Show the account event records in a searchable, plain table."""
    from datetime import timedelta
    from app.audit import load_decision_history
    from app.accounts import AccountRegistry

    root = project_root or ROOT
    st.subheader("Decision History")
    st.caption(
        "A record of meaningful bot actions, including orders and fills. "
        "Repeated unchanged status rows are grouped; Time is the latest occurrence."
    )
    accounts = AccountRegistry(Path(root) / "bot_accounts.json").load()
    account_labels = {
        display_account_name(record.alias, account_id): account_id
        for account_id, record in accounts.items()
    }
    account_options = ["All accounts", *account_labels]
    selected_account = st.selectbox("Account", account_options, key="history_account")
    account_id = account_labels.get(selected_account)
    left, right = st.columns(2)
    with left:
        today = datetime.now(_ET).date()
        try:
            default_start = today.replace(year=today.year - 2)
        except ValueError:  # Feb 29 two years earlier -> Feb 28
            default_start = today.replace(year=today.year - 2, day=28)
        start = st.date_input("From", value=default_start, key="history_start_2y")
    with right:
        end = st.date_input("To", value=datetime.now(_ET).date(), key="history_end")
    symbol_filter = st.text_input("Stock (optional)", key="history_symbol").strip().upper()
    rows = load_decision_history(root, account_id=account_id, start_date=start, end_date=end,
                                 symbol=symbol_filter or None)
    types = sorted({row["_event"] for row in rows})
    sources = sorted({str(row["Source"]) for row in rows if row["Source"] != "Unknown"})
    c1, c2 = st.columns(2)
    with c1:
        selected_type = st.selectbox("Decision type", ["All", *types], key="history_type")
    with c2:
        selected_source = st.selectbox("Stock source", ["All", *sources], key="history_source")
    if selected_type != "All":
        rows = [row for row in rows if row["_event"] == selected_type]
    if selected_source != "All":
        rows = [row for row in rows if row["Source"] == selected_source]
    display = [{key: value for key, value in row.items() if not key.startswith("_")} for row in rows]
    _show_table(st, display, "No bot actions found for these filters.")
