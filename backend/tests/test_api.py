"""API end-to-end tests: workflow, isolation, sync, exports and validation."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import satellite, weather


def _crop_id(client, headers, key="maize"):
    body = client.get("/api/bootstrap", headers=headers).json()
    return next(c["id"] for c in body["crop_types"] if c["key"] == key)


def _weather_payload(days=12, precip_mm=0.0, tmax=12.0, tmin=3.0, rs=220.0):
    today = datetime.now(timezone.utc).date()
    dates = [(today - timedelta(days=days - 1 - i)) for i in range(days)]
    daily = {
        "time": [d.isoformat() for d in dates],
        "weather_code": [2] * len(dates),
        "temperature_2m_max": [tmax] * len(dates),
        "temperature_2m_min": [tmin] * len(dates),
        "relative_humidity_2m_max": [80] * len(dates),
        "relative_humidity_2m_min": [40] * len(dates),
        "precipitation_sum": [precip_mm] * len(dates),
        "rain_sum": [precip_mm] * len(dates),
        "snowfall_sum": [0] * len(dates),
        "wind_speed_10m_mean": [2.0] * len(dates),
        "wind_speed_10m_max": [4.0] * len(dates),
        "wind_gusts_10m_max": [8.0] * len(dates),
        "et0_fao_evapotranspiration": [0.0] * len(dates),
    }
    times, values = [], []
    for d in dates:
        for hour in range(24):
            times.append(f"{d.isoformat()}T{hour:02d}:00")
            values.append(rs)
    return {
        "latitude": 43.505, "longitude": 18.405, "elevation": 500,
        "timezone": "Europe/Sarajevo", "utc_offset_seconds": 3600,
        "daily": daily,
        "hourly": {"time": times, "shortwave_radiation": values},
    }


def _create_cycle(client, headers, field_id, planting="2026-04-15"):
    return client.post(
        f"/api/fields/{field_id}/cycles",
        json={
            "field_id": field_id,
            "crop_type_id": _crop_id(client, headers),
            "variety": "pytest",
            "planting_date": planting,
            "expected_growing_days": 320,
        },
        headers=headers,
    )


def test_health_and_auth_requirements(client):
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/farms").status_code == 401
    r = client.get("/api/farms", headers={"Authorization": "Bearer not-a-token"})
    assert r.status_code == 401


def test_full_field_workflow_with_mocked_weather(client, auth, new_field, monkeypatch):
    monkeypatch.setattr(weather, "fetch_raw", lambda *a, **k: _weather_payload())
    headers = auth["headers"]
    farm_id, field = new_field("Maize Field")
    assert field["area_ha"] == pytest.approx(0.9704, rel=1e-3)

    cycle = _create_cycle(client, headers, field["id"])
    assert cycle.status_code == 200, cycle.text
    cycle_id = cycle.json()["id"]
    assert cycle.json()["status"] == "ACTIVE"

    r = client.post(
        f"/api/fields/{field['id']}/soil",
        json={
            "field_id": field["id"], "sample_date": "2026-05-01",
            "ph": 6.2, "moisture_pct": 8, "organic_matter_pct": 2.1,
            "provenance": "LABORATORY", "moisture_source": "LABORATORY",
            "measurement_method": "pytest laboratory sample",
        },
        headers=headers,
    )
    assert r.status_code == 200, r.text

    r = client.post(
        f"/api/fields/{field['id']}/irrigation",
        json={"field_id": field["id"], "date": "2026-06-10", "method": "drip",
              "volume_m3": 120, "source": "MEASURED"},
        headers=headers,
    )
    assert r.status_code == 200

    # Weather (mocked provider) with FAO-56 ET0 computed locally.
    r = client.get(f"/api/fields/{field['id']}/weather?days=3&past_days=2", headers=headers)
    assert r.status_code == 200, r.text
    wx = r.json()
    assert wx["stale"] is False
    assert len(wx["daily"]) >= 3
    assert all(d["et0_mm"] is not None for d in wx["daily"])
    assert wx.get("provider") in (None, "open-meteo")

    # Water balance uses the same weather and the Kc/TAW supplied by the caller.
    r = client.get(
        f"/api/fields/{field['id']}/water-balance?days=3&kc=1.0&taw_mm=100",
        headers=headers,
    )
    assert r.status_code == 200, r.text
    totals = r.json()["totals"]
    assert totals["et0_mm"] > 0
    assert totals["final_depletion_mm"] > 0
    assert totals["missing_days"] == 0

    # Rule-based recommendations include inputs, confidence basis and limitations.
    r = client.get(f"/api/fields/{field['id']}/recommendations", headers=headers)
    assert r.status_code == 200, r.text
    recs = r.json()["recommendations"]
    assert any(x["rule_id"] == "low_soil_moisture" for x in recs), [x["rule_id"] for x in recs]
    for rec in recs:
        for key in ("rule_id", "severity", "title", "reason", "inputs",
                    "confidence", "confidence_basis", "limitations",
                    "suggested_verification", "data_status"):
            assert key in rec
        assert rec["limitations"]

    # Harvest and yield.
    r = client.post(
        f"/api/cycles/{cycle_id}/harvest",
        json={"cycle_id": cycle_id, "harvest_date": "2026-09-01",
              "quantity": 12000, "unit": "kg"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    expected_yield = 12000 / field["area_ha"]
    assert r.json()["yield_kg_ha"] == pytest.approx(expected_yield, rel=1e-6)
    assert r.json()["status"] == "HARVESTED"

    r = client.post(
        f"/api/cycles/{cycle_id}/harvest",
        json={"cycle_id": cycle_id, "harvest_date": "2026-09-02",
              "quantity": 1000, "unit": "kg"},
        headers=headers,
    )
    assert r.status_code == 409

    r = client.get(f"/api/farms/{farm_id}/yield", headers=headers)
    assert r.status_code == 200
    assert r.json()["overall"]["count"] == 1
    assert r.json()["overall"]["mean"] == pytest.approx(expected_yield, rel=1e-6)

    # Costs and revenue -> gross margin.
    client.post(
        f"/api/fields/{field['id']}/costs",
        json={"field_id": field["id"], "date": "2026-06-01",
              "category": "seeds", "amount": 100, "currency": "EUR"},
        headers=headers,
    )
    client.post(
        f"/api/fields/{field['id']}/revenue",
        json={"field_id": field["id"], "date": "2026-09-01",
              "description": "wheat sale", "amount": 5000, "currency": "EUR"},
        headers=headers,
    )
    r = client.get(f"/api/farms/{farm_id}/finance", headers=headers)
    assert r.status_code == 200
    assert r.json()["totals"]["cost"] == pytest.approx(100)
    assert r.json()["totals"]["revenue"] == pytest.approx(5000)
    assert r.json()["totals"]["gross_margin"] == pytest.approx(4900)


def test_exports_include_provenance_and_formula_guard(client, auth, new_field):
    headers = auth["headers"]
    farm_id, field = new_field("Export Field")
    _create_cycle(client, headers, field["id"])
    client.post(
        f"/api/fields/{field['id']}/soil",
        json={"field_id": field["id"], "sample_date": "2026-05-01", "ph": 6.0,
              "moisture_pct": 20, "provenance": "LABORATORY",
              "moisture_source": "LABORATORY", "measurement_method": "lab"},
        headers=headers,
    )
    client.post(
        f"/api/fields/{field['id']}/revenue",
        json={"field_id": field["id"], "date": "2026-09-01",
              "description": "=1+1", "amount": 100, "currency": "EUR"},
        headers=headers,
    )

    r = client.get(f"/api/farms/{farm_id}/export?entity=all&format=json", headers=headers)
    assert r.status_code == 200
    data = r.json()["data"]
    assert {"fields", "activities", "soil_observations", "irrigation_records",
            "crop_cycles", "cost_records", "revenue_records"} <= set(data)
    assert any(row.get("provenance") == "LABORATORY" for row in data["soil_observations"])

    r = client.get(f"/api/farms/{farm_id}/export?entity=costs_revenue&format=csv", headers=headers)
    assert r.status_code == 200
    assert "'=1+1" in r.text  # spreadsheet formula injection neutralised


def test_sync_push_pull_and_conflict(client, auth, new_field):
    headers = auth["headers"]
    _, field = new_field("Sync Field")
    activity_id = "client-" + uuid.uuid4().hex
    payload = {
        "id": activity_id, "field_id": field["id"], "type": "inspection",
        "date": "2026-06-12T00:00:00Z", "notes": "offline entry",
        "quantity": None, "unit": None, "updated_at": "2026-06-12T10:00:00Z",
    }
    r = client.post(
        "/api/sync/push",
        json={"device_id": "test-device",
              "changes": [{"entity": "activities", "record_id": activity_id,
                           "payload": payload,
                           "client_updated_at": "2026-06-12T10:00:00Z"}]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == [f"activities:{activity_id}"]

    pull = client.get("/api/sync/pull?since=1970-01-01T00:00:00Z", headers=headers).json()
    assert any(a["id"] == activity_id and a["notes"] == "offline entry"
               for a in pull["entities"]["activities"])

    stale = dict(payload)
    stale["notes"] = "stale update"
    stale["updated_at"] = "2026-06-12T09:00:00Z"
    r = client.post(
        "/api/sync/push",
        json={"device_id": "test-device",
              "changes": [{"entity": "activities", "record_id": activity_id,
                           "payload": stale,
                           "client_updated_at": "2026-06-12T09:00:00Z"}]},
        headers=headers,
    )
    assert r.status_code == 200
    assert any(c["id"] == activity_id and c["reason"] == "conflict"
               for c in r.json()["conflicts"])
    pull2 = client.get("/api/sync/pull?since=1970-01-01T00:00:00Z", headers=headers).json()
    assert any(a["id"] == activity_id and a["notes"] == "offline entry"
               for a in pull2["entities"]["activities"])


def test_farm_isolation(client, auth, new_field):
    headers = auth["headers"]
    _, field = new_field("Private Field")
    other = client.post(
        "/api/auth/register",
        json={"username": "other_" + uuid.uuid4().hex[:8], "password": "Passw0rd123",
              "display_name": "Other"},
    )
    assert other.status_code == 200
    headers2 = {"Authorization": f"Bearer {other.json()['access_token']}"}
    farm_id = client.get("/api/farms", headers=headers).json()[-1]["id"]
    assert client.get(f"/api/farms/{farm_id}", headers=headers2).status_code == 404
    assert client.get(f"/api/fields/{field['id']}", headers=headers2).status_code == 404
    assert client.get(f"/api/fields/{field['id']}/cycles", headers=headers2).status_code == 404
    pull = client.get("/api/sync/pull?since=1970-01-01T00:00:00Z", headers=headers2).json()
    assert all(row["id"] != field["id"] for row in pull["entities"]["fields"])


def test_validation_errors(client, auth, new_farm):
    headers = auth["headers"]
    farm = new_farm()
    bowtie = [
        [18.4000, 43.5000], [18.4012, 43.5009],
        [18.4012, 43.5000], [18.4000, 43.5009], [18.4000, 43.5000],
    ]
    r = client.post(
        f"/api/farms/{farm['id']}/fields",
        json={"name": "Bowtie", "geometry": {"type": "Polygon", "coordinates": [bowtie]}},
        headers=headers,
    )
    assert r.status_code == 400
    assert "self-intersecting" in r.text.lower()

    r = client.post(
        f"/api/farms/{farm['id']}/fields",
        json={"name": "Valid", "geometry": {"type": "Polygon", "coordinates": [[
            [18.4000, 43.5000], [18.4012, 43.5000], [18.4012, 43.5009],
            [18.4000, 43.5009], [18.4000, 43.5000],
        ]]}},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    field_id = r.json()["id"]

    r = client.post(
        f"/api/fields/{field_id}/soil",
        json={"field_id": field_id, "sample_date": "2026-05-01", "moisture_pct": 150,
              "provenance": "LABORATORY", "moisture_source": "LABORATORY",
              "measurement_method": "x"},
        headers=headers,
    )
    assert r.status_code == 422

    r = _create_cycle(client, headers, field_id)
    assert r.status_code == 200
    r = _create_cycle(client, headers, field_id, planting="2026-05-01")
    assert r.status_code == 409


def test_field_update_geometry_recalculates_area(client, auth, new_field):
    headers = auth["headers"]
    _, field = new_field("Resize Field")
    old_area = field["area_ha"]
    big = [
        [18.4000, 43.5000], [18.4024, 43.5000], [18.4024, 43.5018],
        [18.4000, 43.5018], [18.4000, 43.5000],
    ]
    r = client.patch(f"/api/fields/{field['id']}", json={"geometry": {"type": "Polygon", "coordinates": [big]}}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["area_ha"] == pytest.approx(old_area * 4, rel=1e-3)


def test_delete_field_cascades(client, auth, new_field):
    headers = auth["headers"]
    _, field = new_field("Delete Me")
    _create_cycle(client, headers, field["id"])
    client.post(f"/api/fields/{field['id']}/activities",
                json={"field_id": field["id"], "type": "inspection",
                      "date": "2026-06-01", "notes": "x"}, headers=headers)
    r = client.delete(f"/api/fields/{field['id']}", headers=headers)
    assert r.status_code in (200, 204)
    assert client.get(f"/api/fields/{field['id']}/cycles", headers=headers).status_code == 404
    assert client.get(f"/api/fields/{field['id']}/activities", headers=headers).status_code == 404


@pytest.mark.skipif(satellite.rasterio is not None, reason="rasterio installed; ingest path is available")
def test_satellite_tif_ingest_is_explicit_when_rasterio_missing(client, auth, new_field):
    headers = auth["headers"]
    _, field = new_field("Satellite Field")
    r = client.post(
        f"/api/fields/{field['id']}/satellite/ingest-tif",
        headers=headers,
        files={"file": ("dummy.tif", b"not-a-tiff", "image/tiff")},
        data={"provider": "manual-upload", "acquired_at": "2026-06-01T00:00:00Z"},
    )
    assert r.status_code == 503
    assert "rasterio" in r.text.lower()