from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable

from app.audit.log import AuditLog
from app.broker.base import BrokerClient
from app.live.idempotency import IdempotencyStore, intent_key
from app.live.modes import TradingMode
from app.live.planner import OrderIntent
from app.live.queue import PendingIntent, PendingIntentStore
from app.live.sizing import sell_share_quantity


@dataclass
class ExecuteResult:
    status: str
    order_id: str | None = None
    filled_qty: float = 0.0
    avg_price: float = 0.0
    commission: float | None = None
    filled_at: str | None = None


def execute_intent(
    intent: OrderIntent,
    broker: BrokerClient,
    idempotency: IdempotencyStore,
    audit: AuditLog,
    mode: TradingMode,
    rth_ok: bool,
    queue: PendingIntentStore,
) -> ExecuteResult:
    key = intent_key(intent.symbol, intent.bar_ts, intent.side)
    if idempotency.already_done(key):
        audit.append("skipped", {"key": key}, actor="worker", cause="strategy_skipped")
        return ExecuteResult("skipped")
    if not rth_ok:
        enqueued = queue.enqueue(
            PendingIntent(
                symbol=intent.symbol,
                side=intent.side,
                bar_ts=intent.bar_ts,
                created_at=intent.bar_ts,
                reason=intent.reason,
                quantity=float(intent.quantity),
                estimated_fees=float(intent.estimated_fees),
                expected_price=intent.expected_price, source=intent.source, sleeve=intent.sleeve,
                buy_setting=intent.buy_setting, sell_setting=intent.sell_setting,
                limit_price=intent.limit_price,
                sizing_budget_usd=intent.sizing_budget_usd,
                sizing_context=intent.sizing_context,
                price_source=intent.price_source,
                price_bar_start=intent.price_bar_start,
                price_bar_end=intent.price_bar_end,
                price_captured_at=intent.price_captured_at,
                price_age_after_end_seconds=intent.price_age_after_end_seconds,
                price_confirmation=intent.price_confirmation,
                price_data_delay_class=intent.price_data_delay_class,
                decision_price=intent.decision_price,
                decision_price_source=intent.decision_price_source,
                decision_price_bar_ts=intent.decision_price_bar_ts,
                decision_price_bar_end=intent.decision_price_bar_end,
                decision_price_captured_at=intent.decision_price_captured_at,
                decision_price_age_after_end_seconds=intent.decision_price_age_after_end_seconds,
                decision_price_confirmation=intent.decision_price_confirmation,
                decision_price_data_delay_class=intent.decision_price_data_delay_class,
                signal_reason=intent.signal_reason,
            )
        )
        # Dedupe: do not spam audit every 5m for the same parked intent.
        if enqueued:
            audit.append(
                "queued",
                {
                    "symbol": intent.symbol,
                    "side": intent.side,
                    "bar_ts": intent.bar_ts,
                    "quantity": float(intent.quantity),
                    "price_source": intent.price_source,
                    "price_bar_start": intent.price_bar_start,
                    "price_bar_end": intent.price_bar_end,
                    "price_age_after_end_seconds": intent.price_age_after_end_seconds,
                    "price_data_delay_class": intent.price_data_delay_class,
                    "decision_price": intent.decision_price,
                    "decision_price_source": intent.decision_price_source,
                    "decision_price_bar_ts": intent.decision_price_bar_ts,
                    "decision_price_data_delay_class": intent.decision_price_data_delay_class,
                },
                actor="worker",
                cause="outside_rth_queue",
            )
        return ExecuteResult("queued")
    if mode in (TradingMode.sim, TradingMode.live_dry_run):
        audit.append(
            "dry_run",
            {"symbol": intent.symbol, "side": intent.side, "quantity": intent.quantity},
            actor="worker",
            cause="strategy_execution",
        )
        idempotency.mark_done(key, {"status": "dry_run"})
        return ExecuteResult("dry_run")
    if mode not in (TradingMode.broker_paper, TradingMode.live):
        return ExecuteResult("skipped")

    # Last-second never-short: re-read broker longs before any SELL hits the wire.
    live_intent = intent
    if intent.side == "SELL":
        live_long = max(0.0, float(broker.get_positions().get(intent.symbol, 0.0)))
        allow_frac = abs(float(intent.quantity) - round(float(intent.quantity))) > 1e-9
        capped = sell_share_quantity(live_long, allow_fractional=allow_frac)
        if capped <= 0:
            audit.append(
                "skipped",
                {"key": key, "reason": "would short", "broker_long": live_long},
                actor="worker",
                cause="strategy_skipped",
            )
            return ExecuteResult("skipped")
        if capped + 1e-9 < float(intent.quantity):
            live_intent = replace(intent, quantity=capped)
            audit.append(
                "sell_capped",
                {
                    "symbol": intent.symbol,
                    "requested": intent.quantity,
                    "capped": capped,
                    "broker_long": live_long,
                },
                actor="worker",
                cause="strategy_execution",
            )

    result = broker.place_market_order(live_intent.symbol, live_intent.side, live_intent.quantity)
    common = {
        "order_id": result.order_id, "status": result.status,
        "symbol": live_intent.symbol, "side": live_intent.side,
        "quantity": float(live_intent.quantity), "expected_price": live_intent.expected_price,
        "reason": live_intent.reason,
        "source": live_intent.source,
        "sleeve": live_intent.sleeve,
        "buy_setting": live_intent.buy_setting,
        "sell_setting": live_intent.sell_setting,
        "cancellation_reason": getattr(result, "cancellation_reason", None),
        "sizing_budget_usd": getattr(live_intent, "sizing_budget_usd", None),
        "sizing_context": getattr(live_intent, "sizing_context", None),
        "price_source": getattr(live_intent, "price_source", None),
        "price_bar_ts": getattr(live_intent, "price_bar_start", None) or live_intent.bar_ts,
        "price_bar_end": getattr(live_intent, "price_bar_end", None),
        "price_captured_at": getattr(live_intent, "price_captured_at", None),
        "price_age_after_end_seconds": getattr(live_intent, "price_age_after_end_seconds", None),
        "price_confirmation": getattr(live_intent, "price_confirmation", None),
        "price_data_delay_class": getattr(live_intent, "price_data_delay_class", None),
        "decision_price": getattr(live_intent, "decision_price", None),
        "decision_price_source": getattr(live_intent, "decision_price_source", None),
        "decision_price_bar_ts": getattr(live_intent, "decision_price_bar_ts", None),
        "decision_price_bar_end": getattr(live_intent, "decision_price_bar_end", None),
        "decision_price_captured_at": getattr(live_intent, "decision_price_captured_at", None),
        "decision_price_age_after_end_seconds": getattr(live_intent, "decision_price_age_after_end_seconds", None),
        "decision_price_confirmation": getattr(live_intent, "decision_price_confirmation", None),
        "decision_price_data_delay_class": getattr(live_intent, "decision_price_data_delay_class", None),
        "signal_reason": getattr(live_intent, "signal_reason", None),
    }
    audit.append("order_submitted", common, actor="worker", cause="strategy_execution")
    if result.status == "partial":
        audit.append(
            "partial",
            {**common, "filled_qty": result.filled_qty, "avg_price": result.avg_price,
             "remaining_qty": result.remaining_qty, "commission": result.commission,
             "commission_currency": result.commission_currency,
             "filled_at": getattr(result, "filled_at", None),
             "estimated_fees": float(live_intent.estimated_fees)},
            actor="worker",
            cause="strategy_execution",
        )
        if result.remaining_qty > 0:
            broker.cancel_order(result.order_id)
            audit.append(
                "cancel",
                {**common, "order_id": result.order_id},
                actor="worker",
                cause="strategy_execution",
            )
    elif result.status == "filled":
        audit.append(
            "fill",
            {
                **common, "filled_qty": result.filled_qty, "avg_price": result.avg_price,
                "commission": result.commission, "commission_currency": result.commission_currency,
                "filled_at": getattr(result, "filled_at", None),
                "estimated_fees": float(live_intent.estimated_fees),
            },
            actor="worker",
            cause="strategy_execution",
        )
    elif result.status == "cancelled":
        audit.append("cancel", common, actor="worker", cause="strategy_execution")
    elif result.status == "rejected":
        audit.append(
            "order_failed",
            {
                "order_id": result.order_id,
                "status": result.status,
                "symbol": live_intent.symbol,
                "side": live_intent.side,
                "expected_price": live_intent.expected_price,
                "source": live_intent.source,
                "sleeve": live_intent.sleeve,
                "reason": live_intent.reason,
            },
            actor="worker",
            cause="strategy_execution_failed",
        )
    # Only pin the bar once shares actually moved (or dry-run). Marking
    # ``submitted``/``cancelled`` blocked same-bar retries while NCLH stayed long.
    if result.status in {"filled", "partial", "dry_run"}:
        idempotency.mark_done(key, {"order_id": result.order_id, "status": result.status})
    return ExecuteResult(result.status, result.order_id, float(result.filled_qty),
                         float(result.avg_price), result.commission,
                         filled_at=getattr(result, "filled_at", None))


