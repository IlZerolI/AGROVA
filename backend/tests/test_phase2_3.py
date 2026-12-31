"""Tests for the Phase 2/3 additions: weather history provenance, satellite
STAC storage/compare, recommendation runs, field reports/exports, analytics
and schema migration. Provider calls are monkeypatched; no real network is used.
"""
from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pathlib import Path
from sqlalchemy import create_engine, text

from app import analytics, main, stac, weather
from app import satellite as sat
from app.weather import WeatherUnavailable


def _history_payload(days: int = 8) -> dict:
    raw = {
        "latitude": 43.5,
        "longitude": 18.4,
        "elevation": 500,
        "timezone": "Europe/Sarajevo",
        "utc_offset_seconds": 3600,
        "daily": {
            "time": [f"2026-12-{10 + i:02d}" for i in range(days)],
            "weather_code": [0] * days,
            "temperature_2m_max": [10 + i for i in range(days)],
            "temperature_2m_min": [2 + i for i in range(days)],
            "relative_humidity_2m_max": [80] * days,
            "relative_humidity_2m_min": [40] * days,
            "precipitation_sum": [0.0] * days,
            "rain_sum": [0.0] * days,
            "snowfall_sum": [0.0] * days,
            "wind_speed_10m_mean": [2.0] * days,
            "wind_speed_10m_max": [4.0] * days,
            "wind_gusts_10m_max": [8.0] * days,
            "et0_fao_evapotranspiration": [1.0] * days,
        },
        "hourly": {"time": [], "shortwave_radiation": []},
    }
    return weather.normalize_raw(raw, history_mode=True).payload


def test_weather_history_upsert_cached_and_stale(monkeypatch, client, auth, new_field):
    _farm, field = new_field("History Field")
    monkeypatch.setattr(weather, "fetch_history", lambda *a, **k: _history_payload(8))
    headers = auth["headers"]

    first = client.get(f"/api/fields/{field['id']}/weather/history", params={"days": 8}, headers=headers)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["row_count"] == 8
    assert body["cached"] is False
    assert body["provenance_summary"]["counts"] == {"open-meteo-historical-model": 8}
    assert body["daily"][0]["provenance"] == "open-meteo-historical-model"

    second = client.get(f"/api/fields/{field['id']}/weather/history", params={"days": 8}, headers=headers)
    assert second.status_code == 200
    assert second.json()["cached"] is True
    assert second.json()["row_count"] == 8

    # Provider failure after data exists must fall back to the cache, stale.
    def _fail(*args, **kwargs):
        raise WeatherUnavailable("provider offline in test")

    monkeypatch.setattr(weather, "fetch_history", _fail)
    stale = client.get(
        f"/api/fields/{field['id']}/weather/history",
        params={"days": 8, "force": "true"},
        headers=headers,
    )
    assert stale.status_code == 200
    assert stale.json()["stale"] is True
    assert stale.json()["provider_error"]
    assert stale.json()["row_count"] == 8


def _fake_scene(scene_id: str, ndvi: float) -> dict:
    return {
        "scene_id": scene_id,
        "acquired_at": "2026-06-01T09:00:00Z" if scene_id == "S2A_TEST_A" else "2026-06-11T09:00:00Z",
        "cloud_cover_pct": 5.0,
        "crs": "EPSG:32633",
        "bands": ["B04", "B08", "SCL"],
        "indices": {
            "ndvi": {
                "formula": "(NIR - RED) / (NIR + RED)",
                "mean": ndvi,
                "p10": ndvi - 0.05,
                "p50": ndvi,
                "p90": ndvi + 0.05,
                "min": ndvi - 0.1,
                "max": ndvi + 0.1,
                "valid_pixel_fraction": 1.0,
            }
        },
        "images": {"ndvi": "ndvi.png"},
        "image_bounds_wgs84": [18.4000, 43.5000, 18.4012, 43.5009],
        "valid_pixel_fraction": 1.0,
        "mask_source": "SCL",
        "processing": "test window",
        "limitations": ["test metadata"],
        "retrieved_at": "2026-12-30T00:00:00Z",
        "data_status": "AVAILABLE",
    }


