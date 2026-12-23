"""City 311 API -> data/requests, by upsert on service_request_id.

A normal run re-reads two things, so nothing can go quietly out of date:

* every request filed or updated in the last WINDOW_DAYS, reaching further back when the newest row held
  is older than that, so a long outage heals itself;
* every request we still hold as open, by id, however old.

`full=True` re-reads all history (about 25 pages, run weekly). Both paths only ever insert and update. Requests that disappeared
upstream are kept.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

import pandas as pd

from . import clean, config, geo, store
from .carto import Carto, CartoError
from .migrate_legacy import finish, load_zip_area

log = logging.getLogger("phiti.ingest")


class ClockError(RuntimeError):
    """Upstream timestamps are not the UTC they claim to be."""


@dataclass
class Report:
    mode: str
    fetched: int = 0
    added: int = 0
    updated: int = 0
    closed: int = 0
    rechecked: int = 0
    not_returned: int = 0
    rows: int = 0
    clocks: dict = field(default_factory=dict)
    partitions: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.partitions)


# --------------------------------------------------------------------------------------- fetching


def graffiti_filter(fields: dict[str, str]) -> str:
    """Graffiti requests with a photo. The label has lived in either of two columns."""
    missing = [c for c in config.CARTO_FIELDS if c not in fields]
    if missing:
        raise CartoError(f"{config.CARTO_TABLE} no longer has column(s) {', '.join(missing)}; it has: {', '.join(sorted(fields))}")
    labels = [c for c in ("subject", "service_name") if c in fields]
    if not labels:
        raise CartoError(f"{config.CARTO_TABLE} has neither subject nor service_name")
    label = " OR ".join(f"{c} = '{config.SUBJECT}'" for c in labels)
    return f"({label}) AND media_url IS NOT NULL AND media_url <> ''"


def window_start(newest: pd.Timestamp, now: pd.Timestamp) -> pd.Timestamp:
    return min(now - pd.Timedelta(days=config.WINDOW_DAYS), newest - pd.Timedelta(days=config.GAP_OVERLAP_DAYS))


def fetch(client: Carto, held: pd.DataFrame, now: pd.Timestamp, full: bool, report: Report) -> pd.DataFrame:
    fields = client.fields(config.CARTO_TABLE)
    base = graffiti_filter(fields)
    rows: dict[int, dict] = {}

    def take(where: str) -> None:
        for page in client.pages(config.CARTO_TABLE, config.CARTO_FIELDS, where):
            rows.update((int(r["cartodb_id"]), r) for r in page)

    if full:
        take(base)
    else:
        since = f"'{window_start(held.requested_at.max(), now):%Y-%m-%dT%H:%M:%SZ}'"
        recent = f"requested_datetime >= {since}"
        if fields.get("updated_datetime") == "date":
            recent += f" OR updated_datetime >= {since}"
        take(f"{base} AND ({recent})")
        seen = {int(r["service_request_id"]) for r in rows.values() if r["service_request_id"]}
        ids = sorted(set(held.request_id[held.status == "open"]) - seen)
        report.rechecked = len(ids)
        # The id column's type differs between table rebuilds; quote ids only if it is text.
        quote = "'" if fields.get("service_request_id") == "string" else ""
        for lo in range(0, len(ids), config.ID_CHUNK):
            chunk = ", ".join(f"{quote}{i}{quote}" for i in ids[lo:lo + config.ID_CHUNK])
            # No label or photo filter here: a request we hold may have lost either upstream.
            take(f"service_request_id IN ({chunk})")
        got = {int(r["service_request_id"]) for r in rows.values() if r["service_request_id"]}
        report.not_returned = len(set(ids) - got)
    report.fetched = len(rows)
    raw = pd.DataFrame(list(rows.values()), columns=config.CARTO_FIELDS)
    return raw[raw.service_request_id.notna()].reset_index(drop=True)


# -------------------------------------------------------------------------------------- normalising


def check_clock(raw: pd.DataFrame, held: pd.DataFrame | None, report: Report, trust: str = "utc") -> pd.Series:
    """Per-row clock for a batch (see clean.py). The API says UTC; make sure it is.

    Raises ClockError when the batch is evidently shifted, unless trust="auto", which converts the
    shifted part, provided the evidence is not contradictory.
    """
    requested, expected = clean.parse_printed(raw.requested_datetime), clean.parse_printed(raw.expected_datetime)
    known = None
    if held is not None and len(held):
        at = pd.Series(held.requested_at.array, index=held.request_id)
        known = raw.service_request_id.astype("int64").map(at)
    found = clean.detect_clock(requested, expected, known)
    report.clocks = {m or "none": f"{c} ({n} rows)" for m, n, c in zip(found["mark"], found["rows"], found["clock"])}
    shifted, unsure = found[found.clock != "utc"], found[~found.sure]
    if shifted.empty and unsure.empty:
        return pd.Series("utc", index=raw.index, dtype=object)
    what = "; ".join(
        f"{r.rows} rows look like '{r.clock}' (hours say {r.histogram or 'nothing'}, known requests say {r.moved or 'nothing'})"
        for r in pd.concat([shifted, unsure]).drop_duplicates().itertuples()
    )
    message = f"timestamps are labelled UTC but do not behave like it: {what}"
    if len(unsure):
        raise ClockError(message + ". The evidence is contradictory: run `python -m pipeline diagnose` and look before importing.")
    if trust != "auto":
        raise ClockError(message + ". Re-run with --clock auto to convert them.")
    report.notes.append(message + ". Converted.")
    marks = clean.clock_from_expected(expected)
    return marks.map(dict(zip(found["mark"], found["clock"]))).fillna("utc").astype(object)


def check_close_clock(raw: pd.DataFrame, clock: pd.Series, report: Report, trust: str = "utc") -> pd.Series:
    """The same for close dates, which were once published on another clock than the rest of their row."""
    updated_at = clean.to_instant(clean.parse_printed(raw.updated_datetime), clock)
    closes = clean.close_clock(clean.parse_printed(raw.closed_datetime), updated_at, clock)
    odd = closes != clock
    if odd.any():
        message = f"{odd.sum()} close dates run on a different clock ('{closes[odd].mode()[0]}') from their rows ('{clock[odd].mode()[0]}')"
        if trust != "auto":
            raise ClockError(message + ". Re-run with --clock auto to convert them.")
        report.notes.append(message + ". Converted.")
    return closes


def normalise(raw: pd.DataFrame, clock: pd.Series, closes: pd.Series | None = None) -> pd.DataFrame:
    df = pd.DataFrame(index=raw.index)
    df["request_id"] = raw.service_request_id.astype("int64")
    df["cartodb_id"] = raw.cartodb_id.astype("Int64")
    df["status"] = clean.clean_status(raw.status)
    df["outcome"] = clean.clean_text(raw.status_notes)
    for col in ("requested", "updated", "expected"):
        df[f"{col}_at"] = clean.to_instant(clean.parse_printed(raw[f"{col}_datetime"]), clock)
    df["closed_at"] = clean.to_instant(clean.parse_printed(raw.closed_datetime), clock if closes is None else closes)
    df["days_to_close"] = float("nan")
    df["address"] = clean.clean_address(raw.address)
    df["zipcode"] = clean.clean_zip(raw.zipcode)
    df["lat"], df["lon"] = clean.clean_coords(raw.lat, raw.lon)
    df["media_key"] = clean.clean_text(raw.media_url).map(clean.media_key).astype(object)
    df = df[df.requested_at.notna()]
    return clean.drop_duplicate_requests(clean.enforce_rules(df)).reset_index(drop=True)


# ------------------------------------------------------------------------------------------ merging


def upsert(held: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Upstream wins, except that a blank never erases something we already know."""
    held, new = held.set_index("request_id"), new.set_index("request_id")
    both = new.index.intersection(held.index)
    old, fresh = held.loc[both], new.loc[both].copy()
    for c in ("address", "zipcode", "media_key"):
        fresh[c] = fresh[c].where(fresh[c] != "", old[c])
    gone = fresh.lat.isna()
    fresh.loc[gone, ["lat", "lon"]] = old.loc[gone, ["lat", "lon"]]
    # A close date, or a whole-day duration, stays while the request stays closed.
    still_closed = (fresh.status == "closed") & (old.status == "closed") & fresh.closed_at.isna()
    fresh.loc[still_closed, "closed_at"] = old.closed_at[still_closed]
    fresh.loc[still_closed, "days_to_close"] = old.days_to_close[still_closed]
    # cartodb_id is reassigned whenever the city rebuilds its table. Not a change worth a diff.
    fresh["cartodb_id"] = old.cartodb_id
    added = new.loc[new.index.difference(both)]
    parts = [held.loc[held.index.difference(both), new.columns], fresh, added[added.media_key != ""]]
    return pd.concat([p for p in parts if len(p)]).reset_index()


