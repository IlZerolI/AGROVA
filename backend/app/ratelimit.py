"""Shared, durable fixed-window rate limiting.

The counter lives in the application database (``rate_limit_buckets``), so all
UVicorn workers/processes against the same database see one budget. PostgreSQL
and SQLite both support the upsert/RETURNING statement used here. If the database
is unavailable the limiter falls back to per-process memory and logs a warning;
this is a resilience fallback, not the production shared mode.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from typing import Any

from sqlalchemy import text

from .db import Base, engine
from .models import RateLimitBucket

logger = logging.getLogger("agrova.ratelimit")

_WINDOW_SECONDS = 60
_memory_buckets: dict[str, deque[float]] = defaultdict(deque)
_memory_lock = threading.Lock()


class SharedRateLimiter:
    def __init__(self) -> None:
        # Be robust when the limiter is used before lifespan migrations.
        Base.metadata.create_all(bind=engine)

    def reset(self) -> None:
        """Clear all counters (tests/ops)."""
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM rate_limit_buckets"))
        with _memory_lock:
            _memory_buckets.clear()

    def hit(self, key: str, limit: int) -> tuple[bool, int, int]:
        """Return (allowed, retry_after_seconds, count) for a fixed window."""
        if limit <= 0:
            return False, _WINDOW_SECONDS, 0
        now = int(time.time())
        window = now // _WINDOW_SECONDS
        stmt = text(
            """
            INSERT INTO rate_limit_buckets (key, window_start, count, updated_at)
            VALUES (:key, :window, 1, :now)
            ON CONFLICT(key) DO UPDATE SET
                count = CASE
                    WHEN rate_limit_buckets.window_start = :window
                    THEN rate_limit_buckets.count + 1
                    ELSE 1
                END,
                window_start = :window,
                updated_at = :now
            RETURNING count
            """
        )
        try:
            with engine.begin() as conn:
                row = conn.execute(
                    stmt,
                    {"key": key, "window": window, "now": now},
                ).first()
            count = int(row[0]) if row else 1
            allowed = count <= limit
            retry = 0 if allowed else max(1, (window + 1) * _WINDOW_SECONDS - now)
            return allowed, retry, count
        except Exception:
            logger.warning("rate_limit_db_fallback key=%s", key, exc_info=True)
            return self._hit_memory(key, limit)

    def _hit_memory(self, key: str, limit: int) -> tuple[bool, int, int]:
        now = time.time()
        with _memory_lock:
            bucket = _memory_buckets[key]
            while bucket and now - bucket[0] > _WINDOW_SECONDS:
                bucket.popleft()
            if len(bucket) >= limit:
                return False, int(max(1, _WINDOW_SECONDS - (now - bucket[0]))), len(bucket)
            bucket.append(now)
            return True, 0, len(bucket)


rate_limiter = SharedRateLimiter()