def _prepare_png(scene_id: str, ndvi: float) -> None:
    path = stac._cache_dir(scene_id) / "ndvi.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    sat.write_png(
        str(path),
        np.array([[ndvi - 0.05, ndvi + 0.05], [ndvi, ndvi]]),
        np.ones((2, 2), dtype=bool),
        -1.0,
        1.0,
    )


def test_satellite_load_storage_dedupe_compare(monkeypatch, client, auth, new_field):
    _farm, field = new_field("Satellite Field")
    headers = auth["headers"]
    scenes = {
        "S2A_TEST_A": _fake_scene("S2A_TEST_A", 0.40),
        "S2A_TEST_B": _fake_scene("S2A_TEST_B", 0.60),
    }
    for sid in scenes:
        _prepare_png(sid, scenes[sid]["indices"]["ndvi"]["mean"])

    monkeypatch.setattr(main.stac, "search_scenes", lambda *a, **k: list(scenes.values()))
    monkeypatch.setattr(
        main.stac,
        "process_scene_window",
        lambda geom, scene: dict(scenes[scene["scene_id"]], metadata_extra=True),
    )

    load = client.post(
        f"/api/fields/{field['id']}/satellite/load",
        json={"scene_id": "S2A_TEST_A", "start": "2026-01-01", "end": "2026-12-31"},
        headers=headers,
    )
    assert load.status_code == 200, load.text
    loaded = load.json()["scene"]
    assert loaded["provider_scene_id"] == "S2A_TEST_A"
    assert loaded["indices"]["ndvi"]["mean"] == 0.40
    assert loaded["images"]["ndvi"].startswith("/api/satellite/scenes/")
    img = client.get(loaded["images"]["ndvi"], headers=headers)
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/png"

    # Re-loading the same scene must not duplicate it.
    again = client.post(
        f"/api/fields/{field['id']}/satellite/load",
        json={"scene_id": "S2A_TEST_A", "start": "2026-01-01", "end": "2026-12-31"},
        headers=headers,
    )
    assert again.status_code == 200
    listed = client.get(f"/api/fields/{field['id']}/satellite/scenes", headers=headers).json()
    assert listed["count"] == 1

    # Load the second scene and compare the two dates.
    second = client.post(
        f"/api/fields/{field['id']}/satellite/load",
        json={"scene_id": "S2A_TEST_B", "start": "2026-01-01", "end": "2026-12-31"},
        headers=headers,
    )
    assert second.status_code == 200, second.text
    second_id = second.json()["scene"]["id"]
    compare = client.get(
        f"/api/fields/{field['id']}/satellite/compare",
        params={"scene_a": second_id, "scene_b": loaded["id"], "index": "ndvi"},
        headers=headers,
    )
    assert compare.status_code == 200, compare.text
    body = compare.json()
    assert body["absolute_change"] == pytest.approx(0.20)
    assert "not a diagnosis" in body["note"]


def test_recommendation_runs_and_compare(monkeypatch, client, auth, new_field):
    _farm, field = new_field("Recommendation Field")
    headers = auth["headers"]
    recs = [{
        "rule_id": "test_rule",
        "severity": "watch",
        "title": "Test rule",
        "reason": "test",
        "inputs": {},
        "confidence": "low",
        "confidence_basis": "test",
        "limitations": ["test"],
        "suggested_verification": "test",
        "field_id": field["id"],
        "field_name": field["name"],
        "data_status": "test",
    }]
    monkeypatch.setattr(
        main,
        "_recommendation_context",
        lambda f, db, days=14, weather_payload=None: (recs, {"frost_day_count": 0}, None, None),
    )

    first = client.post(f"/api/fields/{field['id']}/recommendations/run", json={"days": 14}, headers=headers)
    assert first.status_code == 200, first.text
    first_id = first.json()["run"]["id"]
    second = client.post(f"/api/fields/{field['id']}/recommendations/run", json={"days": 14}, headers=headers)
    assert second.status_code == 200, second.text
    second_id = second.json()["run"]["id"]
    run_id = second_id

    runs = client.get(f"/api/fields/{field['id']}/recommendations/runs", headers=headers).json()
    assert runs["count"] == 2

    changed = [dict(recs[0], severity="action")]
    monkeypatch.setattr(
        main,
        "_recommendation_context",
        lambda f, db, days=14, weather_payload=None: (changed, {"frost_day_count": 0}, None, None),
    )
    third = client.post(f"/api/fields/{field['id']}/recommendations/run", json={"days": 14}, headers=headers)
    assert third.status_code == 200

    comparison = client.get(
        f"/api/fields/{field['id']}/recommendations/runs/{second_id}/compare",
        headers=headers,
    ).json()
    assert comparison["previous_run_id"] == first_id
    assert comparison["counts"]["current"] == 1
    assert comparison["counts"]["previous"] == 1
    # The third run is current; compare the newest two (third vs second) so the
    # changed severity is visible.
    latest = client.get(f"/api/fields/{field['id']}/recommendations/runs", headers=headers).json()["runs"][0]
    comparison2 = client.get(
        f"/api/fields/{field['id']}/recommendations/runs/{latest['id']}/compare",
        headers=headers,
    ).json()
    assert comparison2["changed"] and comparison2["changed"][0]["rule_id"] == "test_rule"
    assert comparison2["changed"][0]["current"]["severity"] == "action"


