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
_COUNTERS: dict[str, dict[str, int]] = {}


def _entry(provider: str) -> dict[str, Any]:
    with _LOCK:
        counters = _COUNTERS.setdefault(provider, {"calls_total": 0, "retries_total": 0, "failures_total": 0})
        return counters


def record_attempt(provider: str) -> None:
    with _LOCK:
        _COUNTERS.setdefault(provider, {"calls_total": 0, "retries_total": 0, "failures_total": 0})["calls_total"] += 1


def record_retry(provider: str) -> None:
    with _LOCK:
        _COUNTERS.setdefault(provider, {"calls_total": 0, "retries_total": 0, "failures_total": 0})["retries_total"] += 1


def record_failure(provider: str, error: str | None = None) -> None:
    with _LOCK:
        _COUNTERS.setdefault(provider, {"calls_total": 0, "retries_total": 0, "failures_total": 0})["failures_total"] += 1
        previous = _STATUS.get(provider, {})
        _STATUS[provider] = {
            "provider": provider,
            "ok": False,
            "latency_ms": previous.get("latency_ms", 0),
            "last_success_at": previous.get("last_success_at"),
            "last_attempt_at": time.time(),
            "last_error": error,
            "consecutive_failures": int(previous.get("consecutive_failures", 0)) + 1,
        }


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