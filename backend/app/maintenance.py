"""Maintenance jobs for expired credentials and rate-limit history.

Run with ``python -m app.maintenance`` or from a scheduler. Pruning is
idempotent and never deletes currently used password-reset/verification tokens.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import delete

from .config import DATA_DIR, settings
from .db import SessionLocal
from .models import AuthToken, RateLimitBucket, RevokedToken, utcnow_naive

LOG_DIR = DATA_DIR / "logs"


def prune_expired_auth_tokens(db, older_than_days: int = 7) -> int:
    cutoff = utcnow_naive() - timedelta(days=max(0, older_than_days))
    result = db.execute(
        delete(AuthToken).where(
            (AuthToken.used_at.is_not(None) & (AuthToken.used_at < cutoff))
            | (AuthToken.expires_at < cutoff)
        )
    )
    return int(result.rowcount or 0)


def prune_revoked_tokens(db, only_expired: bool = True) -> int:
    now = utcnow_naive()
    stmt = delete(RevokedToken)
    if only_expired:
        stmt = stmt.where(RevokedToken.expires_at < now)
    else:
        stmt = stmt.where(RevokedToken.created_at < now - timedelta(days=7))
    result = db.execute(stmt)
    return int(result.rowcount or 0)


def prune_rate_limits(db, older_than_minutes: int = 120) -> int:
    cutoff = utcnow_naive() - timedelta(minutes=max(1, int(older_than_minutes)))
    result = db.execute(delete(RateLimitBucket).where(RateLimitBucket.updated_at < cutoff))
    return int(result.rowcount or 0)


def prune_old_logs(days: int | None = None) -> int:
    """Remove rotated log files older than the retention window; keep the active log."""
    days = settings.log_retention_days if days is None else max(0, int(days))
    cutoff = time.time() - days * 86400
    removed = 0
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    active = LOG_DIR / "agrova.log"
    for path in LOG_DIR.glob("agrova.log*"):
        if path == active or not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def prune_old_previews(days: int | None = None) -> int:
    """Remove satellite preview images older than the retention window."""
    days = settings.preview_retention_days if days is None else max(0, int(days))
    cutoff = time.time() - days * 86400
    removed = 0
    directory = settings.satellite_preview_dir
    directory.mkdir(parents=True, exist_ok=True)
    for path in directory.glob("*.png"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def run_maintenance() -> dict:
    """Run all safe maintenance jobs and return counts."""
    with SessionLocal() as db:
        tokens = prune_expired_auth_tokens(db, settings.auth_token_retention_days)
        revoked = prune_revoked_tokens(db)
        buckets = prune_rate_limits(db)
        db.commit()
    logs = prune_old_logs()
    previews = prune_old_previews()
    return {
        "auth_tokens_removed": tokens,
        "revoked_tokens_removed": revoked,
        "rate_limits_removed": buckets,
        "logs_removed": logs,
        "previews_removed": previews,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.maintenance")
    parser.add_argument("--token-days", type=int, default=None)
    parser.add_argument("--rate-limit-minutes", type=int, default=120)
    parser.add_argument("--log-days", type=int, default=None)
    parser.add_argument("--preview-days", type=int, default=None)
    args = parser.parse_args(argv)
    with SessionLocal() as db:
        result = {
            "auth_tokens_removed": prune_expired_auth_tokens(
                db, args.token_days if args.token_days is not None else settings.auth_token_retention_days
            ),
            "revoked_tokens_removed": prune_revoked_tokens(db),
            "rate_limits_removed": prune_rate_limits(db, args.rate_limit_minutes),
        }
        db.commit()
    result["logs_removed"] = prune_old_logs(args.log_days)
    result["previews_removed"] = prune_old_previews(args.preview_days)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())