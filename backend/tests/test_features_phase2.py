"""Feature tests for alerts, notifications, feedback, report versions,
comparison, data quality, background jobs and sync idempotency."""
from __future__ import annotations

from datetime import date, datetime, timezone
import time
import uuid

from app.db import SessionLocal
from app.models import (
    CropCycle, FieldReport, RecommendationRun, SoilObservation, WeatherHistory,
)


def _register(client, prefix="feat"):
    username = f"{prefix}_{uuid.uuid4().hex[:10]}"
    password = "Passw0rd123"
    response = client.post("/api/auth/register", json={
        "username": username, "password": password, "display_name": "Feature Test",
    })
    assert response.status_code == 200, response.text
    return {"username": username, "password": password,
            "headers": {"Authorization": f"Bearer {response.json()['access_token']}"}}


def _farm_field(client, headers):
    farm = client.post("/api/farms", json={"name": "Feature Farm", "region": "Test"}, headers=headers).json()
    field = client.post(
        f"/api/farms/{farm['id']}/fields",
        json={"name": "Feature Field", "description": "", "geometry": {
            "type": "Polygon",
            "coordinates": [[[18.4, 43.5], [18.401, 43.5], [18.401, 43.501], [18.4, 43.501], [18.4, 43.5]]],
        }},
        headers=headers,
    ).json()
    return farm, field


def _weather(field_id, tmax=35.0, day=None):
    with SessionLocal() as db:
        db.add(WeatherHistory(
            id=uuid.uuid4().hex, field_id=field_id, date=day or date.today(),
            provider="test", provenance="test", is_observed=False, is_forecast=False,
            is_estimated=True, retrieved_at=datetime.now(timezone.utc),
            tmax_c=tmax, tmin_c=10.0, precip_mm=0.0, data_status="TEST",
        ))
        db.commit()


def test_alert_rule_fires_once_and_notification(client, auth):
    _, field = _farm_field(client, auth["headers"])
    _weather(field["id"], tmax=35.0)
    rule = client.post("/api/alert-rules", json={
        "name": "Heat threshold", "rule_type": "severe_weather", "field_id": field["id"],
        "params": {"metric": "tmax_c", "threshold": 30, "operator": ">="},
    }, headers=auth["headers"])
    assert rule.status_code == 200, rule.text
    rule_id = rule.json()["id"]

    first = client.post(f"/api/alert-rules/{rule_id}/evaluate", headers=auth["headers"])
    assert first.status_code == 200, first.text
    assert first.json()["results"][0]["created"] is True
    second = client.post(f"/api/alert-rules/{rule_id}/evaluate", headers=auth["headers"])
    assert second.status_code == 200, second.text
    assert second.json()["results"][0]["created"] is False

    alerts = client.get("/api/alerts", headers=auth["headers"]).json()
    assert len(alerts) == 1
    notifications = client.get("/api/notifications", headers=auth["headers"]).json()
    assert any(n["title"] == alerts[0]["title"] and not n["read"] for n in notifications)
    notification_id = next(n["id"] for n in notifications if n["title"] == alerts[0]["title"])
    assert client.post(f"/api/notifications/{notification_id}/read", headers=auth["headers"]).status_code == 200
    assert client.post("/api/notifications/read-all", headers=auth["headers"]).json()["read"] >= 0


def test_recommendation_feedback_validation_and_list(client, auth):
    _, field = _farm_field(client, auth["headers"])
    with SessionLocal() as db:
        run = RecommendationRun(
            id=uuid.uuid4().hex, field_id=field["id"], inputs={}, recommendations=[],
            data_status="mixed", engine_version="test",
        )
        db.add(run)
        db.commit()
        run_id = run.id

    ok = client.post("/api/recommendations/feedback", headers=auth["headers"], json={
        "run_id": run_id, "field_id": field["id"], "action": "accepted", "note": "useful",
    })
    assert ok.status_code == 200, ok.text
    bad = client.post("/api/recommendations/feedback", headers=auth["headers"], json={
        "run_id": run_id, "field_id": field["id"], "action": "maybe",
    })
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "invalid_feedback_action"
    listed = client.get("/api/recommendations/feedback", headers=auth["headers"]).json()
    assert len(listed) == 1 and listed[0]["action"] == "accepted"


