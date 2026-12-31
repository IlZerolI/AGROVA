"""Production-readiness tests: shared rate limiting, TOTP MFA, email
verification, password reset/session revocation, backup scheduling/retention,
and the shared counter across processes/clients.
"""
from __future__ import annotations

import os
import shutil
import time
from datetime import timedelta
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import backup, maintenance, mfa
from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import AuthToken, RateLimitBucket, RevokedToken, User, utcnow_naive


def _register(client, username: str, email: str | None = None, password: str = "Passw0rd123"):
    payload = {
        "username": username,
        "password": password,
        "display_name": username,
    }
    if email:
        payload["email"] = email
    r = client.post("/api/auth/register", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def test_shared_rate_limit_across_testclients(client, monkeypatch):
    import app.main as main
    from app.ratelimit import rate_limiter

    rate_limiter.reset()
    monkeypatch.setattr(main, "RATE_LIMIT_PER_MINUTE", 2)
    second = TestClient(app)
    try:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/health").status_code == 200
        # Same DB/key => the second process sees the exhausted budget.
        assert second.get("/api/health").status_code == 429
    finally:
        second.close()
        rate_limiter.reset()


def test_2fa_setup_enable_login_replay_and_disable(client):
    username = "mfa_" + os.urandom(4).hex()
    password = "Passw0rd123"
    registered = _register(client, username, password=password)
    headers = {"Authorization": f"Bearer {registered['access_token']}"}
    user_id = registered["user"]["id"]

    setup = client.post("/api/auth/2fa/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    code = mfa.current_totp(secret)
    enabled = client.post(
        "/api/auth/2fa/enable",
        headers=headers,
        json={"password": password, "code": code},
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["enabled"] is True

    # Move the replay cursor back so the current code is a fresh step for the
    # login challenge; the replay window is covered by the direct mfa test below.
    with SessionLocal() as db:
        user = db.get(User, user_id)
        user.totp_last_step = 0
        db.commit()

    challenged = client.post("/api/auth/login", json={"username": username, "password": password})
    assert challenged.status_code == 200, challenged.text
    assert challenged.json()["mfa_required"] is True
    mfa_token = challenged.json()["mfa_token"]

    verified = client.post(
        "/api/auth/mfa/verify", json={"mfa_token": mfa_token, "code": code}
    )
    assert verified.status_code == 200, verified.text
    access = verified.json()["access_token"]
    auth_headers = {"Authorization": f"Bearer {access}"}
    me = client.get("/api/auth/me", headers=auth_headers)
    assert me.status_code == 200
    assert me.json()["totp_enabled"] is True

    # Replay of the same MFA step/token is rejected.
    replay = client.post("/api/auth/mfa/verify", json={"mfa_token": mfa_token, "code": code})
    assert replay.status_code == 401

    disabled = client.post(
        "/api/auth/2fa/disable", headers=auth_headers, json={"password": password}
    )
    assert disabled.status_code == 200
    old_after_disable = client.get("/api/auth/me", headers=auth_headers)
    assert old_after_disable.status_code == 401
    login = client.post("/api/auth/login", json={"username": username, "password": password})
    assert login.status_code == 200
    assert "access_token" in login.json()
    assert "mfa_required" not in login.json() or login.json()["mfa_required"] is False


def test_totp_replay_is_rejected_at_primitive_level():
    secret = mfa.generate_totp_secret()
    code = mfa.current_totp(secret)
    step = mfa.verify_totp(secret, code, last_step=None)
    assert step is not None
    assert mfa.verify_totp(secret, code, last_step=step) is None
    assert mfa.verify_totp(secret, "000000", last_step=None) is None


def test_email_verification_requires_link_before_login(client, monkeypatch):
    monkeypatch.setattr(settings, "require_email_verification", True)
    email = f"verify_{os.urandom(4).hex()}@example.com"
    registered = client.post(
        "/api/auth/register",
        json={
            "username": "verify_" + os.urandom(4).hex(),
            "password": "Passw0rd123",
            "display_name": "Verify User",
            "email": email,
        },
    )
    assert registered.status_code == 200, registered.text
    body = registered.json()
    assert body.get("requires_email_verification") is True
    verification_url = body.get("verification_url")
    assert verification_url and "token=" in verification_url
    token = parse_qs(verification_url.split("?", 1)[1])["token"][0]

    login_blocked = client.post("/api/auth/login", json={"username": body["user"]["username"], "password": "Passw0rd123"})
    assert login_blocked.status_code == 200
    assert login_blocked.json().get("requires_email_verification") is True

    confirmed = client.post("/api/auth/email-verify/confirm", json={"token": token})
    assert confirmed.status_code == 200, confirmed.text
    login_ok = client.post("/api/auth/login", json={"username": body["user"]["username"], "password": "Passw0rd123"})
    assert login_ok.status_code == 200, login_ok.text
    assert "access_token" in login_ok.json()


def test_password_reset_revokes_sessions_and_tokens(client):
    email = f"reset_{os.urandom(4).hex()}@example.com"
    username = "reset_" + os.urandom(4).hex()
    old_password = "OldPassw0rd123"
    registered = _register(client, username, email=email, password=old_password)
    old_access = registered["access_token"]

    request = client.post("/api/auth/password-reset/request", json={"email": email})
    assert request.status_code == 200, request.text
    reset_url = request.json()["reset_url"]
    token = parse_qs(reset_url.split("?", 1)[1])["token"][0]

    # Old session is revoked by the token-version bump.
    old_me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_access}"})
    # The reset happens next, so check revocation after confirming below.

    confirmed = client.post(
        "/api/auth/password-reset/confirm",
        json={"token": token, "new_password": "NewPassw0rd123"},
    )
    assert confirmed.status_code == 200, confirmed.text

    old_me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_access}"})
    assert old_me.status_code == 401
    old_login = client.post("/api/auth/login", json={"username": username, "password": old_password})
    assert old_login.status_code == 401
    new_login = client.post("/api/auth/login", json={"username": username, "password": "NewPassw0rd123"})
    assert new_login.status_code == 200, new_login.text
    assert "access_token" in new_login.json()

    reuse = client.post(
        "/api/auth/password-reset/confirm",
        json={"token": token, "new_password": "AnotherPassw0rd123"},
    )
    assert reuse.status_code == 400


def test_satellite_tif_ingest_valid_and_invalid(client, auth, new_field, tmp_path):
    pytest.importorskip("rasterio")
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    _farm, field = new_field("GeoTIFF Field")
    headers = auth["headers"]
    path = tmp_path / "scene.tif"
    red = np.full((8, 8), 0.20, dtype="float32")
    nir = np.full((8, 8), 0.60, dtype="float32")
    with rasterio.open(
        path, "w", driver="GTiff", height=8, width=8, count=2, dtype="float32",
        crs="EPSG:32633", transform=from_origin(0, 0, 1, 1),
    ) as dst:
        dst.write(red, 1)
        dst.write(nir, 2)
        dst.set_band_description(1, "red")
        dst.set_band_description(2, "nir")

    ok = client.post(
        f"/api/fields/{field['id']}/satellite/ingest-tif",
        headers=headers,
        files={"file": ("scene.tif", path.read_bytes(), "image/tiff")},
        data={"provider": "manual-upload", "acquired_at": "2026-06-01T00:00:00Z", "cloud_cover": "0"},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["indices"]["ndvi"]["mean"] == pytest.approx(0.5, abs=1e-6)
    assert body["preview_url"]
    assert client.get(f"/api/fields/{field['id']}/satellite/scenes", headers=headers).json()["count"] == 1

    bad = client.post(
        f"/api/fields/{field['id']}/satellite/ingest-tif",
        headers=headers,
        files={"file": ("bad.tif", b"not a geotiff", "image/tiff")},
        data={"provider": "manual-upload"},
    )
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "invalid_raster"


def test_logout_revokes_and_logout_all_invalidates_sessions(client):
    username = "logout_" + os.urandom(4).hex()
    password = "Passw0rd123"
    registered = _register(client, username, password=password)
    headers = {"Authorization": f"Bearer {registered['access_token']}"}
    assert client.get("/api/auth/me", headers=headers).status_code == 200

    assert client.post("/api/auth/logout", headers=headers).status_code == 200
    assert client.get("/api/auth/me", headers=headers).status_code == 401

    # A second session can be revoked for every device.
    second = client.post("/api/auth/login", json={"username": username, "password": password}).json()
    second_headers = {"Authorization": f"Bearer {second['access_token']}"}
    assert client.post("/api/auth/logout-all", headers=second_headers).status_code == 200
    assert client.get("/api/auth/me", headers=second_headers).status_code == 401
    assert client.get("/api/auth/me", headers=headers).status_code == 401


def test_password_change_requires_current_password_and_revokes_sessions(client):
    username = "change_" + os.urandom(4).hex()
    old_password = "OldPassw0rd123"
    registered = _register(client, username, password=old_password)
    headers = {"Authorization": f"Bearer {registered['access_token']}"}

    bad = client.post(
        "/api/auth/password-change",
        headers=headers,
        json={"current_password": "wrongpass", "new_password": "NewPassw0rd123"},
    )
    assert bad.status_code == 401

    changed = client.post(
        "/api/auth/password-change",
        headers=headers,
        json={"current_password": old_password, "new_password": "NewPassw0rd123"},
    )
    assert changed.status_code == 200, changed.text
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    assert client.post("/api/auth/login", json={"username": username, "password": old_password}).status_code == 401
    new_login = client.post("/api/auth/login", json={"username": username, "password": "NewPassw0rd123"})
    assert new_login.status_code == 200
    assert "access_token" in new_login.json()


def test_account_export_and_delete(client):
    username = "account_" + os.urandom(4).hex()
    password = "Passw0rd123"
    registered = _register(client, username, password=password)
    headers = {"Authorization": f"Bearer {registered['access_token']}"}

    bad = client.post("/api/account/export", headers=headers, json={"password": "wrongpass"})
    assert bad.status_code == 401
    exported = client.post("/api/account/export", headers=headers, json={"password": password})
    assert exported.status_code == 200, exported.text
    assert exported.json()["data"]["user"]["username"] == username

    changed = client.post(
        "/api/auth/password-change",
        headers=headers,
        json={"current_password": password, "new_password": "NewPassw0rd123"},
    )
    assert changed.status_code == 200
    headers = {"Authorization": f"Bearer {client.post('/api/auth/login', json={'username': username, 'password': 'NewPassw0rd123'}).json()['access_token']}"}
    audit = client.get("/api/audit", headers=headers)
    assert audit.status_code == 200
    assert any(row["action"] == "auth.password_changed" for row in audit.json())
    csv_export = client.get("/api/audit/export", headers=headers, params={"format": "csv"})
    assert csv_export.status_code == 200
    assert "text/csv" in csv_export.headers["content-type"]
    assert "password_changed" in csv_export.text

    wrong_confirm = client.post(
        "/api/account/delete", headers=headers, json={"password": "NewPassw0rd123", "confirm": "not-me"}
    )
    assert wrong_confirm.status_code == 400
    deleted = client.post("/api/account/delete", headers=headers, json={"password": "NewPassw0rd123", "confirm": username})
    assert deleted.status_code == 200, deleted.text
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    assert client.post("/api/auth/login", json={"username": username, "password": "NewPassw0rd123"}).status_code == 401


def test_maintenance_prunes_expired_rows_only(client):
    username = "maintenance_" + os.urandom(4).hex()
    registered = _register(client, username)
    now = utcnow_naive()
    with SessionLocal() as db:
        db.execute(delete(RateLimitBucket))
        user = db.execute(select(User).where(User.username == username)).scalar_one()
        db.add(AuthToken(
            id="old-token", user_id=user.id, token_hash="old-token-hash",
            purpose="email_verify", expires_at=now - timedelta(days=8),
            used_at=now - timedelta(days=9),
        ))
        db.add(RevokedToken(jti="old-revoked", user_id=user.id, expires_at=now - timedelta(days=1)))
        db.add(RateLimitBucket(key="old", window_start=int(now.timestamp()) - 200, count=1,
                              updated_at=now - timedelta(days=1)))
        db.add(RateLimitBucket(key="new", window_start=int(now.timestamp()), count=1, updated_at=now))
        db.commit()

    result = maintenance.run_maintenance()
    assert result["auth_tokens_removed"] == 1
    assert result["revoked_tokens_removed"] == 1
    assert result["rate_limits_removed"] == 1
    with SessionLocal() as db:
        assert db.get(AuthToken, "old-token") is None
        assert db.get(RevokedToken, "old-revoked") is None
        assert db.get(RateLimitBucket, "new") is not None


def test_backup_checksum_rejects_tamper(tmp_path):
    manifest = backup.create_backup(tmp_path / "backups")
    backup_file = tmp_path / "backups" / manifest["backup_file"]
    with backup_file.open("ab") as fh:
        fh.write(b"tamper")
    with pytest.raises(ValueError, match="checksum"):
        backup.verify_backup(backup_file)


def test_backup_cycle_and_retention(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "backup_dir", tmp_path / "backups")
    result = backup.run_backup_cycle()
    assert "backup" in result
    manifest = result["backup"]
    assert manifest["counts"]["users"] >= 1
    backup_file = tmp_path / "backups" / manifest["backup_file"]
    assert backup_file.exists() and backup_file.with_suffix(".manifest.json").exists()

    # Create older copies and apply count retention; only the newest two remain.
    backups = sorted((tmp_path / "backups").glob("agrova-*.db"), key=lambda p: p.stat().st_mtime)
    assert len(backups) >= 1
    newest = backups[-1]
    for index in range(3):
        copy = tmp_path / "backups" / f"agrova-old{index}.db"
        shutil.copy2(newest, copy)
        shutil.copy2(newest.with_suffix(".manifest.json"), copy.with_suffix(".manifest.json"))
        old = time.time() - (index + 1) * 86400
        os.utime(copy, (old, old))
        os.utime(copy.with_suffix(".manifest.json"), (old, old))

    pruned = backup.prune_backups(keep=2, retain_days=3650)
    remaining = list((tmp_path / "backups").glob("agrova-*.db"))
    assert len(remaining) == 2
    assert pruned["removed"]


def test_login_lockout_after_five_failures(client):
    username = "lock_" + os.urandom(4).hex()
    password = "Passw0rd123"
    registered = _register(client, username, password=password)
    for _ in range(5):
        client.post("/api/auth/login", json={"username": username, "password": "wrong"})
    blocked = client.post("/api/auth/login", json={"username": username, "password": password})
    assert blocked.status_code == 429
    assert blocked.json()["detail"]["code"] == "account_locked"


def test_backup_age_retention(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "backup_dir", tmp_path / "age")
    result = backup.create_backup(tmp_path / "age")
    backup_file = tmp_path / "age" / result["backup_file"]
    old = time.time() - 3 * 86400
    os.utime(backup_file, (old, old))
    os.utime(backup_file.with_suffix(".manifest.json"), (old, old))
    pruned = backup.prune_backups(keep=10, retain_days=1)
    assert any(name.endswith(".db") for name in pruned["removed"])
    assert not backup_file.exists()


def test_backup_scheduler_disabled_is_noop(monkeypatch):
    monkeypatch.setattr(settings, "backup_enabled", False)
    assert backup.start_backup_scheduler() is None