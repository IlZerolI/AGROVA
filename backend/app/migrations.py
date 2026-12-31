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

SCHEMA_VERSION = 6

# table -> list of (column, SQLite DDL type, PostgreSQL type)
# indexes added after v6 (no schema version bump; idempotent DDL)
_INDEXES: list[tuple[str, str, list[str]]] = [
    ("ix_weather_history_field_date", "weather_history", ["field_id", "date"]),
    ("ix_recommendation_runs_field_created", "recommendation_runs", ["field_id", "created_at"]),
    ("ix_field_reports_field_created", "field_reports", ["field_id", "created_at"]),
    ("ix_report_revisions_report_version", "report_revisions", ["report_id", "version"]),
    ("ix_notifications_user_read", "notifications", ["user_id", "read_at"]),
    ("ix_alert_events_rule_created", "alert_events", ["rule_id", "created_at"]),
    ("ix_background_jobs_user_status_created", "background_jobs", ["user_id", "status", "created_at"]),
]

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
    "audit_logs": [
        ("seq", "INTEGER", "INTEGER"),
        ("prev_hash", "VARCHAR(128)", "VARCHAR(128)"),
        ("audit_hash", "VARCHAR(128)", "VARCHAR(128)"),
    ],
}


def _table_names() -> set[str]:
    return set(inspect(engine).get_table_names())


def _columns(table: str) -> set[str]:
    try:
        return {col["name"] for col in inspect(engine).get_columns(table)}
    except Exception:
        return set()


def _add_column(table: str, name: str, sqlite_ddl: str, postgres_ddl: str, conn=None) -> bool:
    if name not in _columns(table):
        ddl = postgres_ddl if engine.dialect.name == "postgresql" else sqlite_ddl
        try:
            if conn is None:
                with engine.begin() as connection:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
            else:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
            return True
        except Exception as exc:  # pragma: no cover - defensive
            if "duplicate column" in str(exc).lower() or "already exists" in str(exc).lower():
                return False
            raise
    return False


def _ensure_version_table(conn=None) -> None:
    statement = text(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        "version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL)"
    )
    if conn is None:
        with engine.begin() as connection:
            connection.execute(statement)
        return
    conn.execute(statement)


def _set_version(version: int, conn=None) -> None:
    if conn is None:
        _ensure_version_table()
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM schema_version"))
            connection.execute(text("INSERT INTO schema_version (version, updated_at) VALUES (:v, CURRENT_TIMESTAMP)"),
                             {"v": version})
        return
    _ensure_version_table(conn)
    conn.execute(text("DELETE FROM schema_version"))
    conn.execute(text("INSERT INTO schema_version (version, updated_at) VALUES (:v, CURRENT_TIMESTAMP)"),
                 {"v": version})


def _schema_version_from_conn(conn) -> int:
    try:
        return int(conn.execute(text("SELECT version FROM schema_version")).fetchone()[0])
    except Exception:
        return 0


def _plan_migrations_conn(conn) -> dict[str, Any]:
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


def plan_migrations() -> dict[str, Any]:
    """Describe what migrate() would change without applying it."""
    with engine.connect() as conn:
        return _plan_migrations_conn(conn)


def migrate(*, allow_downgrade: bool = False) -> dict[str, Any]:
    """Create missing tables/columns and record the schema version.

    Safe to run on every startup; returns a summary of what changed. A newer
    schema version is refused unless allow_downgrade=True.
    """
    with engine.connect() as probe:
        current = _schema_version_from_conn(probe)
    if current > SCHEMA_VERSION and not allow_downgrade:
        raise RuntimeError(
            f"Database schema version {current} is newer than application version {SCHEMA_VERSION}; "
            "refusing to migrate"
        )
    # Serialize concurrent startups/migrations with an immediate SQLite write
    # lock (or PostgreSQL's default row/table lock via the transaction).
    lock_conn = engine.connect()
    try:
        lock_conn.exec_driver_sql("PRAGMA busy_timeout=30000")
        lock_conn.exec_driver_sql("BEGIN IMMEDIATE")
        current = _schema_version_from_conn(lock_conn)
        if current > SCHEMA_VERSION and not allow_downgrade:
            raise RuntimeError(
                f"Database schema version {current} is newer than application version {SCHEMA_VERSION}; "
                "refusing to migrate"
            )
        plan = _plan_migrations_conn(lock_conn)
        if not plan["would_apply"]:
            _set_version(SCHEMA_VERSION, lock_conn)
            lock_conn.commit()
            return {"schema_version": SCHEMA_VERSION, "changes": [], "database": str(engine.url)}
        changes: list[str] = []
        Base.metadata.create_all(bind=lock_conn)
        for table, columns in _ADDITIONAL_COLUMNS.items():
            if table not in _table_names():
                continue
            for name, sqlite_ddl, postgres_ddl in columns:
                if _add_column(table, name, sqlite_ddl, postgres_ddl, conn=lock_conn):
                    changes.append(f"added {table}.{name}")
        # A unique index on email is required for verification/reset lookups on
        # databases upgraded from v3; SQLite/PostgreSQL both support IF NOT EXISTS.
        try:
            lock_conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_email ON users(email)"))
        except Exception:
            # Older/limited dialects or pre-existing duplicates: migration still
            # adds the column; the API enforces uniqueness on new writes.
            pass
        for name, table, columns in _INDEXES:
            lock_conn.execute(text(
                f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({', '.join(columns)})"
            ))
        _set_version(SCHEMA_VERSION, lock_conn)
        lock_conn.commit()
        return {"schema_version": SCHEMA_VERSION, "changes": changes, "database": str(engine.url)}
    except Exception:
        lock_conn.rollback()
        raise
    finally:
        lock_conn.close()


if __name__ == "__main__":  # pragma: no cover - manual CLI
    print(migrate())