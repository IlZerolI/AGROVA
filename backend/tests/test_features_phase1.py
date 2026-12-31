"""Feature verification for auth sessions/recovery codes, audit integrity,
provider metrics/tracing, JSON logs and preview conditional requests."""
from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path

from app.mfa import current_totp
from app.request_context import set_request_id
from app.models import AuditLog, MfaRecoveryCode, SatelliteScene, utcnow
from app import stac
from app.config import settings
from app.db import SessionLocal
from app.main import JsonFormatter


def _login(client, username, password):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def test_session_list_and_revoke_one_device(client, auth):
    first = _login(client, auth["username"], auth["password"])
    second = _login(client, auth["username"], auth["password"])
    listed = client.get("/api/auth/sessions", headers={"Authorization": f"Bearer {first['access_token']}"})
    assert listed.status_code == 200, listed.text
    payload = listed.json()
    assert len(payload["sessions"]) >= 2
    assert sum(1 for s in payload["sessions"] if s["current"]) == 1
    other = next(s for s in payload["sessions"] if not s["current"])
    revoked = client.delete(
        f"/api/auth/sessions/{other['jti']}",
        headers={"Authorization": f"Bearer {first['access_token']}"},
    )
    assert revoked.status_code == 200, revoked.text
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {second['access_token']}"}).status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {first['access_token']}"}).status_code == 200


def test_recovery_codes_single_use_and_hashed(client, auth):
    password = auth["password"]
    setup = client.post("/api/auth/2fa/setup", headers=auth["headers"])
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]

    def code(offset=0):
        return current_totp(secret, step_offset=offset)

    enabled = client.post("/api/auth/2fa/enable", headers=auth["headers"],
                          json={"password": password, "code": code(0)})
    assert enabled.status_code == 200, enabled.text

    mfa = client.post("/api/auth/login", json={"username": auth["username"], "password": password})
    assert mfa.status_code == 200 and mfa.json()["mfa_required"] is True
    verified = None
    for offset in range(4):
        candidate = client.post("/api/auth/mfa/verify", json={
            "mfa_token": mfa.json()["mfa_token"], "code": code(offset),
        })
        if candidate.status_code == 200:
            verified = candidate
            break
    assert verified is not None, "MFA verification failed for all recent TOTP steps"
    fresh = {"Authorization": f"Bearer {verified.json()['access_token']}"}

    issued = client.post("/api/auth/2fa/recovery-codes", headers=fresh, json={"password": password})
    assert issued.status_code == 200, issued.text
    codes = issued.json()["codes"]
    assert len(codes) == 10

    # The raw code must not be recoverable from the database.
    with SessionLocal() as db:
        rows = db.query(MfaRecoveryCode).all()
        assert rows
        assert all(row.code_hash != code for row in rows for code in codes)
        assert all(len(row.code_hash) == 64 for row in rows)

    first_login = client.post("/api/auth/login", json={"username": auth["username"], "password": password})
    assert first_login.status_code == 200 and first_login.json()["mfa_required"] is True
    used = client.post("/api/auth/mfa/verify", json={
        "mfa_token": first_login.json()["mfa_token"], "code": codes[0],
    })
    assert used.status_code == 200, used.text
    replay = client.post("/api/auth/mfa/verify", json={
        "mfa_token": first_login.json()["mfa_token"], "code": codes[0],
    })
    assert replay.status_code == 401


def test_audit_hash_chain_detects_tampering(client, auth):
    client.get("/api/farms", headers=auth["headers"])
    integrity = client.get("/api/audit/integrity", headers=auth["headers"])
    assert integrity.status_code == 200
    assert integrity.json()["ok"] is True, integrity.text

    me = client.get("/api/auth/me", headers=auth["headers"]).json()
    with SessionLocal() as db:
        row = db.query(AuditLog).filter(AuditLog.user_id == me["id"]).order_by(AuditLog.seq.desc()).first()
        assert row is not None and row.audit_hash
        row.audit_hash = "tampered"
        db.commit()

    after = client.get("/api/audit/integrity", headers=auth["headers"])
    assert after.status_code == 200
    assert after.json()["ok"] is False
    assert after.json()["issue_count"] >= 1


