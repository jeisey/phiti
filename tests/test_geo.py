import json

import pandas as pd
import shapely
from shapely.geometry import shape

from pipeline import config, geo

KNOWN = {"19102", "19110", "19140", "19147", "19148"}


def grid(z, lat, lon, n=30):
    """n trusted places about 20 m apart."""
    return [(lat + (i // 6) * 2e-4, lon + (i % 6) * 2e-4, z) for i in range(n)]


def voter(*groups):
    df = pd.DataFrame([p for g in groups for p in g], columns=["lat", "lon", "z"])
    return geo.ZipVoter(df.lat, df.lon, df.z.astype(object))


def repair(v, *rows):
    df = pd.DataFrame(rows, columns=["z", "lat", "lon"])
    return geo.repair_zips(df.z.astype(object), df.lat, df.lon, v, KNOWN).tolist()


def test_truncated_zip_is_restored_where_the_map_agrees():
    v = voter(grid("19140", 40.02, -75.13), grid("19110", 39.950, -75.164, 2), grid("19102", 39.9505, -75.1655))
    assert repair(v, ("1914", 40.0201, -75.1301), ("1911", 39.9502, -75.1645), ("19102", 39.95, -75.16)) == ["19140", "19110", "19102"]


def test_truncated_zip_is_not_padded_by_assumption():
    # 1911 far from any 19110: the surroundings decide.
    v = voter(grid("19110", 39.950, -75.164, 2), grid("19147", 39.935, -75.152))
    assert repair(v, ("1911", 39.9352, -75.1518)) == ["19147"]
    # Nothing trusted anywhere near, or no coordinates: honestly blank.
    assert repair(v, ("1914", 40.08, -75.02), ("1914", None, None)) == ["", ""]


def test_blank_zip_needs_a_clear_majority():
    v = voter(grid("19147", 39.935, -75.152), grid("19148", 39.925, -75.152))
    assert repair(v, ("", 39.9354, -75.1516)) == ["19147"]
    mixed = voter([(39.93, -75.15 + i * 1e-4, "19147" if i % 2 else "19148") for i in range(8)])
    assert repair(mixed, ("", 39.93, -75.1496)) == [""]


def test_busy_corner_counts_once():
    v = voter([(39.93, -75.15, "19148")] * 200, [(39.9301, -75.15 + i * 1e-4, "19147") for i in range(8)])
    assert v.votes(39.93, -75.15).index[0] == "19147"


def test_neighborhoods_inside_nearby_and_nowhere():
    h = geo.Neighborhoods()
    assert len(h.names) == 159 and h.names == sorted(h.names)
    pts = pd.DataFrame({
        "lat": [39.9489, 39.9527, 39.9780, 39.9300, None, 39.90], "lon": [-75.1720, -75.1636, -75.1290, -75.1290, -75.16, -75.00],
    })
    got = h.assign(pts.lat, pts.lon).tolist()
    assert got[0] == "Rittenhouse" and got[2] == "Fishtown"
    assert got[4] == "" and got[5] == ""  # no coordinates; New Jersey


def test_point_just_outside_the_map_snaps_to_the_nearest():
    h = geo.Neighborhoods()
    city = shapely.union_all(h.polygons)
    near, far = (city.buffer(d).exterior.coords[0] for d in (0.0008, 0.01))  # about 80 m and 1 km out
    got = h.assign(pd.Series([near[1], far[1]]), pd.Series([near[0], far[0]])).tolist()
    assert not city.covers(shapely.Point(near[:2])) and got[0] != "" and got[1] == ""


def test_site_map_has_shared_borders_and_is_small():
    g = geo.Neighborhoods().site_geojson()
    polys = [shape(f["geometry"]) for f in g["features"]]
    assert all(p.is_valid for p in polys) and shapely.coverage_is_valid(polys)
    assert len(json.dumps(g, separators=(",", ":"))) < 150_000
    assert [f["properties"]["i"] for f in g["features"]] == list(range(159))


def test_zip_reference_is_clean():
    ref = pd.read_csv(config.ZIP_AREA_CSV, dtype=str)
    assert list(ref.columns) == ["zipcode", "area", "neighborhood"] and ref.notna().all().all()
    assert ref.zipcode.is_unique and ref.zipcode.str.fullmatch(r"191\d\d").all()
    text = config.ZIP_AREA_CSV.read_text(encoding="utf-8")
    assert text.isascii() and "Frankfrod" not in text and "Prison" not in text
