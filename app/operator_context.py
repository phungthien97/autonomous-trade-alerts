"""Per-request authenticated operator context for audit attribution."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token

_OPERATOR_LOGIN: ContextVar[str | None] = ContextVar("operator_login", default=None)


def set_operator_identity(login: str | None) -> Token:
    value = str(login or "").strip()
    return _OPERATOR_LOGIN.set(value or None)


def reset_operator_identity(token: Token) -> None:
    _OPERATOR_LOGIN.reset(token)


def current_operator_identity() -> str | None:
    return _OPERATOR_LOGIN.get()


@contextmanager
def bound_operator_identity(login: str | None):
    token = set_operator_identity(login)
    try:
        yield
    finally:
        reset_operator_identity(token)
