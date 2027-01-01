"""Human-readable summaries for capital-plan audit events."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

CAPITAL_PLAN_AUDIT_HEARTBEAT_SECONDS = 2 * 60 * 60


_WAITING_LABELS = {
    "bounce_gate": "waiting for a top-up price bounce",
    "entry_bounce_waiting": "waiting for a first-entry price bounce",
    "entry_history_pending": "waiting for enough hourly price history",
    "cash_clamp": "waiting for enough available cash",
    "hard_budget_drift": "waiting for hard-budget review",
    "target_price_pending": "waiting for allocation target prices",
    "target_generation_pending": "waiting to generate allocation targets",
}
_ZERO_QUANTITY = "zero_quantity"


def _dict_rows(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [row for row in value if isinstance(row, dict)]


def _clean_symbols(values: list[Any]) -> list[str]:
    out: list[str] = []
    for value in values:
        symbol = str(value or "").upper()
        if symbol and symbol not in out:
            out.append(symbol)
    return out


def _reason_label(reason: Any) -> str:
    key = str(reason or "unknown")
    return _WAITING_LABELS.get(key, key.replace("_", " "))


def _grouped_detail(rows: list[dict[str, Any]]) -> str:
    grouped: dict[str, list[str]] = {}
    for row in rows:
        symbol = str(row.get("symbol") or "").upper()
        if not symbol:
            continue
        label = _reason_label(row.get("reason"))
        grouped.setdefault(label, [])
        if symbol not in grouped[label]:
            grouped[label].append(symbol)
    return "; ".join(f"{label}: {', '.join(symbols)}" for label, symbols in grouped.items())


def _quantity_text(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value or "?")
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return f"{number:.4f}".rstrip("0").rstrip(".")


def _order_summary(orders: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for row in orders[:8]:
        symbol = str(row.get("symbol") or "").upper()
        if not symbol:
            continue
        side = str(row.get("side") or "ORDER").upper()
        parts.append(f"{side} {symbol} x{_quantity_text(row.get('shares'))}")
    if len(orders) > 8:
        parts.append(f"+{len(orders) - 8} more")
    return "; ".join(parts)


def _budget_text(value: Any) -> str:
    try:
        return f" Budget: ${float(value):,.2f} USD."
    except (TypeError, ValueError):
        return ""


def capital_plan_summary(result: dict[str, Any] | None) -> dict[str, Any]:
    """Return concise, display-ready facts about one allocation attempt.

    The result dictionaries come from ``execute_scheduled_allocation``.  Older
    audit events only contain status/budget/error, so the text deliberately
    says when per-symbol detail was not recorded instead of inventing it.
    """
    result = result or {}
    status = str(result.get("status") or "unknown")
    error = str(result.get("error") or "").strip()
    orders = _dict_rows(result.get("orders"))
    skipped = _dict_rows(result.get("skipped"))
    waiting_rows = [
        row for row in skipped
        if str(row.get("reason") or "") in _WAITING_LABELS
    ]
    blocking_rows = [
        row for row in skipped
        if str(row.get("reason") or "") not in set(_WAITING_LABELS) | {_ZERO_QUANTITY}
    ]
    explicit_symbols = result.get("symbols") if isinstance(result.get("symbols"), list) else []
    symbols = _clean_symbols(
        list(explicit_symbols)
        + [row.get("symbol") for row in orders]
        + [row.get("symbol") for row in skipped]
    )
    waiting_detail = _grouped_detail(waiting_rows) or str(result.get("waiting_detail") or "")
    blocking_detail = _grouped_detail(blocking_rows) or str(result.get("blocking_detail") or "")
    order_summary = _order_summary(orders) or str(result.get("order_summary") or "")
    try:
        order_count = len(orders) or int(result.get("order_count") or 0)
    except (TypeError, ValueError):
        order_count = len(orders)

    recovery = result.get("recovery") if isinstance(result.get("recovery"), dict) else {}
    if error == "capital_plan_execution_interrupted":
        classification = str(recovery.get("classification") or "unknown")
        detail = str(recovery.get("detail") or "Broker outcome is unknown.")
        base = f"Capital allocation was interrupted and requires operator review ({classification}): {detail}"
    elif error:
        base = f"Capital allocation needs review: {error}"
    elif status == "partial":
        parts: list[str] = []
        if order_count:
            detail = f" ({order_summary})" if order_summary else ""
            parts.append(f"submitted {order_count} allocation order(s) this cycle{detail}")
        if waiting_detail:
            parts.append(waiting_detail)
        if blocking_detail:
            parts.append(f"needs review: {blocking_detail}")
        if not parts:
            parts.append("no per-symbol detail was recorded for this audit row")
        base = "Capital allocation is still in progress; " + "; ".join(parts)
    elif status == "completed":
        if order_count:
            detail = f" ({order_summary})" if order_summary else ""
            base = f"Capital allocation completed after submitting {order_count} order(s){detail}"
        else:
            base = "Capital allocation completed; no additional orders were needed"
    elif status == "deferred":
        if blocking_detail:
            base = f"Capital allocation needs review: {blocking_detail}"
        else:
            base = "Capital allocation was deferred, but no detailed reason was recorded"
    else:
        base = f"Capital allocation status is {status}"

    target_set = result.get("allocation_target_set") if isinstance(result.get("allocation_target_set"), dict) else {}
    target_bits = ", ".join(
        f"{symbol} {int(shares or 0)} sh"
        for symbol, shares in (target_set.get("target_shares") or {}).items()
    )
    target_text = f" Targets: {target_bits}." if target_bits else ""
    return {
        "status": status,
        "budget_usd": result.get("budget_usd"),
        "allocation_id": result.get("allocation_id"),
        "allocation_amount": result.get("allocation_amount"),
        "allocation_currency": result.get("allocation_currency"),
        "execution_cause": result.get("execution_cause"),
        "target_set_id": target_set.get("target_set_id"),
        "target_shares": target_set.get("target_shares"),
        "target_set_created_at_utc": target_set.get("created_at_utc"),
        "error": result.get("error"),
        "recovery": recovery or None,
        "source": "Capital Plan",
        "sleeve": "Portfolio",
        "symbols": symbols,
        "waiting_symbols": _clean_symbols([row.get("symbol") for row in waiting_rows]),
        "blocking_symbols": _clean_symbols([row.get("symbol") for row in blocking_rows]),
        "waiting_detail": waiting_detail,
        "blocking_detail": blocking_detail,
        "order_count": order_count,
        "order_summary": order_summary,
        "reason": base.rstrip(".") + "." + target_text + _budget_text(result.get("budget_usd")),
    }


def capital_plan_audit_signature(summary: dict[str, Any]) -> str:
    """Stable content signature used to suppress unchanged repeated audit rows."""
    encoded = json.dumps(summary or {}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def append_capital_plan_result_transition(
    audit,
    raw_state: dict[str, Any],
    summary: dict[str, Any],
    *,
    now: datetime | None = None,
    heartbeat_seconds: float = CAPITAL_PLAN_AUDIT_HEARTBEAT_SECONDS,
) -> bool:
    """Append a capital-plan row only for state transitions or periodic heartbeats.

    The previous signature is kept in live state rather than rewriting the
    append-only audit log. If state is lost, the worst case is one extra row;
    the audit itself is never mutated.
    """
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    else:
        moment = moment.astimezone(timezone.utc)
    signature = capital_plan_audit_signature(summary)
    prior = raw_state.get("capital_plan_audit") if isinstance(raw_state, dict) else None
    if not isinstance(prior, dict):
        prior = {}
    same_payload = str(prior.get("signature") or "") == signature
    elapsed: float | None = None
    try:
        prior_ts = datetime.fromisoformat(str(prior.get("ts", "")).replace("Z", "+00:00"))
        if prior_ts.tzinfo is None:
            prior_ts = prior_ts.replace(tzinfo=timezone.utc)
        elapsed = (moment - prior_ts.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError):
        elapsed = None

    if same_payload and elapsed is not None and elapsed < float(heartbeat_seconds):
        return False

    if same_payload:
        cause = "capital_plan_heartbeat"
    else:
        cause = str(summary.get("execution_cause") or "capital_plan_update")
    audit.append(
        "capital_plan_result",
        dict(summary),
        actor="worker",
        cause=cause,
        initiated_by="user",
    )
    raw_state["capital_plan_audit"] = {
        "signature": signature,
        "ts": moment.isoformat(),
        "cause": cause,
    }
    return True