def test_report_versions_and_diff(client, auth):
    _, field = _farm_field(client, auth["headers"])
    with SessionLocal() as db:
        report = FieldReport(
            id=uuid.uuid4().hex, field_id=field["id"], report_type="field_report",
            format="json", title="Feature report", payload={"yield": 1.0, "notes": "v1"},
            file_path="", created_at=datetime.now(timezone.utc),
        )
        db.add(report)
        db.commit()
        report_id = report.id

    created = client.post(
        f"/api/fields/{field['id']}/reports/{report_id}/revisions",
        headers=auth["headers"], json={"payload": {"yield": 1.0, "notes": "v1"}},
    )
    assert created.status_code == 200, created.text
    assert created.json()["version"] == 1
    second_revision = client.post(
        f"/api/fields/{field['id']}/reports/{report_id}/revisions",
        headers=auth["headers"], json={"payload": {"yield": 1.5, "notes": "v2"}},
    )
    assert second_revision.status_code == 200, second_revision.text
    assert second_revision.json()["version"] == 2
    revisions = client.get(f"/api/fields/{field['id']}/reports/{report_id}/revisions", headers=auth["headers"]).json()
    assert len(revisions) == 2
    diff = client.get(
        f"/api/fields/{field['id']}/reports/{report_id}/revisions/diff",
        headers=auth["headers"], params={"from_version": 1, "to_version": 2},
    )
    assert diff.status_code == 200, diff.text
    assert any(item["path"] == "$.yield" for item in diff.json()["diff"])


def test_background_jobs_complete_and_compare_quality(client, auth):
    farm, field = _farm_field(client, auth["headers"])
    second_field = client.post(
        f"/api/farms/{farm['id']}/fields",
        json={"name": "Second Field", "description": "", "geometry": {
            "type": "Polygon",
            "coordinates": [[[18.41, 43.5], [18.411, 43.5], [18.411, 43.501], [18.41, 43.501], [18.41, 43.5]]],
        }},
        headers=auth["headers"],
    ).json()
    job = client.post("/api/jobs", headers=auth["headers"], json={
        "type": "echo", "payload": {"hello": "agrova"},
    })
    assert job.status_code == 200, job.text
    job_id = job.json()["id"]
    final = None
    for _ in range(50):
        final = client.get(f"/api/jobs/{job_id}", headers=auth["headers"]).json()
        if final["status"] in {"COMPLETED", "FAILED"}:
            break
        import time
        time.sleep(0.05)
    assert final["status"] == "COMPLETED", final
    assert final["result"] == {"echo": {"hello": "agrova"}}

    compared = client.post("/api/fields/compare", headers=auth["headers"], json={
        "field_ids": [field["id"], second_field["id"]],
    })
    assert compared.status_code == 200, compared.text
    assert len(compared.json()["fields"]) == 2
    quality = client.get(f"/api/fields/{field['id']}/quality", headers=auth["headers"])
    assert quality.status_code == 200
    body = quality.json()
    assert 0 <= body["quality_score"] <= 100
    assert "gaps" in body and "limitations" in body


def test_soil_and_irrigation_range_validation(client, auth):
    _, field = _farm_field(client, auth["headers"])
    invalid_soil = client.post(f"/api/fields/{field['id']}/soil", headers=auth["headers"], json={
        "field_id": field["id"], "sample_date": "2026-01-01", "ph": 15, "moisture_pct": 50,
    })
    assert invalid_soil.status_code == 422
    valid_soil = client.post(f"/api/fields/{field['id']}/soil", headers=auth["headers"], json={
        "field_id": field["id"], "sample_date": "2026-01-01", "ph": 6.5, "moisture_pct": 40,
    })
    assert valid_soil.status_code == 200, valid_soil.text
    invalid_irrigation = client.post(f"/api/fields/{field['id']}/irrigation", headers=auth["headers"], json={
        "field_id": field["id"], "date": "2026-01-01", "method": "drip",
        "volume_m3": -1, "duration_min": 10,
    })
    assert invalid_irrigation.status_code == 422


