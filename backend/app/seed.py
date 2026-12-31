"""Demo seed data (clearly labelled synthetic/demo, not real observations).

The demo account lets reviewers explore every workflow without configuring an
account. All values are illustrative and must be replaced with the user's own
measurements. Set AGROVA_SEED_DEMO=0 to disable seeding.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from . import geo
from .models import (
    Activity, CostRecord, CropCycle, CropType, Farm, Field, IrrigationRecord,
    RevenueRecord, SoilObservation, User, utcnow, new_id,
)
from .security import hash_password

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "agrova-demo-2026"


def _polygon(lat: float, lon: float, width_m: float, height_m: float, notch: bool = True) -> dict[str, Any]:
    """Build a simple field polygon (metre offsets approximated locally)."""
    m_per_lat = 111132.92 - 559.82 * math.cos(2 * math.radians(lat)) + 1.175 * math.cos(4 * math.radians(lat))
    m_per_lon = 111412.84 * math.cos(math.radians(lat)) - 93.5 * math.cos(3 * math.radians(lat))
    dlat = height_m / m_per_lat
    dlon = width_m / m_per_lon
    pts = [
        (lon, lat),
        (lon + dlon, lat),
        (lon + dlon, lat + dlat),
        (lon + dlon * 0.72, lat + dlat * 0.94),
        (lon + dlon * 0.28, lat + dlat * 1.02),
        (lon, lat + dlat),
    ]
    if not notch:
        pts = [(lon, lat), (lon + dlon, lat), (lon + dlon, lat + dlat), (lon, lat + dlat)]
    coords = [[float(x), float(y)] for x, y in pts]
    coords.append(coords[0])
    return {"type": "Polygon", "coordinates": [coords]}


def _crop(session: Session, key: str, name_en: str, name_bs: str, name_hr: str, name_sr: str,
          family: str, days: int, t_base: float, frost: float, heat: float) -> CropType:
    crop = session.query(CropType).filter(CropType.key == key).first()
    if crop:
        return crop
    crop = CropType(
        key=key, name_en=name_en, name_bs=name_bs, name_hr=name_hr, name_sr=name_sr,
        family=family, default_growing_days=days, t_base_c=t_base,
        frost_threshold_c=frost, heat_threshold_c=heat,
    )
    session.add(crop)
    session.flush()
    return crop


def seed_demo(session: Session) -> dict[str, Any]:
    """Create the demo user, farm, fields, cycles, observations and records."""
    existing = session.query(User).filter(User.username == DEMO_USERNAME).first()
    if existing:
        return {"seeded": False, "reason": "demo user already exists"}

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    user = User(
        id=new_id(), username=DEMO_USERNAME, password_hash=hash_password(DEMO_PASSWORD),
        display_name="Demo Farmer (synthetic data)", language="bs", created_at=now,
    )
    session.add(user)
    session.flush()

    farm = Farm(id=new_id(), owner_id=user.id, name="Demo Farm — Žepče (synthetic)",
                region="Zenica-Doboj Canton", country="Bosnia and Herzegovina", created_at=now)
    session.add(farm)
    session.flush()

    crops = {
        "maize": _crop(session, "maize", "Maize", "Kukuruz", "Kukuruz", "Kukuruz", "Poaceae", 130, 8.0, 2.0, 32.0),
        "wheat": _crop(session, "wheat", "Wheat", "Pšenica", "Pšenica", "Pšenica", "Poaceae", 320, 0.0, -6.0, 30.0),
        "barley": _crop(session, "barley", "Barley", "Jurček", "Jurček", "Jurček", "Poaceae", 260, 2.0, -4.0, 30.0),
        "potato": _crop(session, "potato", "Potato", "Krompir", "Krompir", "Krompir", "Solanaceae", 110, 4.0, 0.0, 30.0),
        "tomato": _crop(session, "tomato", "Tomato", "Paradajz", "Paradajz", "Pomidor", "Solanaceae", 120, 10.0, 0.0, 32.0),
        "pepper": _crop(session, "pepper", "Pepper", "Paprika", "Paprika", "Paprika", "Solanaceae", 130, 10.0, 0.0, 32.0),
        "plum": _crop(session, "plum", "Plum", "Šljiva", "Šljiva", "Šljiva", "Rosaceae", 150, 5.0, -2.0, 32.0),
        "apple": _crop(session, "apple", "Apple", "Jabuka", "Jabuka", "Jabuka", "Rosaceae", 170, 5.0, -2.0, 30.0),
        "grape": _crop(session, "grape", "Grape", "Vinova loza", "Vinova loza", "Vinova loza", "Vitaceae", 160, 10.0, -5.0, 35.0),
    }

    definitions = [
        ("field_maize", "Polje kod Žepca — kukuruz", "Maize, 2.8 ha; demo record.",
         "maize", 43.5050, 18.4050, 1650, 1700, "2026-04-25", 130, "HARVESTED", "2026-10-18", 42000, "kg"),
        ("field_wheat", "Vojnici — pšenica", "Wheat, 4.6 ha; demo record.",
         "wheat", 43.5120, 18.4150, 2100, 2200, "2025-10-15", 320, "HARVESTED", "2026-07-22", 58000, "kg"),
        ("field_potato", "Potpiće — krompir", "Potato, 1.6 ha; demo record.",
         "potato", 43.5000, 18.3950, 1250, 1300, "2026-04-05", 110, "HARVESTED", "2026-08-12", 26000, "kg"),
        ("field_barley", "Livada — jurček (winter)", "Winter barley, 2.1 ha; active demo cycle.",
         "barley", 43.5180, 18.4250, 1450, 1450, "2026-10-05", 260, "ACTIVE", None, None, None),
        ("field_apple", "Jablane — apple orchard", "Apple, 2.2 ha; demo record.",
         "apple", 43.5150, 18.4320, 1500, 1500, "2025-03-20", 170, "HARVESTED", "2026-09-08", 18500, "kg"),
    ]

    from datetime import date

    def dt(value: str) -> datetime:
        y, m, d = map(int, value.split("-"))
        return datetime(y, m, d, tzinfo=timezone.utc).replace(tzinfo=None)

    for key, name, description, crop_key, lat, lon, w, h, planted, days, status, harvest_date, qty, unit in definitions:
        geom = _polygon(lat, lon, w, h)
        info = geo.describe_geometry(geom)
        field = Field(
            id=new_id(), farm_id=farm.id, name=name, description=description, geometry=geom,
            area_m2=info["area_m2"], centroid_lat=info["centroid_lat"], centroid_lon=info["centroid_lon"],
            created_at=now, updated_at=now,
        )
        session.add(field)

        cycle = CropCycle(
            id=new_id(), field_id=field.id, crop_type_id=crops[crop_key].id, variety="Demo variety",
            planting_date=dt(planted), expected_growing_days=days, status=status,
            harvest_date=dt(harvest_date) if harvest_date else None,
            harvest_quantity=qty, harvest_unit=unit, notes="Seeded demo record — illustrative values.",
            created_at=now, updated_at=now,
        )
        session.add(cycle)
        session.flush()

        # Soil observations: two per field, mixed provenance, clearly demo.
        for i, (sample_date, moisture, ph, om, prov) in enumerate([
            ("2025-10-10", 24.0, 6.2, 3.1, "LABORATORY"),
            ("2026-04-18", 21.5, 6.4, 3.4, "LABORATORY"),
        ]):
            session.add(SoilObservation(
                id=new_id(), field_id=field.id, sample_date=dt(sample_date),
                sampling_location="Demo sampling point A", soil_type="Cambisol", texture="Silty loam",
                ph=ph, moisture_pct=moisture, moisture_source="LABORATORY" if prov == "LABORATORY" else "USER_OBSERVATION",
                temperature_c=11.0 + i, organic_matter_pct=om, nitrogen_pct=0.14,
                phosphorus_ppm=22 + i * 5, potassium_ppm=140 + i * 10,
                measurement_method="Demo laboratory extract (illustrative)",
                provenance=prov, created_at=now, updated_at=now,
            ))
        # One sensor-style reading on the active field only.
        if status == "ACTIVE":
            session.add(SoilObservation(
                id=new_id(), field_id=field.id, sample_date=dt("2026-11-20"),
                sampling_location="Demo sensor 1", soil_type="Cambisol", texture="Silty loam",
                ph=None, moisture_pct=18.5, moisture_source="SENSOR", temperature_c=7.2,
                measurement_method="Demo soil moisture sensor (illustrative)",
                provenance="SENSOR", created_at=now, updated_at=now,
            ))

        # Activities.
        session.add(Activity(id=new_id(), field_id=field.id, type="planting", date=dt(planted),
                            notes="Demo planting record", quantity=None, unit=None, created_at=now, updated_at=now))
        if status == "HARVESTED" and harvest_date:
            session.add(Activity(id=new_id(), field_id=field.id, type="harvest", date=dt(harvest_date),
                                notes="Demo harvest record", quantity=qty, unit=unit,
                                created_at=now, updated_at=now))
        session.add(Activity(id=new_id(), field_id=field.id, type="inspection", date=dt("2026-06-15"),
                            notes="Demo inspection", quantity=None, unit=None, created_at=now, updated_at=now))

        # Irrigation records (measured demo volumes).
        for i, (d, vol) in enumerate([("2026-05-02", 42.0), ("2026-05-16", 38.0), ("2026-06-01", 51.0)]):
            session.add(IrrigationRecord(
                id=new_id(), field_id=field.id, date=dt(d), method="drip", volume_m3=vol,
                duration_min=90 + i * 5, source="MEASURED", notes="Demo irrigation volume",
                created_at=now, updated_at=now,
            ))

        # Costs and revenue.
        session.add(CostRecord(id=new_id(), field_id=field.id, cycle_id=cycle.id, date=dt("2026-04-20"),
                              category="seeds", description="Demo seed cost", amount=180.0, currency="EUR",
                              created_at=now, updated_at=now))
        session.add(CostRecord(id=new_id(), field_id=field.id, cycle_id=cycle.id, date=dt("2026-05-10"),
                              category="fertilizer", description="Demo fertilizer cost", amount=260.0, currency="EUR",
                              created_at=now, updated_at=now))
        if qty:
            session.add(RevenueRecord(id=new_id(), field_id=field.id, cycle_id=cycle.id, date=dt(harvest_date or "2026-09-01"),
                                     description="Demo harvest sale", amount=float(qty) * 0.45, currency="EUR",
                                     created_at=now, updated_at=now))

    session.commit()
    return {
        "seeded": True,
        "username": DEMO_USERNAME,
        "password": DEMO_PASSWORD,
        "farm_id": farm.id,
        "fields": 5,
        "note": "Synthetic demo data; replace with your own records.",
    }