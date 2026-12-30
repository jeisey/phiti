"""data/ -> site-data/: the compact files the browser loads (docs/DATA_CONTRACT.md section 4).

Output depends only on the input files: same inputs, byte-identical files. Works with no vision data,
with some, or with all of it.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import census, clean, config, geo, store, validate, weather
from .lore import Lore
from .migrate_legacy import load_zip_area
from .site_vision import VisionData

EPOCH = pd.Timestamp("2014-01-01")
OPEN, UNDATED, MISSING = -1, -2, -1
WHOLE_DAY_SHIFT = 0.4  # see spread_days


def _delta(values: np.ndarray) -> list[int]:
    v = np.asarray(values, dtype="int64")
    return np.diff(v, prepend=0).tolist()


def local_minutes(t: pd.Series) -> np.ndarray:
    """Wall-clock minutes since 2014-01-01T00:00 in Philadelphia."""
    naive = t.dt.tz_convert(config.LOCAL_TZ).dt.tz_localize(None)
    return ((naive - EPOCH) // pd.Timedelta(minutes=1)).to_numpy("int64")


def spread_days(df: pd.DataFrame) -> pd.Series:
    """Days to close as the site shows and averages them.

    Rows with a real close date are exact. Rows known only to the whole day are rounded down, so they
    enter near the middle of that day; 0.4 and not 0.5, so that one request on its own still reads as
    the whole number we hold ("4 days", never "5 days").
    """
    return df.days_to_close + df.closed_at.isna() * WHOLE_DAY_SHIFT


def encode_requests(df: pd.DataFrame, ix: dict[str, dict]) -> dict:
    """One year of canonical rows, in canonical order, as columns."""
    days = spread_days(df)
    c = np.where(df.status == "open", OPEN, np.where(days.isna(), UNDATED, (days.fillna(0) * 10).round()))
    addr = list(dict.fromkeys(df.address))
    at = {a: i for i, a in enumerate(addr)}

    def coord(s, origin):
        return ((s - origin) * 1e5).round().fillna(MISSING).astype("int64").tolist()

    reused = np.flatnonzero((df.photo_group != df.request_id).to_numpy())
    groups = df.photo_group.to_numpy()
    return {
        "n": len(df),
        "id": _delta(df.request_id),
        "t": _delta(local_minutes(df.requested_at)),
        "c": c.astype("int64").tolist(),
        "o": df.outcome.map(ix["outcomes"]).tolist(),
        "z": df.zipcode.map(ix["zips"]).fillna(MISSING).astype(int).tolist(),
        "h": df.neighborhood.map(ix["hoods"]).fillna(MISSING).astype(int).tolist(),
        "addr": addr,
        "a": df.address.map(at).tolist(),
        "y": coord(df.lat, 39.8),
        "x": coord(df.lon, -75.3),
        "m": df.media_key.map(clean.pack_media).tolist(),
        "g": [[int(i), int(groups[i])] for i in reused],
    }


def decode_requests(shard: dict, manifest: dict) -> pd.DataFrame:
    """Inverse of `encode_requests`, as the browser does it. Kept next to the encoder on purpose."""
    n = shard["n"]
    pick = lambda names, idx: [names[i] if i >= 0 else "" for i in idx]  # noqa: E731
    group = np.cumsum(shard["id"])
    ids = group.copy()
    for row, first in shard["g"]:
        group[row] = first
    c = np.array(shard["c"])
    y, x = np.array(shard["y"], float), np.array(shard["x"], float)
    return pd.DataFrame({
        "request_id": ids,
        "local_minute": EPOCH + pd.to_timedelta(np.cumsum(shard["t"]), unit="min"),
        "status": np.where(c == OPEN, "open", "closed"),
        "days_to_close": np.where(c >= 0, c / 10, np.nan),
        "outcome": pick(manifest["outcomes"], shard["o"]),
        "zipcode": pick(manifest["zips"], shard["z"]),
        "neighborhood": pick(manifest["hoods"], shard["h"]),
        "address": pick(shard["addr"], shard["a"]),
        "lat": np.where(y == MISSING, np.nan, 39.8 + y / 1e5),
        "lon": np.where(x == MISSING, np.nan, -75.3 + x / 1e5),
        "media_key": [clean.unpack_media(m) for m in shard["m"]],
        "photo_group": group,
    }, index=range(n))


def median_days(df: pd.DataFrame) -> float | None:
    """Median over closed requests whose time to close is known, from the same figures the browser gets."""
    known = df[(df.status == "closed") & df.days_to_close.notna()]
    if known.empty:
        return None
    return round(float((spread_days(known) * 10).round().median() / 10), 1)


def without_takedowns(df: pd.DataFrame, path: Path) -> pd.DataFrame:
    """The requests less those in data/takedowns.csv. The photo goes, so every request that used it goes too."""
    if not Path(path).exists():
        return df
    listed = pd.read_csv(path, dtype=str, encoding="utf-8-sig", keep_default_na=False).request_id.str.strip()
    ids = {int(x) for x in listed if x}  # a typo stops the build: a takedown must not fail quietly
    if unknown := ids - set(df.request_id):
        raise ValueError(f"{path}: no such request: {', '.join(map(str, sorted(unknown)))}")
    return df[~df.photo_group.isin(df.photo_group[df.request_id.isin(ids)])].reset_index(drop=True)


def build(
    out: Path = config.SITE_DIR, requests_dir: Path = config.REQUESTS_DIR, vision_dir: Path = config.VISION_DIR,
    as_of: pd.Timestamp | None = None, state_path: Path = config.STATE_JSON, lore_dir: Path = config.LORE_DIR,
    takedowns: Path = config.TAKEDOWNS_CSV, weather_csv: Path = config.WEATHER_CSV,
    hood_stats: Path = config.HOOD_STATS_CSV,
) -> dict:
    """Write the site payload; returns the manifest."""
    out = Path(out)
    df = without_takedowns(store.canonical_order(store.read_all(requests_dir)), takedowns)
    hoods = geo.Neighborhoods()
    zip_area = load_zip_area()
    df["_year"] = store.local_year(df.requested_at)
    df["_row"] = df.groupby("_year").cumcount()
    years = sorted(int(y) for y in df._year.unique())

    zips = sorted(z for z in df.zipcode.unique() if z)
    area_of = [zip_area.get(z, config.UNKNOWN_AREA) for z in zips]
    areas = sorted(set(area_of) - {config.UNKNOWN_AREA}) + ([config.UNKNOWN_AREA] if config.UNKNOWN_AREA in area_of else [])
    outcomes = [""] + sorted(set(df.outcome) - {""})
    ix = {
        "zips": {z: i for i, z in enumerate(zips)}, "outcomes": {o: i for i, o in enumerate(outcomes)},
        "hoods": {h: i for i, h in enumerate(hoods.names)},
    }

    vision = VisionData.load(vision_dir)
    files: dict[str, bytes] = {}

    def put(name: str, obj) -> str:
        data = store.dump_json(obj)
        files[name] = data
        return f"{name}?h={hashlib.sha256(data).hexdigest()[:8]}"

    data_through = df.requested_at.max()
    writers, hits = vision.site_writers(df, years, ix["hoods"], data_through)
    lore = Lore.load(lore_dir)
    for w in writers:
        if story := lore.of(w["name"]):
            w["lore"] = story
    nearest = vision.nearest_photos(df)
    entries = []
    for y in years:
        part = df[df._year == y].reset_index(drop=True)
        e = {"y": y, "n": len(part), "requests": put(f"requests/{y}.json", encode_requests(part, ix))}
        if (shard := vision.site_shard(part, hits)) is not None:
            e["vision"] = put(f"vision/{y}.json", shard)
        if (sim := nearest.get(y)) is not None:
            e["similar"] = put(f"similar/{y}.json", sim)
        entries.append(e)

    checks = validate.run_checks(df, as_of=as_of, hood_names=hoods.names, zip_area=zip_area)
    extras: dict[str, str] = {}  # left out of the manifest when there is no such data; the site then skips those charts
    if Path(weather_csv).exists():
        daily = weather.read(weather_csv)
        extras["weather"] = put("weather.json", weather.site_payload(daily))
        checks += validate.weather_checks(daily, data_through)
    if Path(hood_stats).exists():
        stats = census.read(hood_stats)
        extras["hood_stats"] = put("hood_stats.json", census.site_payload(stats, hoods.names))
        checks += validate.stats_checks(stats, hoods.names, data_through)
    is_open = df.status == "open"
    state = json.loads(Path(state_path).read_text()) if Path(state_path).exists() else {}
    stamps = [t for t in (state.get("data_as_of"), vision.generated) if t]
    generated = max((pd.Timestamp(t).tz_convert("UTC") for t in stamps), default=df.updated_at.max())
    manifest = {
        "v": 1,
        "generated": generated.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data_through": store._iso_local(pd.Series([data_through]))[0],
        "years": entries,
        "total": len(df),
        "photos": int(df.media_key.nunique()),
        "open": int(is_open.sum()),
        "closed": int((~is_open).sum()),
        "closed_undated": int((~is_open & df.days_to_close.isna()).sum()),
        "median_days": median_days(df),
        "zips": zips, "areas": areas, "zip_area": [areas.index(a) for a in area_of],
        "hoods": hoods.names, "outcomes": outcomes,
        "themes": vision.themes(),
        "coverage": vision.coverage(df),
        "files": {
            "writers": put("writers.json", {"v": 1, "writers": writers}),
            "neighborhoods": put("neighborhoods.json", hoods.site_geojson()),
            **extras,
        },
        "quality": {"checks": [{"name": c.name, "ok": c.ok, "severity": c.severity, "detail": c.detail} for c in checks]},
    }
    # The manifest goes last: a reader never sees it point at a file that is not there yet.
    for name, data in files.items():
        store.atomic_write(out / name, data)
    store.atomic_write(out / "manifest.json", store.dump_json(manifest))
    for old in out.glob("*/*.json"):
        if f"{old.parent.name}/{old.name}" not in files:
            old.unlink()
    return manifest
