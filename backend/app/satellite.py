"""Satellite ingestion and vegetation-index analysis.

No satellite product is downloaded automatically. Sources (Copernicus
Data Space / Sentinel Hub) require user credentials and explicit activation;
when unavailable the API returns a transparent ``UNAVAILABLE`` state.

Index maths is pure NumPy. GeoTIFF ingestion optionally uses rasterio; if it
is not installed the endpoint explains what to install instead of faking data.
Invalid pixels (nodata, NaN, non-positive denominators) and cloud masks (Sentinel-2
SCL classes) are excluded before statistics. Derived PNG previews are written
from the actual raster values, never synthetic placeholders.
"""
from __future__ import annotations

import json
import math
import os
import struct
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

import numpy as np

try:  # optional dependency
    import rasterio  # type: ignore
except Exception:  # pragma: no cover - depends on environment
    rasterio = None


class MissingBands(ValueError):
    def __init__(self, missing: list[str], index_name: str | None = None):
        self.missing = missing
        self.index_name = index_name
        super().__init__(f"Missing band(s) for {index_name or 'index'}: {', '.join(missing)}")


class RasterioUnavailable(RuntimeError):
    pass


class NoValidPixels(ValueError):
    pass


INDEX_DEFINITIONS: dict[str, dict[str, Any]] = {
    "ndvi": {
        "formula": "(NIR - RED) / (NIR + RED)",
        "bands": ["B08_nir", "B04_red"],
        "range": [-1.0, 1.0],
        "interpretation": "Vigour/green biomass proxy; affected by soil background, "
        "atmosphere, saturation in dense canopies and water. It does not diagnose "
        "a specific disease or nutrient deficiency.",
    },
    "evi": {
        "formula": "2.5 * (NIR - RED) / (NIR + 6*RED + 7.5*BLUE + 1)",
        "bands": ["B08_nir", "B04_red", "B02_blue"],
        "range": [-1.0, 1.0],
        "interpretation": "Optimised to reduce soil/atmosphere influence; still a "
        "vegetation index, not a direct measurement of biomass or health.",
    },
    "ndwi": {
        "formula": "(GREEN - NIR) / (GREEN + NIR)",
        "bands": ["B03_green", "B08_nir"],
        "range": [-1.0, 1.0],
        "interpretation": "Water/moisture indicator for vegetation and surfaces; "
        "sensitive to atmosphere and instrument calibration. Not a soil-moisture measurement.",
    },
    "ndmi": {
        "formula": "(NIR - SWIR1) / (NIR + SWIR1)",
        "bands": ["B08_nir", "B11_swir1"],
        "range": [-1.0, 1.0],
        "interpretation": "Normalized difference moisture index; canopy water-content "
        "proxy, not a soil-moisture measurement.",
    },
    "mndwi": {
        "formula": "(GREEN - SWIR1) / (GREEN + SWIR1)",
        "bands": ["B03_green", "B11_swir1"],
        "range": [-1.0, 1.0],
        "interpretation": "Modified NDWI, often better for open water; not a field-wide "
        "soil-moisture measurement.",
    },
}

# Sentinel-2 Scene Classification Layer (SCL) classes considered invalid/cloud.
SCL_INVALID = {0, 1, 3, 8, 9, 10, 11}
SCL_LABELS = {
    0: "no data", 1: "saturated/defective", 2: "dark area", 3: "cloud shadow",
    4: "vegetation", 5: "not vegetated", 6: "water", 7: "unclassified",
    8: "cloud medium probability", 9: "cloud high probability",
    10: "thin cirrus", 11: "snow/ice",
}


def _as_float_band(band: np.ndarray) -> np.ndarray:
    return band.astype("float64", copy=True)


def prepare_band(band: np.ndarray, scale: float = 1.0, offset: float = 0.0) -> np.ndarray:
    """Apply DN scale/offset and convert to reflectance-like float values."""
    arr = _as_float_band(band)
    return arr * float(scale) + float(offset)


def invalid_mask(*arrays: np.ndarray, nodata: float | None = None) -> np.ndarray:
    """True where any band is NaN/inf/nodata (pixel is unusable)."""
    mask = np.zeros(np.broadcast_shapes(*(a.shape for a in arrays)), dtype=bool)
    for arr in arrays:
        mask |= ~np.isfinite(arr)
    if nodata is not None:
        for arr in arrays:
            mask |= arr == float(nodata)
    return mask


def scl_mask(scl: np.ndarray) -> np.ndarray:
    """True where SCL indicates cloud, shadow, snow or no data."""
    return np.isin(scl, list(SCL_INVALID))


