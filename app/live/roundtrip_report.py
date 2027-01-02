"""Reproducible flat-to-flat round-trip and cost-decomposition report.

The report consumes the account audit JSONL. It is intentionally independent
of live state so historical and archived baselines can be replayed exactly.
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from app.atomic import write_text_atomic
from app.live.session import trading_seconds_between

EPS = 1e-9
NY = ZoneInfo("America/New_York")

OPERATIONAL_REASON_PARTS = (
    "required sell",
    "allocation",
    "rebalance",
    "top-up",
    "topup",
    "extra-pool",
    "extra pool",
    "manual",
    "user requested",
    "hard rotate",
    "exit pending",
    "capital plan",
    "reduce",
    "flatten",
)


def parse_ts(value: object) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _float(value: object) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def load_audit_events(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not Path(path).exists():
        return rows
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


@dataclass
class Fill:
    ts: datetime
    event_type: str
    order_id: str
    symbol: str
    side: str
    quantity: float
    price: float
    expected_price: float | None
    decision_price: float | None
    commission: float | None
    estimated_fees: float | None
    reason: str
    source: str
    sleeve: str
    price_source: str | None
    decision_price_source: str | None
    price_data_delay_class: str | None
    decision_price_data_delay_class: str | None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def execution_provenance_complete(self) -> bool:
        return self.expected_price is not None and self.price_source not in (None, "")

    @property
    def decision_provenance_complete(self) -> bool:
        return self.decision_price is not None and self.decision_price_source not in (None, "")

    @property
    def provenance_complete(self) -> bool:
        return self.execution_provenance_complete and self.decision_provenance_complete


def fill_from_event(row: dict[str, Any]) -> Fill | None:
    if row.get("event_type") not in {"fill", "partial"}:
        return None
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    ts = parse_ts(row.get("ts")) or parse_ts(payload.get("filled_at"))
    qty = _float(payload.get("filled_qty", payload.get("quantity")))
    price = _float(payload.get("avg_price", payload.get("price")))
    side = str(payload.get("side") or "").upper()
    symbol = str(payload.get("symbol") or "").upper()
    if (
        ts is None
        or qty is None
        or qty <= 0
        or price is None
        or price <= 0
        or side not in {"BUY", "SELL"}
        or not symbol
    ):
        return None
    return Fill(
        ts=ts,
        event_type=str(row.get("event_type")),
        order_id=str(payload.get("order_id") or ""),
        symbol=symbol,
        side=side,
        quantity=qty,
        price=price,
        expected_price=_float(payload.get("expected_price")),
        decision_price=_float(payload.get("decision_price")),
        commission=_float(payload.get("commission")),
        estimated_fees=_float(payload.get("estimated_fees")),
        reason=str(payload.get("signal_reason") or payload.get("reason") or ""),
        source=str(payload.get("source") or ""),
        sleeve=str(payload.get("sleeve") or ""),
        price_source=payload.get("price_source"),
        decision_price_source=payload.get("decision_price_source"),
        price_data_delay_class=payload.get("price_data_delay_class"),
        decision_price_data_delay_class=payload.get("decision_price_data_delay_class"),
        raw=payload,
    )


@dataclass
class CycleAccumulator:
    symbol: str
    fills: list[Fill] = field(default_factory=list)

    def add(self, fill: Fill) -> None:
        self.fills.append(fill)

    @property
    def buy_qty(self) -> float:
        return sum(fill.quantity for fill in self.fills if fill.side == "BUY")

    @property
    def sell_qty(self) -> float:
        return sum(fill.quantity for fill in self.fills if fill.side == "SELL")

    @property
    def net_qty(self) -> float:
        return self.buy_qty - self.sell_qty


def _weighted(fills: Iterable[Fill], side: str, attr: str) -> tuple[float | None, int]:
    total_qty = 0.0
    total = 0.0
    missing = 0
    for fill in fills:
        if fill.side != side:
            continue
        value = getattr(fill, attr)
        if value is None:
            missing += 1
            continue
        total_qty += fill.quantity
        total += fill.quantity * float(value)
    if total_qty <= EPS:
        return None, missing
    return total / total_qty, missing


def _side_values(fills: Iterable[Fill], side: str) -> tuple[float, float, float, float, int]:
    qty = 0.0
    notional = 0.0
    commissions = 0.0
    estimated = 0.0
    commission_missing = 0
    for fill in fills:
        if fill.side != side:
            continue
        qty += fill.quantity
        notional += fill.quantity * fill.price
        if fill.commission is None:
            commission_missing += 1
        else:
            commissions += fill.commission
        estimated += fill.estimated_fees or 0.0
    return qty, notional, commissions, estimated, commission_missing


def _classification(fills: list[Fill]) -> str:
    text = " ".join(
        f"{fill.reason} {fill.source} {fill.sleeve}".lower()
        for fill in fills
    )
    if any(part in text for part in OPERATIONAL_REASON_PARTS):
        return "allocation_or_ops_involved"
    return "ordinary_signal"


def cycle_summary(cycle: CycleAccumulator, *, sleeve_capital_usd: float | None = None) -> dict[str, Any]:
    fills = sorted(cycle.fills, key=lambda fill: fill.ts)
    buy_qty, buy_notional, buy_commission, buy_estimated, buy_comm_missing = _side_values(fills, "BUY")
    sell_qty, sell_notional, sell_commission, sell_estimated, sell_comm_missing = _side_values(fills, "SELL")
    qty = min(buy_qty, sell_qty)
    buy_fill, _ = _weighted(fills, "BUY", "price")
    sell_fill, _ = _weighted(fills, "SELL", "price")
    buy_order, buy_order_missing = _weighted(fills, "BUY", "expected_price")
    sell_order, sell_order_missing = _weighted(fills, "SELL", "expected_price")
    buy_decision, buy_decision_missing = _weighted(fills, "BUY", "decision_price")
    sell_decision, sell_decision_missing = _weighted(fills, "SELL", "decision_price")

    actual_commission = buy_commission + sell_commission
    gross_pnl = sell_notional - buy_notional
    net_pnl = gross_pnl - actual_commission
    quantity_mismatch = abs(buy_qty - sell_qty) > 1e-7

    refs_complete = (
        qty > EPS
        and not quantity_mismatch
        and buy_decision is not None
        and sell_decision is not None
        and buy_order is not None
        and sell_order is not None
        and buy_fill is not None
        and sell_fill is not None
    )
    decision_reference_pnl = None
    decision_to_order_cost = None
    order_to_fill_execution_cost = None
    decomposition_residual = None
    if refs_complete:
        decision_reference_pnl = qty * (float(sell_decision) - float(buy_decision))
        decision_to_order_cost = (
            qty * (float(buy_order) - float(buy_decision))
            + qty * (float(sell_decision) - float(sell_order))
        )
        order_to_fill_execution_cost = (
            qty * (float(buy_fill) - float(buy_order))
            + qty * (float(sell_order) - float(sell_fill))
        )
        decomposition_residual = gross_pnl - (
            decision_reference_pnl - decision_to_order_cost - order_to_fill_execution_cost
        )

    start = fills[0].ts if fills else None
    end = fills[-1].ts if fills else None
    duration_seconds = (end - start).total_seconds() if start and end else None
    trading_duration_seconds = trading_seconds_between(start, end)
    provenance_missing_fills = sum(1 for fill in fills if not fill.provenance_complete)
    loss = max(0.0, -net_pnl)
    loss_pct_sleeve = None
    rapid_whipsaw_loss = False
    large_cycle_loss = False
    if sleeve_capital_usd is not None and sleeve_capital_usd > 0:
        loss_pct_sleeve = loss / float(sleeve_capital_usd)
        rapid_whipsaw_loss = bool(
            trading_duration_seconds is not None
            and trading_duration_seconds <= 2 * 3600
            and loss_pct_sleeve > 0.01
        )
        large_cycle_loss = bool(loss_pct_sleeve > 0.03)

    return {
        "symbol": cycle.symbol,
        "classification": _classification(fills),
        "start_ts": start.isoformat() if start else None,
        "end_ts": end.isoformat() if end else None,
        "duration_seconds": duration_seconds,
        "duration_hours": duration_seconds / 3600.0 if duration_seconds is not None else None,
        "trading_duration_seconds": trading_duration_seconds,
        "trading_duration_hours": trading_duration_seconds / 3600.0 if trading_duration_seconds is not None else None,
        "quantity": qty,
        "buy_quantity": buy_qty,
        "sell_quantity": sell_qty,
        "quantity_mismatch": quantity_mismatch,
        "buy_fill_avg": buy_fill,
        "sell_fill_avg": sell_fill,
        "buy_order_reference_avg": buy_order,
        "sell_order_reference_avg": sell_order,
        "buy_decision_reference_avg": buy_decision,
        "sell_decision_reference_avg": sell_decision,
        "buy_notional": buy_notional,
        "sell_notional": sell_notional,
        "gross_pnl": gross_pnl,
        "actual_commissions": actual_commission,
        "commission_missing_fills": buy_comm_missing + sell_comm_missing,
        "estimated_or_modeled_fees": buy_estimated + sell_estimated,
        "net_pnl": net_pnl,
        "decision_reference_pnl": decision_reference_pnl,
        "decision_to_order_market_cost": decision_to_order_cost,
        "order_to_fill_execution_cost": order_to_fill_execution_cost,
        "decomposition_residual": decomposition_residual,
        "reference_missing_counts": {
            "buy_order": buy_order_missing,
            "sell_order": sell_order_missing,
            "buy_decision": buy_decision_missing,
            "sell_decision": sell_decision_missing,
        },
        "provenance_complete": provenance_missing_fills == 0,
        "provenance_missing_fills": provenance_missing_fills,
        "loss_pct_of_sleeve": loss_pct_sleeve,
        "rapid_whipsaw_loss": rapid_whipsaw_loss,
        "large_cycle_loss": large_cycle_loss,
        "fill_count": len(fills),
        "order_ids": sorted({fill.order_id for fill in fills if fill.order_id}),
        "reasons": sorted({fill.reason for fill in fills if fill.reason}),
        "sources": sorted({fill.source for fill in fills if fill.source}),
        "sleeves": sorted({fill.sleeve for fill in fills if fill.sleeve}),
    }


def reconstruct_cycles(
    events: Iterable[dict[str, Any]],
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    sleeve_capital_usd: float | None = None,
) -> dict[str, Any]:
    fills: list[Fill] = []
    for row in events:
        fill = fill_from_event(row)
        if fill is None:
            continue
        if start is not None and fill.ts < start:
            continue
        if end is not None and fill.ts > end:
            continue
        fills.append(fill)
    fills.sort(key=lambda fill: fill.ts)

    active: dict[str, CycleAccumulator] = {}
    cycles: list[dict[str, Any]] = []
    unmatched_sells: list[dict[str, Any]] = []
    for fill in fills:
        if fill.side == "SELL" and fill.symbol not in active:
            unmatched_sells.append({
                "symbol": fill.symbol,
                "ts": fill.ts.isoformat(),
                "quantity": fill.quantity,
                "price": fill.price,
                "reason": fill.reason,
            })
            continue
        cycle = active.setdefault(fill.symbol, CycleAccumulator(fill.symbol))
        cycle.add(fill)
        if fill.side == "SELL" and cycle.net_qty <= EPS and cycle.buy_qty > EPS and cycle.sell_qty > EPS:
            cycles.append(cycle_summary(cycle, sleeve_capital_usd=sleeve_capital_usd))
            del active[fill.symbol]

    open_positions = []
    for symbol, cycle in sorted(active.items()):
        buy_qty, buy_notional, buy_commissions, buy_estimated, buy_commission_missing = _side_values(cycle.fills, "BUY")
        sell_qty, sell_notional, _, _, _ = _side_values(cycle.fills, "SELL")
        buy_fill, _ = _weighted(cycle.fills, "BUY", "price")
        buy_order, buy_order_missing = _weighted(cycle.fills, "BUY", "expected_price")
        buy_decision, buy_decision_missing = _weighted(cycle.fills, "BUY", "decision_price")
        entry_refs_complete = bool(
            buy_qty > EPS
            and buy_fill is not None
            and buy_order is not None
            and buy_decision is not None
            and not buy_order_missing
            and not buy_decision_missing
        )
        buy_decision_to_order_cost = None
        buy_order_to_fill_cost = None
        buy_decision_to_fill_cost = None
        if entry_refs_complete:
            buy_decision_to_order_cost = buy_qty * (float(buy_order) - float(buy_decision))
            buy_order_to_fill_cost = buy_qty * (float(buy_fill) - float(buy_order))
            buy_decision_to_fill_cost = buy_qty * (float(buy_fill) - float(buy_decision))
        open_positions.append({
            "symbol": symbol,
            "net_quantity": cycle.net_qty,
            "buy_quantity": buy_qty,
            "sell_quantity": sell_qty,
            "buy_notional": buy_notional,
            "sell_notional": sell_notional,
            "buy_fill_avg": buy_fill,
            "buy_order_reference_avg": buy_order,
            "buy_decision_reference_avg": buy_decision,
            "buy_actual_commissions": buy_commissions,
            "buy_estimated_or_modeled_fees": buy_estimated,
            "buy_commission_missing_fills": buy_commission_missing,
            "buy_decision_to_order_market_cost": buy_decision_to_order_cost,
            "buy_order_to_fill_execution_cost": buy_order_to_fill_cost,
            "buy_decision_to_fill_market_cost": buy_decision_to_fill_cost,
            "entry_cost_provenance_complete": entry_refs_complete,
            "provenance_missing_fills": sum(1 for fill in cycle.fills if not fill.provenance_complete),
            "first_fill_ts": min(fill.ts for fill in cycle.fills).isoformat() if cycle.fills else None,
        })

    ordinary = [row for row in cycles if row["classification"] == "ordinary_signal"]
    involved = [row for row in cycles if row["classification"] != "ordinary_signal"]
    signal_net = sum(float(row["net_pnl"]) for row in ordinary)
    aggregate_loss = max(0.0, -signal_net)
    summary = {
        "cycle_count": len(cycles),
        "ordinary_signal_cycle_count": len(ordinary),
        "allocation_or_ops_involved_cycle_count": len(involved),
        "open_position_count": len(open_positions),
        "unmatched_sell_count": len(unmatched_sells),
        "net_pnl_all_cycles": sum(float(row["net_pnl"]) for row in cycles),
        "net_pnl_ordinary_signal_cycles": signal_net,
        "net_pnl_allocation_or_ops_cycles": sum(float(row["net_pnl"]) for row in involved),
        "actual_commissions": sum(float(row["actual_commissions"]) for row in cycles),
        "estimated_or_modeled_fees": sum(float(row["estimated_or_modeled_fees"]) for row in cycles),
        "decision_reference_pnl": sum(float(row["decision_reference_pnl"] or 0.0) for row in cycles),
        "decision_to_order_market_cost": sum(float(row["decision_to_order_market_cost"] or 0.0) for row in cycles),
        "order_to_fill_execution_cost": sum(float(row["order_to_fill_execution_cost"] or 0.0) for row in cycles),
        "rapid_whipsaw_loss_count": sum(1 for row in cycles if row["rapid_whipsaw_loss"]),
        "large_cycle_loss_count": sum(1 for row in cycles if row["large_cycle_loss"]),
        "provenance_incomplete_cycle_count": sum(1 for row in cycles if not row["provenance_complete"]),
        "provenance_missing_fill_count": sum(int(row["provenance_missing_fills"]) for row in cycles),
        "all_fill_count": len(fills),
        "all_provenance_missing_fill_count": sum(1 for fill in fills if not fill.provenance_complete),
        "all_actual_commissions": sum(float(fill.commission or 0.0) for fill in fills),
        "all_commission_missing_fill_count": sum(1 for fill in fills if fill.commission is None),
        "all_estimated_or_modeled_fees": sum(float(fill.estimated_fees or 0.0) for fill in fills),
        "open_position_buy_actual_commissions": sum(float(row.get("buy_actual_commissions") or 0.0) for row in open_positions),
        "open_position_buy_estimated_or_modeled_fees": sum(float(row.get("buy_estimated_or_modeled_fees") or 0.0) for row in open_positions),
        "open_position_buy_decision_to_order_market_cost": sum(float(row.get("buy_decision_to_order_market_cost") or 0.0) for row in open_positions),
        "open_position_buy_order_to_fill_execution_cost": sum(float(row.get("buy_order_to_fill_execution_cost") or 0.0) for row in open_positions),
        "open_position_buy_decision_to_fill_market_cost": sum(float(row.get("buy_decision_to_fill_market_cost") or 0.0) for row in open_positions),
        "open_position_entry_cost_incomplete_count": sum(1 for row in open_positions if not row.get("entry_cost_provenance_complete")),
        "aggregate_ordinary_signal_loss": aggregate_loss,
    }
    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "summary": summary,
        "cycles": cycles,
        "open_positions": open_positions,
        "unmatched_sells": unmatched_sells,
    }


def write_report(report: dict[str, Any], *, json_path: Path, csv_path: Path | None = None) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(json_path, json.dumps(report, indent=2))
    if csv_path is None:
        return
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "symbol", "classification", "start_ts", "end_ts", "duration_hours", "trading_duration_hours", "quantity",
        "buy_fill_avg", "sell_fill_avg", "buy_order_reference_avg", "sell_order_reference_avg",
        "buy_decision_reference_avg", "sell_decision_reference_avg", "gross_pnl",
        "decision_reference_pnl", "decision_to_order_market_cost", "order_to_fill_execution_cost",
        "actual_commissions", "estimated_or_modeled_fees", "net_pnl", "loss_pct_of_sleeve",
        "rapid_whipsaw_loss", "large_cycle_loss", "provenance_complete", "fill_count",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in report["cycles"]:
            writer.writerow({key: row.get(key) for key in fields})


def build_report(
    events_path: Path,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    baseline_capital_usd: float = 10_000.0,
    sleeve_count: int = 5,
) -> dict[str, Any]:
    sleeve = float(baseline_capital_usd) / max(1, int(sleeve_count))
    report = reconstruct_cycles(
        load_audit_events(events_path),
        start=start,
        end=end,
        sleeve_capital_usd=sleeve,
    )
    report["inputs"] = {
        "events_path": str(events_path),
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "baseline_capital_usd": float(baseline_capital_usd),
        "sleeve_count": int(sleeve_count),
        "sleeve_capital_usd": sleeve,
    }
    summary = report["summary"]
    summary["aggregate_loss_threshold_exceeded"] = bool(
        summary["aggregate_ordinary_signal_loss"] > 0.02 * float(baseline_capital_usd)
    )
    summary["stage1_hard_fail"] = bool(
        summary["rapid_whipsaw_loss_count"]
        or summary["large_cycle_loss_count"]
        or summary["all_provenance_missing_fill_count"]
        or summary["aggregate_loss_threshold_exceeded"]
    )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild flat-to-flat round trips from live audit events")
    parser.add_argument("events", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--baseline-capital-usd", type=float, default=10_000.0)
    parser.add_argument("--sleeve-count", type=int, default=5)
    args = parser.parse_args(argv)
    report = build_report(
        args.events,
        start=parse_ts(args.start),
        end=parse_ts(args.end),
        baseline_capital_usd=args.baseline_capital_usd,
        sleeve_count=args.sleeve_count,
    )
    write_report(report, json_path=args.out, csv_path=args.csv)
    summary = report["summary"]
    print(
        "roundtrips={cycle_count} ordinary={ordinary_signal_cycle_count} "
        "net_ordinary={net_pnl_ordinary_signal_cycles:.2f} "
        "rapid_whipsaws={rapid_whipsaw_loss_count} large_losses={large_cycle_loss_count} "
        "provenance_missing={all_provenance_missing_fill_count} stage1_hard_fail={stage1_hard_fail}".format(**summary)
    )
    print(f"wrote {args.out}")
    if args.csv:
        print(f"wrote {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
