"""One-off: graffiti.csv (and what it lost) -> data/requests/*.csv.

Three inputs, all from git history, so the migration can be repeated after the files are deleted:

* legacy   the final graffiti.csv, 99,795 rows. The base of everything.
* original the first upload, 84,105 rows, before update_data.py ever ran. It still has the untruncated
           zip codes, the 1,445 requests that were dropped because their zip was blank or mistyped, and
           the whole-day time to close of the 30,617 rows whose close date a spreadsheet had already
           reduced to `mm:ss.0` before the first commit.
* resets   one early automatic run whose 205 requests from 24-26 August 2023 were lost when
           graffiti.csv was re-uploaded over it.
"""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pandas as pd

from . import clean, config, geo, store

SOURCES = {
    "legacy": "2eb2011",
    "original": "81d9fee",
    "resets": "40ce1ba",
}
# Timestamp of the last commit that changed graffiti.csv: when this data was last known current.
LEGACY_AS_OF = "2026-05-25T01:03:13+00:00"


def load_source(name: str, path: Path | None = None) -> pd.DataFrame:
    if path is None:
        cmd = ["git", "-C", str(config.ROOT), "show", f"{SOURCES[name]}:graffiti.csv"]
        run = subprocess.run(cmd, capture_output=True)
        if run.returncode:
            raise SystemExit(
                f"cannot read {name} data from git ({SOURCES[name]}). In a shallow clone run "
                f"`git fetch --unshallow`, or pass --{name} PATH."
            )
        raw = run.stdout
    else:
        raw = Path(path).read_bytes()
    return pd.read_csv(io.BytesIO(raw), encoding="latin1", dtype=str, keep_default_na=False)


def transform(raw: pd.DataFrame) -> pd.DataFrame:
    """Raw upstream-shaped rows, in file order, to canonical columns (zips still unrepaired)."""
    df = pd.DataFrame(index=raw.index)
    df["request_id"] = raw.service_request_id.astype("int64")
    df["cartodb_id"] = raw.cartodb_id.astype("Int64")
    df["status"] = clean.clean_status(raw.status)
    # Not an upstream value: an early script wrote "Not Resolved" wherever the note was blank.
    df["outcome"] = clean.clean_text(raw.status_notes).replace("Not Resolved", "")
    df.loc[df.status == "open", "outcome"] = ""

    expected = clean.parse_printed(raw.expected_datetime)
    df["clock"] = clean.fill_clock(clean.clock_from_expected(expected))
    for col, src in [("requested_at", "requested_datetime"), ("updated_at", "updated_datetime"), ("expected_at", "expected_datetime")]:
        df[col] = clean.to_instant(clean.parse_printed(raw[src]), df.clock)
    # `mm:ss.0` is what a spreadsheet left of a close date. Not a date: treated as missing here.
    closed = clean.clean_text(raw.closed_datetime)
    closed = clean.parse_printed(closed.mask(closed.str.fullmatch(r"\d+:\d+\.\d").astype(bool), ""))
    # Rows the automatic job added (ISO dates) in its wall-clock year had closes in true UTC, see clean.py.
    by_job = raw.updated_datetime.str.contains("T")
    df["closed_at"] = clean.to_instant(closed, df.clock.mask(by_job & (df.clock == "wall"), "utc"))
    df["days_to_close"] = float("nan")
    df["address"] = clean.clean_address(raw.address)
    df["zipcode"] = clean.clean_zip(raw.zipcode)
    df["lat"], df["lon"] = clean.clean_coords(raw.lat, raw.lon)
    df["media_key"] = raw.media_url.map(clean.media_key).astype(object)
    return df


