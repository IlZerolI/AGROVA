"""Small, idempotent schema migration runner for SQLite/PostgreSQL.

AGROVA keeps the database local-first. Migrations are additive: they never drop
user data. The runner records the applied schema version in ``schema_version``
and adds columns/tables that are missing on older databases.

For production, back up before upgrading (see app/backup.py) and test restore.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import inspect, text

from . import models  # noqa: F401 - ensure all tables are registered on Base.metadata
from .db import Base, engine

SCHEMA_VERSION = 5

# table -> list of (column, SQLite DDL type, PostgreSQL type)
_ADDITIONAL_COLUMNS: dict[str, list[tuple[str, str, str]]] = {
    "satellite_scenes": [
        ("provider_url", "VARCHAR(1000) DEFAULT ''", "VARCHAR(1000) DEFAULT ''"),
        ("processing", "VARCHAR(500) DEFAULT ''", "VARCHAR(500) DEFAULT ''"),
        ("scene_metadata", "JSON DEFAULT '{}'", "JSON DEFAULT '{}'"),
        ("data_status", "VARCHAR(40) DEFAULT 'AVAILABLE'", "VARCHAR(40) DEFAULT 'AVAILABLE'"),
    ],
    "users": [
        ("email", "VARCHAR(240)", "VARCHAR(240)"),
        ("email_verified_at", "TIMESTAMP", "TIMESTAMP"),
        ("totp_secret", "VARCHAR(255)", "VARCHAR(255)"),
        ("totp_enabled", "BOOLEAN DEFAULT 0", "BOOLEAN DEFAULT FALSE"),
        ("totp_last_step", "INTEGER", "INTEGER"),
        ("failed_login_attempts", "INTEGER DEFAULT 0", "INTEGER DEFAULT 0"),
        ("locked_until", "TIMESTAMP", "TIMESTAMP"),
        ("token_version", "INTEGER DEFAULT 0", "INTEGER DEFAULT 0"),
    ],
}


def _table_names() -> set[str]:
    return set(inspect(engine).get_table_names())


def _columns(table: str) -> set[str]:
    try:
        return {col["name"] for col in inspect(engine).get_columns(table)}
    except Exception:
        return set()


def _add_column(table: str, name: str, sqlite_ddl: str, postgres_ddl: str) -> bool:
    if name not in _columns(table):
        ddl = postgres_ddl if engine.dialect.name == "postgresql" else sqlite_ddl
        try:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
            return True
        except Exception as exc:  # pragma: no cover - defensive
            if "duplicate column" in str(exc).lower() or "already exists" in str(exc).lower():
                return False
            raise
    return False


def _ensure_version_table() -> None:
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE IF NOT EXISTS schema_version ("
            "version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL)"
        ))


def _set_version(version: int) -> None:
    _ensure_version_table()
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM schema_version"))
        conn.execute(text("INSERT INTO schema_version (version, updated_at) VALUES (:v, CURRENT_TIMESTAMP)"),
                     {"v": version})


def _schema_version_from_conn(conn) -> int:
    try:
        return int(conn.execute(text("SELECT version FROM schema_version")).fetchone()[0])
    except Exception:
        return 0


def plan_migrations() -> dict[str, Any]:
    """Describe what migrate() would change without applying it."""
    with engine.connect() as conn:
        current = _schema_version_from_conn(conn)
    existing = _table_names()
    missing_tables = sorted(set(Base.metadata.tables) - existing)
    missing_columns: list[str] = []
    for table, columns in _ADDITIONAL_COLUMNS.items():
        if table not in existing:
            continue
        have = _columns(table)
        for name, _sqlite, _postgres in columns:
            if name not in have:
                missing_columns.append(f"{table}.{name}")
    return {
        "current_version": current,
        "target_version": SCHEMA_VERSION,
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
        "would_apply": bool(missing_tables or missing_columns or current != SCHEMA_VERSION),
    }


def migrate(*, allow_downgrade: bool = False) -> dict[str, Any]:
    """Create missing tables/columns and record the schema version.

    Safe to run on every startup; returns a summary of what changed. A newer
    schema version is refused unless allow_downgrade=True.
    """
    current = _schema_version_from_conn(engine.connect())
    if current > SCHEMA_VERSION and not allow_downgrade:
        raise RuntimeError(
            f"Database schema version {current} is newer than application version {SCHEMA_VERSION}; "
            "refusing to migrate"
        )
    plan = plan_migrations()
    if not plan["would_apply"]:
        _set_version(SCHEMA_VERSION)
        return {"schema_version": SCHEMA_VERSION, "changes": [], "database": str(engine.url)}
    changes: list[str] = []
    Base.metadata.create_all(bind=engine)
    for table, columns in _ADDITIONAL_COLUMNS.items():
        if table not in _table_names():
            continue
        for name, sqlite_ddl, postgres_ddl in columns:
            if _add_column(table, name, sqlite_ddl, postgres_ddl):
                changes.append(f"added {table}.{name}")
    # A unique index on email is required for verification/reset lookups on
    # databases upgraded from v3; SQLite/PostgreSQL both support IF NOT EXISTS.
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_email ON users(email)"))
    except Exception:
        # Older/limited dialects or pre-existing duplicates: migration still
        # adds the column; the API enforces uniqueness on new writes.
        pass
    _set_version(SCHEMA_VERSION)
    return {"schema_version": SCHEMA_VERSION, "changes": changes, "database": str(engine.url)}


if __name__ == "__main__":  # pragma: no cover - manual CLI
    print(migrate())