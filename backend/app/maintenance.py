"""Maintenance jobs for expired credentials and rate-limit history.

Run with ``python -m app.maintenance`` or from a scheduler. Pruning is
idempotent and never deletes currently used password-reset/verification tokens.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta

from sqlalchemy import delete

from .db import SessionLocal
from .models import AuthToken, RateLimitBucket, RevokedToken, utcnow_naive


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


def run_maintenance() -> dict:
    """Run all safe maintenance jobs and return counts."""
    with SessionLocal() as db:
        tokens = prune_expired_auth_tokens(db)
        revoked = prune_revoked_tokens(db)
        buckets = prune_rate_limits(db)
        db.commit()
    return {"auth_tokens_removed": tokens, "revoked_tokens_removed": revoked, "rate_limits_removed": buckets}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.maintenance")
    parser.add_argument("--token-days", type=int, default=7)
    parser.add_argument("--rate-limit-minutes", type=int, default=120)
    args = parser.parse_args(argv)
    with SessionLocal() as db:
        result = {
            "auth_tokens_removed": prune_expired_auth_tokens(db, args.token_days),
            "revoked_tokens_removed": prune_revoked_tokens(db),
            "rate_limits_removed": prune_rate_limits(db, args.rate_limit_minutes),
        }
        db.commit()
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())