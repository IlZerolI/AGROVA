"""Real Sentinel-2 imagery through the Earth Search / AWS Open Data STAC API.

The provider is public and needs no API key: Sentinel-2 L2A COGs are read as
windows (not whole scenes), masked with the Sentinel-2 SCL cloud/shadow/snow
layer, and reduced to field-bounded index rasters and statistics.

Nothing is synthesised: if the provider fails, required bands are missing or no
valid pixels remain, the caller gets a clear error/unavailable state.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

import numpy as np
from pyproj import Transformer
from rasterio.windows import from_bounds
from rasterio.warp import reproject, transform_bounds

from . import geo, satellite
from .config import settings
from .provider_status import record as record_provider_status
from .provider_status import record_attempt, record_failure, record_retry
from .request_context import get_request_id

try:  # rasterio is a runtime dependency for real STAC processing
    import rasterio  # type: ignore
    from rasterio.enums import Resampling
except Exception:  # pragma: no cover
    rasterio = None
    Resampling = None  # type: ignore


COLLECTION = "sentinel-2-c1-l2a"
SEARCH_URL = "https://earth-search.aws.element84.com/v1/search"
ASSET_BAND_KEYS = {
    "red": "B04_red",
    "nir": "B08_nir",
    "blue": "B02_blue",
    "green": "B03_green",
    "swir16": "B11_swir1",
    "scl": "SCL",
}
# Earth Search names the 1.6 µm band "swir16" (B11) and the 2.2 µm band "swir22" (B12).
SWIR1_ASSET = "swir16"


class SatelliteUnavailable(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, detail: Any = None):
        self.status = status
        self.detail = detail
        super().__init__(message)


def _request_json(url: str, *, params: Mapping[str, Any] | None = None,
                 payload: Mapping[str, Any] | None = None, timeout: float = 60.0) -> dict[str, Any]:
    query = urllib.parse.urlencode(params or {}, doseq=True)
    full = f"{url}?{query}" if query else url
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    last_error: Exception | None = None
    attempts = 3
    for attempt in range(attempts):
        started = time.monotonic()
        record_attempt("earth-search")
        request_id = get_request_id()
        request = urllib.request.Request(
            full,
            data=data,
            headers={
                "Accept": "application/json",
                "User-Agent": "AGROVA/2.0 (+agriculture)",
                "X-Request-ID": request_id,
                **({"Content-Type": "application/json"} if data is not None else {}),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
            record_provider_status("earth-search", ok=True,
                                   latency_ms=(time.monotonic() - started) * 1000)
            return result
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:800]
            last_error = SatelliteUnavailable(
                f"STAC request failed with HTTP {exc.code}: {body}", status=exc.code, detail=body
            )
            if exc.code not in (429, 500, 502, 503, 504) or attempt == attempts - 1:
                record_failure("earth-search", str(last_error))
                record_provider_status("earth-search", ok=False,
                                       latency_ms=(time.monotonic() - started) * 1000,
                                       error=str(last_error))
                raise last_error from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = SatelliteUnavailable(f"STAC request failed: {exc}")
            if attempt == attempts - 1:
                record_failure("earth-search", str(last_error))
                record_provider_status("earth-search", ok=False,
                                       latency_ms=(time.monotonic() - started) * 1000,
                                       error=str(last_error))
                raise last_error from exc
        if attempt < attempts - 1:
            record_retry("earth-search")
            time.sleep(0.35 * (attempt + 1))
    raise last_error or SatelliteUnavailable("STAC request failed")


def _normalise_datetime(value: str | None) -> str | None:
    if not value:
        return None
    value = str(value).strip()
    if not value.endswith("Z") and "+" not in value[10:]:
        value = value + "Z"
    return value


def _available_indices(assets: Mapping[str, Any]) -> list[str]:
    keys = set(assets)
    out: list[str] = []
    for name, definition in satellite.INDEX_DEFINITIONS.items():
        required = definition["bands"]
        # Map AGROVA band names to Earth Search asset keys.
        asset_for_band = {
            "B04_red": "red",
            "B08_nir": "nir",
            "B02_blue": "blue",
            "B03_green": "green",
            "B11_swir1": SWIR1_ASSET,
            "SCL": "scl",
        }
        if all(asset_for_band.get(band) in keys for band in required):
            out.append(name)
    return out


def _search_payload(bbox: Iterable[float], start: str | None, end: str | None,
                   max_cloud_cover: float | None, limit: int) -> dict[str, Any]:
    coords = [float(v) for v in bbox]
    if len(coords) != 4:
        raise SatelliteUnavailable("bbox must be [west, south, east, north]")
    west, south, east, north = coords
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise SatelliteUnavailable("Invalid bounding box: expected west<east and south<north within WGS84 limits.")
    datetime_range = None
    if start or end:
        datetime_range = (
            f"{start or '1970-01-01T00:00:00Z'}/"
            f"{end or '2035-12-31T23:59:59Z'}"
        )
    payload: dict[str, Any] = {
        "collections": [COLLECTION],
        "bbox": coords,
        "limit": max(1, min(int(limit), 100)),
    }
    if datetime_range:
        payload["datetime"] = datetime_range
    if max_cloud_cover is not None:
        payload["query"] = {"eo:cloud_cover": {"lt": float(max_cloud_cover)}}
    return payload


def search_scenes(bbox: Iterable[float], start: str | None = None, end: str | None = None,
                  max_cloud_cover: float | None = None, limit: int = 24) -> list[dict[str, Any]]:
    """Search the Earth Search STAC API and return normalised scene candidates."""
    payload = _search_payload(bbox, start, end, max_cloud_cover, limit)
    try:
        data = _request_json(SEARCH_URL, payload=payload, timeout=60)
    except SatelliteUnavailable:
        raise
    features = data.get("features") or []
    scenes: list[dict[str, Any]] = []
    for feature in features:
        props = feature.get("properties") or {}
        assets_raw = feature.get("assets") or {}
        assets: dict[str, Any] = {}
        for key, asset in assets_raw.items():
            if not isinstance(asset, dict):
                continue
            bands = asset.get("raster:bands") or [{}]
            band = bands[0] if isinstance(bands[0], dict) else {}
            assets[key] = {
                "href": asset.get("href"),
                "gsd": asset.get("gsd"),
                "scale": band.get("scale"),
                "offset": band.get("offset"),
                "nodata": band.get("nodata"),
                "type": asset.get("type"),
            }
        epsg = props.get("proj:epsg")
        thumbnail = None
        for link in feature.get("links") or []:
            if link.get("rel") == "thumbnail":
                thumbnail = link.get("href")
                break
        if thumbnail is None and "thumbnail" in assets:
            thumbnail = assets["thumbnail"]["href"]
        scenes.append({
            "provider": "earth-search",
            "scene_id": feature.get("id"),
            "acquired_at": _normalise_datetime(props.get("datetime")),
            "cloud_cover_pct": props.get("eo:cloud_cover"),
            "geometry": feature.get("geometry"),
            "crs": f"EPSG:{epsg}" if epsg else None,
            "tile": props.get("s2:tile_id"),
            "product_uri": props.get("s2:product_uri"),
            "processing_baseline": props.get("s2:processing_baseline"),
            "processing_software": (props.get("processing:software") or {}).get("sentinel-2-c1-l2a-to-stac"),
            "thumbnail": thumbnail,
            "assets": assets,
            "available_indices": _available_indices(assets),
        })
    scenes.sort(key=lambda s: str(s.get("acquired_at") or ""), reverse=True)
    return scenes


def find_scene(scene_id: str, bbox: Iterable[float], start: str | None, end: str | None,
               max_cloud_cover: float | None, limit: int = 100) -> dict[str, Any] | None:
    """Re-search a small window and return one candidate by provider scene id."""
    for scene in search_scenes(bbox, start, end, max_cloud_cover, limit=limit):
        if scene.get("scene_id") == scene_id:
            return scene
    return None


def _safe_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value or "scene").strip("._")
    return (cleaned or "scene")[:120]


def _cache_dir(scene_id: str) -> Path:
    return settings.satellite_storage_dir / "stac" / _safe_name(scene_id)


def _scale_offset(asset: Mapping[str, Any] | None, default_scale: float, default_offset: float) -> tuple[float, float]:
    if not asset:
        return default_scale, default_offset
    scale = asset.get("scale")
    offset = asset.get("offset")
    try:
        return (float(scale), float(offset)) if scale is not None else (default_scale, default_offset)
    except (TypeError, ValueError):
        return default_scale, default_offset


def _read_aligned(asset: Mapping[str, Any] | None, bounds_wgs84: tuple[float, float, float, float],
                  ref_crs: Any, ref_transform: Any, height: int, width: int,
                  resampling: Any = Resampling.bilinear, default_scale: float = 0.0001,
                  default_offset: float = -0.1) -> np.ndarray | None:
    if rasterio is None or asset is None or not asset.get("href"):
        return None
    try:
        with rasterio.open(asset["href"]) as source:
            if source.crs is None:
                return None
            transformer = Transformer.from_crs(4326, source.crs, always_xy=True)
            left, bottom, right, top = transformer.transform_bounds(*bounds_wgs84)
            window = from_bounds(left, bottom, right, top, transform=source.transform)
            window = window.round_offsets().round_shape()
            if window.width <= 0 or window.height <= 0:
                return None
            array = source.read(1, window=window).astype("float64")
            destination = np.full((height, width), np.nan, dtype="float64")
            reproject(
                source=array,
                destination=destination,
                src_transform=source.window_transform(window),
                src_crs=source.crs,
                dst_transform=ref_transform,
                dst_crs=ref_crs,
                resampling=resampling,
                src_nodata=source.nodata,
                dst_nodata=np.nan,
            )
            if asset.get("scl") or asset.get("band") == "SCL" or str(asset.get("type", "")).lower().find("label") >= 0:
                scale, offset = 1.0, 0.0
            else:
                scale, offset = _scale_offset(asset, default_scale, default_offset)
            return destination * scale + offset
    except Exception as exc:
        raise SatelliteUnavailable(f"Could not read satellite asset {asset.get('href')}: {exc}") from exc


def _reference_grid(scene: Mapping[str, Any], bounds_wgs84: tuple[float, float, float, float],
                    max_pixels: int = 4_000_000) -> tuple[Any, Any, int, int]:
    assets = scene.get("assets") or {}
    red = assets.get("red")
    if red is None or not red.get("href"):
        raise SatelliteUnavailable("The scene has no red (B04) asset; NDVI cannot be computed.")
    if rasterio is None:
        raise satellite.RasterioUnavailable(
            "Real STAC processing requires rasterio. Install it with 'pip install rasterio'."
        )
    with rasterio.open(red["href"]) as source:
        if source.crs is None:
            raise SatelliteUnavailable("The scene asset has no CRS.")
        transformer = Transformer.from_crs(4326, source.crs, always_xy=True)
        left, bottom, right, top = transformer.transform_bounds(*bounds_wgs84)
        window = from_bounds(left, bottom, right, top, transform=source.transform)
        window = window.round_offsets().round_shape()
        height, width = int(window.height), int(window.width)
        if height <= 0 or width <= 0:
            raise SatelliteUnavailable("The field bounding box does not intersect the scene footprint.")
        if height * width > max_pixels:
            raise SatelliteUnavailable(
                f"The field bounding box is too large for windowed processing ({height * width} pixels)."
            )
        return source.crs, source.window_transform(window), height, width


def process_scene_window(field_geometry: Mapping[str, Any], scene: Mapping[str, Any],
                         *, use_cache: bool = True) -> dict[str, Any]:
    """Read a field-bounded window of a STAC scene, mask clouds, compute indices and PNGs.

    Returns a metadata document with index statistics, WGS84 image bounds and
    cache paths. Cached results are reused when present.
    """
    scene_id = str(scene.get("scene_id") or "")
    if not scene_id:
        raise SatelliteUnavailable("The scene is missing an identifier.")
    cache = _cache_dir(scene_id)
    metadata_path = cache / "metadata.json"
    if use_cache and metadata_path.exists():
        try:
            cached = json.loads(metadata_path.read_text(encoding="utf-8"))
            if all((cache / name).exists() for name in cached.get("images", {}).values()):
                cached["cached"] = True
                return cached
        except (OSError, json.JSONDecodeError):
            pass

    bounds = geo.geometry_bounds(dict(field_geometry))
    bounds_wgs84 = (bounds["min_lon"], bounds["min_lat"], bounds["max_lon"], bounds["max_lat"])
    ref_crs, ref_transform, height, width = _reference_grid(scene, bounds_wgs84)

    assets = scene.get("assets") or {}
    bands: dict[str, np.ndarray] = {}
    asset_for_band = {
        "B04_red": "red",
        "B08_nir": "nir",
        "B02_blue": "blue",
        "B03_green": "green",
        "B11_swir1": SWIR1_ASSET,
        "SCL": "scl",
    }
    for band, asset_key in asset_for_band.items():
        array = _read_aligned(
            assets.get(asset_key),
            bounds_wgs84,
            ref_crs,
            ref_transform,
            height,
            width,
            resampling=Resampling.nearest if band == "SCL" else Resampling.bilinear,
            default_scale=1.0 if band == "SCL" else 0.0001,
            default_offset=0.0 if band == "SCL" else -0.1,
        )
        if array is not None:
            bands[band] = array

    if "B04_red" not in bands or "B08_nir" not in bands:
        raise SatelliteUnavailable("Required red/NIR bands are missing or unreadable.")

    mask: np.ndarray | None = None
    mask_source = "nodata mask only (SCL unavailable)"
    if "SCL" in bands:
        mask = satellite.scl_mask(bands["SCL"])
        mask_source = "Sentinel-2 SCL cloud/shadow/snow/no-data mask"
    else:
        mask = np.zeros(bands["B04_red"].shape, dtype=bool)

    # Combine nodata/invalid values from every band with the SCL mask.
    invalid = satellite.invalid_mask(*bands.values())
    mask = mask | invalid

    available = [
        name for name, definition in satellite.INDEX_DEFINITIONS.items()
        if all(band in bands for band in definition["bands"])
    ]
    if not available:
        raise SatelliteUnavailable("No supported index can be computed from the available bands.")
    results = satellite.compute_all_indices(bands, mask, available)

    cache.mkdir(parents=True, exist_ok=True)
    images: dict[str, str] = {}
    for name, result in results.items():
        if not result["valid"].any():
            continue
        filename = f"{name.lower()}.png"
        satellite.write_png(str(cache / filename), result["values"], result["valid"])
        images[name] = filename

    ndvi_stats = (results.get("ndvi") or {}).get("stats") or {}
    valid_fraction = float(ndvi_stats.get("valid_pixel_fraction") or 0.0)
    if valid_fraction <= 0:
        raise SatelliteUnavailable("No valid pixels remain after cloud/nodata masking.")

    bounds_utm = transform_bounds(ref_crs, 4326, *rasterio.transform.array_bounds(height, width, ref_transform))
    image_bounds = [float(bounds_utm[0]), float(bounds_utm[1]), float(bounds_utm[2]), float(bounds_utm[3])]

    metadata = {
        "provider": "earth-search",
        "provider_name": "Earth Search (AWS Open Data) / Sentinel-2 L2A",
        "scene_id": scene_id,
        "provider_scene_id": scene_id,
        "acquired_at": scene.get("acquired_at"),
        "cloud_cover_pct": scene.get("cloud_cover_pct"),
        "tile": scene.get("tile"),
        "product_uri": scene.get("product_uri"),
        "processing_baseline": scene.get("processing_baseline"),
        "processing_software": scene.get("processing_software"),
        "crs": str(ref_crs),
        "resolution_m": 10.0,
        "source_resolution_m": 10.0,
        "scl_resolution_m": 20.0,
        "bands": sorted(bands.keys()),
        "indices": {name: result["stats"] for name, result in results.items()},
        "images": images,
        "image_bounds_wgs84": image_bounds,
        "bounds_wgs84": {
            "min_lon": bounds_wgs84[0], "min_lat": bounds_wgs84[1],
            "max_lon": bounds_wgs84[2], "max_lat": bounds_wgs84[3],
        },
        "window": {"height": height, "width": width},
        "valid_pixel_fraction": valid_fraction,
        "mask_source": mask_source,
        "processing": (
            "Field-bounded window read from Earth Search COGs; reflectance scale/offset "
            "0.0001/-0.1; SCL 20 m nearest-resampled to the 10 m reference grid; "
            "NDVI/NDWI/NDMI/MNDWI/EVI computed with AGROVA NumPy; invalid/cloud pixels excluded."
        ),
        "limitations": [
            "The index covers the field bounding box, which may include adjacent land outside the polygon.",
            "Cloud masking uses SCL; thin cirrus, cloud edges and atmospheric residuals can remain.",
            "Surface reflectance is used without terrain correction or atmospheric reprocessing beyond the L2A product.",
            "NDVI/NDWI are proxies, not direct measurements of biomass, soil moisture or crop health.",
            "A single date is a snapshot; trends need multiple cloud-free acquisitions.",
        ],
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "data_status": "AVAILABLE",
        "cached": False,
    }
    metadata_path.write_text(json.dumps(metadata, indent=2, default=str), encoding="utf-8")
    metadata["cached"] = False
    return metadata


def image_path(scene_id: str, index_name: str) -> Path | None:
    path = _cache_dir(scene_id) / f"{index_name.lower()}.png"
    return path if path.exists() else None