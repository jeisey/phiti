"""NOAA's daily weather for Philadelphia -> data/weather/daily.csv, one row per calendar day.

Source: GHCN-Daily, station USW00013739 (Philadelphia International Airport), from NOAA's own public bucket.
One small file holds the station's whole history, so every run reads all of it. As with the requests, nothing
held is ever lost: a value NOAA no longer publishes stays, and an implausible file stops before anything is written.
"""

from __future__ import annotations

import gzip
import io
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from . import config, download, store

# column -> (GHCN element, to US units, decimals, lowest and highest believable value)
FIELDS = {
    "high_f": ("TMAX", lambda v: v / 10 * 9 / 5 + 32, 0, (-25, 115)),
    "low_f": ("TMIN", lambda v: v / 10 * 9 / 5 + 32, 0, (-25, 115)),
    "precip_in": ("PRCP", lambda v: v / 254, 2, (0, 15)),
    "snow_in": ("SNOW", lambda v: v / 25.4, 1, (0, 40)),
    "snow_depth_in": ("SNWD", lambda v: v / 25.4, 1, (0, 60)),
    "wind_mph": ("AWND", lambda v: v / 10 * 2.236936, 1, (0, 80)),
    "gust_mph": ("WSF5", lambda v: v / 10 * 2.236936, 0, (0, 130)),
}
COLUMNS = ["date", *FIELDS]
GHCN = ["ID", "DATE", "ELEMENT", "DATA_VALUE", "M_FLAG", "Q_FLAG", "S_FLAG", "OBS_TIME"]


class WeatherError(RuntimeError):
    """NOAA's file is not what it should be; nothing was written."""


@dataclass
class Report:
    days: int = 0
    added: int = 0
    revised: int = 0
    dropped_values: int = 0
    newest_day: str = ""
    changed: bool = False


def parse(raw: bytes) -> tuple[pd.DataFrame, int]:
    """NOAA's long table -> one row per day in US units, and how many values were left out as unusable.

    NOAA stores tenths of a degree and of a millimetre converted from whole degrees and hundredths of an inch,
    so rounding gives back exactly what the station reported. A trace of rain or snow counts as none.
    """
    text = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
    # NOAA publishes the same rows with a header (plain) and without one (gzipped).
    df = pd.read_csv(io.BytesIO(text), dtype=str, keep_default_na=False, header=None, skiprows=int(text.startswith(b"ID,")))
    if df.shape[1] != len(GHCN):
        raise WeatherError(f"the station file has {df.shape[1]} columns, not {len(GHCN)}")
    df.columns = GHCN
    if set(df.ID) != {config.WEATHER_STATION}:
        raise WeatherError(f"expected station {config.WEATHER_STATION}, found {', '.join(sorted(set(df.ID))[:3]) or 'nothing'}")
    df = df[(df.DATE >= config.WEATHER_FROM.replace("-", "")) & df.ELEMENT.isin([f[0] for f in FIELDS.values()])]
    value = pd.to_numeric(df.DATA_VALUE, errors="coerce")
    usable = (df.Q_FLAG == "") & value.notna() & (value != -9999)  # Q_FLAG: failed one of NOAA's own checks
    dropped = int((~usable).sum())
    wide = df[usable].assign(value=value[usable]).pivot(index="DATE", columns="ELEMENT", values="value")
    out = pd.DataFrame({"date": pd.to_datetime(wide.index, format="%Y%m%d")})
    for name, (element, convert, digits, (low, high)) in FIELDS.items():
        v = convert(wide[element].to_numpy()) if element in wide else float("nan")
        v = pd.Series(v, index=out.index, dtype="float64").round(digits)
        wild = v.notna() & ~v.between(low, high)
        dropped += int(wild.sum())
        out[name] = v.mask(wild)
    upside_down = out.high_f < out.low_f
    dropped += 2 * int(upside_down.sum())
    out.loc[upside_down, ["high_f", "low_f"]] = float("nan")
    return out, dropped


def merge(held: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """NOAA's value wins where it has one; what we hold fills the rest."""
    return new.set_index("date").combine_first(held.set_index("date"))[list(FIELDS)].sort_index().reset_index()


def read(path: Path = config.WEATHER_CSV) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8")
    if list(df.columns) != COLUMNS:
        raise ValueError(f"{path}: columns do not match the data contract")
    df["date"] = pd.to_datetime(df.date, format="%Y-%m-%d")
    return df.astype({c: "float64" for c in FIELDS})


def to_csv_bytes(df: pd.DataFrame) -> bytes:
    out = pd.DataFrame({"date": df.date.dt.strftime("%Y-%m-%d")})
    for name, (_, _, digits, _) in FIELDS.items():
        out[name] = df[name].map(lambda v, d=digits: "" if pd.isna(v) else f"{v:.{d}f}")
    return out.to_csv(index=False, lineterminator="\n").encode()


def run(path: Path = config.WEATHER_CSV, fetch=download.get) -> Report:
    new, dropped = parse(fetch(config.WEATHER_URL))
    if new.empty:
        raise WeatherError("the station file has no days in it")
    held = read(path) if Path(path).exists() else new.iloc[:0]
    both = held.set_index("date").index.intersection(new.set_index("date").index)
    if len(both) < config.WEATHER_MIN_KEPT * len(held):
        raise WeatherError(f"the station file covers only {len(both):,} of the {len(held):,} days we hold")
    merged = merge(held, new)
    before, after = held.set_index("date").loc[both], merged.set_index("date").loc[both]
    revised = int((before.fillna(-999) != after.fillna(-999)).any(axis=1).sum())
    if revised > max(config.WEATHER_MAX_REVISED * len(held), 30):
        raise WeatherError(f"the station file changes {revised:,} of the {len(held):,} days we hold, which is not a normal revision")
    changed = store.atomic_write(path, to_csv_bytes(merged))
    return Report(len(merged), len(merged) - len(held), revised, dropped, f"{merged.date.max():%Y-%m-%d}", changed)


def site_payload(df: pd.DataFrame) -> dict:
    """Columns over consecutive days from 2014-01-01, the site's day zero, so a day's number is its position."""
    days = pd.date_range(config.WEATHER_FROM, df.date.max(), freq="D")
    w = df.set_index("date").reindex(days)

    def ints(s: pd.Series, scale: int = 1) -> list:
        return [None if pd.isna(v) else round(v * scale) for v in s]

    return {
        "v": 1, "n": len(days), "station": config.WEATHER_STATION,
        "hi": ints(w.high_f), "lo": ints(w.low_f), "rain": ints(w.precip_in, 100), "snow": ints(w.snow_in, 10), "gust": ints(w.gust_mph),
    }
