"""Pure cleaning functions. No I/O, no network, no clock.

The clock problem (why `CLOCKS` exists)
---------------------------------------
Upstream labels every timestamp as UTC, but between 2023 and 2025 the label was only sometimes true.
The same request (17067827) was published as 09:42:40Z in one export and 13:42:40Z in the next.
An export shifts a row's timestamps together (closes had one exception, below), and `expected_datetime` (the SLA
target) is always midnight UTC of a calendar date. Its printed time of day is therefore a calibration
mark that says how far that row's clock is off:

    printed expected time   clock     meaning of the row's printed timestamps
    00:00                   utc       correct
    19:00 / 20:00           wall      Philadelphia wall-clock time, mislabelled as UTC
    04:00 / 05:00           double    converted from local to UTC twice, 4-5 h too late

Checked against all 138 automatic commits of graffiti.csv: every ingest batch carries exactly one clock.

    batches committed 2023-08-27 .. 2024-08-19   wall     (as is everything uploaded before)
    batches committed 2024-08-26 .. 2025-03-24   utc
    batches committed 2025-03-31 .. 2025-05-26   double
    batches committed 2025-06-02 ..              utc

The exception: in the wall batches of 2023-08 to 2024-08 the close date alone was already true UTC. None
of those 2,522 closes is printed less than 4 h (in winter 5 h) after its request, where 3% normally are,
and they sit exactly 4 or 5 h after the update stamp that the close itself caused. `close_clock` looks
for that pattern.

After conversion, request ids and request times increase together again, the 11 requests published
under two clocks land on the same second, and closes fall in working hours all year round.
"""

from __future__ import annotations

import base64
import re

import numpy as np
import pandas as pd

from . import config

UTC_DTYPE = "datetime64[us, UTC]"
CLOCKS = ("utc", "wall", "double")
_CLOCK_BY_HOUR = {0: "utc", 19: "wall", 20: "wall", 4: "double", 5: "double"}

# Share of requests by Philadelphia hour of day, from the 82,660 rows of 2014-12 to 2023-08.
# Nobody reports graffiti at 3 am, which is what makes a shifted clock detectable.
HOURLY_REQUESTS = np.array([
    0.0071, 0.0041, 0.0029, 0.0016, 0.0017, 0.0084, 0.0204, 0.0456, 0.0652, 0.0713, 0.0738, 0.0703,
    0.0570, 0.0570, 0.0553, 0.0537, 0.0602, 0.0592, 0.0532, 0.0528, 0.0580, 0.0585, 0.0426, 0.0201,
])

# ------------------------------------------------------------------------------------------- text


def clean_text(s: pd.Series) -> pd.Series:
    """Trim, collapse any whitespace (including non-breaking) and turn null-ish values into ''."""
    s = s.astype("string").fillna("").str.replace(r"\s+", " ", regex=True).str.strip()
    return s.mask(s.isin(["None", "nan", "NaN", "null", "<NA>"]), "").astype(object)


def clean_address(s: pd.Series) -> pd.Series:
    """Tidy text, unescape quotes, and give number ranges back the dash an old export turned into `?`."""
    out = clean_text(s).str.replace("\\'", "'", regex=False)
    return out.str.replace(r"^(\d+)\?(\d+)(?= )", r"\1-\2", regex=True).astype(object)


_OPEN_WORDS = {"open", "new", "submitted", "received", "acknowledged", "assigned", "in progress", "pending", "on hold", "reopened"}


def clean_status(s: pd.Series) -> pd.Series:
    """`open` or `closed`. A status nobody has seen before raises instead of being guessed at."""
    raw = clean_text(s).str.lower()
    out = raw.mask(raw.isin(_OPEN_WORDS), "open").mask(raw.str.startswith("closed"), "closed")
    unknown = sorted(set(out) - {"open", "closed"})
    if unknown:
        raise ValueError(f"unknown request status from upstream: {unknown[:5]}")
    return out.astype(object)


