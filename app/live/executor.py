from __future__ import annotations

from dataclasses import dataclass, replace

from app.audit.log import AuditLog
from app.broker.base import BrokerClient
from app.live.idempotency import IdempotencyStore, intent_key
from app.live.modes import TradingMode
from app.live.order_protection import submit_order_with_cost_protection
from app.live.order_time import broker_requires_order_time_recheck, order_session_open_now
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
    effective_rth_ok = bool(rth_ok)
    if effective_rth_ok and broker_requires_order_time_recheck(broker):
        # A worker cycle can start shortly before an early/full close and reach
        # this point after the bell. Re-check the wall clock at the last
        # order-capable point rather than trusting the cycle-start flag.
        effective_rth_ok = order_session_open_now()
    if not effective_rth_ok:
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

    result = submit_order_with_cost_protection(
        broker,
        live_intent.symbol,
        live_intent.side,
        live_intent.quantity,
        limit_price=live_intent.limit_price,
    )
    common = {
        "order_id": result.order_id, "status": result.status,
        "symbol": live_intent.symbol, "side": live_intent.side,
        "quantity": float(live_intent.quantity), "expected_price": live_intent.expected_price,
        "limit_price": getattr(live_intent, "limit_price", None),
        "order_type": "limit" if live_intent.side == "BUY" else "market",
        "approved_cost_cap_usd": (getattr(live_intent, "sizing_context", None) or {}).get("approved_cost_cap_usd"),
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


def expire_pending_queue(queue: PendingIntentStore, *, audit: AuditLog) -> list[dict]:
    """Expire parked outside-RTH intents without executing them.

    Parked intents capture stale quantities, prices, target membership, and
    account state. The worker must recalculate decisions fresh inside RTH
    instead of submitting these rows through a shortened execution path.
    """
    pending = queue.list_pending()
    if not pending:
        return []
    results: list[dict] = []
    for row in pending:
        audit.append(
            "queue_dropped",
            {
                "symbol": row.symbol,
                "side": row.side,
                "bar_ts": row.bar_ts,
                "created_at": row.created_at,
                "quantity": float(row.quantity or 0.0),
                "reason": "stale_outside_rth_intent",
                "original_reason": row.reason,
                "expected_price": row.expected_price,
                "estimated_fees": row.estimated_fees,
                "source": row.source,
                "sleeve": row.sleeve,
                "sizing_budget_usd": row.sizing_budget_usd,
                "sizing_context": row.sizing_context,
                "price_source": row.price_source,
                "price_bar_start": row.price_bar_start,
                "price_bar_end": row.price_bar_end,
                "price_captured_at": row.price_captured_at,
                "price_age_after_end_seconds": row.price_age_after_end_seconds,
                "price_confirmation": row.price_confirmation,
                "price_data_delay_class": row.price_data_delay_class,
                "decision_price": row.decision_price,
                "decision_price_source": row.decision_price_source,
                "decision_price_bar_ts": row.decision_price_bar_ts,
                "decision_price_bar_end": row.decision_price_bar_end,
                "decision_price_captured_at": row.decision_price_captured_at,
                "decision_price_age_after_end_seconds": row.decision_price_age_after_end_seconds,
                "decision_price_confirmation": row.decision_price_confirmation,
                "decision_price_data_delay_class": row.decision_price_data_delay_class,
                "signal_reason": row.signal_reason,
            },
            actor="worker",
            cause="stale_outside_rth_queue",
        )
        results.append(
            {
                "symbol": row.symbol,
                "side": row.side,
                "status": "expired",
                "reason": "stale_outside_rth_intent",
            }
        )
    queue.clear()
    return results
