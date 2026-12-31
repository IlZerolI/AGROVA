"""Scientific unit tests: geometry, agri calculations and satellite indices."""
from __future__ import annotations

import datetime as dt
import os
import struct
import zlib

import numpy as np
import pytest
from pyproj import Geod
from shapely.geometry import Polygon

from app import agri, geo, satellite


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------
def _ring(cx=18.40, cy=43.50, dx=0.0012, dy=0.0009, closed=True):
    pts = [
        [cx, cy],
        [cx + dx, cy],
        [cx + dx, cy + dy],
        [cx, cy + dy],
    ]
    if closed:
        pts.append(pts[0])
    return pts


def test_area_matches_pyproj_for_1ha_square():
    poly = {"type": "Polygon", "coordinates": [_ring()]}
    info = geo.describe_geometry(geo.validate_geometry(poly))
    geod = Geod(ellps="WGS84")
    expected_area, expected_perimeter = geod.geometry_area_perimeter(Polygon(_ring()[:-1]))
    assert info["area_m2"] == pytest.approx(abs(expected_area), rel=1e-6)
    # Documented approximation: sphere haversine perimeter, ~0.2% ceiling.
    assert info["perimeter_m"] == pytest.approx(abs(expected_perimeter), rel=0.01)


def test_area_matches_pyproj_for_irregular_polygon():
    ring = [
        [18.4000, 43.5000],
        [18.4040, 43.5000],
        [18.4040, 43.5030],
        [18.4020, 43.5040],
        [18.4010, 43.5025],
        [18.4000, 43.5020],
        [18.4000, 43.5000],
    ]
    poly = {"type": "Polygon", "coordinates": [ring]}
    info = geo.describe_geometry(geo.validate_geometry(poly))
    geod = Geod(ellps="WGS84")
    expected_area, _ = geod.geometry_area_perimeter(Polygon(ring[:-1]))
    assert info["area_m2"] == pytest.approx(abs(expected_area), rel=1e-6)


def test_multipolygon_area_is_sum_of_parts():
    a = {"type": "Polygon", "coordinates": [_ring(dx=0.0012, dy=0.0009)]}
    b = {"type": "Polygon", "coordinates": [_ring(cx=18.4100, dx=0.0012, dy=0.0009)]}
    info = geo.describe_geometry(
        geo.validate_geometry({"type": "MultiPolygon", "coordinates": [a["coordinates"], b["coordinates"]]})
    )
    single_a = geo.describe_geometry(geo.validate_geometry(a))
    single_b = geo.describe_geometry(geo.validate_geometry(b))
    assert info["area_m2"] == pytest.approx(single_a["area_m2"] + single_b["area_m2"], rel=1e-6)


def test_centroid_of_rectangle_is_geographic_center():
    poly = {"type": "Polygon", "coordinates": [_ring()]}
    info = geo.describe_geometry(geo.validate_geometry(poly))
    assert info["centroid_lon"] == pytest.approx(18.4006, abs=1e-7)
    assert info["centroid_lat"] == pytest.approx(43.50045, abs=1e-7)


def test_validation_rejects_self_intersecting_ring():
    bow = [
        [18.4000, 43.5000],
        [18.4012, 43.5009],
        [18.4012, 43.5000],
        [18.4000, 43.5009],
        [18.4000, 43.5000],
    ]
    with pytest.raises(Exception) as exc:
        geo.validate_geometry({"type": "Polygon", "coordinates": [bow]})
    assert "self-intersecting" in str(exc.value).lower()


def test_validation_rejects_unclosed_ring():
    with pytest.raises(Exception) as exc:
        geo.validate_geometry({"type": "Polygon", "coordinates": [_ring()[:-1]]})
    assert "close" in str(exc.value).lower() or "ring" in str(exc.value).lower()


def test_validation_rejects_hole_outside_exterior():
    exterior = _ring()
    hole_outside = [
        [18.5000, 43.6000], [18.5010, 43.6000],
        [18.5010, 43.6010], [18.5000, 43.6010], [18.5000, 43.6000],
    ]
    with pytest.raises(Exception) as exc:
        geo.validate_geometry({"type": "Polygon", "coordinates": [exterior, hole_outside]})
    assert "inside" in str(exc.value).lower() or "hole" in str(exc.value).lower()


def test_validation_rejects_non_polygon_and_bad_coordinates():
    with pytest.raises(Exception):
        geo.validate_geometry({"type": "Point", "coordinates": [18.4, 43.5]})
    with pytest.raises(Exception):
        geo.validate_geometry(
            {"type": "Polygon", "coordinates": [
                [[18.4, 200.0], [18.41, 200.0], [18.41, 43.5], [18.4, 43.5], [18.4, 200.0]]
            ]}
        )


