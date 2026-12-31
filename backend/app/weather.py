"""Weather provider integration and agricultural weather indicators.

Provider: Open-Meteo (https://open-meteo.com/), free, no API key, with a
Commercial/CC-BY attribution clause. Coverage for Bosnia and Herzegovina was
verified at design time (Sarajevo coordinates return data). The provider is
abstracted so national institutes (FHMZ / RHI RS) can be added later.

Rules enforced here:
* Every response records provider, retrieval time, forecast period and timezone.
* Missing variables stay missing; no values are imputed.
* Forecast data is labelled as forecast and never as an observation.
* If the provider fails and a cached snapshot exists, the snapshot is returned
  with ``stale=True`` and its original retrieval time; otherwise a clear
  provider-unavailable error is raised.
"""
from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

from . import agri
from .config import settings
from .models import CropType, WeatherSnapshot
from .provider_status import record as record_provider_status
from .provider_status import record_attempt, record_failure, record_retry
from .request_context import get_request_id

DAILY_FIELDS = [
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "relative_humidity_2m_max",
    "relative_humidity_2m_min",
    "precipitation_sum",
    "rain_sum",
    "snowfall_sum",
    "wind_speed_10m_mean",
    "wind_speed_10m_max",
    "wind_gusts_10m_max",
    "et0_fao_evapotranspiration",
    "shortwave_radiation_sum",
]
HOURLY_FIELDS = ["shortwave_radiation"]


class WeatherUnavailable(RuntimeError):
    """The provider could not be reached or returned unusable data."""


@dataclass
class WeatherNormalisation:
    payload: dict[str, Any]
    daily: list[dict[str, Any]]


def _get_json(url: str, timeout: float) -> dict[str, Any]:
    record_attempt("open-meteo")
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "AGROVA/2.0",
            "X-Request-ID": get_request_id(),
        },
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
        record_provider_status("open-meteo", ok=True, latency_ms=(time.monotonic() - started) * 1000)
        return result
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        record_failure("open-meteo", f"Weather provider request failed: {exc}")
        record_provider_status("open-meteo", ok=False,
                               latency_ms=(time.monotonic() - started) * 1000,
                               error=f"Weather provider request failed: {exc}")
        raise WeatherUnavailable(f"Weather provider request failed: {exc}") from exc


def build_url(latitude: float, longitude: float, days: int, past_days: int = 0,
              timezone_name: str = "Europe/Sarajevo",
              forecast_days: int | None = None) -> str:
    params = {
        "latitude": f"{latitude:.6f}",
        "longitude": f"{longitude:.6f}",
        "daily": ",".join(DAILY_FIELDS),
        "hourly": ",".join(HOURLY_FIELDS),
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,wind_direction_10m",
        "timezone": timezone_name,
        "forecast_days": str(max(0, days) if forecast_days is None else max(0, forecast_days)),
        "past_days": str(max(0, past_days)),
        "wind_speed_unit": "ms",
        "temperature_unit": "celsius",
        "precipitation_unit": "mm",
    }
    return settings.open_meteo_url + "?" + urllib.parse.urlencode(params)


def fetch_raw(latitude: float, longitude: float, days: int, past_days: int = 0,
              timezone_name: str = "Europe/Sarajevo",
              forecast_days: int | None = None) -> dict[str, Any]:
    url = build_url(latitude, longitude, days, past_days, timezone_name, forecast_days)
    try:
        return _get_json(url, settings.weather_timeout_seconds)
    except WeatherUnavailable:
        # One transient retry with a short delay.
        record_retry("open-meteo")
        import time
        time.sleep(1.0)
        return _get_json(url, settings.weather_timeout_seconds)