def test_provider_retry_counters_and_metrics(client, monkeypatch):
    import io
    import urllib.error

    calls = 0

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"features":[]}'

    def fake_urlopen(request, timeout=None):
        nonlocal calls
        calls += 1
        assert request.headers.get("X-request-id") or request.headers.get("X-Request-id")
        if calls == 1:
            raise urllib.error.HTTPError(request.full_url, 503, "unavailable", None, io.BytesIO(b"try later"))
        return FakeResponse()

    monkeypatch.setattr(stac.urllib.request, "urlopen", fake_urlopen)
    set_request_id("test-request-id")
    data = stac._request_json("https://example.invalid/search", timeout=2)
    assert data == {"features": []}
    assert calls >= 2

    metrics = client.get("/api/metrics")
    assert metrics.status_code == 200
    body = metrics.text
    assert "agrova_provider_retries_total" in body
    assert "agrova_provider_calls_total" in body


def test_json_formatter_includes_request_id():
    record = logging.LogRecord("agrova", logging.INFO, __file__, 1, "request test", None, None)
    record.request_id = "req-123"
    payload = json.loads(JsonFormatter().format(record))
    assert payload["request_id"] == "req-123"
    assert payload["message"] == "request test"


def test_preview_etag_and_304(client, auth):
    # Create a minimal field/scene/preview without needing real raster processing.
    login = _login(client, auth["username"], auth["password"])
    headers = {"Authorization": f"Bearer {login['access_token']}"}
    farm = client.post("/api/farms", json={"name": "ETag Farm", "region": "Test"}, headers=headers).json()
    field = client.post(
        f"/api/farms/{farm['id']}/fields",
        json={"name": "ETag Field", "description": "", "geometry": {
            "type": "Polygon",
            "coordinates": [[[18.4, 43.5], [18.401, 43.5], [18.401, 43.501], [18.4, 43.501], [18.4, 43.5]]],
        }},
        headers=headers,
    ).json()
    scene_id = uuid.uuid4().hex
    settings.satellite_preview_dir.mkdir(parents=True, exist_ok=True)
    preview = settings.satellite_preview_dir / f"{scene_id}_ndvi.png"
    preview.write_bytes(b"\x89PNG\r\n\x1a\n" + b"fake-png-bytes" * 8)
    with SessionLocal() as db:
        db.add(SatelliteScene(
            id=scene_id, field_id=field["id"], provider="manual-upload", scene_id="etag-scene",
            acquired_at=utcnow(), bands=["B04", "B08"], status="AVAILABLE",
        ))
        db.commit()
    first = client.get(f"/api/satellite/scenes/{scene_id}/preview.png", headers=headers)
    assert first.status_code == 200
    etag = first.headers["etag"]
    assert etag.startswith('"')
    assert "max-age=" in first.headers["cache-control"]
    assert first.headers["last-modified"].endswith("GMT")
    conditional = client.get(
        f"/api/satellite/scenes/{scene_id}/preview.png",
        headers={**headers, "If-None-Match": etag},
    )
    assert conditional.status_code == 304
    assert conditional.headers["etag"] == etag


def test_concurrent_migrations_complete(tmp_path, monkeypatch):
    import threading
    from sqlalchemy import create_engine

    from app import migrations

    db_path = tmp_path / "concurrent.db"
    engine = create_engine(f"sqlite:///{db_path}")
    monkeypatch.setattr(migrations, "engine", engine)
    barrier = threading.Barrier(4)
    results: list[dict] = []
    errors: list[Exception] = []

    def worker():
        try:
            barrier.wait(timeout=10)
            results.append(migrations.migrate())
        except Exception as exc:  # pragma: no cover - diagnostic
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors, errors
    assert len(results) == 4
    assert all(r["schema_version"] == 6 for r in results)
    with engine.connect() as conn:
        assert int(conn.execute(__import__("sqlalchemy").text("SELECT version FROM schema_version")).scalar()) == 6


def test_migration_creates_list_indexes(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect

    from app import migrations

    engine = create_engine(f"sqlite:///{tmp_path / 'indexed.db'}")
    monkeypatch.setattr(migrations, "engine", engine)
    migrations.migrate()
    indexes = set()
    for table in ["weather_history", "recommendation_runs", "field_reports", "report_revisions",
                 "notifications", "alert_events", "background_jobs"]:
        indexes.update(index["name"] for index in inspect(engine).get_indexes(table))
    required = {
        "ix_weather_history_field_date", "ix_recommendation_runs_field_created",
        "ix_field_reports_field_created", "ix_report_revisions_report_version",
        "ix_notifications_user_read", "ix_alert_events_rule_created",
        "ix_background_jobs_user_status_created",
    }
    assert required.issubset(indexes)