def test_field_report_and_export(monkeypatch, client, auth, new_field):
    _farm, field = new_field("Report Field")
    headers = auth["headers"]
    history = _history_payload(5)
    history["analysis"] = {
        "period": {"start": history["daily"][0]["date"], "end": history["daily"][-1]["date"], "days_covered": 5},
        "limitations": ["test"],
    }
    history["provenance_summary"] = {
        "counts": {"open-meteo-historical-model": 5},
        "observed_days": 0,
        "forecast_days": 0,
        "estimated_days": 5,
        "missing_temperature_days": 0,
        "missing_precipitation_days": 0,
        "missing_et0_days": 0,
    }
    monkeypatch.setattr(weather, "get_field_weather_history", lambda *a, **k: history)
    monkeypatch.setattr(
        main,
        "_recommendation_context",
        lambda f, db, days=14, weather_payload=None: (
            [{"rule_id": "test_rule", "severity": "info", "title": "Test"}],
            {"frost_day_count": 0},
            None,
            None,
        ),
    )

    created = client.post(f"/api/fields/{field['id']}/reports", headers=headers)
    assert created.status_code == 200, created.text
    report_id = created.json()["report_id"]
    report = created.json()["report"]
    assert report["report_type"] == "field_report"
    assert report["cycles"] == []
    assert report["moisture"]["precipitation_mm"] == 0.0
    assert report["recommendations"][0]["rule_id"] == "test_rule"

    listed = client.get(f"/api/fields/{field['id']}/reports", headers=headers).json()
    assert listed["count"] == 1 and listed["reports"][0]["id"] == report_id

    csv = client.get(f"/api/fields/{field['id']}/reports/{report_id}/export", params={"format": "csv"}, headers=headers)
    assert csv.status_code == 200
    assert csv.headers["content-type"].startswith("text/csv")
    assert "field,name" in csv.text and "Report" not in csv.text[:0]


def test_analytics_helpers():
    scenes = [
        {"scene_id": "a", "acquired_at": "2026-06-01T00:00:00Z", "indices": {"ndvi": {"mean": 0.30, "p50": 0.30}}},
        {"scene_id": "b", "acquired_at": "2026-06-11T00:00:00Z", "indices": {"ndvi": {"mean": 0.45, "p50": 0.45}}},
        {"scene_id": "c", "acquired_at": "2026-06-21T00:00:00Z", "indices": {"ndvi": {"mean": 0.55, "p50": 0.55}}},
    ]
    ndvi = analytics.vegetation_trend(scenes, "ndvi")
    assert ndvi["trend"]["n"] == 3
    assert ndvi["trend"]["change"] == pytest.approx(0.25)
    assert ndvi["trend"]["direction"] in ("increasing", "flat")
    cycles = analytics.crop_cycle_comparisons([
        {"cycle_id": "1", "crop_name": "Maize", "start_date": "2026-04-01", "end_date": "2026-10-01", "yield_kg_ha": 100.0, "mean_ndvi": 0.5},
        {"cycle_id": "2", "crop_name": "Wheat", "start_date": "2026-04-01", "end_date": "2026-10-01", "yield_kg_ha": 120.0, "mean_ndvi": 0.4},
    ])
    assert cycles["comparisons"][0]["yield_delta_kg_ha"] == pytest.approx(20.0)
    moisture = analytics.moisture_trend(
        {"daily": [
            {"date": "2026-06-01", "precip_mm": 10, "et0_mm": 4, "provenance": "x"},
            {"date": "2026-06-02", "precip_mm": 0, "et0_mm": 6, "provenance": "x"},
        ]},
        [{"date": "2026-06-01", "mean": -0.1}, {"date": "2026-06-02", "mean": -0.2}],
    )
    assert moisture["precipitation_mm"] == pytest.approx(10.0)
    assert moisture["effective_precipitation_mm"] == pytest.approx(10 - 0.2 * 4)
    assert moisture["ndwi_mean"] == pytest.approx(-0.15)


