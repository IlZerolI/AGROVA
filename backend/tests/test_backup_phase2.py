"""Full/encrypted backup and restore verification."""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app import backup, migrations
from app.config import settings


def test_full_backup_includes_files_and_roundtrips(tmp_path, monkeypatch):
    preview = settings.satellite_preview_dir / "retention-test.png"
    preview.parent.mkdir(parents=True, exist_ok=True)
    preview.write_bytes(b"preview-bytes")
    backup_dir = tmp_path / "backups"
    manifest = backup.create_full_backup(backup_dir)
    source = backup_dir / manifest["archive"]
    assert source.exists()
    assert manifest["files"]
    assert any(p["path"].startswith("previews/") for p in manifest["files"])

    report = backup.verify_full_backup(source)
    assert report["counts"] == manifest["counts"]

    # Restore into an isolated live DB/filesystem instead of the test database.
    live_db = tmp_path / "live.db"
    live_db.parent.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(live_db).close()
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{live_db}")
    engine = create_engine(f"sqlite:///{live_db}")
    monkeypatch.setattr(backup, "_db_path", lambda: live_db)
    monkeypatch.setattr(backup, "engine", engine)
    monkeypatch.setattr(migrations, "engine", engine)

    restored = backup.restore_full_backup(source)
    assert restored["counts"] == manifest["counts"]
    assert restored["files_restored"] == len(manifest["files"])
    assert restored["pre_restore_safety_copy"].endswith(".db")


def test_encrypted_backup_roundtrip_and_wrong_password(tmp_path, monkeypatch):
    backup_dir = tmp_path / "enc-backups"
    manifest = backup.create_encrypted_backup("correct-horse-battery", backup_dir)
    # The encrypted manifest does not expose the .enc filename; locate it.
    enc_files = list(backup_dir.glob("agrova-enc-*.enc"))
    assert len(enc_files) == 1
    source = enc_files[0]
    report = backup.verify_encrypted_backup(source, "correct-horse-battery")
    assert report["counts"] == manifest["counts"]
    with pytest.raises(ValueError, match="Wrong encryption password"):
        backup.verify_encrypted_backup(source, "wrong-password")

    live_db = tmp_path / "enc-live.db"
    sqlite3.connect(live_db).close()
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{live_db}")
    engine = create_engine(f"sqlite:///{live_db}")
    monkeypatch.setattr(backup, "_db_path", lambda: live_db)
    monkeypatch.setattr(backup, "engine", engine)
    monkeypatch.setattr(migrations, "engine", engine)
    restored = backup.restore_encrypted_backup(source, "correct-horse-battery")
    assert restored["counts"] == manifest["counts"]
    assert restored["files_restored"] == len(manifest["files"])


def test_offsite_hook_sends_manifest(monkeypatch):
    import urllib.request

    monkeypatch.setattr(settings, "backup_offsite_url", "https://offsite.example/backup")
    monkeypatch.setattr(settings, "backup_offsite_token", "token")
    seen = {}

    class Response:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_request(request, timeout=None):
        seen["body"] = request.data
        seen["headers"] = request.headers
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_request)
    result = backup._offsite_send({"hello": "world"})
    assert result["sent"] is True
    assert seen["headers"]["Authorization"] == "Bearer token"
    assert b'"hello"' in seen["body"]


def test_maintenance_retention_removes_only_old_files(tmp_path, monkeypatch):
    from app import maintenance

    log_dir = Path(settings.database_url.removeprefix("sqlite:///")).parent / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    old_log = log_dir / "agrova.log.1"
    old_log.write_text("old")
    old_time = time.time() - 100 * 86400
    os.utime(old_log, (old_time, old_time))
    active_log = log_dir / "agrova.log"
    active_log.write_text("active")
    old_preview = settings.satellite_preview_dir / "old.png"
    old_preview.write_text("old")
    os.utime(old_preview, (old_time, old_time))
    new_preview = settings.satellite_preview_dir / "new.png"
    new_preview.write_text("new")

    monkeypatch.setattr(settings, "log_retention_days", 30)
    monkeypatch.setattr(settings, "preview_retention_days", 30)
    result = maintenance.run_maintenance()
    assert result["logs_removed"] == 1
    assert result["previews_removed"] == 1
    assert old_log.exists() is False
    assert active_log.exists() is True
    assert old_preview.exists() is False
    assert new_preview.exists() is True