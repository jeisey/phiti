"""Named data-quality checks over the canonical dataset.

`error` checks guard facts the site states; one failure makes the pipeline exit nonzero. `warn` checks
flag things a person should know about that do not make the data wrong.

Details never quote the current time, so a rebuild from unchanged inputs gives unchanged output until a
check actually changes its mind.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import clean, config

ERROR, WARN = "error", "warn"
FRESHNESS = "freshness"
_KEY_RE = re.compile(r"^(?:[0-9a-f]{32}|s:[^\s/]+|u:https?://\S+)$")


@dataclass(frozen=True)
class Check:
    name: str
    severity: str
    ok: bool
    detail: str


def _utc_now() -> pd.Timestamp:
    return pd.Timestamp.now(tz="UTC")


def run_checks(df: pd.DataFrame, as_of: pd.Timestamp | None = None, hood_names: list[str] | None = None, zip_area: dict[str, str] | None = None) -> list[Check]:
    as_of = as_of or _utc_now()
    if zip_area is None:
        from .migrate_legacy import load_zip_area

        zip_area = load_zip_area()
    if hood_names is None:
        from .geo import Neighborhoods

        hood_names = Neighborhoods().names
    n = max(len(df), 1)
    out: list[Check] = []

    def add(name, severity, ok, detail):
        out.append(Check(name, severity, bool(ok), detail))

    def none(name, bad: pd.Series, good: str, problem: str, severity=ERROR):
        k = int(bad.sum())
        ids = ", ".join(map(str, df.request_id[bad].head(3)))
        add(name, severity, k == 0, good if k == 0 else f"{k:,} {problem} (for example {ids})")

    def share(name, bad: pd.Series, limit: float, what: str, of: int | None = None):
        k, total = int(bad.sum()), max(of if of is not None else n, 1)
        add(name, WARN, k / total <= limit, f"{k:,} of {total:,} {what} ({k / total:.1%}, up to {limit:.0%} is fine)")

    closed, opened = df.status == "closed", df.status == "open"
    local = df.requested_at.dt.tz_convert(config.LOCAL_TZ)

    # --- identity
    add("row_count", ERROR, len(df) >= config.MIN_ROWS, f"{len(df):,} requests held, at least {config.MIN_ROWS:,} expected")
    none("request_id_unique", df.request_id.duplicated(keep=False), "no request appears twice", "rows share a request number")
    none("status_known", ~df.status.isin(["open", "closed"]), "every request is either open or closed", "requests have an unknown status")

    # --- time
    none("requested_at_present", df.requested_at.isna(), "every request has a filing time", "requests have no filing time")
    none("no_future_requests", df.requested_at > as_of + pd.Timedelta(days=1), "no request is dated in the future", "requests are dated in the future")
    none("open_has_no_close_date", opened & (df.closed_at.notna() | df.days_to_close.notna()), "no open request carries a close date", "open requests carry a close date")
    none("closed_after_requested", df.closed_at < df.requested_at, "nothing was closed before it was reported", "requests were closed before they were reported")
    real = closed & df.closed_at.notna()
    off = (clean.days_between(df.requested_at, df.closed_at) - df.days_to_close).abs() > 0.011
    whole = closed & df.closed_at.isna() & df.days_to_close.notna()
    invented = whole & ((df.days_to_close % 1 != 0) | (df.days_to_close < 0))
    none("days_to_close_not_imputed", (real & (off | df.days_to_close.isna())) | invented, "every duration comes from the city's own close date", "durations do not come from the city's own close date")
    share("closed_undated", closed & df.days_to_close.isna(), 0.05, "closed requests have no known close date or duration", int(closed.sum()))
    share("closed_to_the_day", whole, 0.05, "closed requests have a duration known only to the day; a full refresh from the city fixes this", int(closed.sum()))
    out.append(_clock_check(df))
    # Hours in which anything was closed, each counted once: a bulk close at midnight is one hour, not
    # thousands of closes, while a clock 4-5 h off moves all of them.
    hours = df.closed_at[real].dt.tz_convert(config.LOCAL_TZ).dt.floor("h").drop_duplicates()
    by_year = hours.dt.hour.between(6, 18).groupby(hours.dt.year).agg(["mean", "size"])
    by_year = by_year[by_year["size"] >= 50]["mean"]
    lowest = 1.0 if by_year.empty else by_year.min()
    worst = "" if by_year.empty else f"; the lowest year is {by_year.idxmin()} with {lowest:.1%}"
    add("closes_in_working_hours", WARN, lowest >= 0.90, f"cleanup crews work days, and {hours.dt.hour.between(6, 18).mean() if len(hours) else 1:.1%} of the hours in which requests were closed lie between 6 am and 7 pm{worst} (at least 90% expected)")

    # --- place
    shaped = df.zipcode.str.fullmatch(r"\d{5}").astype(bool) | (df.zipcode == "")
    none("zip_five_digits", ~shaped, "every zip has five digits", "zips do not have five digits")
    none("zip_in_philadelphia", (df.zipcode != "") & shaped & ~df.zipcode.isin(zip_area), "every zip is a Philadelphia zip", "zips are not on the Philadelphia list", WARN)
    share("zip_missing", df.zipcode == "", 0.01, "requests have no zip")
    none("area_matches_zip", df.area != df.zipcode.map(zip_area).fillna(config.UNKNOWN_AREA), "every area follows from its zip", "requests have an area that does not match their zip")
    inside = df.lat.between(config.LAT_MIN, config.LAT_MAX) & df.lon.between(config.LON_MIN, config.LON_MAX)
    none("coordinates_in_city", ~(inside | (df.lat.isna() & df.lon.isna())), "no point lies outside the city", "requests are placed outside the city")
    share("coordinates_missing", df.lat.isna(), 0.01, "requests have no coordinates")
    none("neighborhood_known", ~df.neighborhood.isin(set(hood_names) | {""}), "every neighborhood is on the map", "requests name a neighborhood that is not on the map")
    share("neighborhood_missing", df.lat.notna() & (df.neighborhood == ""), 0.01, "requests fall in no neighborhood")

    # --- photos
    none("media_key_valid", ~df.media_key.map(lambda k: bool(_KEY_RE.match(k))), "every photo link is well formed", "photo links are malformed")
    none("photo_group_consistent", df.photo_group != clean.assign_photo_groups(df), "photos shared by several requests are linked correctly", "requests are linked to the wrong shared photo")

    # --- currency
    newest = df.requested_at.max()
    age, warn, stop = as_of - newest, config.STALE_AFTER_DAYS, config.STOPPED_AFTER_DAYS
    fresh, stopped = age <= pd.Timedelta(days=warn), age > pd.Timedelta(days=stop)
    add(FRESHNESS, ERROR if stopped or fresh else WARN, fresh, f"newest request is from {newest.tz_convert(config.LOCAL_TZ):%Y-%m-%d}; "
        + (f"within {warn} days" if fresh else f"older than {stop if stopped else warn} days"))
    out.append(_volume_check(local))
    share("open_requests_plausible", opened & (df.requested_at < newest - pd.Timedelta(days=180)), 0.02, "requests are still marked open after 180 days, so many were probably closed since")
    return out


def weather_checks(w: pd.DataFrame, newest_request: pd.Timestamp) -> list[Check]:
    """Over data/weather/daily.csv. Values were already held to believable ranges when they were read (weather.py)."""
    days = pd.date_range(config.WEATHER_FROM, w.date.max(), freq="D")
    twice, holes = int(w.date.duplicated().sum()), len(days) - w.date.nunique()
    blank = int(w[["high_f", "low_f", "precip_in", "snow_in"]].isna().any(axis=1).sum())
    behind = (newest_request.tz_convert(config.LOCAL_TZ).tz_localize(None).normalize() - w.date.max()).days
    return [
        Check("weather_one_row_per_day", ERROR, twice == 0 and w.date.is_monotonic_increasing, f"{len(w):,} days of weather, each once and in order" if not twice else f"{twice:,} days of weather appear twice"),
        Check("weather_complete", WARN, (holes + blank) / len(days) <= 0.01, f"{holes + blank:,} of {len(days):,} days lack temperature, rain or snow (up to 1% is fine)"),
        Check("weather_current", WARN, behind <= config.WEATHER_STALE_DAYS, f"weather is known through {w.date.max():%Y-%m-%d}" + ("" if behind <= config.WEATHER_STALE_DAYS else f", over {config.WEATHER_STALE_DAYS} days behind the newest request")),
    ]


def stats_checks(stats: pd.DataFrame, hood_names: list[str], newest_request: pd.Timestamp) -> list[Check]:
    """Over data/ref/neighborhood_stats.csv."""
    odd = sorted(set(stats.neighborhood) ^ set(hood_names)) + sorted(stats.neighborhood[stats.neighborhood.duplicated()])
    shares = stats.filter(like="_pct")
    wild = int((~(shares.isna() | ((shares >= 0) & (shares <= 100)))).any(axis=1).sum() + (~(stats.median_income.isna() | stats.median_income.between(5_000, 200_000))).sum())
    people, year = int(stats.residents.sum()), int(stats.period.iloc[0][-4:])
    known = stats.residents[stats.median_income.notna()].sum() / max(people, 1)
    return [
        Check("census_covers_neighborhoods", ERROR, not odd, "every neighborhood on the map has census figures" if not odd else f"map and census figures disagree on {len(odd)} neighborhoods (for example {odd[0]})"),
        Check("census_plausible", ERROR, bool(not wild and 1_300_000 < people < 1_900_000 and known > 0.95), f"{people:,} residents, {known:.1%} of them in neighborhoods with enough people to describe" + (f"; {wild} neighborhoods have impossible values" if wild else "")),
        Check("census_current", WARN, newest_request.year - year <= 3, f"figures are from {stats.period.iloc[0]}" + ("" if newest_request.year - year <= 3 else "; a newer release is out")),
    ]


def _clock_check(df: pd.DataFrame) -> Check:
    """Is every quarter in true time, not shifted by 4-5 hours? Two witnesses, see clean.py.

    Due dates are midnight UTC unless the row was shifted, or the city changed the way it writes them. The
    hour of day people file requests is a fair witness only for a large quarter. So it takes both, or the
    hours alone where there are no due dates, to call it an error; one against the other is a warning.
    """
    filed, marks = df.requested_at.dt.tz_localize(None), clean.clock_from_expected(df.expected_at.dt.tz_localize(None))
    wrong, doubtful, seen = [], [], 0
    for q, t in filed.groupby(df.requested_at.dt.year * 10 + df.requested_at.dt.quarter):
        mark = marks[t.index]
        mark = mark[mark != ""]
        due = mark.mode()[0] if len(mark) >= 20 else ""
        hours = clean.histogram_clock(t)
        seen += bool(due or hours)
        name = f"{q // 10}Q{q % 10}"
        off_due, off_hours = due not in ("", "utc"), hours not in ("", "utc")
        if off_hours and (off_due or not due):
            wrong.append(name)
        elif off_hours or (off_due and not hours):
            doubtful.append(name)
    if wrong:
        return Check("clock_consistent", ERROR, False, f"times look shifted by several hours in {', '.join(wrong)}")
    if doubtful:
        return Check("clock_consistent", WARN, False, f"times may be shifted by several hours in {', '.join(doubtful)}: due dates and hour of day disagree")
    return Check("clock_consistent", ERROR, True, f"due dates and the hour of the day put all {seen} quarters tested in the right time zone")


def _volume_check(local: pd.Series) -> Check:
    """Catches the city quietly publishing far fewer photos, which freshness alone does not."""
    newest = local.max()
    age = (newest - local).dt.days
    recent = int((age < 60).sum())
    past = [int(((age >= 60 * i) & (age < 60 * (i + 1))).sum()) for i in range(1, 13)]
    usual = float(np.median(past))
    return Check("recent_volume", WARN, recent >= 0.4 * usual, f"{recent:,} requests in the last 60 days of data, where {usual:,.0f} is usual")


def failures(checks: list[Check], allow_stale: bool = False) -> list[Check]:
    return [c for c in checks if not c.ok and c.severity == ERROR and not (allow_stale and c.name == FRESHNESS)]


def format_checks(checks: list[Check]) -> str:
    mark = {True: "ok  ", False: "FAIL"}
    return "\n".join(f"{mark[c.ok] if c.severity == ERROR or c.ok else 'WARN'}  {c.name:<28} {c.detail}" for c in checks)


def markdown(checks: list[Check]) -> str:
    rows = ["| | check | detail |", "|---|---|---|"]
    for c in sorted(checks, key=lambda c: (c.ok, c.severity != ERROR)):
        state = "pass" if c.ok else ("**FAIL**" if c.severity == ERROR else "warn")
        rows.append(f"| {state} | `{c.name}` | {c.detail} |")
    return "\n".join(rows)
