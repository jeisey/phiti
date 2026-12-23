"""One regression test per defect found in the old graffiti.csv, plus the edges around it."""

import numpy as np
import pandas as pd
import pytest

from pipeline import clean, config


def S(*v):
    return pd.Series(list(v), dtype=object)


# --- defect 1: rstrip('.0') ate trailing zeros


def test_zip_keeps_trailing_zeros():
    assert clean.clean_zip(S("19140", "19140.0", "19130", " 19120 ", "19150-1234", "191101234")).tolist() == [
        "19140", "19140", "19130", "19120", "19150", "19110"]


def test_zip_truncated_is_kept_for_repair_and_junk_is_blank():
    assert clean.clean_zip(S("1914", "192", "196139", "", None, "nan", "None", "abc")).tolist() == ["1914", "192", "", "", "", "", "", ""]


# --- defect 2: days to close measured to today


def test_days_need_a_real_close_date():
    req = pd.to_datetime(pd.Series(["2020-01-01T00:00Z", "2020-01-01T00:00Z"]))
    closed = pd.to_datetime(pd.Series(["2020-01-03T12:00Z", None]))
    days = clean.days_between(req, closed)
    assert days[0] == 2.5 and np.isnan(days[1])


def test_open_request_never_keeps_a_close_date_or_duration():
    t = lambda *v: pd.to_datetime(pd.Series(list(v)), utc=True)  # noqa: E731
    df = pd.DataFrame({
        "status": ["open", "closed", "closed"], "requested_at": t("2020-01-02", "2020-01-02", "2020-01-02"),
        "closed_at": t("2020-01-05", "2020-01-01", None), "days_to_close": [3.0, np.nan, 7.0],
    })
    out = clean.enforce_rules(df)
    assert out.closed_at.isna().all()  # open; closed before filed; no date
    assert np.isnan(out.days_to_close[0]) and np.isnan(out.days_to_close[1]) and out.days_to_close[2] == 7.0


# --- defect 4: four clocks behind one "+00:00"


def test_same_request_published_under_two_clocks_is_one_instant():
    # Request 17067827, as printed in two consecutive weekly exports; then 17492596 in March 2025.
    for a, ea, b, eb in [
        ("2024-08-16 09:42:40+00:00", "2024-08-26T20:00:00Z", "2024-08-16 13:42:40+00:00", "2024-08-27T00:00:00Z"),
        ("2025-03-21 13:25:23+00:00", "2025-04-01T00:00:00Z", "2025-03-21 17:25:23+00:00", "2025-04-01T04:00:00Z"),
    ]:
        clock = clean.clock_from_expected(clean.parse_printed(S(ea, eb)))
        assert clock.nunique() == 2
        t = clean.to_instant(clean.parse_printed(S(a, b)), clock)
        due = clean.to_instant(clean.parse_printed(S(ea, eb)), clock)
        assert t[0] == t[1] and due[0] == due[1]


@pytest.mark.parametrize("due,clock", [
    ("12/31/2014 19:00", "wall"), ("10/4/2016 20:00", "wall"), ("2024-11-28T00:00:00Z", "utc"),
    ("2025-05-01T04:00:00Z", "double"), ("", ""), ("2025-05-01T13:37:00Z", ""),
])
def test_calibration_mark(due, clock):
    assert clean.clock_from_expected(clean.parse_printed(S(due))).tolist() == [clock]


def test_wall_clock_follows_daylight_saving():
    t = clean.to_instant(clean.parse_printed(S("1/15/2019 9:00", "7/15/2019 9:00", "11/3/2019 1:30")), "wall")
    assert [x.isoformat() for x in t] == ["2019-01-15T14:00:00+00:00", "2019-07-15T13:00:00+00:00", "2019-11-03T05:30:00+00:00"]


def test_rows_without_a_mark_take_the_clock_of_their_batch():
    assert clean.fill_clock(S("wall", "", "utc", "", "double", "")).tolist() == ["wall", "wall", "utc", "utc", "double", "double"]


def printed_batch(clock: str, n: int = 2000, start="2024-01-08", seed=0):
    """Requests at realistic local hours, all in winter time, printed under the given clock."""
    rng = np.random.default_rng(seed)
    p = clean.HOURLY_REQUESTS / clean.HOURLY_REQUESTS.sum()
    local = pd.Series(pd.Timestamp(start) + pd.to_timedelta(rng.integers(0, 60, n), "D") + pd.to_timedelta(rng.choice(24, n, p=p), "h") + pd.to_timedelta(rng.integers(0, 60, n), "min")).astype("datetime64[us]")
    true = clean.to_instant(local, "wall")
    due = (true.dt.normalize() + pd.Timedelta(days=9)).dt.tz_localize(None)
    shift = {"utc": 0, "wall": -5, "double": 5}[clock]
    utc = true.dt.tz_localize(None)
    return utc + pd.Timedelta(hours=shift), due + pd.Timedelta(hours=shift), true


def clocks(*args, **kw):
    clock, basis, moved = clean.detect_clock(*args, **kw)
    return set(clock), set(basis), moved


