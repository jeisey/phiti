"""City 311 API -> data/requests, by upsert on service_request_id.

A normal run re-reads two things, so nothing can go quietly out of date:

* every request filed or updated in the last WINDOW_DAYS, reaching further back when the newest row held
  is older than that, so a long outage heals itself;
* every request we still hold as open, by id, however old.

`full=True` re-reads all history (about 25 pages, run weekly). Both paths only ever insert and update.
Requests that disappeared upstream are kept.

It runs unattended, so one odd row must not stop it and a broken feed must not damage what we hold: rows
that cannot be used are set aside, whatever is left out is counted and reported by reason, and a run whose
result is implausible as a whole stops before anything is written.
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


class SuspectData(RuntimeError):
    """What upstream returned is not plausible enough to store."""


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
    newest_upstream: str = ""
    recent_upstream: int = 0  # graffiti requests in the recent window, usable or not
    left_out: dict = field(default_factory=dict)  # of those, reason -> how many we do not take
    unknown_hosts: dict = field(default_factory=dict)  # new requests left out for it, of any age: host -> how many
    set_aside: dict = field(default_factory=dict)  # unusable rows: reason -> request ids
    blanked: dict = field(default_factory=dict)  # unusable single values: what -> how many
    photo_differs: int = 0
    older_ignored: int = 0
    clocks: dict = field(default_factory=dict)
    partitions: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.partitions)


# --------------------------------------------------------------------------------------- fetching


HAS_PHOTO = "trim(coalesce(media_url, '')) <> ''"


def _labels(fields: dict[str, str]) -> list[str]:
    """The label has lived in either of two columns."""
    missing = [c for c in config.CARTO_FIELDS if c not in fields]
    if missing:
        raise CartoError(f"{config.CARTO_TABLE} no longer has column(s) {', '.join(missing)}; it has: {', '.join(sorted(fields))}")
    labels = [c for c in ("subject", "service_name") if c in fields]
    if not labels:
        raise CartoError(f"{config.CARTO_TABLE} has neither subject nor service_name")
    return labels


def graffiti_filter(fields: dict[str, str]) -> str:
    return "(" + " OR ".join(f"lower(trim({c})) = '{config.SUBJECT}'" for c in _labels(fields)) + ")"


def about_graffiti(fields: dict[str, str]) -> str:
    """Wider than the filter: anything labelled with the word, to notice when the label changes."""
    return "(" + " OR ".join(f"{c} ILIKE '%graffiti%'" for c in _labels(fields)) + ")"


def window_start(newest: pd.Timestamp, now: pd.Timestamp) -> pd.Timestamp:
    return min(now - pd.Timedelta(days=config.WINDOW_DAYS), newest - pd.Timedelta(days=config.GAP_OVERLAP_DAYS))


def survey(client: Carto, fields: dict[str, str], since: str, now: pd.Timestamp, report: Report) -> pd.Timestamp:
    """How much there is upstream before any filter of ours, and the newest filing time in it."""
    label, recent = graffiti_filter(fields), f"requested_datetime >= '{since}'"
    n = client.query(
        f"SELECT max(CASE WHEN {label} THEN requested_datetime END) AS newest, "
        f"count(CASE WHEN {recent} THEN 1 END) AS recent, "
        f"count(CASE WHEN {recent} AND {label} THEN 1 END) AS labelled, "
        f"count(CASE WHEN {recent} AND {label} AND {HAS_PHOTO} THEN 1 END) AS photos "
        f"FROM {config.CARTO_TABLE} WHERE {about_graffiti(fields)} "
        f"AND requested_datetime <= '{now + pd.Timedelta(days=1):%Y-%m-%dT%H:%M:%SZ}'"
    )["rows"][0]
    if not n["newest"]:
        raise CartoError("upstream has no graffiti requests at all, which cannot be right")
    report.recent_upstream = int(n["recent"])
    report.left_out = {k: v for k, v in {
        "no photo": int(n["labelled"]) - int(n["photos"]),
        f"label mentions graffiti but is not '{config.SUBJECT}'": int(n["recent"]) - int(n["labelled"]),
    }.items() if v}
    newest = clean.parse_printed(pd.Series([n["newest"]]), strict=False).dt.tz_localize("UTC")[0]
    report.newest_upstream = "" if pd.isna(newest) else f"{newest:%Y-%m-%d}"
    return newest


def fetch(client: Carto, held: pd.DataFrame, now: pd.Timestamp, full: bool, report: Report) -> tuple[pd.DataFrame, bool]:
    """Rows as the API returns them, and whether the city is serving an old copy of its data."""
    fields = client.fields(config.CARTO_TABLE)
    base = f"{graffiti_filter(fields)} AND {HAS_PHOTO}"
    newest_held = held.requested_at.max()
    since = f"{window_start(newest_held, now):%Y-%m-%dT%H:%M:%SZ}"
    newest = survey(client, fields, since, now, report)
    old_copy = bool(newest < newest_held - pd.Timedelta(days=config.OLD_FEED_DAYS))
    if old_copy:
        report.notes.append(
            f"the city is serving old data: its newest graffiti request is from {newest:%Y-%m-%d}, while we already hold one from "
            f"{newest_held:%Y-%m-%d}. Nothing we hold was replaced by an older version; only requests new to us and newer versions were taken."
        )
    # By request and row number: a table rebuilt during the run gives old row numbers to other requests.
    rows: dict[tuple, dict] = {}

    def take(where: str) -> None:
        for page in client.pages(config.CARTO_TABLE, config.CARTO_FIELDS, where):
            rows.update(((r["service_request_id"], r["cartodb_id"]), r) for r in page)

    def ids_read() -> set[int]:
        return set(clean.clean_id(pd.Series([k[0] for k in rows], dtype=object)).dropna())

    if full:
        take(base)
        ids = set(held.request_id)
    else:
        recent = f"requested_datetime >= '{since}'"
        if fields.get("updated_datetime") == "date":
            recent += f" OR updated_datetime >= '{since}'"
        take(f"{base} AND ({recent})")
        ids = set(held.request_id[held.status == "open"]) - ids_read()
    # Open requests the filter did not find are asked for by number: a request we hold may have lost its
    # label or photo upstream, and would otherwise stay open here for good.
    todo = sorted(set(held.request_id[held.status == "open"]) - ids_read())
    report.rechecked = len(todo)
    # The id column's type differs between table rebuilds. As text, ids may even end in ".0".
    text = fields.get("service_request_id") == "string"
    before, after = ("'", ".0'" if any(str(k[0]).endswith(".0") for k in rows) else "'") if text else ("", "")
    for lo in range(0, len(todo), config.ID_CHUNK):
        chunk = ", ".join(f"{before}{i}{after}" for i in todo[lo:lo + config.ID_CHUNK])
        take(f"service_request_id IN ({chunk})")
    report.not_returned = len(ids - ids_read())
    report.fetched = len(rows)
    return pd.DataFrame(list(rows.values()), columns=config.CARTO_FIELDS, dtype=object), old_copy


# -------------------------------------------------------------------------------------- normalising


def check_clock(raw: pd.DataFrame, held: pd.DataFrame | None, report: Report, trust: str = "utc") -> pd.Series:
    """Per-row clock for a batch (see clean.py). The API says UTC; make sure it is.

    `trust` says what to do about rows that are not: "utc" stops, "auto" converts them, and "trust" takes
    every timestamp as printed, whatever the evidence says.
    """
    requested = clean.parse_printed(raw.requested_datetime, strict=False)
    known = None
    if held is not None and len(held):
        at = pd.Series(held.requested_at.array, index=held.request_id)
        known = clean.clean_id(raw.service_request_id).map(at).astype(clean.UTC_DTYPE)
    clock, basis, moved = clean.detect_clock(requested, clean.parse_printed(raw.expected_datetime, strict=False), known)
    seen = requested.notna()
    report.clocks = {
        c: ", ".join(f"{n:,} by {why}" for why, n in basis[seen & (clock == c)].value_counts().items())
        for c in clean.CLOCKS if (seen & (clock == c)).any()
    }
    shifted = {c: v for c, v in report.clocks.items() if c != "utc"}
    held_too = int((known.notna() & seen).sum()) if known is not None else 0
    problem = "; ".join(f"rows on clock '{c}': {v}" for c, v in shifted.items())
    if moved >= 30 and moved > held_too / 2:
        problem = f"{moved:,} of {held_too:,} requests we already hold now have another filing time, and no known shift explains it"
        if trust != "trust":
            raise ClockError(problem + ". Run `python -m pipeline diagnose` and look before importing; --clock trust takes the times as printed.")
    if trust == "trust":
        report.notes.append("CLOCK CHECK SWITCHED OFF by --clock trust: every timestamp was taken as printed. " + (f"The check would have objected: {problem}." if problem else "It had no objection."))
        report.clocks = {"utc": f"{int(seen.sum()):,} by --clock trust"}
        return pd.Series("utc", index=raw.index, dtype=object)
    for c in clean.CLOCKS:
        marked = seen & (clock == c) & (basis == "due dates")
        if (hours := clean.histogram_clock(requested[marked])) and hours != c:
            message = f"the due dates of {marked.sum():,} new requests say clock '{c}', but the hours of the day they were filed clearly say '{hours}'"
            if c != "utc" and hours == "utc":  # two against one for the label: do not convert this many rows on a mark alone
                raise ClockError(message + ". If the city now writes due dates differently, --clock trust takes the times as printed.")
            report.notes.append(message + ". Went by the due dates.")
    if shifted:
        message = f"timestamps are labelled UTC but are not: {problem}"
        if trust != "auto":
            raise ClockError(message + ". Re-run with --clock auto to convert them.")
        report.notes.append(message + ". Converted.")
    return clock


def check_close_clock(raw: pd.DataFrame, clock: pd.Series, held: pd.DataFrame | None, report: Report, trust: str = "utc") -> pd.Series:
    """The same for close dates, which were once published on another clock than the rest of their row."""
    if trust == "trust":
        return clock
    updated_at = clean.to_instant(clean.parse_printed(raw.updated_datetime, strict=False), clock)
    known = None
    if held is not None and len(held):
        known = clean.clean_id(raw.service_request_id).map(pd.Series(held.closed_at.array, index=held.request_id)).astype(clean.UTC_DTYPE)
    closed = clean.parse_printed(raw.closed_datetime, strict=False)
    closes = clean.close_clock(closed, updated_at, clock, known)
    odd = (closes != clock) & closed.notna()
    if odd.any():
        message = f"{odd.sum():,} close dates run on a different clock ('{closes[odd].mode()[0]}') from their rows ('{clock[odd].mode()[0]}')"
        if trust != "auto":
            raise ClockError(message + ". Re-run with --clock auto to convert them.")
        report.notes.append(message + ". Converted.")
    return closes


def normalise(raw: pd.DataFrame, clock: pd.Series, closes: pd.Series, held: pd.DataFrame, now: pd.Timestamp, report: Report) -> pd.DataFrame:
    """Upstream rows -> canonical columns. Rows that cannot be used are set aside in the report."""
    df = pd.DataFrame(index=raw.index)
    df["request_id"] = clean.clean_id(raw.service_request_id)
    df["cartodb_id"] = pd.to_numeric(raw.cartodb_id, errors="coerce").astype("Int64")
    df["status"] = clean.clean_status(raw.status, strict=False)
    df["outcome"] = clean.clean_text(raw.status_notes).mask(df.status == "open", "")
    tomorrow = now + pd.Timedelta(days=1)
    for col, name in [("requested", "filing date"), ("closed", "close date"), ("updated", "update date"), ("expected", "due date")]:
        printed = clean.parse_printed(raw[f"{col}_datetime"], strict=False)
        unread = printed.isna() & (clean.clean_text(raw[f"{col}_datetime"]) != "")
        # Year 1 or 9999 would not survive the conversion below.
        wild = (printed.dt.year < 1990) | (printed.dt.year > 2100)
        at = clean.to_instant(printed.mask(wild), closes if col == "closed" else clock)
        ahead = (at > tomorrow) & (col != "expected")
        df[f"{col}_at"] = at.mask(ahead & (col != "requested"))
        if col != "requested":
            for what, bad in [("unreadable", unread), ("impossible", wild | ahead)]:
                if bad.any():
                    report.blanked[f"{what} {name}"] = int(bad.sum())
    df["days_to_close"] = float("nan")
    df["address"] = clean.clean_address(raw.address)
    df["zipcode"] = clean.clean_zip(raw.zipcode)
    df["lat"], df["lon"] = clean.clean_coords(raw.lat, raw.lon)
    df["media_key"] = clean.clean_text(raw.media_url).map(clean.media_key).astype(object)

    host = df.media_key.map(clean.photo_host)
    foreign = (host != "") & ~host.isin(config.PHOTO_HOSTS)
    # A request we hold keeps the photo it came with, so only new ones depend on the link.
    has_photo = df.request_id.isin(held.request_id[held.media_key != ""])
    why = pd.Series("", index=df.index, dtype=object)
    for reason, bad in [
        ("no valid request number", df.request_id.isna()),
        ("filing date missing or unreadable", df.requested_at.isna()),
        ("filed in the future", df.requested_at > tomorrow),
        (f"filed before {config.EARLIEST_REQUEST[:4]}", df.requested_at < pd.Timestamp(config.EARLIEST_REQUEST, tz="UTC")),
        ("photo link is not a web address", (host == "?") & ~has_photo),
    ]:
        why[bad & (why == "")] = reason
    unknown = (df.status == "") & (why == "")
    why[unknown] = "unknown status " + clean.clean_text(raw.status)[unknown].map(lambda v: repr(v[:40]))
    bad = why != ""
    shown = clean.clean_text(raw.service_request_id)
    report.set_aside = {k: shown[g.index].tolist() for k, g in why[bad].groupby(why[bad])}
    if bad.sum() > max(config.MAX_BAD_ROWS, config.MAX_BAD_SHARE * len(raw)):
        raise SuspectData(f"{bad.sum():,} of {len(raw):,} rows from upstream cannot be used, too many to skip. {_aside(report)}")

    # Not a fault of the row: the photo is somewhere nobody has looked at yet.
    elsewhere = foreign & ~has_photo & ~bad
    report.unknown_hosts = {h[:60]: int(n) for h, n in host[elsewhere].value_counts().items()}
    recent = df.requested_at >= window_start(held.requested_at.max(), now)
    for reason, rows in [("photo on an unknown host", elsewhere), ("unusable row", bad)]:
        if n := int((rows & recent).sum()):
            report.left_out[reason] = n
    df = df[~bad & ~elsewhere].copy()
    df["request_id"] = df.request_id.astype("int64")
    return clean.drop_duplicate_requests(clean.enforce_rules(df)).reset_index(drop=True)


def _aside(report: Report) -> str:
    return "; ".join(f"{k}: {len(v):,} (for example {', '.join(x or 'blank' for x in v[:3])})" for k, v in report.set_aside.items())


# ------------------------------------------------------------------------------------------ merging


def upsert(held: pd.DataFrame, new: pd.DataFrame, report: Report | None = None) -> pd.DataFrame:
    """Upstream wins, except that

    * an older version of a request, or a reopening without a date, never replaces the one we hold;
    * a blank never erases something we already know;
    * a photo we hold stays: it is the key under which it was scanned and credited to writers.
    """
    report = report or Report("")
    held, new = held.set_index("request_id"), new.set_index("request_id")
    both = new.index.intersection(held.index)
    old, fresh = held.loc[both], new.loc[both]
    undated_reopening = fresh.updated_at.isna() & (old.status == "closed") & (fresh.status == "open")
    older = (fresh.updated_at < old.updated_at) | undated_reopening
    report.older_ignored = int(older.sum())
    both = both[~older]
    old, fresh = held.loc[both], new.loc[both].copy()

    report.photo_differs = int(((old.media_key != "") & (fresh.media_key != "") & (old.media_key != fresh.media_key)).sum())
    fresh["media_key"] = old.media_key.where(old.media_key != "", fresh.media_key)
    for c in ("address", "zipcode"):
        fresh[c] = fresh[c].where(fresh[c] != "", old[c])
    for c in ("updated_at", "expected_at"):
        fresh[c] = fresh[c].fillna(old[c])
    gone = fresh.lat.isna()
    fresh.loc[gone, ["lat", "lon"]] = old.loc[gone, ["lat", "lon"]]
    still_closed = (fresh.status == "closed") & (old.status == "closed")
    fresh["outcome"] = fresh.outcome.where((fresh.outcome != "") | ~still_closed, old.outcome)
    # What we know about the close stays too, as long as it still fits the filing time.
    undated = still_closed & fresh.closed_at.isna()
    dated = undated & old.closed_at.notna()
    fresh.loc[dated, "closed_at"] = old.closed_at[dated]
    whole = undated & old.closed_at.isna() & ((fresh.requested_at - old.requested_at).abs() < pd.Timedelta(days=1))
    fresh.loc[whole, "days_to_close"] = old.days_to_close[whole]
    # cartodb_id is reassigned whenever the city rebuilds its table. Not a change worth a diff.
    fresh["cartodb_id"] = old.cartodb_id
    added = new.loc[new.index.difference(held.index)]
    parts = [held.loc[held.index.difference(both), new.columns], fresh, added[added.media_key != ""]]
    return pd.concat([p for p in parts if len(p)]).reset_index()


def check_losses(before: pd.DataFrame, after: pd.DataFrame, read: pd.Index, report: Report, old_copy: bool) -> None:
    """Stop when a run would undo much of what we know. Both frames are indexed by request."""
    was = before[before.status == "closed"]
    now_is = after.loc[was.index]
    lost = (now_is.status == "open") | (was.days_to_close.notna() & now_is.days_to_close.isna())
    n, reread = int(lost.sum()), int(was.index.isin(read).sum())
    # A normal run re-reads too few closed requests to ever reach 5% of all, hence the second test.
    if n > config.MAX_LOST_SHARE * len(was) and n >= 20 or n >= 200 and n > reread / 2:
        raise SuspectData(f"this run would reopen, or take the duration from, {n:,} of {len(was):,} closed requests ({reread:,} of them were re-read). Look upstream first; --accept-losses goes ahead.")
    if not old_copy and report.mode != "full" and report.rechecked >= config.MIN_RECHECKED and report.not_returned > report.rechecked / 2:
        raise SuspectData(f"upstream returned only {report.rechecked - report.not_returned:,} of the {report.rechecked:,} open requests asked for by number. Look upstream first; --accept-losses goes ahead.")


def run(full: bool = False, clock: str = "utc", client: Carto | None = None, now: pd.Timestamp | None = None, accept_losses: bool = False) -> Report:
    now = now or pd.Timestamp.now(tz="UTC")
    held = store.read_all()
    report = Report("full" if full else "incremental")
    raw, old_copy = fetch(client or Carto(), held, now, full, report)
    if raw.empty and not old_copy:
        raise CartoError(f"upstream has graffiti requests up to {report.newest_upstream} but returned none of them with a photo")
    if full and not old_copy and report.not_returned > (1 - config.MIN_FULL_COVERAGE) * len(held):  # harmless, nothing is ever deleted
        report.notes.append(f"upstream returned only {1 - report.not_returned / len(held):.0%} of the requests we hold; the rest are kept as they were")
    rows_clock = check_clock(raw, held, report, clock)
    new = normalise(raw, rows_clock, check_close_clock(raw, rows_clock, held, report, clock), held, now, report)

    merged = upsert(held, new, report)
    zip_area = load_zip_area()
    todo = ~clean.is_full_zip(merged.zipcode)
    if todo.any():
        voter = geo.ZipVoter(merged.lat, merged.lon, merged.zipcode)
        merged["zipcode"] = geo.repair_zips(merged.zipcode, merged.lat, merged.lon, voter, set(zip_area))
    merged = finish(merged, zip_area)

    before = held.set_index("request_id")
    after = merged.set_index("request_id")
    if not accept_losses:
        check_losses(before, after, pd.Index(new.request_id), report, old_copy)
    common = after.index.intersection(before.index)
    report.added = len(after) - len(common)
    report.closed = int(((before.status[common] == "open") & (after.status[common] == "closed")).sum())
    a = pd.util.hash_pandas_object(after.loc[common, before.columns], index=False)
    b = pd.util.hash_pandas_object(before.loc[common], index=False)
    report.updated = int((a.to_numpy() != b.to_numpy()).sum())
    report.rows = len(merged)
    _explain(report)
    report.partitions = store.write_all(merged)
    state = _state()
    if report.changed or not state:
        state = {"source": f"{report.mode} ingest", "data_as_of": _stamp(now), "rows": len(merged), "last_checked": _stamp(now)}
    elif _older_than(state.get("last_checked"), now):  # a quiet feed: still show a sign of life
        state["last_checked"] = _stamp(now)
    _write_state(state)
    return report


def _explain(report: Report) -> None:
    """What a person should know about the run, in sentences."""
    add = report.notes.append
    out = sum(report.left_out.values())
    if out > config.MAX_LEFT_OUT * report.recent_upstream:
        add(f"{out:,} of {report.recent_upstream:,} recent graffiti requests upstream were left out ({out / max(report.recent_upstream, 1):.0%}): "
            + "; ".join(f"{k}: {v:,}" for k, v in report.left_out.items()))
    if report.unknown_hosts:
        add("new requests were left out because their photo is on a host nobody has checked: " + "; ".join(f"{h}: {n:,}" for h, n in report.unknown_hosts.items())
            + ". If it is the city's, add it to PHOTO_HOSTS in pipeline/config.py")
    if report.set_aside:
        add(f"{sum(map(len, report.set_aside.values())):,} unusable rows were set aside. {_aside(report)}")
    if report.blanked:
        add("unusable values were left blank: " + "; ".join(f"{k}: {v:,}" for k, v in report.blanked.items()))
    if report.photo_differs:
        add(f"{report.photo_differs:,} requests now link to another photo upstream; the photo we hold was kept")
    if report.older_ignored:
        add(f"{report.older_ignored:,} times an older upstream version was ignored, because we hold a newer one")


# ------------------------------------------------------------------------------------------- state


def _stamp(t: pd.Timestamp) -> str:
    return f"{t:%Y-%m-%dT%H:%M:%SZ}"


def _older_than(stamp: str | None, now: pd.Timestamp) -> bool:
    return not stamp or now - pd.Timestamp(stamp) > pd.Timedelta(days=config.HEARTBEAT_DAYS)


def _state() -> dict:
    return json.loads(config.STATE_JSON.read_text(encoding="utf-8")) if config.STATE_JSON.exists() else {}


def _write_state(state: dict) -> None:
    store.atomic_write(config.STATE_JSON, (json.dumps(state, indent=1) + "\n").encode())


def heartbeat(now: pd.Timestamp | None = None) -> bool:
    """For runs that failed: leave a dated trace every HEARTBEAT_DAYS, or GitHub ends the schedule.

    Successful runs leave `last_checked` themselves. Returns whether a trace was due.
    """
    now, state = now or pd.Timestamp.now(tz="UTC"), _state()
    if not (_older_than(state.get("last_checked"), now) and _older_than(state.get("last_failed"), now)):
        return False
    _write_state({**state, "last_failed": _stamp(now)})
    return True


def diagnose(client: Carto | None = None) -> str:
    """What upstream publishes right now: columns, labels, newest dates, photo hosts. Reads counts only."""
    client = client or Carto()
    fields = client.fields(config.CARTO_TABLE)
    lines = [f"columns: {', '.join(f'{k} ({v})' for k, v in sorted(fields.items()))}"]
    like, label = about_graffiti(fields), graffiti_filter(fields)

    def ask(title: str, sql: str, show) -> None:
        lines.append(f"\n{title}")
        try:
            lines.extend("  " + show(r) for r in client.query(sql)["rows"])
        except CartoError as e:  # the other questions may still have an answer
            lines.append(f"  no answer: {str(e).splitlines()[0]}")

    for title, where in [("whole table", "TRUE"), (f"graffiti (label is '{config.SUBJECT}')", label)]:
        ask(title, f"SELECT count(*) AS n, min(requested_datetime) AS first, max(requested_datetime) AS last, max(updated_datetime) AS updated, "
            f"max(closed_datetime) AS closed FROM {config.CARTO_TABLE} WHERE {where}",
            lambda r: f"{r['n']} rows, filed {r['first']} to {r['last']}, last update {r['updated']}, last close {r['closed']}")
    for col in ("subject", "service_name"):
        if col in fields:
            ask(f"labels in {col}", f"SELECT {col} AS label, count(*) AS n, count(CASE WHEN {HAS_PHOTO} THEN 1 END) AS photos, max(requested_datetime) AS newest "
                f"FROM {config.CARTO_TABLE} WHERE {col} ILIKE '%graffiti%' GROUP BY 1 ORDER BY 2 DESC LIMIT 20",
                lambda r: f"{r['label']!r}: {r['n']} requests, {r['photos']} with a photo, newest {r['newest']}")
    ask("graffiti requests per month by photo host, last 24 months",
        f"SELECT left(CAST(requested_datetime AS text), 7) AS month, CASE WHEN NOT ({HAS_PHOTO}) THEN 'none' "
        f"WHEN media_url LIKE '%://%' THEN split_part(split_part(media_url, '://', 2), '/', 1) ELSE 'not a web address' END AS host, count(*) AS n "
        f"FROM {config.CARTO_TABLE} WHERE {like} AND requested_datetime >= '{_months_ago(23)}' GROUP BY 1, 2 ORDER BY 1 DESC, 3 DESC LIMIT 1000",
        lambda r: f"{r['month']}  {r['n']:>6}  {r['host']}")
    return "\n".join(lines)


def _months_ago(n: int) -> str:
    today = pd.Timestamp.now(tz="UTC")
    return f"{pd.Timestamp(today.year, today.month, 1) - pd.DateOffset(months=n):%Y-%m-%d}"
