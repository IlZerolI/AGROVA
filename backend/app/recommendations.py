"""Transparent rule-based decision support.

Every recommendation carries its reason, the exact inputs used, data timestamps,
a confidence label with its basis, limitations and a suggested verification.
Rules deliberately avoid dosing recommendations: no fertilizer or pesticide
quantities, no disease diagnoses. Outputs are prompts for field verification
and, where relevant, consultation with a local agronomist.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

SEVERITY_ORDER = {"info": 0, "watch": 1, "action": 2}


def _dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time(), tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _rec(
    *,
    rule_id: str,
    severity: str,
    title: str,
    reason: str,
    inputs: dict[str, Any],
    confidence: str,
    confidence_basis: str,
    limitations: list[str],
    suggested_verification: str,
    field_id: str,
    field_name: str,
    data_status: str,
) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "severity": severity,
        "title": title,
        "reason": reason,
        "inputs": inputs,
        "confidence": confidence,
        "confidence_basis": confidence_basis,
        "limitations": limitations,
        "suggested_verification": suggested_verification,
        "data_status": data_status,
        "field": {"id": field_id, "name": field_name},
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def _weather_inputs(analysis: Mapping[str, Any]) -> dict[str, Any]:
    period = analysis.get("period") or {}
    return {
        "period": period,
        "frost_days": analysis.get("frost_days"),
        "heat_days": analysis.get("heat_days"),
        "precipitation_mm": analysis.get("precipitation_mm"),
        "effective_precipitation_mm": analysis.get("effective_precipitation_mm"),
        "et0_mm_sum": analysis.get("et0_mm_sum"),
        "max_gust_ms": analysis.get("max_gust_ms"),
        "source": "Open-Meteo (provider forecast/history)",
        "retrieved_at": analysis.get("retrieved_at"),
    }


def recommendations_for_field(
    *,
    field: Mapping[str, Any],
    crop: Mapping[str, Any] | None,
    soil_observations: list[Mapping[str, Any]],
    weather: Mapping[str, Any] | None,
    satellite_series: list[Mapping[str, Any]],
    irrigation_records: list[Mapping[str, Any]],
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Evaluate the field's rules and return ordered, de-duplicated advice."""
    today = today or datetime.now(timezone.utc).date()
    out: list[dict[str, Any]] = []
    field_id = str(field.get("id"))
    field_name = str(field.get("name") or field_id)
    base_limitations = [
        "Recommendations are rule-based prompts, not prescriptions or diagnoses.",
        "Thresholds are configurable reference values; soil, climate, variety and local practice change the response.",
        "Always verify in the field and consult an agronomist before any intervention.",
    ]

    # 1. Frost exposure in the analysis window.
    if weather and (weather.get("frost_day_count") or 0) > 0 and crop:
        inputs = _weather_inputs(weather)
        inputs["threshold_c"] = crop.get("frost_threshold_c")
        out.append(_rec(
            rule_id="frost_risk",
            severity="action" if weather["frost_day_count"] >= 2 else "watch",
            title="Frost conditions detected in the weather window",
            reason=(f"{weather['frost_day_count']} day(s) at or below {crop.get('frost_threshold_c')} °C "
                    f"minimum temperature in the analysis period."),
            inputs=inputs,
            confidence="medium",
            confidence_basis="Provider forecast/history; threshold is a crop/region reference, not a site measurement.",
            limitations=base_limitations + [
                "Frost depends on radiation, dew, humidity, topography and management; a minimum-temperature threshold is a proxy.",
                "Forecast frost can change; re-check the 24–48 h outlook.",
            ],
            suggested_verification="Walk the field at dawn, check tender growth and soil surface temperature, and protect sensitive varieties if needed.",
            field_id=field_id, field_name=field_name, data_status="provider_forecast",
        ))

    # 2. Heat exposure.
    if weather and (weather.get("heat_day_count") or 0) > 0 and crop:
        out.append(_rec(
            rule_id="heat_exposure",
            severity="watch",
            title="Heat thresholds exceeded",
            reason=(f"{weather['heat_day_count']} day(s) at or above {crop.get('heat_threshold_c')} °C "
                    f"maximum temperature."),
            inputs=_weather_inputs(weather) | {"threshold_c": crop.get("heat_threshold_c")},
            confidence="medium",
            confidence_basis="Provider forecast/history; threshold is a crop/region reference.",
            limitations=base_limitations + [
                "Heat stress depends on duration, humidity, wind and growth stage, not only daily maximum temperature.",
            ],
            suggested_verification="Check crop stage and any leaf rolling/wilting; schedule sensitive operations outside the hottest hours.",
            field_id=field_id, field_name=field_name, data_status="provider_forecast",
        ))

    # 3. Dry spell with high evaporative demand.
    if weather and weather.get("et0_mm_sum") is not None:
        period_days = max(1, int((weather.get("period") or {}).get("days_covered") or 1))
        avg_et0 = float(weather["et0_mm_sum"]) / period_days
        dry_spell = (
            float(weather.get("effective_precipitation_mm") or 0.0) < 20.0
            and avg_et0 >= 4.0
            and period_days >= 7
        )
        if dry_spell:
            soil_moisture = None
            if soil_observations:
                latest = max(soil_observations, key=lambda s: str(s.get("sample_date")))
                soil_moisture = latest.get("moisture_pct")
            inputs = _weather_inputs(weather) | {
                "average_et0_mm_per_day": round(avg_et0, 2),
                "latest_soil_moisture_pct": soil_moisture,
            }
            out.append(_rec(
                rule_id="dry_spell",
                severity="watch",
                title="Prolonged dry conditions with high evapotranspiration",
                reason=(f"{period_days} days with {float(weather.get('effective_precipitation_mm') or 0.0):.1f} mm "
                        f"effective precipitation and {avg_et0:.1f} mm/day average ET0."),
                inputs=inputs,
                confidence="medium" if soil_moisture is None else "high",
                confidence_basis=("Weather only; no recent soil moisture observation." if soil_moisture is None
                                 else "Weather plus a recent soil-moisture observation."),
                limitations=base_limitations + [
                    "Effective precipitation is a modelling approximation; runoff, percolation and root depth are simplified.",
                    "Low soil moisture may already be reflected in the observation; use the value shown.",
                ],
                suggested_verification="Check soil moisture at representative depths and review irrigation planning with the water-balance tool.",
                field_id=field_id, field_name=field_name, data_status="provider_forecast+soil_observation",
            ))

    # 4. Soil moisture: missing or low.
    if soil_observations:
        latest = max(soil_observations, key=lambda s: str(s.get("sample_date")))
        moisture = latest.get("moisture_pct")
        if moisture is not None and float(moisture) < 20.0:
            out.append(_rec(
                rule_id="low_soil_moisture",
                severity="watch",
                title="Low soil moisture recorded",
                reason=f"Latest observation on {latest.get('sample_date')} records {float(moisture):.1f}% volumetric moisture.",
                inputs={
                    "sample_date": latest.get("sample_date"),
                    "moisture_pct": moisture,
                    "provenance": latest.get("provenance"),
                    "measurement_method": latest.get("measurement_method"),
                    "field_id": field_id,
                },
                confidence="high" if latest.get("provenance") in ("LABORATORY", "SENSOR") else "low",
                confidence_basis=f"Observation provenance: {latest.get('provenance')}.",
                limitations=base_limitations + [
                    "Point samples may not represent the whole field; sampling location and depth matter.",
                    "Soil moisture percentage depends on the measurement method and volume basis.",
                ],
                suggested_verification="Re-check at multiple locations/depths and compare with the water-balance estimate before irrigating.",
                field_id=field_id, field_name=field_name, data_status=str(latest.get("provenance")),
            ))
        else:
            age_days = (today - _dt(latest.get("sample_date")).date()).days if _dt(latest.get("sample_date")) else None
            if age_days is not None and age_days > 365:
                out.append(_rec(
                    rule_id="stale_soil_data",
                    severity="info",
                    title="Soil data is older than one year",
                    reason=f"Latest soil observation is from {latest.get('sample_date')} ({age_days} days ago).",
                    inputs={"sample_date": latest.get("sample_date"), "provenance": latest.get("provenance")},
                    confidence="low",
                    confidence_basis="Data age is known; agronomic relevance is not.",
                    limitations=base_limitations + ["Soil conditions change with season, tillage and inputs."],
                    suggested_verification="Plan a fresh sample with documented depth, location and laboratory/sensor method.",
                    field_id=field_id, field_name=field_name, data_status=str(latest.get("provenance")),
                ))
    else:
        out.append(_rec(
            rule_id="no_soil_data",
            severity="info",
            title="No soil observations recorded",
            reason="This field has no soil measurement records in AGROVA.",
            inputs={"soil_observation_count": 0},
            confidence="low",
            confidence_basis="Absence of data is certain; agronomic conditions are unknown.",
            limitations=base_limitations + ["Do not infer soil properties from weather or satellite data."],
            suggested_verification="Record a baseline sample (type, texture, pH, organic matter, method, provenance) or state that no data exists.",
            field_id=field_id, field_name=field_name, data_status="user_absence",
        ))

    # 5. Vegetation-index decline between the two most recent scenes.
    if len(satellite_series) >= 2:
        ordered = sorted(satellite_series, key=lambda s: str(s.get("acquired_at")))
        prev, cur = ordered[-2], ordered[-1]
        prev_stats = (prev.get("indices") or {}).get("ndvi", {})
        cur_stats = (cur.get("indices") or {}).get("ndvi", {})
        if prev_stats.get("mean") is not None and cur_stats.get("mean") is not None:
            delta = float(cur_stats["mean"]) - float(prev_stats["mean"])
            valid_fraction = min(
                float(prev_stats.get("valid_pixel_fraction") or 0),
                float(cur_stats.get("valid_pixel_fraction") or 0),
            )
            if delta < -0.10 and valid_fraction >= 0.5:
                out.append(_rec(
                    rule_id="ndvi_decline",
                    severity="watch",
                    title="Vegetation index declined between scenes",
                    reason=(f"NDVI mean changed from {float(prev_stats['mean']):.3f} on "
                            f"{prev.get('acquired_at')[:10]} to {float(cur_stats['mean']):.3f} on "
                            f"{cur.get('acquired_at')[:10]} (Δ {delta:+.3f})."),
                    inputs={
                        "previous_scene": prev.get("scene_id"),
                        "current_scene": cur.get("scene_id"),
                        "previous_ndvi": prev_stats["mean"],
                        "current_ndvi": cur_stats["mean"],
                        "delta": round(delta, 6),
                        "valid_pixel_fraction": round(valid_fraction, 4),
                        "provider": cur.get("provider"),
                    },
                    confidence="medium" if valid_fraction >= 0.7 else "low",
                    confidence_basis=f"Valid-pixel fraction {valid_fraction:.0%} in both scenes; index is derived, not a field measurement.",
                    limitations=base_limitations + [
                        "NDVI changes can come from management, phenology, soil, haze, cloud residuals or sensor differences.",
                        "A decline does not identify a cause or a specific disease/nutrient problem.",
                    ],
                    suggested_verification="Inspect the field, compare with weather/irrigation records, and use ground truth or additional imagery before acting.",
                    field_id=field_id, field_name=field_name, data_status="satellite_derived",
                ))

    # 6. Harvest overdue relative to the expected growing period.
    if crop and crop.get("status") == "ACTIVE" and crop.get("planting_date"):
        planted = _dt(crop.get("planting_date"))
        expected_days = int(crop.get("expected_growing_days") or 0)
        if planted and expected_days > 0:
            expected_end = planted.date() + timedelta(days=expected_days)
            if today > expected_end:
                out.append(_rec(
                    rule_id="harvest_overdue",
                    severity="watch",
                    title="Expected harvest date has passed",
                    reason=f"Planting on {planted.date().isoformat()} with a {expected_days}-day period implies ~{expected_end.isoformat()}.",
                    inputs={"planting_date": planted.isoformat(), "expected_growing_days": expected_days,
                            "expected_end": expected_end.isoformat(), "today": today.isoformat()},
                    confidence="low",
                    confidence_basis="Calendar estimate from the user-entered growing period; maturity varies with weather and variety.",
                    limitations=base_limitations + [
                        "Growing degree days and phenology are more informative than calendar days.",
                        "Do not harvest or delay decisions on calendar estimates alone.",
                    ],
                    suggested_verification="Check crop maturity, grain moisture/starch or tuber size, and record the actual harvest date/quantity.",
                    field_id=field_id, field_name=field_name, data_status="user_record",
                ))

    # 7. Wind exposure for field operations.
    if weather and (weather.get("max_gust_ms") or 0) >= 15:
        out.append(_rec(
            rule_id="strong_wind",
            severity="watch",
            title="Strong gusts in the weather window",
            reason=f"Maximum gust in the period is {float(weather['max_gust_ms']):.1f} m/s.",
            inputs=_weather_inputs(weather),
            confidence="medium",
            confidence_basis="Provider forecast/history; gust representation varies by model and height.",
            limitations=base_limitations + [
                "Gust factors and local terrain/trees can produce stronger surface gusts than the grid value.",
            ],
            suggested_verification="Defer sensitive operations (spraying, drying, lightweight equipment) if conditions match and re-check the forecast.",
            field_id=field_id, field_name=field_name, data_status="provider_forecast",
        ))

    # 8. Water balance need without recent irrigation.
    if weather and weather.get("et0_mm_sum") is not None and irrigation_records:
        recent_irrigation = any(
            _dt(r.get("date")) and _dt(r.get("date")) >= datetime.now(timezone.utc) - timedelta(days=14)
            for r in irrigation_records
        )
        if not recent_irrigation and float(weather.get("et0_mm_sum") or 0) >= 20:
            out.append(_rec(
                rule_id="no_recent_irrigation",
                severity="info",
                title="High evaporative demand without recent irrigation records",
                reason=f"{int((weather.get('period') or {}).get('days_covered') or 0)}-day ET0 sums to "
                       f"{float(weather['et0_mm_sum']):.1f} mm; no irrigation in the last 14 days.",
                inputs=_weather_inputs(weather) | {"irrigation_records_last_14_days": 0},
                confidence="low",
                confidence_basis="Weather demand plus the absence of records; water balance was not computed for this field.",
                limitations=base_limitations + [
                    "Irrigation may have occurred outside AGROVA; absence of a record is not proof of no water.",
                    "ET0 is reference evapotranspiration, not crop water use without a Kc.",
                ],
                suggested_verification="Verify field moisture and irrigation records; run the water-balance tool with Kc and TAW.",
                field_id=field_id, field_name=field_name, data_status="provider_forecast",
            ))

    # Deterministic ordering and de-duplication by rule id (keep highest severity).
    severity_rank = {k: i for i, k in enumerate(SEVERITY_ORDER)}
    best: dict[str, dict[str, Any]] = {}
    for rec in sorted(out, key=lambda r: (-severity_rank.get(r["severity"], 9), r["created_at"])):
        best.setdefault(rec["rule_id"], rec)
    return sorted(best.values(), key=lambda r: (-severity_rank.get(r["severity"], 9), r["rule_id"]))


def farm_summary_recommendations(
    *,
    farm_name: str,
    field_recommendations: list[dict[str, Any]],
) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for rec in field_recommendations:
        counts[rec["severity"]] = counts.get(rec["severity"], 0) + 1
    return {
        "farm_name": farm_name,
        "counts": counts,
        "total": len(field_recommendations),
        "recommendations": field_recommendations,
        "note": "Aggregate view of field-level rules; see each field for inputs, timestamps and limitations.",
    }