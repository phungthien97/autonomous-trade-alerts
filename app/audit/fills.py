"""Consistent audit rows for broker orders placed outside the signal worker."""

from __future__ import annotations

from app.audit.log import AuditLog


def record_broker_order(
    audit: AuditLog,
    result,
    *,
    symbol: str,
    side: str,
    quantity: float,
    expected_price: float | None,
    reason: str,
    source: str | None = None,
    sleeve: str | None = None,
    estimated_fees: float | None = None,
    price_metadata: dict | None = None,
    limit_price: float | None = None,
    approved_cost_cap_usd: float | None = None,
    actor: str | None = None,
    cause: str | None = None,
    initiated_by: str | None = None,
) -> None:
    if source is None:
        account_id = audit._account_id()
        try:
            root = audit.path.parents[4]
            from app.accounts import AccountRegistry
            account = AccountRegistry(root / "bot_accounts.json").load().get(account_id)
            if account is not None:
                source = "Manual" if account.stock_source == "manual" else "Automatic"
        except (IndexError, OSError, ValueError):
            pass
    common = {
        "order_id": getattr(result, "order_id", None),
        "status": getattr(result, "status", "unknown"),
        "symbol": symbol,
        "side": side,
        "quantity": float(quantity),
        "expected_price": expected_price,
        "source": source,
        "sleeve": sleeve,
        "reason": reason,
        "estimated_fees": estimated_fees,
        "cancellation_reason": getattr(result, "cancellation_reason", None),
        "limit_price": limit_price,
        "approved_cost_cap_usd": approved_cost_cap_usd,
        "order_type": "limit" if limit_price is not None else "market",
    }
    meta = dict(price_metadata or {})
    if meta:
        common.update({
            "price_source": meta.get("price_source"),
            "price_bar_ts": meta.get("bar_start_at"),
            "price_bar_end": meta.get("bar_end_at"),
            "price_captured_at": meta.get("captured_at_utc"),
            "price_age_after_end_seconds": meta.get("age_after_bar_end_seconds"),
            "price_confirmation": meta.get("confirmation_method"),
            "price_data_delay_class": meta.get("data_delay_class"),
        })
    audit.append("order_submitted", common, actor=actor, cause=cause, initiated_by=initiated_by)
    status = str(getattr(result, "status", "unknown"))
    if status in {"filled", "partial"}:
        audit.append("partial" if status == "partial" else "fill", {
            **common,
            "filled_qty": float(getattr(result, "filled_qty", 0.0)),
            "avg_price": float(getattr(result, "avg_price", 0.0)),
            "remaining_qty": float(getattr(result, "remaining_qty", 0.0)),
            "filled_at": getattr(result, "filled_at", None),
            "commission": getattr(result, "commission", None),
            "commission_currency": getattr(result, "commission_currency", None),
        }, actor=actor, cause=cause, initiated_by=initiated_by)
    elif status == "cancelled":
        audit.append("cancel", common, actor=actor, cause=cause, initiated_by=initiated_by)
    elif status == "rejected":
        audit.append("order_failed", common, actor=actor, cause=cause, initiated_by=initiated_by)
