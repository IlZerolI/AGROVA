"""Small thread-safe provider health/status store.

The app uses external satellite/weather providers. This records the last
attempt per provider so `/api/provider-status` can expose latency, failures and
staleness without adding a metrics server dependency.
"""
from __future__ import annotations

import threading
import time
from typing import Any

_LOCK = threading.Lock()
_STATUS: dict[str, dict[str, Any]] = {}


def record(provider: str, *, ok: bool, latency_ms: float, error: str | None = None) -> None:
    now = time.time()
    with _LOCK:
        previous = _STATUS.get(provider, {})
        _STATUS[provider] = {
            "provider": provider,
            "ok": ok,
            "latency_ms": round(latency_ms, 1),
            "last_success_at": previous.get("last_success_at") if ok else previous.get("last_success_at"),
            "last_attempt_at": now,
            "last_error": None if ok else error,
            "consecutive_failures": 0 if ok else int(previous.get("consecutive_failures", 0)) + 1,
        }
        if ok:
            _STATUS[provider]["last_success_at"] = now


def snapshot() -> dict[str, dict[str, Any]]:
    with _LOCK:
        return {key: dict(value) for key, value in _STATUS.items()}