def test_satellite_tif_ingest_without_rasterio_returns_503(client, auth, new_field, monkeypatch):
    monkeypatch.setattr(sat, "rasterio", None)
    _farm, field = new_field("Missing Rasterio Field")
    headers = auth["headers"]
    r = client.post(
        f"/api/fields/{field['id']}/satellite/ingest-tif",
        headers=headers,
        files={"file": ("dummy.tif", b"not-a-tiff", "image/tiff")},
        data={"provider": "manual-upload", "acquired_at": "2026-06-01T00:00:00Z"},
    )
    assert r.status_code == 503
    assert "rasterio" in r.text.lower()


def test_structured_logging_request(client, auth):
    from app.config import DATA_DIR

    log = DATA_DIR / "logs" / "agrova.log"
    before = log.read_text(encoding="utf-8") if log.exists() else ""
    client.get("/api/health")
    after = log.read_text(encoding="utf-8") if log.exists() else ""
    assert len(after) > len(before)
    assert "request id=" in after
    assert "method=GET" in after
    assert "path=/api/health" in after


def test_satellite_load_missing_scene_and_processing_errors(monkeypatch, client, auth, new_field):
    _farm, field = new_field("Satellite Error Field")
    headers = auth["headers"]
    available = _fake_scene("S2A_OTHER", 0.5)
    _prepare_png("S2A_OTHER", 0.5)

    # A scene that is not in the search result must 404 and persist nothing.
    monkeypatch.setattr(main.stac, "search_scenes", lambda *a, **k: [available])
    missing = client.post(
        f"/api/fields/{field['id']}/satellite/load",
        json={"scene_id": "S2A_MISSING", "start": "2026-01-01", "end": "2026-12-31"},
        headers=headers,
    )
    assert missing.status_code == 404
    assert client.get(f"/api/fields/{field['id']}/satellite/scenes", headers=headers).json()["count"] == 0

    # Provider processing failures map to explicit codes and do not create rows.
    monkeypatch.setattr(main.stac, "search_scenes", lambda *a, **k: [available])
    monkeypatch.setattr(main.stac, "process_scene_window", lambda geom, scene: (_ for _ in ()).throw(sat.NoValidPixels("all pixels masked")))
    no_pixels = client.post(
        f"/api/fields/{field['id']}/satellite/load",
        json={"scene_id": "S2A_OTHER", "start": "2026-01-01", "end": "2026-12-31"},
        headers=headers,
    )
    assert no_pixels.status_code == 422
    assert no_pixels.json()["detail"]["code"] == "no_valid_pixels"
    assert client.get(f"/api/fields/{field['id']}/satellite/scenes", headers=headers).json()["count"] == 0

    monkeypatch.setattr(main.stac, "process_scene_window", lambda geom, scene: (_ for _ in ()).throw(sat.RasterioUnavailable("rasterio missing")))
    no_rasterio = client.post(
        f"/api/fields/{field['id']}/satellite/load",
        json={"scene_id": "S2A_OTHER", "start": "2026-01-01", "end": "2026-12-31"},
        headers=headers,
    )
    assert no_rasterio.status_code == 503
    assert no_rasterio.json()["detail"]["code"] == "rasterio_unavailable"


