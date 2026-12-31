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
import base64
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import zipfile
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


def _collect_data_files() -> list[tuple[str, Path]]:
    """Include user data artifacts (satellite, previews, mail) in full backups."""
    roots = [
        ("satellite", settings.satellite_storage_dir),
        ("previews", settings.satellite_preview_dir),
        ("mail", settings.mail_dir),
    ]
    out: list[tuple[str, Path]] = []
    for prefix, directory in roots:
        if not directory.exists():
            continue
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                out.append((f"{prefix}/{path.relative_to(directory)}".replace("\\", "/"), path))
    return out


def _full_manifest(db_path: Path, zip_path: Path, files: list[tuple[str, Path]]) -> dict[str, Any]:
    conn = sqlite3.connect(db_path)
    try:
        counts = _counts(conn)
        version = _schema_version(conn)
    finally:
        conn.close()
    file_entries = []
    for arcname, path in files:
        file_entries.append({"path": arcname, "size": path.stat().st_size, "sha256": _sha256(path)})
    manifest = {
        "app": "AGROVA",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "database": str(db_path),
        "archive": zip_path.name,
        "sha256": _sha256(zip_path),
        "size_bytes": zip_path.stat().st_size,
        "schema_version": version,
        "counts": counts,
        "files": file_entries,
        "note": "Full backup includes the SQLite database and satellite/previews/mail artifacts.",
    }
    return manifest


