"""SQLite backup and restoration for AGROVA.

The default deployment is local SQLite. Backups use SQLite's online backup API,
so they are consistent while the app is running. Restoration replaces the
current database after writing a pre-restore safety copy and running the
idempotent migration runner. For PostgreSQL deployments use pg_dump/pg_restore
(or point AGROVA_DATABASE_URL at Postgres and adapt this module); the CLI is
intentionally explicit and never overwrites without a safety copy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import settings
from .db import engine


def _db_path() -> Path:
    url = settings.database_url
    if not url.startswith("sqlite:///"):
        raise ValueError("Backup/restore currently supports SQLite AGROVA_DATABASE_URL")
    return Path(url.removeprefix("sqlite:///"))


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    out: dict[str, int] = {}
    for table in sorted(tables):
        try:
            out[table] = int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        except Exception:
            continue
    return out


def _schema_version(conn: sqlite3.Connection) -> int:
    try:
        return int(conn.execute("SELECT version FROM schema_version").fetchone()[0])
    except Exception:
        return 0


def create_backup(dest_dir: str | Path | None = None) -> dict[str, Any]:
    """Write a consistent backup plus a JSON manifest; return its summary."""
    db = _db_path()
    if not db.exists():
        raise FileNotFoundError(f"Database not found: {db}")
    dest = Path(dest_dir) if dest_dir else settings.data_dir / "backups"
    dest.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = dest / f"agrova-{stamp}.db"
    # Avoid collisions if two backups start in the same second.
    suffix = 1
    while target.exists():
        target = dest / f"agrova-{stamp}-{suffix}.db"
        suffix += 1

    src = sqlite3.connect(db)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    check = sqlite3.connect(target)
    try:
        version = _schema_version(check)
        counts = _counts(check)
    finally:
        check.close()
    manifest = {
        "app": "AGROVA",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "database": str(db),
        "backup_file": target.name,
        "sha256": _sha256(target),
        "size_bytes": target.stat().st_size,
        "schema_version": version,
        "counts": counts,
        "note": "Synthetic/demo data is included only if present in the database; exports remain the portable record.",
    }
    manifest_path = target.with_suffix(".manifest.json")
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def verify_backup(backup_file: str | Path) -> dict[str, Any]:
    """Validate manifest SHA-256, SQLite integrity and counts before a restore."""
    source = Path(backup_file)
    manifest_path = source.with_suffix(".manifest.json")
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing backup manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    actual = _sha256(source)
    expected = manifest.get("sha256")
    if not expected or actual != expected:
        raise ValueError("Backup checksum mismatch; refusing restore")
    conn = sqlite3.connect(source)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError(f"Backup integrity check failed: {integrity}")
        version = _schema_version(conn)
        counts = _counts(conn)
        stored_counts = manifest.get("counts") or {}
        missing = {table: count for table, count in stored_counts.items() if counts.get(table) != count}
        if missing:
            raise ValueError(f"Backup counts do not match manifest: {missing}")
    finally:
        conn.close()
    return {"backup_file": str(source), "sha256": actual, "schema_version": version, "counts": counts}


def restore_backup(backup_file: str | Path, *, dispose_engine: bool = True) -> dict[str, Any]:
    """Restore a backup created by create_backup.

    A pre-restore safety copy is written next to the live database. The app
    should be restarted after restoring (or the process must call dispose and
    reconnect); for CLI use, stop the server first.
    """
    verification = verify_backup(backup_file)
    source = Path(backup_file)
    db = _db_path()
    if not db.exists():
        raise FileNotFoundError(f"Live database not found: {db}")
    safety = db.with_name(f"{db.stem}.pre-restore-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}{db.suffix}")
    shutil.copy2(db, safety)

    # Validate the backup before replacing the live file.
    check = sqlite3.connect(source)
    try:
        version = verification["schema_version"]
        counts = verification["counts"]
    finally:
        check.close()
    if version == 0:
        # A valid SQLite file may simply predate schema_version; still allow it.
        pass

    shutil.copy2(source, db)
    if dispose_engine:
        engine.dispose()
    from . import migrations

    migrations.migrate()
    return {
        "restored_from": str(source),
        "live_database": str(db),
        "pre_restore_safety_copy": str(safety),
        "schema_version": version,
        "counts": counts,
        "verified_sha256": verification["sha256"],
        "note": "Restart the application so all connections use the restored database.",
    }


logger = logging.getLogger("agrova.backup")
_cycle_lock = threading.Lock()


def prune_backups(keep: int | None = None, retain_days: int | None = None) -> dict[str, Any]:
    """Apply count/age retention to the backup directory.

    Returns the list of removed backup filenames. Backups and their manifests
    are removed as pairs; orphan manifests are cleaned up too.
    """
    keep = settings.backup_retain_backups if keep is None else max(0, int(keep))
    days = settings.backup_retain_days if retain_days is None else max(1, int(retain_days))
    directory = Path(settings.backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    now = time.time()
    cutoff = now - days * 86400
    backups = sorted(
        directory.glob("agrova-*.db"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed: list[str] = []

    def _remove_pair(db_path: Path) -> None:
        manifest = db_path.with_suffix(".manifest.json")
        for path in (db_path, manifest):
            if path.exists():
                try:
                    path.unlink()
                    removed.append(path.name)
                except OSError:
                    pass

    # Age retention first, then count retention for the remaining newest backups.
    for path in backups:
        try:
            if path.stat().st_mtime < cutoff:
                _remove_pair(path)
        except OSError:
            continue
    remaining = sorted(
        directory.glob("agrova-*.db"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for path in remaining[keep:]:
        _remove_pair(path)
    # Orphan manifests (e.g. interrupted cleanup) should not accumulate.
    for manifest in directory.glob("agrova-*.manifest.json"):
        candidate = directory / (manifest.name[: -len(".manifest.json")] + ".db")
        if not candidate.exists():
            try:
                manifest.unlink()
                removed.append(manifest.name)
            except OSError:
                pass
    return {"removed": removed, "kept": len(remaining) - max(0, len(remaining) - keep), "directory": str(directory)}


def run_backup_cycle() -> dict[str, Any]:
    """Create a backup and apply retention. Safe to call from the scheduler/CLI."""
    if not _cycle_lock.acquire(blocking=False):
        return {"skipped": True, "reason": "another backup cycle is running"}
    try:
        manifest = create_backup(settings.backup_dir)
        pruned = prune_backups()
        try:
            from . import main as app_main

            app_main.METRICS["backup_cycles_total"] += 1
        except Exception:
            pass
        logger.info(
            "backup_cycle complete file=%s schema=%s counts=%s pruned=%s",
            manifest.get("backup_file"), manifest.get("schema_version"), manifest.get("counts"), pruned.get("removed"),
        )
        return {"backup": manifest, "pruned": pruned}
    finally:
        _cycle_lock.release()


def _backup_scheduler_loop(stop_event: threading.Event, interval_seconds: int) -> None:
    while not stop_event.wait(max(60, int(interval_seconds))):
        for attempt in range(1, 4):
            try:
                run_backup_cycle()
                break
            except Exception:
                logger.exception("backup_cycle_failed attempt=%s", attempt)
                try:
                    from . import main as app_main

                    app_main.METRICS["backup_failures_total"] += 1
                except Exception:
                    pass
                if attempt < 3:
                    time.sleep(min(300, 5 * attempt))


def start_backup_scheduler() -> tuple[threading.Thread, threading.Event] | None:
    if not settings.backup_enabled:
        return None
    stop_event = threading.Event()
    thread = threading.Thread(
        target=_backup_scheduler_loop,
        args=(stop_event, settings.backup_interval_hours * 3600),
        name="agrova-backup",
        daemon=True,
    )
    thread.start()
    return thread, stop_event


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.backup")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--dir", default=None)
    r = sub.add_parser("restore")
    r.add_argument("--file", required=True)
    r.add_argument("--no-dispose", action="store_true")
    r.add_argument("--dry-run", action="store_true")
    sub.add_parser("run", help="run one backup + retention cycle")
    sub.add_parser("prune", help="apply backup retention only")
    v = sub.add_parser("verify", help="verify manifest/checksum/integrity")
    v.add_argument("--file", default=None)
    args = parser.parse_args(argv)
    if args.command == "verify" and not args.file:
        candidates = sorted(Path(settings.backup_dir).glob("agrova-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not candidates:
            print("ERROR: no backup file found; pass --file", file=sys.stderr)
            return 2
        args.file = candidates[0]

    try:
        if args.command == "backup":
            print(json.dumps(create_backup(args.dir), indent=2))
        elif args.command == "run":
            print(json.dumps(run_backup_cycle(), indent=2))
        elif args.command == "prune":
            print(json.dumps(prune_backups(), indent=2))
        elif args.command == "verify":
            print(json.dumps(verify_backup(args.file), indent=2))
        elif args.dry_run:
            print(json.dumps(verify_backup(args.file), indent=2))
        else:
            print(json.dumps(restore_backup(args.file, dispose_engine=not args.no_dispose), indent=2))
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())