from __future__ import annotations

from typing import Mapping, Sequence


def seed_fixed_target_set(
    state: dict,
    *,
    symbols: Sequence[str],
    budget_usd: float,
    target_shares: Mapping[str, int],
    target_set_id: str = "test-target-set",
) -> dict:
    """Seed the minimum authoritative target contract needed by worker tests."""
    ordered = [str(symbol).upper() for symbol in symbols]
    signature = {"symbols": ordered, "budget_usd": float(budget_usd)}
    targets = {str(symbol).upper(): int(target_shares.get(str(symbol).upper(), 0)) for symbol in ordered}
    state["allocation_signature"] = signature
    state["allocation_target_set"] = {
        "version": 1,
        "target_set_id": target_set_id,
        "source": "test_fixture",
        "budget_usd": float(budget_usd),
        "active_symbols": ordered,
        "allocation_signature": signature,
        "target_shares": targets,
        "symbols": {},
    }
    assets = state.setdefault("assets", {})
    for symbol in ordered:
        row = assets.setdefault(symbol, {})
        row["base_target_shares"] = targets[symbol]
        row["rebalance_signature"] = dict(signature)
        row["target_set_id"] = target_set_id
    return state