# -------------------------------------------------------------------------------------------- zip


def clean_zip(s: pd.Series) -> pd.Series:
    """5-digit zip, or the bare digits when truncated (3-4 digits), or ''.

    Only a literal decimal suffix (`19140.0`) is removed. The old code used `rstrip('.0')`, which
    strips *characters*, so 19140 became 1914.
    """
    z = clean_text(s).str.replace(r"\.0+$", "", regex=True)
    z = z.str.replace(r"^(\d{5})[- ]?\d{4}$", r"\1", regex=True)
    return z.where(z.str.fullmatch(r"\d{3,5}"), "")


def is_full_zip(z: pd.Series) -> pd.Series:
    return z.str.fullmatch(r"\d{5}").astype(bool)


# ------------------------------------------------------------------------------------------ media

_HASH_HOST = "d17aqltn7cihbm.cloudfront.net"
_SEQ_HOST = "d21tc4b3k3r3vo.cloudfront.net"
_HASH_RE = re.compile(rf"^https?://{re.escape(_HASH_HOST)}/uploads/large_([0-9a-f]{{32}})$")
_SEQ_RE = re.compile(rf"^https?://{re.escape(_SEQ_HOST)}/uploads/27412/requests/([^/\s?#]+)$")


def repair_media_url(url: str) -> str:
    """Undo free text pasted into a known image URL.

    `https://d21tc  COMPLETED 8/5/15 BY TF/JH 4b3k3r3vo.cloudfront.net/uploads/...` is the known host
    split at some position with a note in between, so look for exactly that split. Stray blanks inside
    a file name (`5499ba8c58638- 369.jpg`) are simply removed: the city's names never contain any.
    """
    url = (url or "").strip()
    if not re.search(r"\s", url):
        return url
    for host in (_HASH_HOST, _SEQ_HOST):
        full = f"https://{host}/uploads/"
        for i in range(len(full), len("https://"), -1):
            head, rest = full[:i], full[i:]
            j = url.find(rest, i) if url.startswith(head) else -1
            if j >= 0:
                fixed = full + re.sub(r"\s+", "", url[j + len(rest):])
                return fixed if _HASH_RE.match(fixed) or _SEQ_RE.match(fixed) else url
    return url


def media_key(url: str) -> str:
    url = repair_media_url(url)
    if m := _HASH_RE.match(url):
        return m.group(1)
    if m := _SEQ_RE.match(url):
        return f"s:{m.group(1)}"
    return f"u:{url}" if url else ""


def media_url(key: str) -> str:
    """Inverse of `media_key`."""
    if key.startswith("s:"):
        return f"https://{_SEQ_HOST}/uploads/27412/requests/{key[2:]}"
    if key.startswith("u:"):
        return key[2:]
    return f"https://{_HASH_HOST}/uploads/large_{key}"


def pack_media(key: str) -> str:
    """22-char base64url for a hash key; other keys pass through."""
    if key[:2] in ("s:", "u:"):
        return key
    return base64.urlsafe_b64encode(bytes.fromhex(key)).decode().rstrip("=")


def unpack_media(packed: str) -> str:
    if packed[:2] in ("s:", "u:"):
        return packed
    return base64.urlsafe_b64decode(packed + "==").hex()


# ------------------------------------------------------------------------------------------- time


