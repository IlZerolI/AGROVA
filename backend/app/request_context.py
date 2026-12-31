"""Request-id context shared with outbound provider calls."""
from __future__ import annotations

from contextvars import ContextVar

REQUEST_ID: ContextVar[str] = ContextVar("agrova_request_id", default="")


def set_request_id(value: str) -> None:
    REQUEST_ID.set(value)


def get_request_id() -> str:
    return REQUEST_ID.get()