def run(full: bool = False, clock: str = "utc", client: Carto | None = None, now: pd.Timestamp | None = None) -> Report:
    now = now or pd.Timestamp.now(tz="UTC")
    held = store.read_all()
    report = Report("full" if full else "incremental")
    raw = fetch(client or Carto(), held, now, full, report)
    if raw.empty:
        raise CartoError("upstream returned no graffiti requests at all, which cannot be right")
    if full:
        back = held.request_id.isin(raw.service_request_id.astype("int64")).mean()
        report.not_returned = int(round((1 - back) * len(held)))
        if back < config.MIN_FULL_COVERAGE:  # harmless, since nothing is ever deleted, but worth knowing
            report.notes.append(f"upstream returned only {back:.0%} of the requests we hold; the rest are kept as they were")
    rows_clock = check_clock(raw, held, report, clock)
    new = normalise(raw, rows_clock, check_close_clock(raw, rows_clock, report, clock))

    merged = upsert(held, new)
    zip_area = load_zip_area()
    todo = ~clean.is_full_zip(merged.zipcode)
    if todo.any():
        voter = geo.ZipVoter(merged.lat, merged.lon, merged.zipcode)
        merged["zipcode"] = geo.repair_zips(merged.zipcode, merged.lat, merged.lon, voter, set(zip_area))
    merged = finish(merged, zip_area)

    before = held.set_index("request_id")
    after = merged.set_index("request_id")
    common = after.index.intersection(before.index)
    report.added = len(after) - len(common)
    report.closed = int(((before.status[common] == "open") & (after.status[common] == "closed")).sum())
    a = pd.util.hash_pandas_object(after.loc[common, before.columns], index=False)
    b = pd.util.hash_pandas_object(before.loc[common], index=False)
    report.updated = int((a.to_numpy() != b.to_numpy()).sum())
    report.rows = len(merged)
    report.partitions = store.write_all(merged)
    if report.changed or not config.STATE_JSON.exists():
        store.atomic_write(config.STATE_JSON, (json.dumps({
            "source": f"{report.mode} ingest", "data_as_of": f"{now:%Y-%m-%dT%H:%M:%SZ}", "rows": len(merged),
        }, indent=1) + "\n").encode())
    return report