def normalize_raw(raw: dict[str, Any], *, provider: str = "open-meteo",
                  retrieved_at: datetime | None = None,
                  history_mode: bool = False) -> WeatherNormalisation:
    """Convert a provider response into AGROVA's stable daily schema.

    Unknown/missing values remain null. The provider's own units are recorded
    alongside each row so consumers can audit the conversion.
    """
    retrieved_at = retrieved_at or datetime.now(timezone.utc)
    offset_seconds = int(raw.get("utc_offset_seconds") or 0)
    reference_date = (retrieved_at + timedelta(seconds=offset_seconds)).date()
    daily_raw = raw.get("daily") or {}
    dates = daily_raw.get("time") or []
    units = daily_raw.get("units") or {}
    # Open-Meteo returns daily shortwave only in some plans; aggregate the hourly
    # W/m² series to MJ/m²/day (1 W/m² for one hour = 0.0036 MJ/m²).
    hourly = raw.get("hourly") or {}
    hourly_times = hourly.get("time") or []
    hourly_values = hourly.get("shortwave_radiation") or []
    hourly_shortwave: dict[str, float] = {}
    for t, v in zip(hourly_times, hourly_values):
        if v is None:
            continue
        day = str(t)[:10]
        hourly_shortwave[day] = hourly_shortwave.get(day, 0.0) + float(v) * 0.0036
    daily: list[dict[str, Any]] = []
    for i, day_str in enumerate(dates):
        def pick(key: str) -> float | None:
            vals = daily_raw.get(key)
            if not isinstance(vals, list) or i >= len(vals):
                return None
            value = vals[i]
            return None if value is None else float(value)

        shortwave = pick("shortwave_radiation_sum")
        shortwave_source = "daily_sum" if shortwave is not None else None
        if shortwave is None:
            shortwave = hourly_shortwave.get(day_str)
            shortwave_source = "hourly_sum" if day_str in hourly_shortwave else None
        row = {
            "date": day_str,
            "weather_code": pick("weather_code"),
            "tmax_c": pick("temperature_2m_max"),
            "tmin_c": pick("temperature_2m_min"),
            "rh_max_pct": pick("relative_humidity_2m_max"),
            "rh_min_pct": pick("relative_humidity_2m_min"),
            "precip_mm": pick("precipitation_sum"),
            "rain_mm": pick("rain_sum"),
            "snow_mm": pick("snowfall_sum"),
            "wind_avg_ms": pick("wind_speed_10m_mean"),
            "wind_max_ms": pick("wind_speed_10m_max"),
            "gust_ms": pick("wind_gusts_10m_max"),
            "shortwave_mj_m2": shortwave,
            "shortwave_source": shortwave_source,
            "et0_provider_mm": pick("et0_fao_evapotranspiration"),
        }
        row["is_forecast"] = day_str > reference_date.isoformat()
        if history_mode:
            # Archive/past_days data from Open-Meteo is model/reanalysis output,
            # not a station observation. ET0 is computed locally by FAO-56.
            row["provenance"] = "open-meteo-historical-model"
            row["is_observed"] = False
            row["is_forecast"] = False
            row["is_estimated"] = True
            row["et0_provenance"] = "fao56-computed"
        else:
            row["provenance"] = "open-meteo-forecast"
            row["is_observed"] = False
            row["is_estimated"] = True
            row["et0_provenance"] = "fao56-computed"
        # FAO-56 ET0 computed locally; provider value kept for cross-checking.
        et0 = None
        required = (row["tmax_c"], row["tmin_c"], row["rh_max_pct"], row["rh_min_pct"],
                    row["wind_avg_ms"], row["shortwave_mj_m2"])
        if all(v is not None for v in required):
            try:
                et0 = agri.et0_fao56(
                    t_max_c=row["tmax_c"],
                    t_min_c=row["tmin_c"],
                    rh_max_pct=row["rh_max_pct"],
                    rh_min_pct=row["rh_min_pct"],
                    wind_m_s=row["wind_avg_ms"],
                    rs_mj_m2_day=row["shortwave_mj_m2"],
                    latitude_deg=float(raw.get("latitude", 0)),
                    day=date.fromisoformat(day_str),
                )
            except (ValueError, OverflowError):
                et0 = None
        row["et0_mm"] = et0
        daily.append(row)

    current_raw = raw.get("current") or {}
    current = None
    if current_raw:
        current = {
            "time": current_raw.get("time"),
            "temperature_c": current_raw.get("temperature_2m"),
            "relative_humidity_pct": current_raw.get("relative_humidity_2m"),
            "apparent_temperature_c": current_raw.get("apparent_temperature"),
            "precip_mm": current_raw.get("precipitation"),
            "weather_code": current_raw.get("weather_code"),
            "wind_speed_ms": current_raw.get("wind_speed_10m"),
            "wind_direction_deg": current_raw.get("wind_direction_10m"),
        }

    payload = {
        "provider": provider,
        "provider_url": settings.open_meteo_url,
        "retrieved_at": retrieved_at.isoformat(),
        "timezone": raw.get("timezone"),
        "timezone_abbreviation": raw.get("timezone_abbreviation"),
        "utc_offset_seconds": raw.get("utc_offset_seconds"),
        "latitude": raw.get("latitude"),
        "longitude": raw.get("longitude"),
        "elevation_m": raw.get("elevation"),
        "daily_units": units,
        "current": current,
        "daily": daily,
        "provenance_mode": "historical_model" if history_mode else "forecast",
        "is_observed": False,
        "is_estimated": True,
        "data_status": "HISTORICAL_MODEL" if history_mode else "FORECAST",
        "note": ("Open-Meteo archive/past_days data is historical model/reanalysis output, "
                 "not a station observation. Forecast days are model forecasts. ET0 is computed "
                 "locally with FAO-56 and is therefore an estimate." if history_mode else
                 "Forecast and analysis values from the provider; forecast days are not observations. "
                 "ET0 is computed locally with FAO-56 and is therefore an estimate."),
    }
    return WeatherNormalisation(payload=payload, daily=daily)