@pytest.mark.parametrize("n", [1, 60, 2000])
@pytest.mark.parametrize("clock", clean.CLOCKS)
def test_due_dates_give_the_clock_however_small_the_batch(clock, n):
    printed, due, _ = printed_batch(clock, n=n)
    assert clocks(printed, due) == ({clock}, {"due dates"}, 0)


def test_known_requests_overrule_due_dates():
    """The city starts writing due dates as local midnight. Held requests show that the times are fine."""
    printed, due, true = printed_batch("utc", n=40)
    known = true.where(true.index < 20)
    assert clocks(printed, due + pd.Timedelta(hours=5), known) == ({"utc"}, {"known requests"}, 0)


def test_hours_of_the_day_never_overrule_better_evidence():
    printed, due, true = printed_batch("wall")
    assert clean.histogram_clock(printed) == "wall"
    assert clocks(printed, due + pd.Timedelta(hours=5))[0] == {"utc"}  # marks say utc
    evening = pd.Series(pd.Timestamp("2018-01-20T02:00") + pd.to_timedelta(np.arange(900) % 120, "min")).astype("datetime64[us]")
    none = pd.Series(pd.NaT, index=evening.index, dtype="datetime64[us]")
    scores = clean.clock_scores(evening)
    assert max(scores, key=scores.get) != "utc"  # what used to stop the import on 15 days of 2018
    assert clocks(evening, none, evening.dt.tz_localize("UTC").astype(clean.UTC_DTYPE)) == ({"utc"}, {"known requests"}, 0)
    assert clocks(evening, none) == ({"utc"}, {"nothing but the label"}, 0)


def test_hours_of_the_day_decide_when_there_is_nothing_else():
    printed, _, _ = printed_batch("wall")
    none = pd.Series(pd.NaT, index=printed.index, dtype="datetime64[us]")
    assert clocks(printed, none) == ({"wall"}, {"hours of the day"}, 0)
    assert clocks(printed[:900], none[:900]) == ({"utc"}, {"nothing but the label"}, 0)


@pytest.mark.parametrize("known_too", [True, False])
def test_rows_without_a_due_date_follow_the_rest_of_the_batch(known_too):
    printed, due, true = printed_batch("wall", n=300)
    due[::12] = pd.NaT
    got, basis, _ = clocks(printed, due, true.where(true.index % 5 != 0) if known_too else None)
    assert got == {"wall"} and "nothing but the label" not in basis


def test_unmarked_rows_split_where_the_clock_changed():
    """Held requests still in UTC, new ones in wall-clock time: new rows without a due date are new rows."""
    old, old_due, old_true = printed_batch("utc", n=200, start="2024-01-08")
    new, new_due, _ = printed_batch("wall", n=40, start="2024-04-08", seed=1)
    new_due[::4] = old_due[::4] = pd.NaT
    join = lambda a, b: pd.concat([a, b], ignore_index=True)  # noqa: E731
    clock, _, _ = clean.detect_clock(join(old, new), join(old_due, new_due), join(old_true, pd.Series(pd.NaT, index=new.index, dtype=clean.UTC_DTYPE)))
    assert set(clock[:200]) == {"utc"} and set(clock[200:]) == {"wall"}


def test_known_requests_that_fit_no_clock_are_counted():
    printed, due, true = printed_batch("utc", n=50)
    assert clocks(printed + pd.Timedelta(hours=9), due, true)[2] == 50


def test_unreadable_or_offset_timestamps_raise():
    with pytest.raises(ValueError):
        clean.parse_printed(S("yesterday"))
    with pytest.raises(ValueError):
        clean.parse_printed(S("2024-01-01T00:00:00-05:00"))


# --- defect 5: duplicate request ids


def test_best_duplicate_wins():
    df = pd.DataFrame({
        "request_id": [7, 7, 8, 8, 9], "status": ["open", "closed", "open", "open", "closed"],
        "updated_at": pd.to_datetime(["2024-02-02", "2024-02-01", "2024-01-01", "2024-01-05", "2024-01-01"], utc=True),
        "cartodb_id": [1, 2, 3, 4, 5],
    })
    assert clean.drop_duplicate_requests(df).cartodb_id.tolist() == [2, 4, 5]


# --- defect 6: photos reused across requests


def test_photo_group_is_the_first_request_with_the_photo():
    df = pd.DataFrame({
        "request_id": [30, 10, 20], "media_key": ["a", "a", "b"],
        "requested_at": pd.to_datetime(["2020-01-01", "2020-01-02", "2020-01-01"], utc=True),
    })
    assert clean.assign_photo_groups(df).tolist() == [30, 30, 20]


# --- defect 7: media urls and coordinates