def diagnose(client: Carto | None = None) -> str:
    """What upstream publishes right now: columns, labels, and photos per month. Reads counts only."""
    client = client or Carto()
    fields = client.fields(config.CARTO_TABLE)
    lines = [f"columns: {', '.join(f'{k} ({v})' for k, v in sorted(fields.items()))}"]
    for col in ("subject", "service_name"):
        if col in fields:
            rows = client.query(
                f"SELECT {col} AS label, count(*) AS n, count(nullif(media_url, '')) AS photos, max(requested_datetime) AS newest "
                f"FROM {config.CARTO_TABLE} WHERE {col} ILIKE '%graffiti%' GROUP BY 1 ORDER BY 2 DESC LIMIT 20"
            )["rows"]
            lines += [f"{col} = {r['label']!r}: {r['n']} requests, {r['photos']} with a photo, newest {r['newest']}" for r in rows]
    label = " OR ".join(f"{c} ILIKE '%graffiti%'" for c in ("subject", "service_name") if c in fields)
    rows = client.query(
        f"SELECT left(requested_datetime::text, 7) AS month, count(*) AS n, count(nullif(media_url, '')) AS photos, "
        f"count(CASE WHEN media_url LIKE '%cloudfront%' THEN 1 END) AS cloudfront "
        f"FROM {config.CARTO_TABLE} WHERE ({label}) GROUP BY 1 ORDER BY 1 DESC LIMIT 24"
    )["rows"]
    lines += [f"{r['month']}: {r['n']} requests, {r['photos']} with a photo, {r['cloudfront']} on cloudfront" for r in rows]
    return "\n".join(lines)
