"""Shared pytest fixtures for AGROVA.

The app uses a temporary SQLite database for the test session. Weather calls are
mocked in the API tests so the suite does not depend on network access.
"""
from __future__ import annotations

import os
import sys
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Must be set before importing the app: config reads it at import time.
os.environ.setdefault("AGROVA_DATA_DIR", tempfile.mkdtemp(prefix="agrova-tests-"))

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    # The limiter is shared/durable; isolate tests from each other's counters.
    from app.ratelimit import rate_limiter

    rate_limiter.reset()
    yield
    rate_limiter.reset()


@pytest.fixture
def auth(client):
    username = "u_" + uuid.uuid4().hex[:10]
    password = "Passw0rd123"
    r = client.post(
        "/api/auth/register",
        json={"username": username, "password": password, "display_name": "Pytest User"},
    )
    assert r.status_code == 200, r.text
    return {
        "headers": {"Authorization": f"Bearer {r.json()['access_token']}"},
        "username": username,
        "password": password,
    }


@pytest.fixture
def new_farm(client, auth):
    def _make(name: str = "Test Farm", region: str = "Test"):
        r = client.post("/api/farms", json={"name": name, "region": region}, headers=auth["headers"])
        assert r.status_code == 200, r.text
        return r.json()

    return _make


SQUARE_RING = [
    [18.4000, 43.5000],
    [18.4012, 43.5000],
    [18.4012, 43.5009],
    [18.4000, 43.5009],
    [18.4000, 43.5000],
]


@pytest.fixture
def new_field(client, auth, new_farm):
    def _make(name: str = "Test Field", ring=None):
        farm = new_farm()
        r = client.post(
            f"/api/farms/{farm['id']}/fields",
            json={
                "name": name,
                "description": "pytest field",
                "geometry": {"type": "Polygon", "coordinates": [ring or SQUARE_RING]},
            },
            headers=auth["headers"],
        )
        assert r.status_code == 200, r.text
        return farm["id"], r.json()

    return _make


def synthetic_weather(
    days: int = 12,
    precip_mm: float = 0.0,
    tmax_c: float = 12.0,
    tmin_c: float = 3.0,
    shortwave_w_m2: float = 220.0,
) -> dict:
    """A minimal Open-Meteo-shaped payload, ending today (Europe/Sarajevo)."""
    today = datetime.now(timezone.utc).date()
    dates = [(today - timedelta(days=days - 1 - i)) for i in range(days)]
    daily = {
        "time": [d.isoformat() for d in dates],
        "weather_code": [2] * len(dates),
        "temperature_2m_max": [tmax_c] * len(dates),
        "temperature_2m_min": [tmin_c] * len(dates),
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
    hourly_times = []
    hourly_values = []
    for d in dates:
        for hour in range(24):
            hourly_times.append(f"{d.isoformat()}T{hour:02d}:00")
            hourly_values.append(shortwave_w_m2)
    return {
        "latitude": 43.505,
        "longitude": 18.405,
        "elevation": 500,
        "timezone": "Europe/Sarajevo",
        "utc_offset_seconds": 3600,
        "daily": daily,
        "hourly": {"time": hourly_times, "shortwave_radiation": hourly_values},
    }