def _copy_database(src: Path, dst: Path) -> None:
    source = sqlite3.connect(src)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def create_full_backup(dest_dir: str | Path | None = None) -> dict[str, Any]:
    """Create a self-contained zip with the database and uploaded/preview/mail files."""
    db = _db_path()
    if not db.exists():
        raise FileNotFoundError(f"Database not found: {db}")
    dest = Path(dest_dir) if dest_dir else settings.backup_dir
    dest.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = dest / f"agrova-full-{stamp}.zip"
    suffix = 1
    while target.exists():
        target = dest / f"agrova-full-{stamp}-{suffix}.zip"
        suffix += 1
    copy_path = dest / f".{target.stem}.database.db"
    _copy_database(db, copy_path)
    files = _collect_data_files()
    try:
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(copy_path, "database.db")
            for arcname, path in files:
                zf.write(path, arcname)
            manifest_for_zip = _full_manifest(copy_path, target, files)
            # Remove the placeholder hash before embedding; the external manifest
            # carries the final archive hash.
            manifest_for_zip.pop("sha256", None)
            zf.writestr("manifest.json", json.dumps(manifest_for_zip, indent=2))
        manifest = _full_manifest(copy_path, target, files)
        manifest["archive"] = target.name
        manifest["backup_file"] = str(target)
        manifest["sha256"] = _sha256(target)
        target.with_suffix(".manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    finally:
        try:
            copy_path.unlink()
        except OSError:
            pass
    return manifest


def _read_full_manifest(source: Path) -> dict[str, Any]:
    manifest_path = source.with_suffix(".manifest.json")
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing full backup manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    actual = _sha256(source)
    if manifest.get("sha256") != actual:
        raise ValueError("Full backup checksum mismatch; refusing restore")
    return manifest


def _verify_zip_manifest(zip_path: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    with zipfile.ZipFile(zip_path) as zf:
        bad = zf.testzip()
        if bad is not None:
            raise ValueError(f"Full backup archive entry corrupt: {bad}")
        inner = json.loads(zf.read("manifest.json"))
        if inner.get("counts") != manifest.get("counts"):
            raise ValueError("Full backup counts do not match manifest")
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "database.db"
            db_path.write_bytes(zf.read("database.db"))
            check = sqlite3.connect(db_path)
            try:
                if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Full backup integrity check failed")
                counts = _counts(check)
            finally:
                check.close()
            if counts != manifest.get("counts"):
                raise ValueError("Full backup database counts do not match manifest")
            if inner.get("schema_version") != manifest.get("schema_version"):
                raise ValueError("Full backup schema version mismatch")
            for entry in manifest.get("files", []):
                member = entry["path"]
                if member.startswith("/") or ".." in Path(member).parts:
                    raise ValueError(f"Unsafe full backup member: {member}")
                data = zf.read(member)
                if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
                    raise ValueError(f"Full backup file checksum mismatch: {member}")
    return {"backup_file": str(zip_path), "sha256": manifest["sha256"], "schema_version": manifest["schema_version"], "counts": manifest["counts"], "files": len(manifest.get("files", []))}


def verify_full_backup(backup_file: str | Path) -> dict[str, Any]:
    source = Path(backup_file)
    manifest = _read_full_manifest(source)
    return _verify_zip_manifest(source, manifest)


def _safe_extract(zf: zipfile.ZipFile, destination: Path) -> None:
    for member in zf.infolist():
        name = member.filename
        if name.startswith("/") or ".." in Path(name).parts:
            raise ValueError(f"Unsafe backup member: {name}")
        zf.extract(member, destination)


def _restore_zip(zip_path: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    db = _db_path()
    if not db.exists():
        raise FileNotFoundError(f"Live database not found: {db}")
    safety = db.with_name(f"{db.stem}.pre-restore-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}{db.suffix}")
    shutil.copy2(db, safety)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        with zipfile.ZipFile(zip_path) as zf:
            _safe_extract(zf, tmp_path)
        restored_db = tmp_path / "database.db"
        shutil.copy2(restored_db, db)
        # Restore data files into the data root, preserving relative paths.
        data_root = Path(settings.database_url.removeprefix("sqlite:///")).parent
        for entry in manifest.get("files", []):
            member = tmp_path / entry["path"]
            if not member.exists():
                raise ValueError(f"Full backup file missing: {entry['path']}")
            target = data_root / entry["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(member, target)
    if engine.dispose:
        engine.dispose()
    from . import migrations

    migrations.migrate()
    return {
        "restored_from": str(zip_path),
        "live_database": str(db),
        "pre_restore_safety_copy": str(safety),
        "schema_version": manifest["schema_version"],
        "counts": manifest["counts"],
        "files_restored": len(manifest.get("files", [])),
        "verified_sha256": manifest["sha256"],
        "note": "Restart the application so all connections use the restored database.",
    }


def restore_full_backup(backup_file: str | Path, *, dispose_engine: bool = True) -> dict[str, Any]:
    verification = verify_full_backup(backup_file)
    report = _restore_zip(Path(backup_file), json.loads(Path(backup_file).with_suffix(".manifest.json").read_text(encoding="utf-8")))
    if not dispose_engine:
        engine.dispose()
    return report


def _derive_fernet_key(password: str, salt: bytes) -> bytes:
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    key = Scrypt(salt=salt, length=32, n=2 ** 14, r=8, p=1).derive(password.encode("utf-8"))
    return Fernet(base64.urlsafe_b64encode(key))


def create_encrypted_backup(password: str, dest_dir: str | Path | None = None) -> dict[str, Any]:
    if len(password) < 8:
        raise ValueError("Encryption password must be at least 8 characters")
    source = create_full_backup(dest_dir)
    zip_path = Path(source["backup_file"])
    salt = os.urandom(16)
    token = _derive_fernet_key(password, salt).encrypt(zip_path.read_bytes())
    dest = zip_path.parent
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = dest / f"agrova-enc-{stamp}.enc"
    suffix = 1
    while target.exists():
        target = dest / f"agrova-enc-{stamp}-{suffix}.enc"
        suffix += 1
    target.write_bytes(token)
    manifest = {
        "app": "AGROVA",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "encrypted": True,
        "algorithm": "Fernet",
        "kdf": "scrypt",
        "salt": salt.hex(),
        "sha256": hashlib.sha256(token).hexdigest(),
        "size_bytes": target.stat().st_size,
        "source_backup": source["backup_file"],
        "source_sha256": source["sha256"],
        "schema_version": source["schema_version"],
        "counts": source["counts"],
        "files": source["files"],
        "note": "Encrypted full backup; decrypt with the same password.",
    }
    target.with_suffix(".manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _decrypt_backup(source: Path, password: str) -> tuple[Path, dict[str, Any]]:
    manifest_path = source.with_suffix(".manifest.json")
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing encrypted backup manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not manifest.get("encrypted"):
        raise ValueError("Not an encrypted backup")
    actual = _sha256(source)
    if manifest.get("sha256") != actual:
        raise ValueError("Encrypted backup checksum mismatch; refusing restore")
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    salt = bytes.fromhex(manifest["salt"])
    key = Scrypt(salt=salt, length=32, n=2 ** 14, r=8, p=1).derive(password.encode("utf-8"))
    fernet = Fernet(base64.urlsafe_b64encode(key))
    try:
        zip_bytes = fernet.decrypt(source.read_bytes())
    except Exception as exc:
        raise ValueError("Wrong encryption password or corrupt encrypted backup") from exc
    tmp = Path(tempfile.mkdtemp(prefix="agrova-enc-"))
    zip_path = tmp / "backup.zip"
    zip_path.write_bytes(zip_bytes)
    # The archive carries its own manifest; read it for verification.
    with zipfile.ZipFile(zip_path) as zf:
        inner = json.loads(zf.read("manifest.json"))
    return zip_path, {**manifest, "sha256": manifest["sha256"], "_inner": inner, "_tmp": str(tmp)}


def verify_encrypted_backup(backup_file: str | Path, password: str) -> dict[str, Any]:
    source = Path(backup_file)
    zip_path, manifest = _decrypt_backup(source, password)
    try:
        inner = manifest["_inner"]
        outer = {**manifest, "counts": inner["counts"], "schema_version": inner["schema_version"], "files": inner["files"]}
        return _verify_zip_manifest(zip_path, outer)
    finally:
        shutil.rmtree(manifest.get("_tmp", ""), ignore_errors=True)


def restore_encrypted_backup(backup_file: str | Path, password: str, *, dispose_engine: bool = True) -> dict[str, Any]:
    source = Path(backup_file)
    zip_path, manifest = _decrypt_backup(source, password)
    try:
        inner = manifest["_inner"]
        outer = {**manifest, "counts": inner["counts"], "schema_version": inner["schema_version"], "files": inner["files"]}
        report = _restore_zip(zip_path, outer)
    finally:
        shutil.rmtree(manifest.get("_tmp", ""), ignore_errors=True)
    if not dispose_engine:
        engine.dispose()
    return report


def _offsite_send(manifest: dict[str, Any]) -> dict[str, Any]:
    import urllib.error
    import urllib.request

    if not settings.backup_offsite_url:
        return {"sent": False, "reason": "not_configured"}
    headers = {"Content-Type": "application/json", "User-Agent": "AGROVA/2.0"}
    if settings.backup_offsite_token:
        headers["Authorization"] = f"Bearer {settings.backup_offsite_token}"
    request = urllib.request.Request(
        settings.backup_offsite_url, data=json.dumps(manifest).encode("utf-8"),
        headers=headers, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return {"sent": True, "status": getattr(response, "status", 200)}
    except Exception as exc:
        logger.warning("backup_offsite_failed url=%s error=%s", settings.backup_offsite_url, exc)
        return {"sent": False, "error": str(exc)}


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
        offsite = _offsite_send(manifest)
        try:
            from . import main as app_main

            app_main.METRICS["backup_cycles_total"] += 1
        except Exception:
            pass
        logger.info(
            "backup_cycle complete file=%s schema=%s counts=%s pruned=%s",
            manifest.get("backup_file"), manifest.get("schema_version"), manifest.get("counts"), pruned.get("removed"),
        )
        return {"backup": manifest, "pruned": pruned, "offsite": offsite}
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
    b.add_argument("--full", action="store_true", help="include satellite/previews/mail files")
    b.add_argument("--encrypt", default=None, help="encrypt the full backup with this password")
    r = sub.add_parser("restore")
    r.add_argument("--file", required=True)
    r.add_argument("--password", default=None)
    r.add_argument("--no-dispose", action="store_true")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--full", action="store_true", help="restore a full zip backup")
    sub.add_parser("run", help="run one backup + retention cycle")
    sub.add_parser("prune", help="apply backup retention only")
    v = sub.add_parser("verify", help="verify manifest/checksum/integrity")
    v.add_argument("--file", default=None)
    v.add_argument("--password", default=None)
    v.add_argument("--full", action="store_true", help="verify a full zip backup")
    v.add_argument("--encrypted", action="store_true", help="verify an encrypted full backup")
    args = parser.parse_args(argv)
    if args.command == "verify" and not args.file:
        candidates = sorted(Path(settings.backup_dir).glob("agrova-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not candidates:
            print("ERROR: no backup file found; pass --file", file=sys.stderr)
            return 2
        args.file = candidates[0]

    try:
        if args.command == "backup":
            if args.encrypt:
                print(json.dumps(create_encrypted_backup(args.encrypt, args.dir), indent=2))
            elif args.full:
                print(json.dumps(create_full_backup(args.dir), indent=2))
            else:
                print(json.dumps(create_backup(args.dir), indent=2))
        elif args.command == "run":
            print(json.dumps(run_backup_cycle(), indent=2))
        elif args.command == "prune":
            print(json.dumps(prune_backups(), indent=2))
        elif args.command == "verify":
            if args.file is None:
                if args.encrypted:
                    candidates = sorted(Path(settings.backup_dir).glob("agrova-enc-*.enc"), key=lambda p: p.stat().st_mtime, reverse=True)
                else:
                    candidates = sorted(Path(settings.backup_dir).glob("agrova-full-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
                if not candidates:
                    print("ERROR: no backup file found; pass --file", file=sys.stderr)
                    return 2
                args.file = candidates[0]
            if args.encrypted:
                print(json.dumps(verify_encrypted_backup(args.file, args.password or ""), indent=2))
            elif args.full:
                print(json.dumps(verify_full_backup(args.file), indent=2))
            else:
                print(json.dumps(verify_backup(args.file), indent=2))
        elif args.dry_run:
            if args.full:
                print(json.dumps(verify_full_backup(args.file), indent=2))
            else:
                print(json.dumps(verify_backup(args.file), indent=2))
        elif args.full:
            print(json.dumps(restore_full_backup(args.file), indent=2))
        elif args.password:
            print(json.dumps(restore_encrypted_backup(args.file, args.password, dispose_engine=not args.no_dispose), indent=2))
        else:
            print(json.dumps(restore_backup(args.file, dispose_engine=not args.no_dispose), indent=2))
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())