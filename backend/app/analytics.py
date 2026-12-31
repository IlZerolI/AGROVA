"""Field analytics: trends, seasonality and report assembly.

All functions are deterministic transformations of supplied data. Nothing here
fetches a provider or estimates a value that the caller did not supply; missing
values stay missing and are reported with reasons.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from . import agri


def _points(scenes: Sequence[Mapping[str, Any]], index_name: str) -> list[dict[str, Any]]:
    out = []
    for scene in scenes:
        indices = scene.get("indices") or {}
        stats = indices.get(index_name)
        if not stats or stats.get("mean") is None:
            continue
        acquired = scene.get("acquired_at")
        try:
            day = datetime.fromisoformat(str(acquired).replace("Z", "+00:00")).date()
        except Exception:
            continue
        out.append({
            "date": day.isoformat(),
            "mean": float(stats["mean"]),
            "p50": stats.get("p50"),
            "valid_pixel_fraction": stats.get("valid_pixel_fraction"),
            "scene_id": scene.get("scene_id"),
            "provider_scene_id": scene.get("provider_scene_id") or scene.get("scene_id"),
            "cloud_cover_pct": scene.get("cloud_cover_pct"),
        })
    out.sort(key=lambda p: p["date"])
    return out


def _trend(points: Sequence[Mapping[str, Any]], values: Sequence[float]) -> dict[str, Any]:
    trend = agri.linear_trend(list(values))
    n = len(values)
    first = points[0]["date"] if points else None
    last = points[-1]["date"] if points else None
    try:
        span_days = max(1, (date.fromisoformat(last) - date.fromisoformat(first)).days) if first and last else 1
    except Exception:
        span_days = 1
    slope_per_observation = trend.get("slope")
    slope_per_day = None
    if slope_per_observation is not None and n > 1:
        slope_per_day = round(float(slope_per_observation) * (n - 1) / span_days, 6)
    change = round(float(values[-1]) - float(values[0]), 6) if n else None
    r2 = trend.get("r2")
    if n < 3:
        confidence = "low"
        direction = "insufficient_data"
    elif abs(slope_per_day or 0.0) < 0.002:
        confidence = "medium"
        direction = "flat"
    elif r2 is not None and float(r2) >= 0.7:
        confidence = "high" if n >= 5 and span_days >= 30 else "medium"
        direction = "increasing" if float(slope_per_day) > 0 else "decreasing"
    else:
        confidence = "low"
        direction = "increasing" if float(slope_per_day) > 0 else "decreasing"
    return {
        "n": n,
        "start": first,
        "end": last,
        "span_days": span_days,
        "mean_start": round(float(values[0]), 6) if n else None,
        "mean_end": round(float(values[-1]), 6) if n else None,
        "change": change,
        "slope_per_observation": slope_per_observation,
        "slope_per_day": slope_per_day,
        "linear": trend,
        "direction": direction,
        "confidence": confidence,
        "limitations": [
            "Vegetation indices are affected by cloud/atmospheric correction, viewing geometry, soil background and residue.",
            "A trend is a statistical description of the supplied scenes, not a diagnosis or yield prediction.",
        ],
    }


def vegetation_trend(scenes: Sequence[Mapping[str, Any]], index_name: str = "ndvi") -> dict[str, Any]:
    points = _points(scenes, index_name)
    values = [p["mean"] for p in points]
    return {
        "index_name": index_name,
        "points": points,
        "trend": _trend(points, values),
        "missing": [] if points else ["No scene with a valid " + index_name + " mean is stored for this field."],
        "note": "NDVI/NDWI values are per-scene window statistics; dates are acquisition dates.",
    }


def moisture_trend(
    weather: Mapping[str, Any] | None,
    ndwi_points: Sequence[Mapping[str, Any]] | None = None,
    soil_moisture: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    daily = (weather or {}).get("daily") or []
    precip = sum(float(r.get("precip_mm") or 0.0) for r in daily)
    et0 = sum(float(r.get("et0_mm") or 0.0) for r in daily)
    effective = sum(
        max(0.0, float(r.get("precip_mm") or 0.0) - 0.2 * float(r.get("et0_mm") or 0.0))
        for r in daily
    )
    ndwi = [float(p["mean"]) for p in (ndwi_points or []) if p.get("mean") is not None]
    soil = [float(s.get("moisture_pct")) for s in (soil_moisture or []) if s.get("moisture_pct") is not None]
    ndwi_trend = _trend(list(ndwi_points or [])[:0], ndwi) if ndwi else {"n": 0, "slope_per_day": None}
    # Rebuild the trend from actual points when available.
    if ndwi_points:
        ndwi_trend = _trend(ndwi_points, ndwi)
    return {
        "window": {
            "start": daily[0].get("date") if daily else None,
            "end": daily[-1].get("date") if daily else None,
            "days": len(daily),
        },
        "precipitation_mm": round(precip, 3),
        "et0_mm": round(et0, 3),
        "effective_precipitation_mm": round(effective, 3),
        "ndwi_mean": round(sum(ndwi) / len(ndwi), 6) if ndwi else None,
        "ndwi_trend": ndwi_trend,
        "soil_moisture_latest_pct": soil[-1] if soil else None,
        "soil_moisture_points": len(soil),
        "limitations": [
            "Precipitation and ET0 are Open-Meteo model output; effective precipitation is a simple P - 20% ET0 proxy.",
            "NDWI is a relative canopy/water proxy, not a soil moisture measurement.",
            "Soil moisture, when supplied, is a sampled field measurement and may not represent the whole field.",
        ],
    }


def seasonal_comparison(scenes: Sequence[Mapping[str, Any]], index_name: str = "ndvi") -> dict[str, Any]:
    grouped: dict[str, list[float]] = {}
    for point in _points(scenes, index_name):
        month = point["date"][:7]
        grouped.setdefault(month, []).append(float(point["mean"]))
    months = [
        {
            "month": month,
            "n": len(values),
            "mean": round(sum(values) / len(values), 6),
            "min": round(min(values), 6),
            "max": round(max(values), 6),
        }
        for month, values in sorted(grouped.items())
    ]
    current = months[-1] if months else None
    previous = months[-2] if len(months) > 1 else None
    delta = None
    if current and previous:
        delta = round(float(current["mean"]) - float(previous["mean"]), 6)
    return {
        "index_name": index_name,
        "months": months,
        "current_month": current,
        "previous_month": previous,
        "delta_current_minus_previous": delta,
        "limitations": [
            "Monthly means mix scenes with different cloud, geometry and crop stages.",
            "With fewer than two months there is no seasonal comparison.",
        ],
        "note": "Seasonal comparison uses only acquired scenes; missing months stay absent.",
    }


def crop_cycle_comparisons(cycles: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    rows = []
    for cycle in sorted(cycles, key=lambda c: str(c.get("start_date") or "")):
        rows.append({
            "cycle_id": cycle.get("id"),
            "crop": cycle.get("crop_name") or cycle.get("crop"),
            "variety": cycle.get("variety"),
            "start_date": cycle.get("start_date"),
            "end_date": cycle.get("end_date"),
            "yield_kg_ha": cycle.get("yield_kg_ha"),
            "total_yield_kg": cycle.get("total_yield_kg"),
            "mean_ndvi": cycle.get("mean_ndvi"),
            "precipitation_mm": cycle.get("precipitation_mm"),
            "et0_mm": cycle.get("et0_mm"),
            "irrigation_mm": cycle.get("irrigation_mm"),
            "notes": cycle.get("notes"),
        })
    comparisons = []
    for previous, current in zip(rows, rows[1:]):
        comparisons.append({
            "previous_cycle_id": previous.get("cycle_id"),
            "current_cycle_id": current.get("cycle_id"),
            "yield_delta_kg_ha": (
                round(float(current["yield_kg_ha"]) - float(previous["yield_kg_ha"]), 4)
                if current.get("yield_kg_ha") is not None and previous.get("yield_kg_ha") is not None
                else None
            ),
            "mean_ndvi_delta": (
                round(float(current["mean_ndvi"]) - float(previous["mean_ndvi"]), 6)
                if current.get("mean_ndvi") is not None and previous.get("mean_ndvi") is not None
                else None
            ),
        })
    return {
        "cycles": rows,
        "comparisons": comparisons,
        "limitations": [
            "Cycles differ in crop, variety, weather and management; a delta is descriptive, not a treatment effect.",
            "Missing yields or indices remain missing and are not interpolated.",
        ],
    }


def build_field_report(
    *,
    field: Mapping[str, Any],
    cycles: Sequence[Mapping[str, Any]],
    scenes: Sequence[Mapping[str, Any]],
    weather: Mapping[str, Any] | None,
    recommendations: Sequence[Mapping[str, Any]],
    water_balance: Mapping[str, Any] | None,
    crop: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Assemble a transparent field report from already-fetched data."""
    ndvi = vegetation_trend(scenes, "ndvi")
    ndwi = vegetation_trend(scenes, "ndwi")
    moisture = moisture_trend(weather, ndwi.get("points"), [])
    cycle_metrics = []
    # Attach the latest NDVI mean per cycle where a scene falls inside the cycle window.
    for cycle in cycles:
        start = str(cycle.get("start_date") or "")
        end = str(cycle.get("end_date") or "")
        means = [
            p["mean"] for p in ndwi.get("points", [])
            if (not start or p["date"] >= start) and (not end or p["date"] <= end)
        ]
        cycle_metrics.append({
            **cycle,
            "mean_ndwi_in_cycle": round(sum(means) / len(means), 6) if means else None,
        })
    cycle_comparisons = crop_cycle_comparisons(cycle_metrics)
    return {
        "report_type": "field_report",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "field": {
            "id": field.get("id"),
            "name": field.get("name"),
            "area_ha": field.get("area_ha"),
            "geometry": field.get("geometry"),
            "crop": crop,
        },
        "cycles": cycles,
        "crop_cycle_comparisons": cycle_comparisons,
        "vegetation": {"ndvi": ndvi, "ndwi": ndwi},
        "moisture": moisture,
        "weather": {
            "provider": (weather or {}).get("provider"),
            "retrieved_at": (weather or {}).get("retrieved_at"),
            "stale": (weather or {}).get("stale"),
            "analysis": (weather or {}).get("analysis"),
            "provenance_summary": (weather or {}).get("provenance_summary"),
            "note": (weather or {}).get("note"),
        },
        "recommendations": list(recommendations),
        "water_balance": water_balance,
        "data_status": "mixed",
        "limitations": [
            "Satellite indices are scene-window statistics from real provider imagery; they are not ground measurements.",
            "Weather archive/forecast values are model output; ET0 is FAO-56 computed.",
            "Recommendations are rule-based prompts with inputs and limitations; they are not prescriptions or diagnoses.",
            "The report is a snapshot; later acquisitions/observations can change every section.",
        ],
        "notes": [
            "Missing data is reported as null/missing with a reason; it is not imputed.",
            "All values are accompanied by their source and processing context where available.",
        ],
    }