def _as_date(value: str) -> date:
    return date.fromisoformat(str(value)[:10])


def analyse_period(daily: Iterable[dict[str, Any]], crop: CropType | None,
                   start: date | None = None, end: date | None = None,
                   effective_method: str = "P_minus_20pct_ET0") -> dict[str, Any]:
    """Compute transparent weather indicators for a date range.

    Missing values are counted, never filled. GDD uses the crop's base temperature
    (or 0 C when no crop is supplied). Frost/heat thresholds come from the crop
    catalogue defaults and are regional reference values, not universal rules.
    """
    rows = [r for r in daily if r.get("date")]
    if start is not None:
        rows = [r for r in rows if _as_date(r["date"]) >= start]
    if end is not None:
        rows = [r for r in rows if _as_date(r["date"]) <= end]
    rows = sorted(rows, key=lambda r: r["date"])
    t_base = float(getattr(crop, "t_base_c", 0.0) if crop else 0.0)
    t_upper = getattr(crop, "t_upper_c", None) if crop else None
    frost_threshold = float(getattr(crop, "frost_threshold_c", 2.0) if crop else 2.0)
    heat_threshold = float(getattr(crop, "heat_threshold_c", 32.0) if crop else 32.0)

    gdd = agri.gdd_series(
        [{"date": r["date"], "tmin_c": r.get("tmin_c"), "tmax_c": r.get("tmax_c")} for r in rows],
        t_base, t_upper,
    )
    precip_total = 0.0
    et0_total = 0.0
    effective_total = 0.0
    provider_et0_total = 0.0
    frost_days: list[str] = []
    heat_days: list[str] = []
    rain_days = 0
    missing_temp = 0
    missing_precip = 0
    missing_et0 = 0
    wind_max = 0.0
    gust_max = 0.0
    for r in rows:
        if r.get("tmin_c") is None or r.get("tmax_c") is None:
            missing_temp += 1
        if r.get("precip_mm") is None:
            missing_precip += 1
        else:
            precip_total += max(0.0, float(r["precip_mm"]))
            if float(r["precip_mm"]) >= 1.0:
                rain_days += 1
        if r.get("et0_mm") is None:
            missing_et0 += 1
        else:
            et0_total += float(r["et0_mm"])
            effective_total += agri.effective_precipitation(
                float(r.get("precip_mm") or 0.0), float(r["et0_mm"]), effective_method
            )
        if r.get("et0_provider_mm") is not None:
            provider_et0_total += float(r["et0_provider_mm"])
        if r.get("tmin_c") is not None and float(r["tmin_c"]) <= frost_threshold:
            frost_days.append(r["date"])
        if r.get("tmax_c") is not None and float(r["tmax_c"]) >= heat_threshold:
            heat_days.append(r["date"])
        wind_max = max(wind_max, float(r.get("wind_max_ms") or r.get("wind_avg_ms") or 0.0))
        gust_max = max(gust_max, float(r.get("gust_ms") or 0.0))

    return {
        "period": {
            "start": rows[0]["date"] if rows else None,
            "end": rows[-1]["date"] if rows else None,
            "days_covered": len(rows),
            "requested_start": start.isoformat() if start else None,
            "requested_end": end.isoformat() if end else None,
        },
        "crop": {"name_en": getattr(crop, "name_en", None), "t_base_c": t_base,
                 "frost_threshold_c": frost_threshold, "heat_threshold_c": heat_threshold},
        "growing_degree_days": gdd["total_gdd"],
        "gdd_days": gdd["days"],
        "gdd_skipped_days": gdd["skipped_days"],
        "precipitation_mm": round(precip_total, 2),
        "rain_days_ge_1mm": rain_days,
        "et0_mm_sum": round(et0_total, 2),
        "et0_provider_mm_sum": round(provider_et0_total, 2),
        "effective_precipitation_mm": round(effective_total, 2),
        "effective_precipitation_method": effective_method,
        "frost_days": frost_days,
        "frost_day_count": len(frost_days),
        "heat_days": heat_days,
        "heat_day_count": len(heat_days),
        "max_wind_ms": round(wind_max, 2),
        "max_gust_ms": round(gust_max, 2),
        "missing_temperature_days": missing_temp,
        "missing_precipitation_days": missing_precip,
        "missing_et0_days": missing_et0,
        "limitations": [
            "Indicators are summaries of provider forecast/history, not on-site measurements.",
            "Frost and heat thresholds are crop/region reference defaults; local agronomy may differ.",
            "GDD uses the average method and the configured base temperature; cultivar responses vary.",
            "Forecast values can change; re-read before operational decisions.",
        ],
    }


