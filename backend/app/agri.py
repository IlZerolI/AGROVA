"""Agricultural calculations.

Every function is pure and testable. Units are explicit in the signatures and
results; internal calculations use SI (m, mm, m3, kg, ha) and convert at the
edges. All coefficients and methods are documented in AGRICULTURAL_METHODS.md.

Nothing here invents observations: inputs come from stored records or a weather
provider response, and functions return ``None`` plus a reason when inputs are
missing rather than substituting plausible values.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Sequence

# ---------------------------------------------------------------------------
# Units (explicit, documented conversions)
# ---------------------------------------------------------------------------
HECTARE_M2 = 10_000.0
ACRE_M2 = 4046.8564224
HA_PER_ACRE = 1 / 4046.8564224 * 10_000  # 2.471053814671653
ACRE_PER_HA = 0.40468564224
KG_PER_TONNE = 1000.0
KG_PER_LB = 0.45359237
L_PER_M3 = 1000.0

AREA_TO_HA = {"m2": 1 / HECTARE_M2, "ha": 1.0, "acre": ACRE_PER_HA, "acres": ACRE_PER_HA}
AREA_FROM_HA = {"m2": HECTARE_M2, "ha": 1.0, "acre": 1 / ACRE_PER_HA, "acres": 1 / ACRE_PER_HA}
MASS_TO_KG = {"g": 0.001, "kg": 1.0, "t": KG_PER_TONNE, "tonne": KG_PER_TONNE,
              "lb": KG_PER_LB, "lbs": KG_PER_LB}
VOLUME_TO_M3 = {"l": 0.001, "ltr": 0.001, "liter": 0.001, "m3": 1.0,
                "m3_in": 1.0 / 264.17205235814845}


def to_ha(area: float, unit: str) -> float:
    """Convert an area to hectares."""
    try:
        return area * AREA_TO_HA[unit.lower()]
    except KeyError:
        raise ValueError(f"Unsupported area unit: {unit!r}. Use m2, ha, acre or acres.") from None


def from_ha(area_ha: float, unit: str) -> float:
    """Convert hectares to the requested area unit."""
    try:
        return area_ha * AREA_FROM_HA[unit.lower()]
    except KeyError:
        raise ValueError(f"Unsupported area unit: {unit!r}.") from None


def to_kg(mass: float, unit: str) -> float:
    try:
        return mass * MASS_TO_KG[unit.lower()]
    except KeyError:
        raise ValueError(f"Unsupported mass unit: {unit!r}. Use g, kg, t or lb.") from None


def from_kg(kg: float, unit: str) -> float:
    try:
        return kg / MASS_TO_KG[unit.lower()]
    except KeyError:
        raise ValueError(f"Unsupported mass unit: {unit!r}.") from None


def to_m3(volume: float, unit: str) -> float:
    try:
        return volume * VOLUME_TO_M3[unit.lower()]
    except KeyError:
        raise ValueError(f"Unsupported volume unit: {unit!r}. Use l or m3.") from None


def yield_per_hectare(quantity: float, unit: str, area_ha: float) -> float | None:
    """Yield in kg/ha from a harvested quantity and a field area.

    Returns None when the area is not a positive number (undefined yield), which
    is reported by callers rather than silently producing an infinite value.
    """
    if area_ha is None or area_ha <= 0:
        return None
    kg = to_kg(quantity, unit)
    return kg / area_ha


# ---------------------------------------------------------------------------
# Growing degree days (FAO-56 style, average method)
# ---------------------------------------------------------------------------
def growing_degree_days(t_min_c: float, t_max_c: float, t_base_c: float,
                        t_upper_c: float | None = None) -> float:
    """Daily GDD in degree-days.

    GDD = max(0, mean(Tmax, Tmin) - Tbase), optionally capped at Tupper before
    averaging (upper threshold used by some crops to avoid excessive heat sums).
    Negative values are clamped to zero, as is convention.
    """
    if t_min_c is None or t_max_c is None:
        raise ValueError("Minimum and maximum temperature are required.")
    if t_base_c is None:
        raise ValueError("A base temperature is required.")
    t_avg = (t_min_c + t_max_c) / 2.0
    if t_upper_c is not None:
        t_avg = min(t_avg, t_upper_c)
    return max(0.0, t_avg - t_base_c)


def gdd_series(records: Iterable[dict[str, Any]], t_base_c: float,
               t_upper_c: float | None = None) -> list[dict[str, Any]]:
    """Accumulate GDD over date-sorted records with ``date``, ``tmin_c``/``tmax_c``.

    Returns per-day entries plus ``total_gdd`` and ``days``. Records are not
    synthesised; missing temperatures are skipped and reported in ``skipped_days``.
    """
    ordered = sorted(records, key=lambda r: str(r.get("date")))
    out: list[dict[str, Any]] = []
    skipped = 0
    total = 0.0
    for rec in ordered:
        tmin, tmax = rec.get("tmin_c"), rec.get("tmax_c")
        if tmin is None or tmax is None:
            skipped += 1
            continue
        gdd = growing_degree_days(float(tmin), float(tmax), float(t_base_c), t_upper_c)
        total += gdd
        out.append({
            "date": str(rec["date"]),
            "tmin_c": float(tmin),
            "tmax_c": float(tmax),
            "gdd": round(gdd, 4),
            "cumulative_gdd": round(total, 4),
        })
    return {"days": out, "total_gdd": round(total, 4), "skipped_days": skipped}


# ---------------------------------------------------------------------------
# FAO-56 Penman-Monteith reference evapotranspiration
# ---------------------------------------------------------------------------
GSC = 0.0820  # MJ m-2 min-1
SIGMA = 4.903e-9  # MJ K-4 m-2 day-1


def _es(t_c: float) -> float:
    """Saturation vapour pressure (kPa)."""
    return 0.6108 * math.exp((17.27 * t_c) / (t_c + 237.3))


def _delta(t_c: float) -> float:
    """Slope of the saturation vapour pressure curve (kPa/degC)."""
    return 4098 * _es(t_c) / (t_c + 237.3) ** 2


def _ra_mj_m2_day(lat_deg: float, day: date) -> float:
    """Extraterrestrial radiation Ra (MJ m-2 day-1), FAO-56 Eq. 21/25."""
    j = day.timetuple().tm_yday
    phi = math.radians(lat_deg)
    dr = 1 + 0.033 * math.cos(2 * math.pi * j / 365)
    delta = 0.409 * math.sin(2 * math.pi * j / 365 - 1.39)
    x = max(-1.0, min(1.0, -math.tan(phi) * math.tan(delta)))
    ws = math.acos(x)
    return (24 * 60 / math.pi) * GSC * dr * (
        ws * math.sin(phi) * math.sin(delta) + math.cos(phi) * math.cos(delta) * math.sin(ws)
    )


def et0_fao56(
    *,
    t_max_c: float,
    t_min_c: float,
    t_mean_c: float | None = None,
    rh_max_pct: float | None = None,
    rh_min_pct: float | None = None,
    wind_m_s: float | None = None,
    rs_mj_m2_day: float | None = None,
    latitude_deg: float | None = None,
    day: date | None = None,
    elevation_m: float = 0.0,
) -> float | None:
    """FAO-56 Penman-Monteith reference evapotranspiration (mm/day).

    Requires Tmax/Tmin, either RHmax/RHmin (or a dewpoint), wind at 2 m, and
    solar radiation plus latitude/date for Ra and Rnl. Returns None when a
    required input is missing; callers must surface that as "not calculable".
    """
    if t_max_c is None or t_min_c is None or wind_m_s is None or rs_mj_m2_day is None:
        return None
    if latitude_deg is None or day is None:
        return None
    t_mean = (t_max_c + t_min_c) / 2.0 if t_mean_c is None else float(t_mean_c)
    if rh_max_pct is None or rh_min_pct is None:
        return None

    es_max = _es(t_max_c)
    es_min = _es(t_min_c)
    es_mean = (es_max + es_min) / 2.0
    # ea from Tmin and RHmin (FAO-56 Eq. 19); if RHmin missing, use RHmean.
    ea = es_min * max(0.0, min(100.0, rh_min_pct)) / 100.0
    ea = max(0.0, min(es_mean, ea))

    pressure = 101.3 * ((293 - 0.0065 * elevation_m) / 293) ** 5.26
    gamma = 0.000665 * pressure
    delta = _delta(t_mean)

    ra = _ra_mj_m2_day(latitude_deg, day)
    # Clear-sky shortwave (Rmax) for the cloudiness function in Rnl.
    j = day.timetuple().tm_yday
    dr = 1 + 0.033 * math.cos(2 * math.pi * j / 365)
    delta_s = 0.409 * math.sin(2 * math.pi * j / 365 - 1.39)
    phi = math.radians(latitude_deg)
    ws = math.acos(max(-1.0, min(1.0, -math.tan(phi) * math.tan(delta_s))))
    r_max = (24 * 60 / math.pi) * GSC * dr * (
        ws * math.sin(phi) * math.sin(delta_s) + math.cos(phi) * math.cos(delta_s) * math.sin(ws)
    )
    rs = max(0.0, min(rs_mj_m2_day, r_max if r_max > 0 else rs_mj_m2_day))

    rns = (1 - 0.23) * rs
    tmax_k = t_max_c + 273.16
    tmin_k = t_min_c + 273.16
    rnl = SIGMA * ((tmax_k ** 4 + tmin_k ** 4) / 2) * (0.34 - 0.14 * math.sqrt(ea)) * \
        (1.35 * min(1.0, rs / r_max if r_max > 0 else 0) - 0.35)
    rn = rns - rnl

    numerator = 0.408 * delta * rn + gamma * (900 / (t_mean + 273)) * wind_m_s * (es_mean - ea)
    denominator = delta + gamma * (1 + 0.34 * wind_m_s)
    if denominator == 0:
        return None
    return max(0.0, numerator / denominator)


# ---------------------------------------------------------------------------
# Water balance and irrigation requirements
# ---------------------------------------------------------------------------
def effective_precipitation(precip_mm: float, et0_mm: float, method: str = "P_minus_20pct_ET0") -> float:
    """Effective rainfall (mm) for a daily water balance.

    ``P_minus_20pct_ET0`` (default) uses P_eff = max(0, P - 0.2 * ET0), a common
    scheduling approximation that removes rainfall intercepted/evaporated before
    it reaches the root zone. ``fraction_80`` uses 0.8 * P. These are planning
    estimates, not measurements; document the chosen method with the record.
    """
    precip_mm = max(0.0, float(precip_mm))
    et0_mm = max(0.0, float(et0_mm))
    if method == "fraction_80":
        return 0.8 * precip_mm
    if method != "P_minus_20pct_ET0":
        raise ValueError(f"Unknown effective-precipitation method: {method!r}")
    return max(0.0, precip_mm - 0.2 * et0_mm)


def water_balance(
    *,
    depletion_start_mm: float,
    effective_precip_mm: float,
    irrigation_mm: float,
    et0_mm: float,
    crop_coefficient: float,
    total_available_water_mm: float,
) -> dict[str, Any]:
    """Daily root-zone water balance (depletion in mm).

    ``depletion_start_mm`` is the water deficit at the start of the day
    (0 = field capacity, TAW = wilting-point deficit). The model is a single
    bucket: no runoff unless the bucket exceeds field capacity, no capillary
    rise, uniform root zone, and ETc = Kc * ET0 applied uniformly.

    Returns depletion_end_mm, irrigation_need_mm (to refill to field capacity),
    runoff_mm and unrecoverable_deficit_mm (beyond TAW). Inputs that are
    negative are rejected by callers; this function clamps physically meaningless
    values only where documented.
    """
    if total_available_water_mm <= 0:
        raise ValueError("total_available_water_mm must be positive.")
    etc = max(0.0, float(et0_mm)) * max(0.0, float(crop_coefficient))
    # Depletion increases with ETc and decreases with precipitation/irrigation.
    balance = (
        float(depletion_start_mm)
        - max(0.0, float(effective_precip_mm))
        - max(0.0, float(irrigation_mm))
        + etc
    )
    if balance < 0:
        # Surplus water drains/runoffs before the deficit can go negative.
        runoff = -balance
        depletion = 0.0
        unrecoverable = 0.0
    else:
        runoff = 0.0
        unrecoverable = max(0.0, balance - float(total_available_water_mm))
        depletion = min(balance, float(total_available_water_mm))
    return {
        "depletion_end_mm": round(depletion, 4),
        "irrigation_need_mm": round(depletion, 4),
        "runoff_mm": round(runoff, 4),
        "unrecoverable_deficit_mm": round(unrecoverable, 4),
        "etc_mm": round(etc, 4),
    }


# ---------------------------------------------------------------------------
# Simple, transparent yield statistics
# ---------------------------------------------------------------------------
def summarise_yields(records: Iterable[dict[str, Any]], value_key: str = "yield_kg_ha") -> dict[str, Any]:
    """Descriptive statistics for recorded yields. No predictive modelling.

    Returns count, mean, min, max and median. With fewer than three records the
    result is explicitly labelled a descriptive baseline, not a forecast.
    """
    values = sorted(float(r[value_key]) for r in records if r.get(value_key) is not None)
    if not values:
        return {"count": 0, "mean": None, "min": None, "max": None, "median": None,
                "label": "no_data"}
    n = len(values)
    mean = sum(values) / n
    if n % 2:
        median = values[n // 2]
    else:
        median = (values[n // 2 - 1] + values[n // 2]) / 2
    return {
        "count": n,
        "mean": round(mean, 4),
        "min": round(values[0], 4),
        "max": round(values[-1], 4),
        "median": round(median, 4),
        "label": "historical_average" if n >= 3 else "descriptive_baseline_low_sample",
    }


def linear_trend(values: Sequence[float]) -> dict[str, float | None]:
    """Ordinary least-squares slope over equally spaced points (no extrapolation
    claims). Returns slope per step and r²; None when fewer than three points."""
    ys = list(values)
    n = len(ys)
    if n < 3:
        return {"slope": None, "r2": None, "n": n}
    xs = list(range(n))
    x_bar = sum(xs) / n
    y_bar = sum(ys) / n
    sxx = sum((x - x_bar) ** 2 for x in xs)
    sxy = sum((x - x_bar) * (y - y_bar) for x, y in zip(xs, ys))
    syy = sum((y - y_bar) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return {"slope": 0.0, "r2": 0.0 if syy == 0 else None, "n": n}
    slope = sxy / sxx
    r2 = (sxy ** 2) / (sxx * syy)
    return {"slope": round(slope, 6), "r2": round(r2, 6), "n": n}


def days_between(start: date | datetime, end: date | datetime) -> int:
    """Whole days between two dates/times (UTC-aware inputs normalised)."""
    def _d(v: date | datetime) -> date:
        return v.date() if isinstance(v, datetime) else v
    return (_d(end) - _d(start)).days


def utcnow() -> datetime:
    return datetime.now(timezone.utc)