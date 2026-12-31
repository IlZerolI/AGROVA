"""CSV/JSON exports with provenance columns.

CSV values that could be interpreted as spreadsheet formulas are prefixed with
an apostrophe. Exports never include password hashes or secrets.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, date
from typing import Any, Iterable, Mapping


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    text = str(value)
    if text.startswith(("=", "+", "@", "\t", "\r")):
        return "'" + text
    return text


def rows_to_csv(columns: list[str], rows: Iterable[Mapping[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_cell(row.get(col)) for col in columns])
    return buffer.getvalue()


def fields_rows(fields: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for f in fields:
        rows.append({
            "id": f.get("id"),
            "farm_id": f.get("farm_id"),
            "name": f.get("name"),
            "description": f.get("description"),
            "area_m2": f.get("area_m2"),
            "area_ha": f.get("area_ha"),
            "area_acres": f.get("area_acres"),
            "perimeter_m": f.get("perimeter_m"),
            "centroid_lat": f.get("centroid_lat"),
            "centroid_lon": f.get("centroid_lon"),
            "geometry_wkt_or_geojson": json.dumps(f.get("geometry"), ensure_ascii=False),
            "current_cycle_id": f.get("current_cycle_id"),
            "updated_at": f.get("updated_at"),
        })
    return rows


def activities_rows(activities: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{
        "id": a.get("id"), "field_id": a.get("field_id"), "type": a.get("type"),
        "date": a.get("date"), "notes": a.get("notes"), "quantity": a.get("quantity"),
        "unit": a.get("unit"), "created_at": a.get("created_at"),
    } for a in activities]


def soil_rows(observations: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{
        "id": o.get("id"), "field_id": o.get("field_id"), "sample_date": o.get("sample_date"),
        "sampling_location": o.get("sampling_location"), "soil_type": o.get("soil_type"),
        "texture": o.get("texture"), "ph": o.get("ph"), "moisture_pct": o.get("moisture_pct"),
        "moisture_source": o.get("moisture_source"), "temperature_c": o.get("temperature_c"),
        "organic_matter_pct": o.get("organic_matter_pct"), "nitrogen_pct": o.get("nitrogen_pct"),
        "phosphorus_ppm": o.get("phosphorus_ppm"), "potassium_ppm": o.get("potassium_ppm"),
        "measurement_method": o.get("measurement_method"), "provenance": o.get("provenance"),
        "created_at": o.get("created_at"),
    } for o in observations]


def irrigation_rows(records: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{
        "id": r.get("id"), "field_id": r.get("field_id"), "date": r.get("date"),
        "method": r.get("method"), "volume_m3": r.get("volume_m3"),
        "duration_min": r.get("duration_min"), "source": r.get("source"), "notes": r.get("notes"),
        "created_at": r.get("created_at"),
    } for r in records]


def harvest_rows(cycles: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{
        "id": c.get("id"), "field_id": c.get("field_id"), "crop_type_id": c.get("crop_type_id"),
        "crop": c.get("crop_name"), "variety": c.get("variety"),
        "planting_date": c.get("planting_date"), "harvest_date": c.get("harvest_date"),
        "quantity": c.get("harvest_quantity"), "unit": c.get("harvest_unit"),
        "quantity_kg": c.get("harvest_quantity_kg"), "field_area_ha": c.get("field_area_ha"),
        "yield_kg_ha": c.get("yield_kg_ha"), "provenance": c.get("provenance", "USER_RECORDED"),
    } for c in cycles]


def costs_revenue_rows(costs: Iterable[Mapping[str, Any]], revenues: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for c in costs:
        rows.append({"type": "cost", "id": c.get("id"), "field_id": c.get("field_id"),
                     "cycle_id": c.get("cycle_id"), "date": c.get("date"), "category": c.get("category"),
                     "description": c.get("description"), "amount": c.get("amount"),
                     "currency": c.get("currency")})
    for r in revenues:
        rows.append({"type": "revenue", "id": r.get("id"), "field_id": r.get("field_id"),
                     "cycle_id": r.get("cycle_id"), "date": r.get("date"), "category": "revenue",
                     "description": r.get("description"), "amount": r.get("amount"),
                     "currency": r.get("currency")})
    return rows


def farm_to_dict(farm: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in farm.items() if k != "password_hash"}


def bundle_to_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str, indent=2)


CSV_COLUMNS = {
    "fields": ["id", "farm_id", "name", "description", "area_m2", "area_ha", "area_acres",
               "perimeter_m", "centroid_lat", "centroid_lon", "geometry_wkt_or_geojson",
               "current_cycle_id", "updated_at"],
    "activities": ["id", "field_id", "type", "date", "notes", "quantity", "unit", "created_at"],
    "soil": ["id", "field_id", "sample_date", "sampling_location", "soil_type", "texture", "ph",
             "moisture_pct", "moisture_source", "temperature_c", "organic_matter_pct",
             "nitrogen_pct", "phosphorus_ppm", "potassium_ppm", "measurement_method", "provenance",
             "created_at"],
    "irrigation": ["id", "field_id", "date", "method", "volume_m3", "duration_min", "source", "notes", "created_at"],
    "harvests": ["id", "field_id", "crop_type_id", "crop", "variety", "planting_date", "harvest_date",
                 "quantity", "unit", "quantity_kg", "field_area_ha", "yield_kg_ha", "provenance"],
    "costs_revenue": ["type", "id", "field_id", "cycle_id", "date", "category", "description", "amount", "currency"],
}