def _safe_ratio(num: np.ndarray, den: np.ndarray, epsilon: float = 1e-12) -> tuple[np.ndarray, np.ndarray]:
    valid = np.isfinite(num) & np.isfinite(den) & (np.abs(den) > epsilon)
    out = np.full(np.broadcast_shapes(num.shape, den.shape), np.nan, dtype="float64")
    np.divide(num, den, out=out, where=valid)
    return out, valid


def compute_index(index_name: str, bands: Mapping[str, np.ndarray],
                 mask: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Return (values, valid_mask) for one index. Missing bands raise MissingBands."""
    if index_name not in INDEX_DEFINITIONS:
        raise KeyError(f"Unknown index: {index_name}")
    required = INDEX_DEFINITIONS[index_name]["bands"]
    missing = [b for b in required if b not in bands or bands[b] is None]
    if missing:
        raise MissingBands(missing, index_name)
    b = {k: _as_float_band(v) for k, v in bands.items()}
    if index_name == "ndvi":
        values, valid = _safe_ratio(b["B08_nir"] - b["B04_red"], b["B08_nir"] + b["B04_red"])
    elif index_name == "evi":
        values, valid = _safe_ratio(
            2.5 * (b["B08_nir"] - b["B04_red"]),
            b["B08_nir"] + 6 * b["B04_red"] + 7.5 * b["B02_blue"] + 1.0,
        )
    elif index_name == "ndwi":
        values, valid = _safe_ratio(b["B03_green"] - b["B08_nir"], b["B03_green"] + b["B08_nir"])
    elif index_name == "ndmi":
        values, valid = _safe_ratio(b["B08_nir"] - b["B11_swir1"], b["B08_nir"] + b["B11_swir1"])
    elif index_name == "mndwi":
        values, valid = _safe_ratio(b["B03_green"] - b["B11_swir1"], b["B03_green"] + b["B11_swir1"])
    else:  # pragma: no cover - guarded above
        raise KeyError(index_name)
    if mask is not None:
        valid = valid & ~mask
    values = np.where(valid, values, np.nan)
    return values, valid


def index_stats(values: np.ndarray, valid: np.ndarray, index_name: str) -> dict[str, Any]:
    vals = values[valid]
    total = valid.size
    valid_count = int(valid.sum())
    if valid_count == 0:
        return {
            "index_name": index_name,
            "formula": INDEX_DEFINITIONS[index_name]["formula"],
            "valid_pixel_count": 0,
            "valid_pixel_fraction": 0.0,
            "mean": None, "p10": None, "p50": None, "p90": None, "min": None, "max": None,
            "interpretation": INDEX_DEFINITIONS[index_name]["interpretation"],
        }
    return {
        "index_name": index_name,
        "formula": INDEX_DEFINITIONS[index_name]["formula"],
        "valid_pixel_count": valid_count,
        "valid_pixel_fraction": round(valid_count / total, 6),
        "mean": round(float(np.mean(vals)), 6),
        "p10": round(float(np.percentile(vals, 10)), 6),
        "p50": round(float(np.percentile(vals, 50)), 6),
        "p90": round(float(np.percentile(vals, 90)), 6),
        "min": round(float(np.min(vals)), 6),
        "max": round(float(np.max(vals)), 6),
        "interpretation": INDEX_DEFINITIONS[index_name]["interpretation"],
    }


def compute_all_indices(bands: Mapping[str, np.ndarray], mask: np.ndarray | None = None,
                       names: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
    """Compute all requested indices and return arrays plus per-index statistics."""
    results: dict[str, dict[str, Any]] = {}
    for name in (names or INDEX_DEFINITIONS.keys()):
        values, valid = compute_index(name, bands, mask)
        results[name] = {
            "values": values,
            "valid": valid,
            "stats": index_stats(values, valid, name),
        }
    return results


# ---------------------------------------------------------------------------
# Minimal lossless PNG writer (RGBA, filter 0) for derived previews
# ---------------------------------------------------------------------------
_NDVI_STOPS = np.array([
    [-1.0, 12, 12, 12, 255],
    [-0.2, 70, 90, 120, 255],
    [0.0, 150, 170, 120, 255],
    [0.2, 110, 170, 70, 255],
    [0.4, 60, 150, 40, 255],
    [0.7, 20, 110, 30, 255],
    [1.0, 10, 70, 20, 255],
], dtype=float)

_LUT = np.zeros((256, 4), dtype=np.uint8)
for _i in range(256):
    _v = -1.0 + 2.0 * _i / 255.0
    _row = np.array([_v, 0, 0, 0])
    for _k in range(4):
        _LUT[_i, _k] = int(np.interp(_v, _NDVI_STOPS[:, 0], _NDVI_STOPS[:, _k + 1]))


def write_png(path: str, values: np.ndarray, valid: np.ndarray, vmin: float = -1.0,
              vmax: float = 1.0) -> str:
    """Write an RGBA PNG of a derived index; invalid pixels are transparent."""
    arr = np.asarray(values, dtype="float64")
    mask = np.asarray(valid, dtype=bool)
    if arr.shape != mask.shape:
        raise ValueError("values and valid mask must have the same shape")
    if not np.isfinite([vmin, vmax]).all() or vmax <= vmin:
        raise ValueError("Require finite vmax > vmin.")
    t = (np.clip(arr, vmin, vmax) - vmin) / (vmax - vmin)
    # NaN values are invalid; cast only finite values to avoid invalid casts.
    t = np.where(mask, np.nan_to_num(t, nan=0.0, posinf=1.0, neginf=0.0), 0.0)
    idx = np.clip((t * 255).round().astype(int), 0, 255)
    rgba = _LUT[idx]
    rgba[~mask] = (0, 0, 0, 0)
    # PNG rows are top-to-bottom; rasters are north-up, so flip vertically.
    rgba = np.flipud(rgba)
    rows, cols = arr.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(rows))
    ihdr = struct.pack(">IIBBBBB", cols, rows, 8, 6, 0, 0, 0)  # 8-bit RGBA
    payload = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 6))
        + _png_chunk(b"IEND", b"")
    )
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(payload)
    return path


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


# ---------------------------------------------------------------------------
# GeoTIFF ingestion (rasterio optional)
# ---------------------------------------------------------------------------
@dataclass
class RasterGrid:
    bands: dict[str, np.ndarray]
    crs: str | None
    resolution_m: float | None
    transform: tuple[float, ...] | None
    nodata: float | None
    acquired_at: datetime | None
    cloud_cover_pct: float | None


def _normalise_band_name(name: str) -> str:
    key = name.strip().lower().replace(" ", "").replace("_", "").replace("-", "")
    aliases = {
        "b02": "B02_blue", "blue": "B02_blue", "b03": "B03_green", "green": "B03_green",
        "b04": "B04_red", "red": "B04_red", "b08": "B08_nir", "nir": "B08_nir",
        "b11": "B11_swir1", "swir1": "B11_swir1", "scl": "SCL",
    }
    return aliases.get(key, key)


def read_geotiff(path: str, sidecar: dict[str, Any] | None = None) -> RasterGrid:
    if rasterio is None:
        raise RasterioUnavailable(
            "GeoTIFF ingestion requires the optional 'rasterio' package. "
            "Install it (pip install rasterio) or provide analysis through a supported provider."
        )
    sidecar = sidecar or {}
    with rasterio.open(path) as src:
        descriptions = [ (d or "").strip() for d in (src.descriptions or []) ]
        bands: dict[str, np.ndarray] = {}
        scales = src.scales or (1.0,) * src.count
        offsets = src.offsets or (0.0,) * src.count
        nodata = src.nodata
        for idx in range(src.count):
            name = descriptions[idx] if idx < len(descriptions) and descriptions[idx] else ""
            key = _normalise_band_name(name) if name else f"BAND{idx+1}"
            if key in bands:
                key = f"{key}_{idx+1}"
            arr = src.read(idx + 1).astype("float64")
            scale = float(scales[idx]) if idx < len(scales) else 1.0
            offset = float(offsets[idx]) if idx < len(offsets) else 0.0
            # Sentinel-2 L2A users often supply uint16 DN without scale metadata.
            if (scale == 1.0 and offset == 0.0 and nodata not in (0, 1) and arr.size
                    and float(np.nanmax(arr)) > 2 and np.issubdtype(src.dtypes[idx], np.integer)):
                scale, offset = 1.0 / 10000.0, 0.0
            bands[key] = arr * scale + offset
        # Sidecar mapping: {"bands": {"B02": 1, "B04": 3, ...}} (1-based positions)
        band_map = sidecar.get("bands")
        if isinstance(band_map, dict):
            remap: dict[str, np.ndarray] = {}
            for name, pos in band_map.items():
                if isinstance(pos, int) and 1 <= pos <= src.count:
                    remap[_normalise_band_name(str(name))] = bands.get(f"BAND{pos}", bands.get(_normalise_band_name(str(name))))
            if remap:
                bands = remap
        transform = src.transform
        res = abs(transform.a) if transform else None
        acquired = None
        for key in ("acquired_at", "date", "datetime"):
            if src.tags().get(key):
                try:
                    acquired = datetime.fromisoformat(str(src.tags()[key]).replace("Z", "+00:00"))
                    break
                except ValueError:
                    pass
        if acquired is None and sidecar.get("acquired_at"):
            try:
                acquired = datetime.fromisoformat(str(sidecar["acquired_at"]).replace("Z", "+00:00"))
            except ValueError:
                acquired = None
        cloud = None
        for key in ("cloud_cover", "cloud_cover_pct"):
            if sidecar.get(key) is not None:
                cloud = float(sidecar[key])
                break
        return RasterGrid(
            bands=bands,
            crs=str(src.crs) if src.crs else None,
            resolution_m=float(res) if res else None,
            transform=tuple(transform)[:6] if transform else None,
            nodata=nodata,
            acquired_at=acquired,
            cloud_cover_pct=cloud,
        )


def build_cloud_mask(bands: Mapping[str, np.ndarray]) -> tuple[np.ndarray | None, str]:
    if "SCL" in bands:
        return scl_mask(bands["SCL"]), "Sentinel-2 SCL cloud/shadow/snow mask"
    return None, "no SCL band; cloud masking not available"


def computable_indices(bands: Mapping[str, np.ndarray]) -> list[str]:
    """Indices whose required bands are all present (for partial uploads)."""
    return [
        name for name, spec in INDEX_DEFINITIONS.items()
        if all(band in bands and bands[band] is not None for band in spec["bands"])
    ]


def process_scene(bands: Mapping[str, np.ndarray], nodata: float | None = None,
                 names: Iterable[str] | None = None,
                 include_arrays: bool = False) -> dict[str, Any]:
    """Validate, mask and compute indices. Raises MissingBands/NoValidPixels."""
    mask, mask_source = build_cloud_mask(bands)
    invalid = invalid_mask(*bands.values(), nodata=nodata) if bands else None
    if invalid is not None:
        mask = invalid if mask is None else (mask | invalid)
    all_names = list(INDEX_DEFINITIONS.keys() if names is None else names)
    missing: list[str] = []
    for name in all_names:
        required = INDEX_DEFINITIONS[name]["bands"]
        for band in required:
            if band not in bands or bands[band] is None:
                if band not in missing:
                    missing.append(band)
    if missing:
        raise MissingBands(missing, "scene")
    results = compute_all_indices(bands, mask, all_names)
    any_valid = any(r["valid"].any() for r in results.values())
    if not any_valid:
        raise NoValidPixels("No valid pixels remain after invalid/cloud masking.")
    output = {
        "indices": {name: r["stats"] for name, r in results.items()},
        "mask_source": mask_source,
        "valid_pixel_fraction": round(
            float(np.mean([r["valid"].mean() for r in results.values()])), 6
        ),
        "cloud_mask": "applied" if mask is not None else "none",
    }
    if include_arrays:
        output["arrays"] = {
            name: {"values": r["values"], "valid": r["valid"]} for name, r in results.items()
        }
    return output


def preview_from_results(results: Mapping[str, Any], path: str, index_name: str = "ndvi",
                        vmin: float = -1.0, vmax: float = 1.0) -> str | None:
    if index_name not in results:
        return None
    data = results[index_name]
    return write_png(path, data["values"], data["valid"], vmin, vmax)


def compare_index(current: Mapping[str, Any], previous: Mapping[str, Any],
                  index_name: str = "ndvi") -> dict[str, Any]:
    """Compare two stored index summaries (statistics only)."""
    def _stats(entry: Any) -> Mapping[str, Any] | None:
        if not isinstance(entry, dict):
            return None
        return entry.get("stats", entry)

    cur = _stats(current.get(index_name)) if isinstance(current, dict) else None
    prev = _stats(previous.get(index_name)) if isinstance(previous, dict) else None
    if not cur or not prev or cur.get("mean") is None or prev.get("mean") is None:
        return {"index_name": index_name, "change": None, "absolute_change": None,
                "relative_change": None, "note": "Insufficient valid data for comparison."}
    delta = round(float(cur["mean"]) - float(prev["mean"]), 6)
    rel = round(delta / abs(float(prev["mean"])), 6) if float(prev["mean"]) != 0 else None
    return {
        "index_name": index_name,
        "absolute_change": delta,
        "relative_change": rel,
        "current_mean": cur["mean"],
        "previous_mean": prev["mean"],
        "current_date": current.get("acquired_at"),
        "previous_date": previous.get("acquired_at"),
        "note": "A change is a signal for field inspection, not a diagnosis of disease, "
        "nutrient deficiency or irrigation need.",
    }