@pytest.mark.parametrize("url,key", [
    ("https://d17aqltn7cihbm.cloudfront.net/uploads/large_9a68169f703fd469c174cc21f1511a9e", "9a68169f703fd469c174cc21f1511a9e"),
    ("https://d21tc4b3k3r3vo.cloudfront.net/uploads/27412/requests/Z8omBUYJ-369.jpg", "s:Z8omBUYJ-369.jpg"),
    ("https://d21tc  COMPLETED 8/5/15 BY TF/JH 4b3k3r3vo.cloudfront.net/uploads/27412/requests/55be74848de01-369.jpg", "s:55be74848de01-369.jpg"),
    ("https://d21t COMPLETED BY CM 2/19/15 Cs  c4b3k3r3vo.cloudfront.net/uploads/27412/requests/54dc2f9e1443d-369.jpg", "s:54dc2f9e1443d-369.jpg"),
    ("https://d21tc4b3k3r3vo.cloudfront.net/uploads/27412/requests/5499ba8c58638- 369.jpg", "s:5499ba8c58638-369.jpg"),
    ("https://philly311.file.force.com/servlet/servlet.FileDownload?file=X&operationContext=S1", "u:https://philly311.file.force.com/servlet/servlet.FileDownload?file=X&operationContext=S1"),
    ("", ""),
])
def test_media_key(url, key):
    assert clean.media_key(url) == key
    if key:
        assert clean.unpack_media(clean.pack_media(key)) == key
        assert clean.media_key(clean.media_url(key)) == key


def test_unrepairable_url_is_left_alone():
    assert clean.media_key("https://example.com/a b.jpg") == "u:https://example.com/a b.jpg"


def test_packed_hash_is_22_characters():
    assert len(clean.pack_media("9a68169f703fd469c174cc21f1511a9e")) == 22


def test_coordinates_are_blanked_as_a_pair():
    lat, lon = clean.clean_coords(S("39.95", "", "39.95", "0", "41.0"), S("-75.16", "-75.16", None, "0", "-75.16"))
    assert lat.notna().tolist() == [True, False, False, False, False] and lon.notna().tolist() == lat.notna().tolist()


# --- the rest


def test_status():
    assert clean.clean_status(S("Open", "Closed", " closed ", "In Progress")).tolist() == ["open", "closed", "closed", "open"]
    with pytest.raises(ValueError):
        clean.clean_status(S("Exploded"))


def test_text_whitespace_and_nulls():
    assert clean.clean_text(S(" 1  Boathouse\u00a0Row ", None, "nan")).tolist() == ["1 Boathouse Row", "", ""]


def test_address_range_gets_its_dash_back():
    assert clean.clean_address(S("1933\u20131999 S 18th St")).tolist() == ["1933-1999 S 18th St"]
    assert clean.clean_address(S("1301?1373 S  Carlisle St", "2726 GERMANTOWN AVE - ??", "Elfreth\\'s Alley")).tolist() == [
        "1301-1373 S Carlisle St", "2726 GERMANTOWN AVE - ??", "Elfreth's Alley"]


def close_batch(n=60, closes_in="utc", rows_in="wall"):
    """Closes that stamp `updated` 3 s later, printed on two clocks. Winter and summer."""
    true = pd.Series(pd.date_range("2024-02-01T14:00", periods=n, freq="53h", tz="UTC"))
    zone = {"utc": "UTC", "wall": "America/New_York"}
    show = lambda t, c: t.dt.tz_convert(zone[c]).dt.tz_localize(None).astype("datetime64[us]")
    return true, show(true, closes_in), show(true + pd.Timedelta(seconds=3), rows_in), pd.Series(rows_in, index=true.index, dtype=object)


@pytest.mark.parametrize("closes_in,rows_in", [("utc", "wall"), ("wall", "wall"), ("utc", "utc"), ("wall", "utc")])
def test_close_dates_on_a_clock_of_their_own(closes_in, rows_in):
    true, closed, updated, clock = close_batch(120, closes_in, rows_in)
    found = clean.close_clock(closed, clean.to_instant(updated, clock), clock, min_rows=5)
    assert set(found) == {closes_in}
    assert (clean.to_instant(closed, found) == true).all()


def test_close_clock_learns_from_held_closes_and_from_its_neighbours():
    true, closed, updated, clock = close_batch(120)
    updated = updated + pd.Timedelta(days=30)  # later edits have overwritten the update stamps
    known = true.where(true.index < 40)
    found = clean.close_clock(closed, clean.to_instant(updated, clock), clock, known)
    assert set(found) == {"utc"}


def test_close_clock_needs_evidence():
    _, closed, updated, clock = close_batch(20)
    assert set(clean.close_clock(closed, clean.to_instant(updated, clock), clock)) == {"wall"}  # too few
    _, closed, updated, clock = close_batch(200)
    later = clean.to_instant(updated, clock) + pd.Timedelta(days=400)  # stamps overwritten by a later edit
    assert set(clean.close_clock(closed, later, clock)) == {"wall"}


def test_hour_profile_is_a_distribution_over_the_day():
    assert len(clean.HOURLY_REQUESTS) == 24 and abs(clean.HOURLY_REQUESTS.sum() - 1) < 0.005
    assert config.LOCAL_TZ == "America/New_York"