def test_point_in_polygon_and_bounds():
    poly = {"type": "Polygon", "coordinates": [_ring()]}
    assert geo.point_in_polygon(18.4006, 43.50045, poly["coordinates"][0]) is True
    assert geo.point_in_polygon(18.5000, 43.6000, poly["coordinates"][0]) is False
    bounds = geo.geometry_bounds(poly)
    assert bounds["min_lon"] == pytest.approx(18.4000)
    assert bounds["max_lat"] == pytest.approx(43.5009)


# ---------------------------------------------------------------------------
# Agricultural calculations
# ---------------------------------------------------------------------------
def test_unit_conversions():
    assert agri.to_ha(1.5, "ha") == pytest.approx(1.5)
    assert agri.to_ha(10000, "m2") == pytest.approx(1.0)
    assert agri.to_ha(1, "acre") == pytest.approx(0.40468564224, rel=1e-12)
    assert agri.to_kg(2500, "kg") == pytest.approx(2500)
    assert agri.to_kg(1, "tonne") == pytest.approx(1000)
    assert agri.to_kg(1000, "lb") == pytest.approx(453.59237, rel=1e-9)
    assert agri.to_m3(1000, "l") == pytest.approx(1.0)
    assert agri.to_m3(1, "m3") == pytest.approx(1.0)


def test_growing_degree_days_basic_and_upper_cutoff():
    assert agri.growing_degree_days(5, 20, 10) == pytest.approx(2.5)
    assert agri.growing_degree_days(5, 40, 10, 30) == pytest.approx(12.5)
    assert agri.growing_degree_days(0, 5, 10) == pytest.approx(0.0)


def test_effective_precipitation_methods():
    assert agri.effective_precipitation(20, 10) == pytest.approx(18.0)
    assert agri.effective_precipitation(20, 10, method="fraction_80") == pytest.approx(16.0)
    assert agri.effective_precipitation(0, 10) == pytest.approx(0.0)
    with pytest.raises(ValueError):
        agri.effective_precipitation(10, 10, method="unknown")


def test_water_balance_conserves_mass_and_clamps_at_taw():
    r = agri.water_balance(
        depletion_start_mm=0, effective_precip_mm=10, irrigation_mm=0,
        et0_mm=4, crop_coefficient=1.0, total_available_water_mm=100,
    )
    assert r["depletion_end_mm"] == 0.0
    assert r["runoff_mm"] == pytest.approx(6.0)
    assert r["irrigation_need_mm"] == 0.0

    r = agri.water_balance(
        depletion_start_mm=90, effective_precip_mm=0, irrigation_mm=0,
        et0_mm=10, crop_coefficient=1.0, total_available_water_mm=100,
    )
    assert r["depletion_end_mm"] == pytest.approx(100.0)
    assert r["irrigation_need_mm"] == pytest.approx(100.0)
    assert r["runoff_mm"] == 0.0

    r = agri.water_balance(
        depletion_start_mm=50, effective_precip_mm=0, irrigation_mm=0,
        et0_mm=10, crop_coefficient=1.0, total_available_water_mm=100,
    )
    assert r["depletion_end_mm"] == pytest.approx(60.0)
    assert r["irrigation_need_mm"] == pytest.approx(60.0)

    r = agri.water_balance(
        depletion_start_mm=0, effective_precip_mm=0, irrigation_mm=20,
        et0_mm=4, crop_coefficient=1.0, total_available_water_mm=100,
    )
    assert r["runoff_mm"] == pytest.approx(16.0)
    assert r["depletion_end_mm"] == 0.0

    r = agri.water_balance(
        depletion_start_mm=0, effective_precip_mm=0, irrigation_mm=0,
        et0_mm=200, crop_coefficient=1.0, total_available_water_mm=100,
    )
    assert r["depletion_end_mm"] == pytest.approx(100.0)
    assert r["unrecoverable_deficit_mm"] == pytest.approx(100.0)


def test_et0_positive_with_full_inputs_and_none_when_missing():
    et0 = agri.et0_fao56(
        t_max_c=30, t_min_c=15, rh_max_pct=80, rh_min_pct=40,
        wind_m_s=2.0, rs_mj_m2_day=22.0, latitude_deg=43.5,
        day=dt.date(2026, 6, 29), elevation_m=500,
    )
    assert et0 is not None and et0 > 0
    high = agri.et0_fao56(
        t_max_c=30, t_min_c=15, rh_max_pct=80, rh_min_pct=40,
        wind_m_s=2.0, rs_mj_m2_day=30.0, latitude_deg=43.5,
        day=dt.date(2026, 6, 29), elevation_m=500,
    )
    assert high >= et0
    assert agri.et0_fao56(
        t_max_c=30, t_min_c=15, rh_max_pct=80, rh_min_pct=40,
        wind_m_s=2.0, rs_mj_m2_day=None, latitude_deg=43.5,
        day=dt.date(2026, 6, 29), elevation_m=500,
    ) is None


