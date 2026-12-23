"""Read and write data/requests/*.csv. Writes are atomic and refuse to lose data."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pandas as pd

from . import config
from .clean import UTC_DTYPE


class ShrinkError(RuntimeError):
    """The new dataset is missing too many requests that the old one had."""


def atomic_write(path: Path, data: bytes) -> bool:
    """Write via a temp file and rename. Returns False (and touches nothing) if unchanged."""
    path = Path(path)
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return True


def dump_json(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _iso_local(s: pd.Series) -> pd.Series:
    t = s.dt.tz_convert(config.LOCAL_TZ).dt.strftime("%Y-%m-%dT%H:%M:%S%z")
    return (t.str[:-2] + ":" + t.str[-2:]).where(s.notna(), "")


def local_year(requested_at: pd.Series) -> pd.Series:
    return requested_at.dt.tz_convert(config.LOCAL_TZ).dt.year


def canonical_order(df: pd.DataFrame) -> pd.DataFrame:
    return df.sort_values(["requested_at", "request_id"], kind="stable").reset_index(drop=True)


def to_csv_bytes(df: pd.DataFrame) -> bytes:
    out = df[config.COLUMNS].copy()
    for c in config.TIME_COLUMNS:
        out[c] = _iso_local(out[c])
    out["days_to_close"] = out.days_to_close.map(lambda v: "" if pd.isna(v) else f"{v:.2f}")
    for c in ("lat", "lon"):
        out[c] = out[c].map(lambda v: "" if pd.isna(v) else f"{v:.6f}")
    out["cartodb_id"] = out.cartodb_id.map(lambda v: "" if pd.isna(v) else str(int(v)))
    buf = io.StringIO()
    out.to_csv(buf, index=False, lineterminator="\n")
    return buf.getvalue().encode("utf-8")


def read_partition(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")
    if list(df.columns) != config.COLUMNS:
        raise ValueError(f"{path}: columns do not match the data contract")
    for c in config.TIME_COLUMNS:
        df[c] = pd.to_datetime(df[c].replace("", None), format="ISO8601", utc=True).astype(UTC_DTYPE)
    for c in ("days_to_close", "lat", "lon"):
        df[c] = pd.to_numeric(df[c].replace("", None)).astype("float64")
    df["cartodb_id"] = pd.to_numeric(df.cartodb_id.replace("", None)).astype("Int64")
    for c in ("request_id", "photo_group"):
        df[c] = df[c].astype("int64")
    for c in ("status", "outcome", "address", "zipcode", "neighborhood", "area", "media_key"):
        df[c] = df[c].astype(object)
    return df


def partitions(directory: Path = config.REQUESTS_DIR) -> dict[int, Path]:
    return {int(p.stem): p for p in sorted(Path(directory).glob("[0-9][0-9][0-9][0-9].csv"))}


def read_all(directory: Path = config.REQUESTS_DIR) -> pd.DataFrame:
    parts = [read_partition(p) for p in partitions(directory).values()]
    if not parts:
        raise FileNotFoundError(f"no request partitions in {directory}; run `python -m pipeline migrate`")
    return pd.concat(parts, ignore_index=True)


def write_all(df: pd.DataFrame, directory: Path = config.REQUESTS_DIR) -> list[str]:
    """Write every partition that changed; returns their names.

    Every partition is serialised before the first file is replaced, and nothing is written at all if
    more than MAX_SHRINK of the requests already on disk would be missing afterwards.
    """
    directory = Path(directory)
    if df.request_id.duplicated().any():
        raise ValueError("request_id must be unique")
    old = partitions(directory)
    if old:
        have = set().union(*(pd.read_csv(p, usecols=["request_id"]).request_id for p in old.values()))
        lost = have - set(df.request_id)
        if len(lost) > config.MAX_SHRINK * len(have):
            raise ShrinkError(f"refusing to write: {len(lost)} of {len(have)} known requests would vanish")
    df = canonical_order(df)
    files = {int(y): to_csv_bytes(g) for y, g in df.groupby(local_year(df.requested_at))}
    changed = [f"{y}.csv" for y, data in files.items() if atomic_write(directory / f"{y}.csv", data)]
    for y in set(old) - set(files):
        old[y].unlink()
        changed.append(f"{y}.csv")
    return sorted(changed)
