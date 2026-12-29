"""Read and filter account-scoped bot decision events."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo
from pathlib import Path

from app.audit.log import AuditLog
from app.live.capital_plan_audit import capital_plan_summary

EASTERN = ZoneInfo("America/New_York")


def _eastern_parts(stamp: str) -> tuple[str, date | None]:
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return str(stamp), None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo("UTC"))
    local = moment.astimezone(EASTERN)
    return local.strftime("%Y-%m-%d %I:%M:%S %p %Z"), local.date()


def load_decision_history(
    project_root: Path,
    *,
    account_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    symbol: str | None = None,
    decision_type: str | None = None,
    source: str | None = None,
) -> list[dict]:
    """Load newest-first rows, isolating each configured account's event log."""
    root = Path(project_root)
    logs = []
    if account_id:
        logs.append((account_id, root / "accounts" / account_id / "live" / "audit" / "events.jsonl"))
    else:
        accounts = root / "accounts"
        if accounts.is_dir():
            for folder in accounts.iterdir():
                path = folder / "live" / "audit" / "events.jsonl"
                if folder.is_dir() and path.exists():
                    logs.append((folder.name, path))
        legacy = root / "state_live" / "audit" / "events.jsonl"
        if legacy.exists():
            logs.append(("", legacy))

    rows: list[dict] = []
    for account, path in logs:
        audit = AuditLog(path)
        for raw in audit.read_all():
            payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
            stamp = str(raw.get("ts", ""))
            stamp_display, day = _eastern_parts(stamp)
            event = str(raw.get("event_type", "event"))
            capital_summary = capital_plan_summary(payload) if event == "capital_plan_result" else None
            capital_symbols = list((capital_summary or {}).get("symbols") or [])
            row = {
                "Time (Eastern)": stamp_display,
                "Account": raw.get("account_id") or account or "Legacy",
                "Stock": (
                    ", ".join(capital_symbols) or "Portfolio"
                    if capital_summary is not None
                    else payload.get("symbol", payload.get("stock", ""))
                ),
                "Source": (
                    "Capital Plan"
                    if capital_summary is not None
                    else payload.get("source", "Unknown")
                ),
                "Sleeve": (
                    "Portfolio"
                    if capital_summary is not None
                    else payload.get("sleeve", "Unknown")
                ),
                "Decision": event.replace("_", " ").title(),
                "Price": payload.get("avg_price", payload.get("expected_price")),
                "Buy setting": payload.get("buy_setting"),
                "Sell setting": payload.get("sell_setting"),
                "Commission": payload.get("commission"),
                "Reason": (
                    str((capital_summary or {}).get("reason") or "")
                    if capital_summary is not None
                    else payload.get("reason", payload.get("message", ""))
                ),
                "_event": event,
                "_day": day,
                "_ts": stamp,
                "_symbols": {str(symbol).upper() for symbol in capital_symbols},
            }
            if start_date and (day is None or day < start_date):
                continue
            if end_date and (day is None or day > end_date):
                continue
            if symbol:
                wanted = symbol.upper()
                row_symbols = set(row.get("_symbols") or {str(row["Stock"]).upper()})
                if wanted not in row_symbols:
                    continue
            if decision_type and event != decision_type:
                continue
            if source and str(row["Source"]).lower() != source.lower():
                continue
            rows.append(row)
    return sorted(rows, key=lambda row: row["_ts"], reverse=True)