def flush_pending_queue(
    queue: PendingIntentStore,
    *,
    broker: BrokerClient,
    idempotency: IdempotencyStore,
    audit: AuditLog,
    mode: TradingMode,
    allow_side: Callable[[PendingIntent], str | None] | None = None,
) -> list[dict]:
    """Execute parked intents now that US RTH is open.

    ``allow_side(intent)`` returns None to proceed, or a skip reason string
    (e.g. ``exit_only``, ``entry_history_pending``, ``zero_qty``). Soft-rotate / bounce gates
    belong to the caller. Queue is cleared up front so a failed place cannot
    re-enqueue the same rows in a weird loop.
    """
    pending = queue.list_pending()
    if not pending:
        return []
    queue.clear()
    results: list[dict] = []
    for row in pending:
        reason = allow_side(row) if allow_side is not None else None
        if reason:
            audit.append(
                "queue_dropped",
                {"symbol": row.symbol, "side": row.side, "bar_ts": row.bar_ts, "reason": reason},
                actor="worker",
                cause="queue_drop",
            )
            results.append({"symbol": row.symbol, "side": row.side, "status": "dropped", "reason": reason})
            continue
        qty = float(row.quantity or 0.0)
        if qty <= 0:
            audit.append(
                "queue_dropped",
                {"symbol": row.symbol, "side": row.side, "bar_ts": row.bar_ts, "reason": "zero_qty"},
                actor="worker",
                cause="queue_drop",
            )
            results.append({"symbol": row.symbol, "side": row.side, "status": "dropped", "reason": "zero_qty"})
            continue
        intent = OrderIntent(
            symbol=row.symbol,
            side=row.side,
            quantity=qty,
            estimated_fees=float(row.estimated_fees or 0.0),
            bar_ts=row.bar_ts,
            reason=row.reason or "queued",
            limit_price=row.limit_price,
            expected_price=row.expected_price, source=row.source, sleeve=row.sleeve,
            buy_setting=row.buy_setting, sell_setting=row.sell_setting,
            sizing_budget_usd=row.sizing_budget_usd,
            sizing_context=row.sizing_context,
            price_source=row.price_source,
            price_bar_start=row.price_bar_start,
            price_bar_end=row.price_bar_end,
            price_captured_at=row.price_captured_at,
            price_age_after_end_seconds=row.price_age_after_end_seconds,
            price_confirmation=row.price_confirmation,
            price_data_delay_class=row.price_data_delay_class,
            decision_price=row.decision_price,
            decision_price_source=row.decision_price_source,
            decision_price_bar_ts=row.decision_price_bar_ts,
            decision_price_bar_end=row.decision_price_bar_end,
            decision_price_captured_at=row.decision_price_captured_at,
            decision_price_age_after_end_seconds=row.decision_price_age_after_end_seconds,
            decision_price_confirmation=row.decision_price_confirmation,
            decision_price_data_delay_class=row.decision_price_data_delay_class,
            signal_reason=row.signal_reason,
        )
        result = execute_intent(intent, broker, idempotency, audit, mode, True, queue)
        results.append(
            {
                "symbol": row.symbol,
                "side": row.side,
                "status": result.status,
                "order_id": result.order_id,
            }
        )
    return results