def test_summarise_yields_and_linear_trend():
    stats = agri.summarise_yields(
        [{"yield_kg_ha": 10}, {"yield_kg_ha": 20}, {"yield_kg_ha": 30}]
    )
    assert stats["count"] == 3
    assert stats["mean"] == pytest.approx(20)
    assert stats["median"] == pytest.approx(20)
    assert stats["label"] == "historical_average"

    low = agri.summarise_yields([{"yield_kg_ha": 10}, {"yield_kg_ha": 20}])
    assert low["label"] == "descriptive_baseline_low_sample"
    assert agri.summarise_yields([])["label"] == "no_data"

    trend = agri.linear_trend([1, 2, 3, 4])
    assert trend["slope"] == pytest.approx(1.0)
    assert trend["r2"] == pytest.approx(1.0)
    assert agri.linear_trend([1, 2])["slope"] is None


# ---------------------------------------------------------------------------
# Satellite indices
# ---------------------------------------------------------------------------
def _bands(nir=0.40, red=0.10, swir=0.20, blue=0.15, green=0.25):
    return {
        "B08_nir": np.full((8, 8), nir),
        "B04_red": np.full((8, 8), red),
        "B11_swir1": np.full((8, 8), swir),
        "B02_blue": np.full((8, 8), blue),
        "B03_green": np.full((8, 8), green),
    }


def test_index_formulas_are_correct():
    out = satellite.process_scene(_bands(), nodata=None)
    assert out["indices"]["ndvi"]["mean"] == pytest.approx(0.6)
    assert out["indices"]["evi"]["mean"] == pytest.approx(0.24)
    # NDWI must be (Green - NIR)/(Green + NIR), not NDMI.
    assert out["indices"]["ndwi"]["mean"] == pytest.approx((0.25 - 0.40) / 0.65, abs=1e-6)
    assert out["indices"]["ndmi"]["mean"] == pytest.approx((0.40 - 0.20) / 0.60, abs=1e-6)
    assert out["indices"]["mndwi"]["mean"] == pytest.approx((0.25 - 0.20) / 0.45, abs=1e-6)


def test_scl_cloud_mask_and_nodata_are_applied():
    bands = _bands()
    scl = np.full((8, 8), 4, dtype=int)  # vegetation
    scl[0:2, :] = 3  # cloud shadow
    bands["SCL"] = scl
    out = satellite.process_scene(bands, nodata=None)
    assert out["mask_source"].startswith("Sentinel-2 SCL")
    assert out["indices"]["ndvi"]["valid_pixel_count"] == 48

    bands2 = _bands()
    bands2["B08_nir"] = bands2["B08_nir"].copy()
    bands2["B08_nir"][0, 0] = -9999
    out2 = satellite.process_scene(bands2, nodata=-9999)
    assert out2["indices"]["ndvi"]["valid_pixel_count"] == 63


def test_missing_bands_and_no_valid_pixels():
    with pytest.raises(satellite.MissingBands):
        satellite.process_scene({"B08_nir": np.zeros((4, 4))}, nodata=None)

    all_cloud = _bands()
    all_cloud["SCL"] = np.zeros((8, 8), dtype=int)  # class 0 = no data everywhere
    with pytest.raises(satellite.NoValidPixels):
        satellite.process_scene(all_cloud, nodata=None)


def test_png_writer_masks_invalid_pixels_and_preserves_orientation():
    values = np.full((4, 6), 0.5)
    valid = np.ones((4, 6), dtype=bool)
    valid[0, 0] = False
    path = os.path.join(os.environ.get("TMPDIR", "."), "agrova_test_ndvi.png")
    satellite.write_png(path, values, valid, -1, 1)

    with open(path, "rb") as fh:
        payload = fh.read()
    assert payload[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", payload[16:24])
    assert (width, height) == (6, 4)
    idat = payload.split(b"IDAT", 1)[1].split(b"IEND", 1)[0]
    raw = zlib.decompress(idat)
    stride = 1 + width * 4
    pixels = []
    for y in range(height):
        row = raw[y * stride:(y + 1) * stride]
        assert row[0] == 0  # filter type 0
        pixels.append(np.frombuffer(row[1:], dtype=np.uint8).reshape(width, 4))
    rgba = np.flipud(np.stack(pixels))  # PNG rows are bottom-up in file order
    assert (rgba[..., 3] == 0).sum() == 1  # exactly one invalid, transparent pixel
    assert (rgba[..., 3][rgba[..., 3] != 0] == 255).all()


def test_compare_index_reports_change_and_limitation():
    current = {"ndvi": {"mean": 0.70}, "acquired_at": "2026-07-01"}
    previous = {"ndvi": {"mean": 0.60}, "acquired_at": "2026-06-01"}
    cmp = satellite.compare_index(current, previous, "ndvi")
    assert cmp["absolute_change"] == pytest.approx(0.10)
    assert cmp["relative_change"] == pytest.approx(0.1666667, rel=1e-5)
    assert "not a diagnosis" in cmp["note"].lower()