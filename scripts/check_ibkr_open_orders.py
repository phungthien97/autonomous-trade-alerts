#!/usr/bin/env python3
"""Read-only preflight that fails when IBKR reports any open orders."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from typing import Any


def summarize_open_order(row: Any) -> dict[str, Any]:
    order = getattr(row, "order", None)
    contract = getattr(row, "contract", None)
    status = getattr(row, "orderStatus", None)
    return {
        "order_id": str(getattr(order, "orderId", "") or ""),
        "account": str(getattr(order, "account", "") or ""),
        "symbol": str(getattr(contract, "symbol", "") or ""),
        "side": str(getattr(order, "action", "") or ""),
        "quantity": str(getattr(order, "totalQuantity", "") or ""),
        "remaining": str(getattr(status, "remaining", "") or ""),
        "status": str(getattr(status, "status", "") or ""),
    }


def probe_open_orders(host: str, port: int, client_id: int, timeout: float) -> dict[str, Any]:
    result: dict[str, Any] = {
        "host": host,
        "port": int(port),
        "client_id": int(client_id),
        "connected": False,
        "open_order_count": 0,
        "open_orders": [],
    }
    ib = None
    stage = "import_or_event_loop"
    try:
        asyncio.set_event_loop(asyncio.new_event_loop())
        from ib_insync import IB

        ib = IB()
        stage = "connect"
        ib.connect(host, int(port), clientId=int(client_id), timeout=float(timeout), readonly=True)
        result["connected"] = True
        stage = "reqAllOpenOrders"
        rows = list(ib.reqAllOpenOrders() or [])
        result["open_orders"] = [summarize_open_order(row) for row in rows]
        result["open_order_count"] = len(result["open_orders"])
    except Exception as exc:
        result["error_type"] = type(exc).__name__
        result["error_stage"] = stage
    finally:
        if ib is not None:
            try:
                ib.disconnect()
            except Exception:
                pass
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.environ.get("IB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("IB_PORT", "4002")))
    parser.add_argument("--client-id", type=int, default=int(os.environ.get("IB_CLIENT_ID", "1")))
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args(argv)

    result = probe_open_orders(args.host, args.port, args.client_id, args.timeout)
    print(json.dumps(result, indent=2, sort_keys=True))
    if result["open_order_count"]:
        return 1
    return 0 if result["connected"] and "error_type" not in result else 2


if __name__ == "__main__":
    raise SystemExit(main())
