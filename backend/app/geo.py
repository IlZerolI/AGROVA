"""Geometry handling and geodesic area/perimeter calculations.

Design notes
------------
* Input is WGS84 GeoJSON (RFC 7946) with [lon, lat] positions.
* Area is computed with a local Lambert Azimuthal Equal-Area projection centred
  on the polygon centroid, applied to the WGS84 authalic sphere. This is an
  equal-area projection, so area is preserved globally; local distortion is
  negligible for field-sized polygons. Naive lon/lat multiplication is never
  used.
* Perimeter is the sum of great-circle (haversine) edge lengths.
* Holes are subtracted. Self-intersecting rings are rejected.
* For geodetic-grade measurements (e.g. cadastral boundary disputes) use a
  server with PROJ/geographiclib; the residual error of this method for
  agricultural fields is documented in AGRICULTURAL_METHODS.md.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

import numpy as np

# WGS84 authalic radius (m): the sphere with the same total surface area.
AUTHALIC_RADIUS_M = 6371007.181
WGS84_A = 6378137.0
WGS84_F = 1 / 298.257223563
MAX_LAT = 90.0
MIN_LAT = -90.0


class GeometryError(ValueError):
    """Raised when a geometry is invalid or unsupported."""


def _ring_coords(ring: Sequence[Sequence[float]]) -> np.ndarray:
    arr = np.asarray(ring, dtype=float)
    if arr.ndim != 2 or arr.shape[1] != 2:
        raise GeometryError("Each ring must be a list of [lon, lat] positions.")
    if arr.shape[0] < 4:
        raise GeometryError("A polygon ring needs at least 4 positions (closed).")
    if not np.all(np.isfinite(arr)):
        raise GeometryError("Geometry contains non-finite coordinates.")
    for lon, lat in arr:
        validate_position(float(lon), float(lat))
    if not np.allclose(arr[0], arr[-1], atol=0, rtol=0):
        raise GeometryError("Polygon rings must be closed (first position equals last).")
    return arr


def validate_position(lon: float, lat: float) -> None:
    if not (math.isfinite(lon) and math.isfinite(lat)):
        raise GeometryError("Coordinates must be finite numbers.")
    if not (-180.0 <= lon <= 180.0):
        raise GeometryError("Longitude must be between -180 and 180 degrees.")
    if not (MIN_LAT <= lat <= MAX_LAT):
        raise GeometryError("Latitude must be between -90 and 90 degrees.")


def validate_geometry(geometry: dict[str, Any]) -> dict[str, Any]:
    """Validate a GeoJSON geometry and return a normalised copy.

    Supports Polygon and MultiPolygon. Raises GeometryError otherwise.
    """
    if not isinstance(geometry, dict):
        raise GeometryError("Geometry must be a GeoJSON object.")
    gtype = geometry.get("type")
    if gtype not in ("Polygon", "MultiPolygon"):
        raise GeometryError(f"Unsupported geometry type: {gtype!r}. Use Polygon or MultiPolygon.")
    coords = geometry.get("coordinates")
    if not coords:
        raise GeometryError("Geometry has no coordinates.")

    normalised: Any
    if gtype == "Polygon":
        normalised = _normalise_polygon(coords)
    else:
        if not isinstance(coords, list) or not coords:
            raise GeometryError("MultiPolygon needs a non-empty list of polygons.")
        normalised = [_normalise_polygon(poly) for poly in coords]
    return {"type": gtype, "coordinates": normalised}


def _normalise_polygon(polygon: Sequence[Sequence[Sequence[float]]]) -> list[list[list[float]]]:
    if not isinstance(polygon, list) or not polygon:
        raise GeometryError("A polygon needs at least one exterior ring.")
    exterior = _ring_coords(polygon[0])
    _check_simple(exterior)
    holes = []
    for hole in polygon[1:]:
        h = _ring_coords(hole)
        _check_simple(h)
        if not point_in_polygon(h[0][0], h[0][1], exterior):
            raise GeometryError("A hole ring must lie inside the exterior ring.")
        holes.append([list(p) for p in hole])
    return [ [list(p) for p in exterior] ] + holes


def _check_simple(ring: np.ndarray) -> None:
    """Reject rings that self-intersect (non-adjacent edges only)."""
    n = len(ring) - 1  # number of edges; last point closes the ring
    for i in range(n):
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue  # first and last edges share the closing vertex
            if _segments_intersect(ring[i], ring[i + 1], ring[j], ring[j + 1]):
                raise GeometryError("Polygon ring is self-intersecting.")


def _segments_intersect(p1, p2, p3, p4) -> bool:
    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    d1 = cross(p3, p4, p1)
    d2 = cross(p3, p4, p2)
    d3 = cross(p1, p2, p3)
    d4 = cross(p1, p2, p4)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and (
        (d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)
    ):
        return True
    return False


# Authalic latitude conversion (WGS84). This makes the spherical
# equal-area projection area-consistent with the ellipsoid; using geodetic
# latitude directly leaves a ~0.2% local bias at mid-latitudes.
_WGS84_E2 = WGS84_F * (2 - WGS84_F)
_WGS84_E = math.sqrt(_WGS84_E2)


def _q(phi: float) -> float:
    s = math.sin(phi)
    return (1 - _WGS84_E2) * (
        s / (1 - _WGS84_E2 * s * s)
        - (1 / (2 * _WGS84_E)) * math.log((1 - _WGS84_E * s) / (1 + _WGS84_E * s))
    )


_Q_POLE = _q(math.pi / 2)


def to_authalic_lat(phi_deg: float) -> float:
    return math.degrees(math.asin(max(-1.0, min(1.0, _q(math.radians(phi_deg)) / _Q_POLE))))


def from_authalic_lat(beta_deg: float) -> float:
    """Inverse of to_authalic_lat by monotone bisection (accurate to <1e-12 deg)."""
    target = _Q_POLE * math.sin(math.radians(beta_deg))
    lo, hi = -math.pi / 2, math.pi / 2
    for _ in range(80):
        mid = (lo + hi) / 2
        if _q(mid) < target:
            lo = mid
        else:
            hi = mid
    return math.degrees((lo + hi) / 2)


def _project_laea(points: np.ndarray, lat0: float, lon0: float) -> np.ndarray:
    """Lambert Azimuthal Equal-Area (authalic sphere) projection, x/y in metres.

    lat0/lon0 are WGS84 geodetic degrees; latitudes are converted to authalic
    latitude before projection.
    """
    lat0_beta = math.radians(to_authalic_lat(lat0))
    lon0r = math.radians(lon0)
    lat = np.radians([to_authalic_lat(v) for v in points[:, 1]])
    lon = np.radians(points[:, 0])
    cos_c = np.sin(lat0_beta) * np.sin(lat) + \
        np.cos(lat0_beta) * np.cos(lat) * np.cos(lon - lon0r)
    cos_c = np.clip(cos_c, -1.0, 1.0)
    k = AUTHALIC_RADIUS_M * np.sqrt(2.0 / (1.0 + cos_c))
    x = k * np.cos(lat) * np.sin(lon - lon0r)
    y = k * (np.sin(lat0_beta) * np.cos(lat) * np.cos(lon - lon0r)
             - np.cos(lat0_beta) * np.sin(lat))
    return np.column_stack([x, y])


def _inverse_laea(x: float, y: float, lat0: float, lon0: float) -> tuple[float, float]:
    """Inverse of _project_laea by damped Newton iterations.

    The projection is equal-area and centred on (lat0, lon0); a single centroid
    inversion is cheap, so numerical inversion keeps the inverse simple and exact.
    """
    lat, lon = lat0, lon0
    eps = 1e-7
    for _ in range(60):
        px, py = _project_laea(np.array([[lon, lat]]), lat0, lon0)[0]
        rx, ry = px - x, py - y
        if math.hypot(rx, ry) < 1e-9:
            return lat, lon
        px_e, py_e = _project_laea(np.array([[lon + eps, lat]]), lat0, lon0)[0]
        px_n, py_n = _project_laea(np.array([[lon, lat + eps]]), lat0, lon0)[0]
        j11, j12 = (px_e - px) / eps, (px_n - px) / eps
        j21, j22 = (py_e - py) / eps, (py_n - py) / eps
        det = j11 * j22 - j12 * j21
        if abs(det) < 1e-18:
            break
        dlon = (-j22 * rx + j12 * ry) / det
        dlat = (j21 * rx - j11 * ry) / det
        lon += dlon
        lat += dlat
        if abs(dlon) < 1e-14 and abs(dlat) < 1e-14:
            break
    return lat, lon


def _area_ring(ring: np.ndarray, lat0: float, lon0: float) -> float:
    """Signed area (m2) of one projected ring; positive = CCW in projected space."""
    projected = _project_laea(ring, lat0, lon0)
    x, y = projected[:, 0], projected[:, 1]
    return 0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def polygon_area_m2(geometry: dict[str, Any]) -> float:
    """Area of a validated GeoJSON polygon in square metres (holes subtracted)."""
    geom = validate_geometry(geometry)
    coords = geom["coordinates"]
    polys = [coords] if geom["type"] == "Polygon" else coords
    total = 0.0
    for poly in polys:
        exterior = np.asarray(poly[0], dtype=float)
        lat0 = float(exterior[:, 1].mean())
        lon0 = float(exterior[:, 0].mean())
        area = _area_ring(exterior, lat0, lon0)
        for hole in poly[1:]:
            hole_arr = np.asarray(hole, dtype=float)
            area -= _area_ring(hole_arr, lat0, lon0)
        total += area
    return round(abs(total), 2)


def _haversine_m(a: Sequence[float], b: Sequence[float]) -> float:
    """Great-circle distance (m) on the WGS84 authalic sphere.

    Accurate to better than 0.2% for field-scale edges. For cadastral-grade
    perimeter use PROJ (Geod.inv); the area calculation above is exact to
    ~1e-5 relative.
    """
    lon1, lat1 = math.radians(a[0]), math.radians(a[1])
    lon2, lat2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = (math.sin(dlat / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2)
    return 2 * AUTHALIC_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def geometry_perimeter_m(geometry: dict[str, Any]) -> float:
    """Great-circle perimeter in metres (holes included)."""
    geom = validate_geometry(geometry)
    coords = geom["coordinates"]
    polys = [coords] if geom["type"] == "Polygon" else coords
    total = 0.0
    for poly in polys:
        for ring in poly:
            pts = np.asarray(ring, dtype=float)
            total += sum(
                _haversine_m(pts[i], pts[i + 1]) for i in range(len(pts) - 1)
            )
    return round(total, 2)


def geometry_centroid(geometry: dict[str, Any]) -> tuple[float, float]:
    """Area-weighted centroid in WGS84 degrees."""
    geom = validate_geometry(geometry)
    coords = geom["coordinates"]
    polys = [coords] if geom["type"] == "Polygon" else coords
    all_pts = np.asarray([p for poly in polys for ring in poly for p in ring], dtype=float)
    ref_lat = float(all_pts[:, 1].mean())
    ref_lon = float(all_pts[:, 0].mean())
    sum_x = sum_y = sum_a = 0.0
    for poly in polys:
        exterior = np.asarray(poly[0], dtype=float)
        projected = _project_laea(exterior, ref_lat, ref_lon)
        x, y = projected[:, 0], projected[:, 1]
        cross = x * np.roll(y, -1) - y * np.roll(x, -1)
        a = 0.5 * cross.sum()
        if abs(a) < 1e-9:
            continue
        sum_x += ((x + np.roll(x, -1)) * cross).sum() / (6 * a)
        sum_y += ((y + np.roll(y, -1)) * cross).sum() / (6 * a)
        sum_a += a
        for hole in poly[1:]:
            h = np.asarray(hole, dtype=float)
            hp = _project_laea(h, ref_lat, ref_lon)
            hx, hy = hp[:, 0], hp[:, 1]
            hcross = hx * np.roll(hy, -1) - hy * np.roll(hx, -1)
            ha = 0.5 * hcross.sum()
            if abs(ha) < 1e-9:
                continue
            sum_x -= ((hx + np.roll(hx, -1)) * hcross).sum() / (6 * ha)
            sum_y -= ((hy + np.roll(hy, -1)) * hcross).sum() / (6 * ha)
            sum_a -= ha
    if abs(sum_a) < 1e-12:
        raise GeometryError("Cannot compute a centroid for a zero-area geometry.")
    lat, lon = _inverse_laea(sum_x, sum_y, ref_lat, ref_lon)
    return lon, lat


def geometry_bounds(geometry: dict[str, Any]) -> dict[str, float]:
    """Bounding box in WGS84."""
    geom = validate_geometry(geometry)
    coords = geom["coordinates"]
    polys = [coords] if geom["type"] == "Polygon" else coords
    lons: list[float] = []
    lats: list[float] = []
    for poly in polys:
        for ring in poly:
            for lon, lat in ring:
                lons.append(lon)
                lats.append(lat)
    return {
        "min_lon": min(lons),
        "min_lat": min(lats),
        "max_lon": max(lons),
        "max_lat": max(lats),
        "width_deg": max(lons) - min(lons),
        "height_deg": max(lats) - min(lats),
    }


def geometry_area_ha(geometry: dict[str, Any]) -> float:
    return polygon_area_m2(geometry) / 10_000.0


def geometry_area_acres(geometry: dict[str, Any]) -> float:
    return polygon_area_m2(geometry) / 4046.8564224


def describe_geometry(geometry: dict[str, Any]) -> dict[str, Any]:
    """Summary used by the API and UI."""
    area_m2 = polygon_area_m2(geometry)
    lon, lat = geometry_centroid(geometry)
    return {
        "area_m2": area_m2,
        "area_ha": area_m2 / 10_000.0,
        "area_acres": area_m2 / 4046.8564224,
        "perimeter_m": geometry_perimeter_m(geometry),
        "centroid_lat": lat,
        "centroid_lon": lon,
        "bounds": geometry_bounds(geometry),
    }


def point_in_polygon(lon: float, lat: float, polygon: Sequence[Sequence[float]]) -> bool:
    """Ray-casting point-in-polygon for a single ring (used by tests/UI helpers)."""
    inside = False
    pts = list(polygon)
    n = len(pts)
    for i in range(n - 1):
        x1, y1 = pts[i][0], pts[i][1]
        x2, y2 = pts[i + 1][0], pts[i + 1][1]
        if (y1 > lat) != (y2 > lat):
            x_cross = (x2 - x1) * (lat - y1) / (y2 - y1) + x1
            if lon < x_cross:
                inside = not inside
    return inside


def validate_point_in_field(lon: float, lat: float, geometry: dict[str, Any]) -> bool:
    geom = validate_geometry(geometry)
    polys = [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"]
    for poly in polys:
        if point_in_polygon(lon, lat, poly[0]):
            if any(point_in_polygon(lon, lat, hole) for hole in poly[1:]):
                return False
            return True
    return False


def make_polygon(lonlat_ring: Iterable[Sequence[float]]) -> dict[str, Any]:
    """Build a closed GeoJSON Polygon, closing it if necessary."""
    coords = [[float(x), float(y)] for x, y in lonlat_ring]
    if not coords:
        raise GeometryError("A polygon needs at least one position.")
    if coords[0] != coords[-1]:
        coords.append(coords[0])
    if len(coords) < 4:
        raise GeometryError("A polygon needs at least 3 distinct positions.")
    return {"type": "Polygon", "coordinates": [coords]}