def _snapshot_is_fresh(snapshot: WeatherSnapshot | None, minutes: int) -> bool:
    if snapshot is None:
        return False
    retrieved = snapshot.retrieved_at
    if retrieved.tzinfo is None:
        retrieved = retrieved.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - retrieved
    return age <= timedelta(minutes=minutes)


def _snapshot_age_minutes(snapshot: WeatherSnapshot) -> float:
    retrieved = snapshot.retrieved_at
    if retrieved.tzinfo is None:
        retrieved = retrieved.replace(tzinfo=timezone.utc)
    return round((datetime.now(timezone.utc) - retrieved).total_seconds() / 60, 1)


def get_field_weather(session, field, days: int = 7, past_days: int = 0,
                      timezone_name: str = "Europe/Sarajevo", force: bool = False):
    """Return normalised weather, using the cache unless forced.

    Caches per field location. On provider failure, returns the latest snapshot
    marked stale when available; otherwise raises WeatherUnavailable.
    """
    from .models import WeatherSnapshot  # local import to avoid cycles

    existing = (
        session.query(WeatherSnapshot)
        .filter(WeatherSnapshot.field_id == field.id)
        .order_by(WeatherSnapshot.retrieved_at.desc())
        .first()
    )
    if not force and _snapshot_is_fresh(existing, settings.weather_cache_minutes):
        payload = dict(existing.payload)
        payload["cached"] = True
        payload["stale"] = False
        payload["age_minutes"] = _snapshot_age_minutes(existing)
        return payload

    try:
        raw = fetch_raw(field.centroid_lat, field.centroid_lon, days, past_days, timezone_name)
        norm = normalize_raw(
            raw,
            retrieved_at=datetime.now(timezone.utc),
        )
    except WeatherUnavailable as exc:
        if existing is not None:
            payload = dict(existing.payload)
            payload["cached"] = True
            payload["stale"] = True
            payload["provider_error"] = str(exc)
            payload["age_minutes"] = _snapshot_age_minutes(existing)
            return payload
        raise WeatherUnavailable(
            f"No cached weather and the provider is unreachable: {exc}"
        ) from exc

    snapshot = WeatherSnapshot(
        field_id=field.id,
        provider=norm.payload["provider"],
        latitude=float(field.centroid_lat),
        longitude=float(field.centroid_lon),
        retrieved_at=datetime.now(timezone.utc),
        observed_at=datetime.now(timezone.utc),
        payload=norm.payload,
    )
    session.add(snapshot)
    session.commit()
    return norm.payload