def parse_printed(s: pd.Series) -> pd.Series:
    """Printed timestamp -> naive datetime exactly as printed (the zone label is ignored)."""
    s = clean_text(s)
    out = pd.Series(pd.NaT, index=s.index, dtype="datetime64[us]")
    us = s.str.match(r"^\d{1,2}/\d{1,2}/\d{4} \d{1,2}:\d{2}$").astype(bool)
    iso = s.str.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}").astype(bool)
    if us.any():
        out[us] = pd.to_datetime(s[us], format="%m/%d/%Y %H:%M").astype("datetime64[us]")
    if iso.any():
        bad_zone = s[iso].str.contains(r"[+-]\d{2}:?\d{2}$") & ~s[iso].str.contains(r"\+00:?00$")
        if bad_zone.any():
            raise ValueError(f"unexpected UTC offset in upstream timestamp: {s[iso][bad_zone].iloc[0]!r}")
        out[iso] = (
            pd.to_datetime(s[iso], format="ISO8601", utc=True)
            .dt.tz_localize(None).astype("datetime64[us]").dt.floor("s")
        )
    unread = (s != "") & ~us & ~iso
    if unread.any():
        raise ValueError(f"unreadable timestamp(s) from upstream: {s[unread].iloc[0]!r} (+{unread.sum() - 1})")
    return out


def clock_from_expected(expected_printed: pd.Series) -> pd.Series:
    """Per-row clock from the calibration mark, '' where there is no usable mark."""
    return expected_printed.dt.hour.map(_CLOCK_BY_HOUR).where(expected_printed.dt.minute == 0).fillna("").astype(object)


def fill_clock(clock: pd.Series) -> pd.Series:
    """Rows without a mark take the clock of the row before them.

    Valid only in ingest (file) order, where every batch has a single clock.
    """
    return clock.replace("", np.nan).ffill().bfill().fillna("utc").astype(object)


def _local_to_utc(naive: pd.Series) -> pd.Series:
    # The repeated hour in November is read as its first (daylight time) pass.
    return naive.dt.tz_localize(
        config.LOCAL_TZ, ambiguous=np.ones(len(naive), dtype=bool), nonexistent="shift_forward"
    ).dt.tz_convert("UTC").astype(UTC_DTYPE)


def to_instant(printed: pd.Series, clock) -> pd.Series:
    """Printed timestamp + clock -> true instant (UTC)."""
    clock = pd.Series(clock, index=printed.index) if isinstance(clock, str) else clock
    as_utc = printed.dt.tz_localize("UTC").astype(UTC_DTYPE)
    out = as_utc.copy()
    wall, double = clock == "wall", clock == "double"
    if wall.any():
        out[wall] = _local_to_utc(printed[wall])
    if double.any():
        out[double] = (
            as_utc[double].dt.tz_convert(config.LOCAL_TZ).dt.tz_localize(None)
            .dt.tz_localize("UTC").astype(UTC_DTYPE)
        )
    return out


def clock_scores(printed: pd.Series) -> dict[str, float]:
    """Mean log-likelihood of the request-hour histogram under each clock. Highest wins."""
    printed = printed.dropna()
    base = np.log(HOURLY_REQUESTS / HOURLY_REQUESTS.sum())
    return {
        c: float(base[to_instant(printed, c).dt.tz_convert(config.LOCAL_TZ).dt.hour.to_numpy()].mean())
        for c in CLOCKS
    }


def _histogram_clock(printed: pd.Series) -> str:
    scores = clock_scores(printed)
    return max(scores, key=scores.get)


def detect_clock(requested: pd.Series, expected: pd.Series, known: pd.Series | None = None, min_rows: int = 150) -> pd.DataFrame:
    """Which clock was each part of a batch printed in? One row per calibration mark found.

    The mark alone proves nothing, because the city may change how it writes due dates. Two witnesses
    decide: the hour-of-day histogram of requests (needs `min_rows` rows), and, where the true instant of
    a request is already `known`, how far its printed time has moved. `sure` is False when they
    contradict each other, or when they call a shift that the mark does not confirm.
    """
    marks = clock_from_expected(expected)
    out = []
    for mark, t in requested.dropna().groupby(marks):
        histogram = _histogram_clock(t) if len(t) >= min_rows else ""
        moved = ""
        if known is not None:
            hours = (t.dt.tz_localize("UTC") - known[t.index]).dt.total_seconds().dropna() / 3600
            if len(hours) >= 30:
                mid = hours.median()
                moved = "wall" if -5.05 < mid < -3.95 else "double" if 3.95 < mid < 5.05 else "utc" if abs(mid) < 0.05 else "?"
        votes = {histogram, moved} - {""}
        clock = histogram or moved.replace("?", "") or "utc"
        sure = len(votes) <= 1 and "?" not in votes and (clock == "utc" or clock == mark or len({histogram, moved}) == 1)
        # Uniform marks could hide a shifted stretch, so every large quarter is also looked at alone.
        if sure and clock == "utc":
            for _, g in t.groupby(t.dt.year * 10 + t.dt.quarter):
                if len(g) >= min_rows and (found := _histogram_clock(g)) != "utc":
                    clock, sure = found, False
                    break
        out.append((mark, len(t), histogram, moved, clock, sure))
    return pd.DataFrame(out, columns=["mark", "rows", "histogram", "moved", "clock", "sure"])


