"""Small canonical and upstream rows for the pipeline tests."""

from __future__ import annotations

import pandas as pd

from pipeline import clean, config
from pipeline.migrate_legacy import finish

BASE = {
    "request_id": 1000, "cartodb_id": 1, "status": "closed", "outcome": "Issue Resolved",
    "requested_at": "2024-10-01T14:00:00Z", "closed_at": "2024-10-03T14:00:00Z", "updated_at": "2024-10-03T14:00:10Z",
    "expected_at": "2024-10-10T00:00:00Z", "days_to_close": None, "address": "1500 MARKET ST", "zipcode": "19102",
    "lat": 39.9526, "lon": -75.1652, "media_key": "0" * 32,
}


def canonical(*rows: dict) -> pd.DataFrame:
    """Rows that differ from BASE where told to, run through the same finishing step as real data."""
    out = []
    for i, r in enumerate(rows):
        row = {**BASE, "request_id": 1000 + i, "cartodb_id": 1 + i, "media_key": f"{i:032x}", **r}
        if row["status"] == "open":
            row["closed_at"], row["outcome"] = None, ""
        if "updated_at" not in r:
            row["updated_at"] = row["closed_at"] or row["requested_at"]
        out.append(row)
    df = pd.DataFrame(out)
    for c in config.TIME_COLUMNS:
        df[c] = pd.to_datetime(df[c], utc=True).astype(clean.UTC_DTYPE)
    for c in ("days_to_close", "lat", "lon"):
        df[c] = pd.to_numeric(df[c]).astype("float64")
    df["cartodb_id"] = df.cartodb_id.astype("Int64")
    return finish(df)


def upstream(**over) -> dict:
    """One row as the CARTO API returns it."""
    return {
        "cartodb_id": 1, "service_request_id": 1000, "status": "Closed", "status_notes": "Issue Resolved",
        "requested_datetime": "2024-10-01T14:00:00Z", "updated_datetime": "2024-10-03T14:00:10Z",
        "expected_datetime": "2024-10-10T00:00:00Z", "closed_datetime": "2024-10-03T14:00:00Z",
        "address": "1500 MARKET ST", "zipcode": "19102", "media_url": clean.media_url("0" * 32),
        "lat": 39.9526, "lon": -75.1652, **over,
    }


LEGACY_COLUMNS = [
    "cartodb_id", "objectid", "service_request_id", "status", "status_notes", "requested_datetime", "updated_datetime",
    "expected_datetime", "closed_datetime", "address", "zipcode", "media_url", "lat", "lon", "time_to_close", "area",
]


def legacy(**over) -> dict:
    """One row as graffiti.csv held it: all strings."""
    return {
        "cartodb_id": "1", "objectid": "1", "service_request_id": "1000", "status": "Closed", "status_notes": "Issue Resolved",
        "requested_datetime": "2019-10-01 10:00:00+00:00", "updated_datetime": "3/12/2022 6:22", "expected_datetime": "10/9/2019 20:00",
        "closed_datetime": "2019-10-03 10:00:00+00:00", "address": "1500 MARKET ST", "zipcode": "19102",
        "media_url": clean.media_url("0" * 32), "lat": "39.9526", "lon": "-75.1652", "time_to_close": "2", "area": "Center City", **over,
    }


def legacy_frame(*rows: dict) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=LEGACY_COLUMNS, dtype=object).fillna("")