def test_geo_area_perimeter_centroid_and_point_in_polygon():
    from app import geo

    square = geo.make_polygon([(0, 0), (0.01, 0), (0.01, 0.01), (0, 0.01)])
    area = geo.polygon_area_m2(square)
    assert 1.0e6 < area < 1.4e6
    assert geo.geometry_perimeter_m(square) == pytest.approx(0.04 * 111_320, rel=0.05)
    lon, lat = geo.geometry_centroid(square)
    assert lon == pytest.approx(0.005, abs=1e-9)
    assert lat == pytest.approx(0.005, abs=1e-9)
    ring = square["coordinates"][0]
    assert geo.point_in_polygon(0.005, 0.005, ring)
    assert not geo.point_in_polygon(0.02, 0.02, ring)
    bounds = geo.geometry_bounds(square)
    assert bounds["min_lon"] == pytest.approx(0)
    assert bounds["max_lat"] == pytest.approx(0.01)


def test_rate_limit_returns_429(client, auth, monkeypatch):
    from app.ratelimit import rate_limiter

    rate_limiter.reset()
    monkeypatch.setattr(main, "RATE_LIMIT_PER_MINUTE", 2)
    headers = auth["headers"]
    try:
        assert client.get("/api/health", headers=headers).status_code == 200
        assert client.get("/api/health", headers=headers).status_code == 200
        limited = client.get("/api/health", headers=headers)
        assert limited.status_code == 429
        assert limited.json()["code"] == "rate_limited"
        assert int(limited.headers.get("retry-after", "0")) > 0
    finally:
        rate_limiter.reset()


def test_backup_restore_roundtrip(tmp_path, monkeypatch):
    import sqlite3

    from app import backup, migrations
    from app.config import settings

    db = tmp_path / "agrova.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO t (value) VALUES ('keep-me')")
    con.commit()
    con.close()

    monkeypatch.setattr(settings, "database_url", f"sqlite:///{db}")
    manifest = backup.create_backup(tmp_path / "backups")
    assert manifest["counts"]["t"] == 1
    backup_file = tmp_path / "backups" / manifest["backup_file"]

    # Modify the live DB, then restore the backup.
    con = sqlite3.connect(db)
    con.execute("INSERT INTO t (value) VALUES ('gone')")
    con.commit()
    con.close()
    monkeypatch.setattr(migrations, "migrate", lambda: {"schema_version": 3})
    result = backup.restore_backup(backup_file, dispose_engine=False)
    assert result["schema_version"] == manifest["schema_version"]
    con = sqlite3.connect(db)
    rows = [r[0] for r in con.execute("SELECT value FROM t ORDER BY value")]
    con.close()
    assert rows == ["keep-me"]
    assert Path(result["pre_restore_safety_copy"]).exists()


def test_production_config_guard_rejects_unsafe_settings(client, monkeypatch):
    from app.config import settings, validate_production_config

    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "seed_demo", True)
    with pytest.raises(RuntimeError, match="SEED_DEMO"):
        validate_production_config()

    monkeypatch.setattr(settings, "seed_demo", False)
    monkeypatch.setattr(settings, "dev_show_reset_tokens", True)
    with pytest.raises(RuntimeError, match="DEV_SHOW"):
        validate_production_config()

    monkeypatch.setattr(settings, "dev_show_reset_tokens", False)
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "cors_origins", ["https://agrova.example"])
    validate_production_config()


def test_migration_plan_and_newer_version_guard(tmp_path, monkeypatch):
    from app import migrations
    from app.db import Base, engine

    migrations.engine = engine
    Base.metadata.create_all(engine)
    migrations._set_version(migrations.SCHEMA_VERSION)
    plan = migrations.plan_migrations()
    assert plan["current_version"] == migrations.SCHEMA_VERSION
    assert plan["would_apply"] is False

    with engine.begin() as conn:
        conn.execute(text("UPDATE schema_version SET version = 999"))
    with pytest.raises(RuntimeError, match="newer"):
        migrations.migrate()
    with engine.begin() as conn:
        conn.execute(text("UPDATE schema_version SET version = :v"), {"v": migrations.SCHEMA_VERSION})