def fetch_history(latitude: float, longitude: float, days: int = 90,
                  timezone_name: str = "Europe/Sarajevo") -> dict[str, Any]:
    """Fetch past_days archive data (model/reanalysis, not station observations)."""
    days = max(1, min(92, int(days)))
    raw = fetch_raw(latitude, longitude, 1, days, timezone_name, forecast_days=0)
    return normalize_raw(raw, history_mode=True, retrieved_at=datetime.now(timezone.utc)).payload


def _history_row_from_db(row: WeatherHistory) -> dict[str, Any]:
    return {
        "date": row.date.isoformat() if row.date else None,
        "tmax_c": row.tmax_c,
        "tmin_c": row.tmin_c,
        "rh_max_pct": row.rh_max_pct,
        "rh_min_pct": row.rh_min_pct,
        "precip_mm": row.precip_mm,
        "rain_mm": row.rain_mm,
        "snow_mm": row.snow_mm,
        "wind_avg_ms": row.wind_avg_ms,
        "wind_max_ms": row.wind_max_ms,
        "gust_ms": row.gust_ms,
        "shortwave_mj_m2": row.shortwave_mj_m2,
        "et0_mm": row.et0_mm,
        "et0_provider_mm": row.et0_provider_mm,
        "gdd": row.gdd,
        "provenance": row.provenance,
        "is_observed": bool(row.is_observed),
        "is_forecast": bool(row.is_forecast),
        "is_estimated": bool(row.is_estimated),
        "data_status": row.data_status,
        "retrieved_at": row.retrieved_at.isoformat() if row.retrieved_at else None,
    }