def migrate(legacy: pd.DataFrame, original: pd.DataFrame, resets: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    ids = set(legacy.service_request_id)
    lost_a = original[~original.service_request_id.isin(ids)]
    lost_b = resets[
        ~resets.service_request_id.isin(ids | set(original.service_request_id)) & (resets.media_url.str.strip() != "")
    ]
    base, rec_a, rec_b = transform(legacy), transform(lost_a), transform(lost_b)

    stale_close = (legacy.status == "Open") & (legacy.closed_datetime != "")
    report: dict = {
        "legacy_rows": len(legacy),
        "timestamps_by_clock": base.clock.value_counts().sort_index().to_dict(),
        "open_rows_with_close_date_cleared": int(stale_close.sum()),
        "placeholder_outcomes_cleared": int((legacy.status_notes == "Not Resolved").sum()),
        "media_urls_repaired": int((legacy.media_url.str.contains(r"\s")).sum()),
        "recovered_blank_zip": len(lost_a), "recovered_reset": len(lost_b),
    }

    # Zips: the original export knows what 3,491 of the truncated codes were.
    truth = original.set_index("service_request_id").zipcode
    legacy_ids = legacy.service_request_id
    cut = ~clean.is_full_zip(base.zipcode)
    known_truth = legacy_ids[cut].map(truth).fillna("")
    known_truth = known_truth.where(known_truth.str.fullmatch(r"\d{5}").astype(bool), "")
    base.loc[cut, "zipcode"] = known_truth.where(known_truth != "", base.zipcode[cut])
    report["zips_truncated"] = int(cut.sum())
    report["zips_restored_from_original"] = int((known_truth != "").sum())

    df = pd.concat([base, rec_a, rec_b], ignore_index=True)
    zip_area = load_zip_area()
    known = set(zip_area)
    voter = geo.ZipVoter(df.lat, df.lon, df.zipcode)
    todo = ~clean.is_full_zip(df.zipcode)
    from_legacy = pd.Series(range(len(df))) < len(base)
    df["zipcode"] = geo.repair_zips(df.zipcode, df.lat, df.lon, voter, known)
    got = clean.is_full_zip(df.zipcode)
    report["zips_restored_from_geography"] = int((todo & got & from_legacy).sum())
    report["zips_unresolved"] = int((todo & ~got & from_legacy).sum())
    report["recovered_blank_zip_filled"] = int((todo & got & ~from_legacy).sum())
    report["recovered_blank_zip_unresolved"] = int((todo & ~got & ~from_legacy).sum())

    # Whole days to close, from before the close dates were destroyed.
    days = original[original.closed_datetime.str.fullmatch(r"\d+:\d+\.\d")].set_index("service_request_id")
    days = days[days.status == "Closed"].time_to_close.astype(float)
    undated = (df.status == "closed") & df.closed_at.isna()
    df.loc[undated, "days_to_close"] = df.request_id[undated].astype(str).map(days)
    report["closed_without_date"] = int((undated & from_legacy).sum())
    report["closed_without_date_whole_days_known"] = int((undated & from_legacy & df.days_to_close.notna()).sum())

    before = len(base)
    df["_legacy"] = from_legacy
    df = clean.drop_duplicate_requests(df)
    report["duplicate_requests_removed"] = before - int(df._legacy.sum())
    df = finish(df, zip_area)
    report["rows"] = len(df)
    report["photos"] = int(df.media_key.nunique())
    report["photo_reuse_rows"] = int((df.photo_group != df.request_id).sum())
    assert report["legacy_rows"] - report["duplicate_requests_removed"] + len(lost_a) + len(lost_b) == len(df)
    return df, report


def load_zip_area(path: Path = config.ZIP_AREA_CSV) -> dict[str, str]:
    ref = pd.read_csv(path, dtype=str, encoding="utf-8")
    return dict(zip(ref.zipcode, ref.area))


def finish(df: pd.DataFrame, zip_area: dict[str, str] | None = None, hoods: geo.Neighborhoods | None = None) -> pd.DataFrame:
    """Everything derived: rules, area, neighborhood, photo groups, order. Shared with ingest."""
    zip_area = zip_area or load_zip_area()
    hoods = hoods or geo.Neighborhoods()
    df = clean.enforce_rules(df)
    df["area"] = df.zipcode.map(zip_area).fillna(config.UNKNOWN_AREA).astype(object)
    df["neighborhood"] = hoods.assign(df.lat, df.lon)
    df["photo_group"] = clean.assign_photo_groups(df)
    return store.canonical_order(df[config.COLUMNS])


def run(legacy: Path | None = None, original: Path | None = None, resets: Path | None = None) -> dict:
    df, report = migrate(load_source("legacy", legacy), load_source("original", original), load_source("resets", resets))
    written = store.write_all(df)
    store.atomic_write(config.STATE_JSON, (json.dumps({
        "source": "legacy migration", "data_as_of": LEGACY_AS_OF, "rows": len(df), "migration": report,
    }, indent=1) + "\n").encode())
    return {**report, "partitions_written": written}
