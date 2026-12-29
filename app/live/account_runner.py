"""Isolated execution boundary for one configured IBKR account."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Generic, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class AccountRunResult(Generic[T]):
    account_id: str
    ok: bool
    value: T | None = None
    error: str | None = None


def run_account(account_id: str, operation: Callable[[], T]) -> AccountRunResult[T]:
    """Run one account operation and retain failures as account-scoped results."""
    if not account_id:
        raise ValueError("account_id is required")
    try:
        return AccountRunResult(account_id=account_id, ok=True, value=operation())
    except Exception as exc:  # noqa: BLE001 - isolate this account from peer runs
        return AccountRunResult(account_id=account_id, ok=False, error=f"{type(exc).__name__}: {exc}")


def run_accounts(accounts: dict[str, Callable[[], T]]) -> dict[str, AccountRunResult[T]]:
    """Run registered account operations independently; preserve each result."""
    return {account_id: run_account(account_id, operation) for account_id, operation in accounts.items()}
