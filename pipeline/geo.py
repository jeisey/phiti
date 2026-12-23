"""Geography: neighborhood lookup, zip repair from surrounding requests, map geometry."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
from shapely.geometry import mapping, shape
from shapely.strtree import STRtree

from . import config

# MAPNAME is already human; these few read like database labels.
DISPLAY_NAMES = {
    "Fishtown - Lower Kensington": "Fishtown",
    "Germantown - Morton": "Morton (Germantown)",
    "Germantown - Penn Knox": "Penn Knox (Germantown)",
    "Germantown - Westside": "Westside Germantown",
    "Northeast Phila Airport": "Northeast Airport",
}

_LAT0 = 40.0
_M_LAT = 111_045.0
_M_LON = 111_320.0 * float(np.cos(np.radians(_LAT0)))


def to_metres(lon, lat) -> np.ndarray:
    """Local flat projection. Under 0.1% error across the city, plenty for 150 m decisions."""
    return np.column_stack([(np.asarray(lon) + 75.15) * _M_LON, (np.asarray(lat) - _LAT0) * _M_LAT])


# ---------------------------------------------------------------------------------- neighborhoods


class Neighborhoods:
    def __init__(self, path: Path = config.HOODS_GEOJSON):
        feats = json.loads(Path(path).read_text(encoding="utf-8"))["features"]
        feats.sort(key=lambda f: f["properties"]["name"])
        self.names: list[str] = [f["properties"]["name"] for f in feats]
        self.polygons = [shape(f["geometry"]) for f in feats]
        flat = shapely.transform(self.polygons, lambda c: to_metres(c[:, 0], c[:, 1]))
        self._tree = STRtree(flat)

    def assign(self, lat: pd.Series, lon: pd.Series) -> pd.Series:
        """Neighborhood name per point, the nearest one within 150 m if in none, else ''."""
        out = np.full(len(lat), "", dtype=object)
        ok = np.flatnonzero((lat.notna() & lon.notna()).to_numpy())
        if len(ok):
            pts = shapely.points(to_metres(lon.to_numpy()[ok], lat.to_numpy()[ok]))
            # `covers` hits both sides of a shared border: the first name alphabetically wins.
            pi, hi = self._tree.query(pts, predicate="covered_by")
            best = np.full(len(ok), len(self.names))
            np.minimum.at(best, pi, hi)
            miss = np.flatnonzero(best == len(self.names))
            if len(miss):
                mi, hi = self._tree.query_nearest(
                    pts[miss], max_distance=config.HOOD_FALLBACK_M, all_matches=False
                )
                best[miss[mi]] = hi
            hit = best < len(self.names)
            out[ok[hit]] = np.array(self.names, dtype=object)[best[hit]]
        return pd.Series(out, index=lat.index, dtype=object)

    def site_geojson(self) -> dict:
        """Simplified as one coverage, so neighbours keep sharing identical borders."""
        simple = shapely.set_precision(shapely.coverage_simplify(self.polygons, 0.00022), 0)
        feats = []
        for i, (name, poly) in enumerate(zip(self.names, simple)):
            geom = mapping(poly)
            geom = {"type": geom["type"], "coordinates": _round(geom["coordinates"], 5)}
            feats.append({"type": "Feature", "properties": {"i": i, "name": name}, "geometry": geom})
        return {"type": "FeatureCollection", "features": feats}


def _round(coords, nd):
    if isinstance(coords[0], (int, float)):
        return [round(coords[0], nd), round(coords[1], nd)]
    rings = [_round(c, nd) for c in coords]
    if isinstance(coords[0][0], (int, float)):  # a ring: drop points that rounding made identical
        rings = [p for i, p in enumerate(rings) if i == 0 or p != rings[i - 1]]
    return rings


def prepare_reference(source: Path, dest: Path = config.HOODS_GEOJSON) -> None:
    """One-off (needs shapely 2.2): OpenDataPhilly file -> clean shared-border coverage, human names."""
    src = json.loads(Path(source).read_text(encoding="utf-8"))["features"]
    polys = shapely.set_precision([shape(f["geometry"]) for f in src], 1e-6)
    polys = shapely.coverage_clean(list(polys), snapping_distance=2e-5, gap_width=1.2e-4)
    if not shapely.coverage_is_valid(polys):
        raise ValueError("neighborhood polygons do not form a clean coverage")
    feats = []
    for f, p in zip(src, polys):
        geom = mapping(p)
        name = f["properties"]["MAPNAME"].strip()
        name = DISPLAY_NAMES.get(name, name)
        feats.append({
            "type": "Feature", "properties": {"name": name},
            "geometry": {"type": geom["type"], "coordinates": _round(geom["coordinates"], 6)},
        })
    feats.sort(key=lambda f: f["properties"]["name"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    head = {
        "type": "FeatureCollection", "name": "philadelphia-neighborhoods",
        "attribution": "Philadelphia neighborhoods by Abaca Labs (OpenDataPhilly), CC BY 4.0",
        "license": "https://creativecommons.org/licenses/by/4.0/",
    }
    lines = ",\n".join(json.dumps(f, ensure_ascii=False, separators=(",", ":")) for f in feats)
    dest.write_text(json.dumps(head)[:-1] + ', "features": [\n' + lines + "\n]}\n", encoding="utf-8")


# -------------------------------------------------------------------------------------------- zip


class ZipVoter:
    """Reads a zip off the surrounding requests whose zip is trusted."""

    def __init__(self, lat: pd.Series, lon: pd.Series, zipcode: pd.Series):
        pts = pd.DataFrame({"lat": lat.round(5), "lon": lon.round(5), "z": zipcode}).dropna()
        pts = pts[pts.z.str.fullmatch(r"\d{5}")]
        # One vote per place, so a corner reported 100 times does not outvote its block.
        pts = pts.groupby(["lat", "lon", "z"]).size().rename("n").reset_index()
        pts = pts.sort_values(["lat", "lon", "n", "z"], ascending=[True, True, False, True])
        pts = pts.drop_duplicates(["lat", "lon"]).reset_index(drop=True)
        self.z = pts.z.to_numpy(dtype=object)
        self.xy = to_metres(pts.lon, pts.lat)
        self._tree = STRtree(shapely.points(self.xy))

    def votes(self, lat: float, lon: float, radius: float = config.ZIP_VOTE_RADIUS_M, k: int = config.ZIP_VOTE_K) -> pd.Series:
        """Share of the nearest places holding each zip, best first."""
        if len(self.z) == 0 or not (np.isfinite(lat) and np.isfinite(lon)):
            return pd.Series(dtype=float)
        here = to_metres([lon], [lat])
        idx = self._tree.query(shapely.points(here)[0], predicate="dwithin", distance=radius)
        if len(idx) == 0:
            return pd.Series(dtype=float)
        d = np.hypot(*(self.xy[idx] - here).T)
        near = idx[np.lexsort((idx, d))[:k]]
        return pd.Series(self.z[near]).value_counts(normalize=True).sort_index().sort_values(ascending=False, kind="stable")


def repair_zips(zips: pd.Series, lat: pd.Series, lon: pd.Series, voter: ZipVoter, known: set[str]) -> pd.Series:
    """Resolve truncated and blank zips from geography. Unresolvable ones become ''.

    A truncated code suggests the zip it was cut from (1914 -> 19140). The suggestion is accepted only
    if the map agrees that zip is around here (it holds one of the 40 nearest places within 1 km);
    otherwise, and for blanks, the immediate neighbours decide by a clear majority. Measured on held-out
    addresses of the original export: see tests/test_geo.py.
    """
    out = zips.copy()
    for i in zips.index[~zips.str.fullmatch(r"\d{5}").astype(bool)]:
        guess = zips[i].ljust(5, "0") if zips[i] else ""
        if guess in known and guess in voter.votes(lat[i], lon[i], config.ZIP_GUESS_RADIUS_M, config.ZIP_GUESS_K).index:
            out[i] = guess
            continue
        votes = voter.votes(lat[i], lon[i])
        if len(votes) and votes.iloc[0] >= config.ZIP_VOTE_SHARE:
            out[i] = votes.index[0]
        else:
            out[i] = ""
    return out