def close_clock(closed: pd.Series, updated_at: pd.Series, clock: pd.Series, min_rows: int = 50) -> pd.Series:
    """Clock of the printed close dates, which need not be that of the rest of the row.

    Closing a request normally updates it in the same minute, so the right clock is the one under which
    closes land on `updated_at` (true instants). Decided per quarter; a quarter with too few closes, or
    where later edits have overwritten the update stamps, keeps the clock of its rows.
    """
    out = clock.copy()
    for (c, _), t in closed.dropna().groupby([clock, closed.dt.year * 10 + closed.dt.quarter]):
        if len(t) < min_rows:
            continue
        share = {
            k: ((to_instant(t, k) - updated_at[t.index]).abs() <= pd.Timedelta(minutes=6)).mean() for k in CLOCKS
        }
        best = max(share, key=share.get)
        if best != c and share[best] >= 0.3:
            out[t.index] = best
    return out


def days_between(requested: pd.Series, closed: pd.Series) -> pd.Series:
    """Days from request to a *published* close. Missing stays missing, never measured to today."""
    return ((closed - requested).dt.total_seconds() / 86400).round(2)


# ------------------------------------------------------------------------------------------- rows


def clean_coords(lat: pd.Series, lon: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Numeric, 6 dp, blanked as a pair when missing or outside the city's bounding box."""
    lat, lon = pd.to_numeric(lat, errors="coerce"), pd.to_numeric(lon, errors="coerce")
    ok = lat.between(config.LAT_MIN, config.LAT_MAX) & lon.between(config.LON_MIN, config.LON_MAX)
    return lat.where(ok).round(6).astype("float64"), lon.where(ok).round(6).astype("float64")


def drop_duplicate_requests(df: pd.DataFrame) -> pd.DataFrame:
    """One row per request_id: closed beats open, then the latest update, then the latest upstream id."""
    order = df.assign(_closed=(df.status == "closed").astype(int)).sort_values(
        ["request_id", "_closed", "updated_at", "cartodb_id"], na_position="first", kind="stable"
    )
    keep = order.index[~order.request_id.duplicated(keep="last")]
    return df.loc[df.index.isin(keep)]


def assign_photo_groups(df: pd.DataFrame) -> pd.Series:
    """request_id of the earliest request that used the same photo."""
    order = df.sort_values(["requested_at", "request_id"], kind="stable")
    first = order.drop_duplicates("media_key").set_index("media_key").request_id
    return df.media_key.map(first).astype("int64")


def enforce_rules(df: pd.DataFrame) -> pd.DataFrame:
    """Cross-column rules every canonical row obeys, whatever its source."""
    df = df.copy()
    is_open = df.status == "open"
    df.loc[is_open, "closed_at"] = pd.NaT
    df.loc[df.closed_at < df.requested_at, "closed_at"] = pd.NaT  # impossible, so not a real date
    exact = days_between(df.requested_at, df.closed_at)
    df["days_to_close"] = exact.where(df.closed_at.notna(), df.days_to_close).where(~is_open)
    return df