def test_stac_retries_transient_failures(monkeypatch):
    import io
    import urllib.error

    from app import stac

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
        if calls == 1:
            raise urllib.error.HTTPError(request.full_url, 503, "unavailable", None, io.BytesIO(b"try later"))
        return FakeResponse()

    monkeypatch.setattr(stac.urllib.request, "urlopen", fake_urlopen)
    data = stac._request_json("https://example.invalid/search", timeout=2)
    assert data == {"features": []}
    assert calls >= 2


def test_body_size_limit_is_enforced(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "max_upload_bytes", 10)
    response = client.post(
        "/api/health",
        content=b"0123456789abc",
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["code"] == "body_too_large"


def test_metrics_and_ready_endpoint(client):
    metrics = client.get("/api/metrics")
    assert metrics.status_code == 200
    body = metrics.text
    assert "agrova_requests_total" in body
    assert "agrova_rate_limited_total" in body
    ready = client.get("/api/ready")
    assert ready.status_code == 200, ready.text
    payload = ready.json()
    assert payload["database"] in {"ok", "degraded_low_disk"}
    assert "free_disk_gb" in payload


def test_security_headers_are_present(client):
    response = client.get("/api/health", headers={"x-forwarded-proto": "https"})
    assert response.status_code == 200
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("x-frame-options") == "DENY"
    assert response.headers.get("referrer-policy") == "no-referrer"
    assert "default-src 'self'" in response.headers.get("content-security-policy", "")
    assert "max-age=" in response.headers.get("strict-transport-security", "")


def test_migration_adds_columns_and_preserves_rows(tmp_path, monkeypatch):
    from app import migrations

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE satellite_scenes (
                id VARCHAR(32) PRIMARY KEY,
                field_id VARCHAR(32),
                scene_id VARCHAR(120),
                acquired_at DATETIME,
                cloud_cover_pct FLOAT,
                crs VARCHAR(80),
                resolution_m FLOAT,
                status VARCHAR(40),
                error VARCHAR(500)
            )
        """))
        conn.execute(text(
            "INSERT INTO satellite_scenes (id, field_id, scene_id, acquired_at, cloud_cover_pct, crs, resolution_m, status, error) "
            "VALUES ('old1', 'f1', 'S2A_OLD', '2026-01-01 00:00:00', 12.5, 'EPSG:32633', 10.0, 'AVAILABLE', '')"
        ))
        # v3 users table: the new auth columns must be added without losing rows.
        conn.execute(text("""
            CREATE TABLE users (
                id VARCHAR(32) PRIMARY KEY,
                username VARCHAR(80) UNIQUE NOT NULL,
                password_hash VARCHAR(255) NOT NULL,
                display_name VARCHAR(120) NOT NULL,
                language VARCHAR(10) NOT NULL,
                created_at DATETIME NOT NULL
            )
        """))
        conn.execute(text(
            "INSERT INTO users (id, username, password_hash, display_name, language, created_at) "
            "VALUES ('u1', 'olduser', 'hash', 'Old User', 'en', '2026-01-01 00:00:00')"
        ))

    monkeypatch.setattr(migrations, "engine", engine)
    result = migrations.migrate()
    assert result["schema_version"] == 5
    with engine.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(satellite_scenes)"))}
        assert {"scene_metadata", "provider_url", "processing", "data_status"} <= cols
        user_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(users)"))}
        assert {"email", "email_verified_at", "totp_secret", "totp_enabled",
                "token_version", "locked_until"} <= user_cols
        tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
        assert {"auth_tokens", "rate_limit_buckets"} <= tables
        assert conn.execute(text("SELECT COUNT(*) FROM satellite_scenes")).scalar() == 1
        assert conn.execute(text("SELECT version FROM schema_version")).scalar() == 5
        # Existing values survive.
        assert conn.execute(text("SELECT scene_id FROM satellite_scenes WHERE id='old1'")).scalar() == "S2A_OLD"
        assert conn.execute(text("SELECT username FROM users WHERE id='u1'")).scalar() == "olduser"
        assert conn.execute(text("SELECT email FROM users WHERE id='u1'")).scalar() is None