def test_sync_push_idempotency(client, auth):
    farm, _ = _farm_field(client, auth["headers"])
    field_id = uuid.uuid4().hex
    change = {
        "entity": "fields", "record_id": field_id,
        "payload": {
            "farm_id": farm["id"], "name": "Idempotent Field", "description": "",
            "geometry": {"type": "Polygon", "coordinates": [[[18.5, 43.5], [18.501, 43.5], [18.501, 43.501], [18.5, 43.501], [18.5, 43.5]]]},
        },
        "client_updated_at": datetime.now(timezone.utc).isoformat(),
    }
    headers = {**auth["headers"], "Idempotency-Key": "idem-test-1"}
    first = client.post("/api/sync/push", headers=headers, json={"device_id": "test", "changes": [change]})
    assert first.status_code == 200, first.text
    second = client.post("/api/sync/push", headers=headers, json={"device_id": "test", "changes": [change]})
    assert second.status_code == 200, second.text
    assert second.json() == first.json()
    fields = client.get(f"/api/farms/{farm['id']}/fields", headers=auth["headers"]).json()
    assert len(fields) == 2
    assert any(f["name"] == "Idempotent Field" for f in fields)
    reuse = client.post("/api/sync/push", headers=headers, json={
        "device_id": "test",
        "changes": [{**change, "payload": {**change["payload"], "name": "Different"}}],
    })
    assert reuse.status_code == 409
    assert reuse.json()["detail"]["code"] == "idempotency_key_reuse"


def test_pagination_bounds_lists(client, auth):
    farm_a, field_a = _farm_field(client, auth["headers"])
    farm_b, _ = _farm_field(client, auth["headers"])
    page = client.get("/api/farms", headers=auth["headers"], params={"limit": 1, "offset": 0})
    assert page.status_code == 200
    assert len(page.json()) == 1
    page2 = client.get("/api/farms", headers=auth["headers"], params={"limit": 1, "offset": 1})
    assert len(page2.json()) == 1
    assert page.json()[0]["id"] != page2.json()[0]["id"]

    for index in range(2):
        created = client.post(f"/api/fields/{field_a['id']}/soil", headers=auth["headers"], json={
            "field_id": field_a["id"], "sample_date": f"2026-01-0{index + 1}",
            "ph": 6.0 + index, "moisture_pct": 30 + index,
        })
        assert created.status_code == 200, created.text
    first = client.get(f"/api/fields/{field_a['id']}/soil", headers=auth["headers"],
                      params={"limit": 1, "offset": 0})
    second = client.get(f"/api/fields/{field_a['id']}/soil", headers=auth["headers"],
                       params={"limit": 1, "offset": 1})
    assert first.status_code == 200 and second.status_code == 200
    assert len(first.json()) == 1 and len(second.json()) == 1
    assert first.json()[0]["id"] != second.json()[0]["id"]
    assert farm_a["id"] != farm_b["id"]


def test_satellite_search_job_stores_scene_metadata(client, auth, monkeypatch):
    import app.main as main

    farm, field = _farm_field(client, auth["headers"])

    def fake_search(bbox, start, end, max_cloud, limit=24):
        return [{
            "scene_id": "sentinel-2-test-scene",
            "acquired_at": "2026-01-02T00:00:00Z",
            "cloud_cover_pct": 3.0,
            "bands": ["B02", "B03", "B04", "B08"],
            "indices": {},
        }]

    monkeypatch.setattr(main.stac, "search_scenes", fake_search)
    created = client.post("/api/jobs", headers=auth["headers"], json={
        "type": "satellite_search",
        "payload": {"field_id": field["id"]},
    })
    assert created.status_code == 200, created.text
    job_id = created.json()["id"]
    job = None
    for _ in range(40):
        current = client.get(f"/api/jobs/{job_id}", headers=auth["headers"])
        assert current.status_code == 200
        job = current.json()
        if job["status"] in {"COMPLETED", "FAILED"}:
            break
        time.sleep(0.05)
    assert job["status"] == "COMPLETED", job.get("error")
    assert job["result"]["stored"] == 1
    assert job["result"]["count"] == 1
    scenes = client.get(f"/api/fields/{field['id']}/satellite/scenes", headers=auth["headers"])
    assert scenes.status_code == 200
    assert scenes.json()["count"] == 1
    assert scenes.json()["scenes"][0]["provider_scene_id"] == "sentinel-2-test-scene"