def _provenance_summary(daily: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for row in daily:
        key = str(row.get("provenance") or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return {
        "counts": counts,
        "observed_days": sum(1 for r in daily if r.get("is_observed")),
        "forecast_days": sum(1 for r in daily if r.get("is_forecast")),
        "estimated_days": sum(1 for r in daily if r.get("is_estimated")),
        "missing_temperature_days": sum(1 for r in daily if r.get("tmin_c") is None or r.get("tmax_c") is None),
        "missing_precipitation_days": sum(1 for r in daily if r.get("precip_mm") is None),
        "missing_et0_days": sum(1 for r in daily if r.get("et0_mm") is None),
        "note": "Open-Meteo archive/forecast values are model output; ET0 is FAO-56 computed from model inputs. "
                "None of these are station observations unless a future provider supplies observed data.",
    }


def _history_payload(rows: list[WeatherHistory], *, field: Field, crop: CropType | None,
                    cached: bool, stale: bool, retrieved_at: datetime,
                    provider_error: str | None = None) -> dict[str, Any]:
    rows = sorted(rows, key=lambda r: r.date)
    daily = [_history_row_from_db(r) for r in rows]
    start = rows[0].date if rows else None
    end = rows[-1].date if rows else None
    analysis = analyse_period(daily, crop, start, end) if daily else {
        "period": {"start": None, "end": None, "days_covered": 0},
        "limitations": ["No weather history is available."],
    }
    return {
        "provider": "open-meteo",
        "provider_url": settings.open_meteo_url,
        "timezone": "Europe/Sarajevo",
        "latitude": field.centroid_lat,
        "longitude": field.centroid_lon,
        "retrieved_at": retrieved_at.isoformat() if retrieved_at else None,
        "daily": daily,
        "analysis": analysis,
        "provenance_summary": _provenance_summary(daily),
        "row_count": len(daily),
        "stored": True,
        "cached": cached,
        "stale": stale,
        "provider_error": provider_error,
        "data_status": "STALE_CACHE" if stale else "HISTORICAL_MODEL",
        "note": ("Historical Open-Meteo model/reanalysis data. ET0 is computed locally with FAO-56. "
                 "Values are not station observations."),
    }


def get_field_weather_history(
    session,
    field: Field,
    days: int = 90,
    crop: CropType | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Return stored/fetched daily weather history, upserting by field/date/provider."""
    from .models import WeatherHistory  # local import to avoid cycles

    days = max(1, min(92, int(days)))
    existing = (
        session.query(WeatherHistory)
        .filter(WeatherHistory.field_id == field.id)
        .order_by(WeatherHistory.date.asc())
        .all()
    )
    if not force and len(existing) >= days:
        return _history_payload(
            existing[-days:], field=field, crop=crop, cached=True, stale=False,
            retrieved_at=existing[-1].retrieved_at or datetime.now(timezone.utc),
        )

    try:
        payload = fetch_history(field.centroid_lat, field.centroid_lon, days)
    except WeatherUnavailable as exc:
        if existing:
            return _history_payload(
                existing[-days:], field=field, crop=crop, cached=True, stale=True,
                retrieved_at=existing[-1].retrieved_at or datetime.now(timezone.utc),
                provider_error=str(exc),
            )
        raise

    by_date = {row.date: row for row in existing}
    now = datetime.now(timezone.utc)
    for row in payload["daily"]:
        day = date.fromisoformat(str(row["date"])[:10])
        obj = by_date.get(day)
        if obj is None:
            obj = WeatherHistory(
                field_id=field.id, date=day, provider=payload.get("provider", "open-meteo"),
                retrieved_at=now,
            )
            session.add(obj)
        obj.provider = payload.get("provider", "open-meteo")
        obj.provenance = row.get("provenance") or "open-meteo-historical-model"
        obj.is_observed = bool(row.get("is_observed"))
        obj.is_forecast = bool(row.get("is_forecast"))
        obj.is_estimated = bool(row.get("is_estimated"))
        obj.retrieved_at = now
        obj.tmax_c = row.get("tmax_c")
        obj.tmin_c = row.get("tmin_c")
        obj.rh_max_pct = row.get("rh_max_pct")
        obj.rh_min_pct = row.get("rh_min_pct")
        obj.precip_mm = row.get("precip_mm")
        obj.rain_mm = row.get("rain_mm")
        obj.snow_mm = row.get("snow_mm")
        obj.wind_avg_ms = row.get("wind_avg_ms")
        obj.wind_max_ms = row.get("wind_max_ms")
        obj.gust_ms = row.get("gust_ms")
        obj.shortwave_mj_m2 = row.get("shortwave_mj_m2")
        obj.et0_mm = row.get("et0_mm")
        obj.et0_provider_mm = row.get("et0_provider_mm")
        obj.data_status = "HISTORICAL_MODEL"
        by_date[day] = obj
    session.commit()

    ordered = [by_date[d] for d in sorted(by_date)]
    return _history_payload(
        ordered[-days:], field=field, crop=crop, cached=False, stale=False, retrieved_at=now
    )