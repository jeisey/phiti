"""Ingest against a pretend CARTO table that understands the handful of queries we send."""

import json
import re

import pandas as pd
import pytest
from helpers import canonical, upstream
from test_carto import Response, Session
from test_clean import printed_batch

from pipeline import clean, cli, config, ingest, store, validate
from pipeline.carto import Carto, CartoError, CartoUnavailable

NOW = pd.Timestamp("2024-11-01T12:00:00Z")
FIELDS = {**{c: {"type": "string"} for c in config.CARTO_FIELDS}, "cartodb_id": {"type": "number"},
          "service_request_id": {"type": "number"}, "updated_datetime": {"type": "date"}, "subject": {"type": "string"}, "service_name": {"type": "string"}}


class Upstream:
    def __init__(self, rows, fields=FIELDS):
        self.rows, self.fields, self.sql = rows, fields, []

    def __call__(self, sql):
        self.sql.append(sql)
        if "LIMIT 0" in sql:
            return Response(payload={"rows": [], "fields": self.fields})
        if "AS newest" in sql:
            return Response(payload={"rows": [self.survey(re.search(r"requested_datetime >= '([^']+)'", sql)[1])]})
        rows = [r for r in self.rows if r["cartodb_id"] > int(re.search(r"cartodb_id > (\d+)", sql)[1])]
        if m := re.search(r"service_request_id IN \(([^)]*)\)", sql):
            rows = [r for r in rows if str(r["service_request_id"]) in {x.strip(" '") for x in m[1].split(",")}]
        else:
            rows = [r for r in rows if (r["media_url"] or "").strip() and "label" not in r]
            if m := re.search(r"requested_datetime >= '([^']+)'(?: OR updated_datetime >= '([^']+)')?", sql):
                rows = [r for r in rows if r["requested_datetime"] >= m[1] or (m[2] and r["updated_datetime"] >= m[2])]
        rows = sorted(rows, key=lambda r: r["cartodb_id"])[: int(re.search(r"LIMIT (\d+)", sql)[1])]
        return Response(payload={"rows": rows})

    def survey(self, since):
        """Rows are graffiti unless they say otherwise with a `label` of their own."""
        mine = [r for r in self.rows if r.get("label", "graffiti removal") == "graffiti removal"]
        when = [r["requested_datetime"] for r in mine if str(r["requested_datetime"])[:4] < "2027"]
        recent = lambda rows: [r for r in rows if (r["requested_datetime"] or "") >= since]  # noqa: E731
        return {"newest": max(when, default=None), "recent": len(recent(self.rows)), "labelled": len(recent(mine)),
                "photos": sum(bool((r["media_url"] or "").strip()) for r in recent(mine))}

    def client(self):
        return Carto(Session(handler=self), attempts=2, sleep=lambda s: None)


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_JSON", tmp_path / "state.json")
    d = tmp_path / "requests"
    read, write = store.read_all, store.write_all
    monkeypatch.setattr(store, "read_all", lambda directory=d: read(directory))
    monkeypatch.setattr(store, "write_all", lambda df, directory=d: write(df, directory))
    return lambda *rows: write(canonical(*rows), d)


# --- defect 3: open requests never closed


def test_old_open_request_is_rechecked_and_closed(data):
    data({"request_id": 1000, "requested_at": "2023-01-05T14:00:00Z", "status": "open"}, {"request_id": 1001})
    up = Upstream([upstream(requested_datetime="2023-01-05T14:00:00Z", closed_datetime="2023-01-09T15:00:00Z", updated_datetime="2023-01-09T15:00:00Z")])
    r = ingest.run(client=up.client(), now=NOW)
    row = store.read_all().set_index("request_id").loc[1000]
    assert (r.closed, r.updated, r.added) == (1, 1, 0) and r.partitions == ["2023.csv"]
    assert row.status == "closed" and row.outcome == "Issue Resolved" and row.days_to_close == 4.04


def test_new_reopened_and_disappeared_requests(data):
    data({"request_id": 1000}, {"request_id": 1001, "requested_at": "2023-03-01T14:00:00Z", "closed_at": None, "status": "open"})
    up = Upstream([
        upstream(status="Open", closed_datetime=None, status_notes=None),
        upstream(cartodb_id=2, service_request_id=2000, media_url=clean.media_url("a" * 32)),
    ])
    r = ingest.run(client=up.client(), now=NOW)
    df = store.read_all().set_index("request_id")
    assert r.added == 1 and r.not_returned == 1 and sorted(df.index) == [1000, 1001, 2000]
    assert df.status[1000] == "open" and pd.isna(df.closed_at[1000]) and pd.isna(df.days_to_close[1000])


def test_cartodb_id_is_not_an_identity(data):
    """The old upsert matched on it, so a recycled id dropped a new request and closed an old one."""
    data({"request_id": 1000, "cartodb_id": 77, "status": "open", "requested_at": "2024-01-05T14:00:00Z"})
    up = Upstream([upstream(cartodb_id=77, service_request_id=3000, media_url=clean.media_url("b" * 32))])
    ingest.run(client=up.client(), now=NOW)
    df = store.read_all().set_index("request_id")
    assert sorted(df.index) == [1000, 3000] and df.status[1000] == "open"


def test_blank_upstream_values_do_not_erase_known_ones(data):
    data({"request_id": 1000, "closed_at": None, "days_to_close": 11, "status": "closed"})
    up = Upstream([upstream(zipcode=None, address="", lat=None, lon=None, closed_datetime=None)])
    ingest.run(full=True, client=up.client(), now=NOW)
    row = store.read_all().iloc[0]
    assert (row.zipcode, row.address, row.lat) == ("19102", "1500 MARKET ST", 39.9526)
    assert row.days_to_close == 11 and pd.isna(row.closed_at)


def test_a_photo_taken_down_upstream_is_remembered(data):
    data({"request_id": 1000, "requested_at": "2023-01-05T14:00:00Z", "status": "open"})
    up = Upstream([upstream(requested_datetime="2023-01-05T14:00:00Z", closed_datetime="2023-01-09T15:00:00Z", media_url=None)])
    ingest.run(client=up.client(), now=NOW)
    row = store.read_all().iloc[0]
    assert (row.status, row.media_key) == ("closed", "0" * 32)


def test_whole_day_duration_gives_way_to_a_real_close_date(data):
    data({"request_id": 1000, "requested_at": "2021-10-01T14:00:00Z", "closed_at": None, "days_to_close": 11})
    up = Upstream([upstream(requested_datetime="2021-10-01T14:00:00Z", closed_datetime="2021-10-12T20:00:00Z", updated_datetime="2021-10-12T20:00:00Z")])
    ingest.run(full=True, client=up.client(), now=NOW)
    assert store.read_all().days_to_close[0] == 11.25


def test_window_reaches_back_over_an_outage():
    newest = pd.Timestamp("2024-01-10T00:00:00Z")
    assert ingest.window_start(newest, NOW) == newest - pd.Timedelta(days=config.GAP_OVERLAP_DAYS)
    assert ingest.window_start(NOW, NOW) == NOW - pd.Timedelta(days=config.WINDOW_DAYS)


def test_full_reads_all_history_and_keeps_what_upstream_lost(data):
    data({"request_id": 1000, "requested_at": "2016-05-01T14:00:00Z"}, {"request_id": 1001, "requested_at": "2016-05-02T14:00:00Z"})
    up = Upstream([
        upstream(requested_datetime="2016-05-01T14:00:00Z", closed_datetime="2016-05-08T14:00:00Z"),
        upstream(cartodb_id=5, service_request_id=900, requested_datetime="2015-05-01T14:00:00Z", closed_datetime="2015-05-02T14:00:00Z", media_url=clean.media_url("c" * 32)),
    ])
    r = ingest.run(full=True, client=up.client(), now=NOW)
    df = store.read_all().set_index("request_id")
    assert sorted(df.index) == [900, 1000, 1001] and df.days_to_close[1000] == 7 and (r.added, r.updated, r.not_returned) == (1, 1, 1)
    assert not any("IN (" in q or "requested_datetime >=" in q for q in up.sql if "ORDER BY" in q)


def test_full_also_closes_requests_that_lost_their_photo_upstream(data):
    data({"request_id": 1000, "requested_at": "2016-05-01T14:00:00Z", "status": "open", "closed_at": "", "days_to_close": ""})
    up = Upstream([upstream(requested_datetime="2016-05-01T14:00:00Z", closed_datetime="2016-05-08T14:00:00Z", media_url=None), upstream(cartodb_id=2, service_request_id=2000)])
    r = ingest.run(full=True, client=up.client(), now=NOW)
    df = store.read_all().set_index("request_id")
    assert r.rechecked == 1 and df.status[1000] == "closed" and df.media_key[1000]


def test_second_identical_run_changes_nothing(data, tmp_path):
    data({"request_id": 1000})
    up = Upstream([upstream(status_notes="Other"), upstream(cartodb_id=2, service_request_id=2000, media_url=clean.media_url("a" * 32))])
    assert ingest.run(client=up.client(), now=NOW).changed
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    r = ingest.run(client=up.client(), now=NOW + pd.Timedelta(hours=1))
    assert not r.changed and (r.added, r.updated, r.closed) == (0, 0, 0)
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


def test_filter_uses_the_label_columns_that_exist():
    both = ingest.graffiti_filter(FIELDS)
    assert "lower(trim(subject)) = 'graffiti removal' OR lower(trim(service_name)) = 'graffiti removal'" in both
    assert "service_name" not in ingest.graffiti_filter({k: v for k, v in FIELDS.items() if k != "service_name"})
    with pytest.raises(CartoError, match="closed_datetime"):
        ingest.graffiti_filter({k: v for k, v in FIELDS.items() if k != "closed_datetime"})


# --- defect 4, live side: a batch that is not in UTC


def batch(clock, n=600):
    printed, due, _ = printed_batch(clock, n=n)
    f = "%Y-%m-%dT%H:%M:%SZ"
    return [upstream(cartodb_id=i + 1, service_request_id=5000 + i, requested_datetime=printed[i].strftime(f), expected_datetime=due[i].strftime(f),
                     updated_datetime=printed[i].strftime(f), closed_datetime=None, status="Open", media_url=clean.media_url(f"{i:032x}")) for i in range(n)]


def test_wall_clock_labelled_as_utc_stops_the_import(data):
    data({"request_id": 1000, "requested_at": "2024-01-01T14:00:00Z"})
    before = store.read_all()
    with pytest.raises(ingest.ClockError, match="labelled UTC but are not: rows on clock 'wall': 600 by due dates.*--clock auto"):
        ingest.run(client=Upstream(batch("wall")).client(), now=NOW)
    assert store.read_all().equals(before)


def test_clock_auto_converts_to_true_instants(data):
    data({"request_id": 1000, "requested_at": "2024-01-01T14:00:00Z"})
    ingest.run(client=Upstream(batch("wall")).client(), now=NOW, clock="auto")
    got = store.read_all().set_index("request_id").requested_at
    true = printed_batch("wall", n=600)[2]
    assert (got[5000 + true.index].reset_index(drop=True) == true).all()


def test_close_dates_on_another_clock_stop_the_import(data):
    """As published from August 2023 to August 2024: closes in UTC next to a wall-clock update stamp."""
    data({"request_id": 1000, "requested_at": "2024-01-01T14:00:00Z"})
    rows = batch("utc")[:200]
    for i, r in enumerate(rows):
        r.update(closed_datetime=f"2024-10-0{1 + i % 9}T18:00:00Z", updated_datetime=f"2024-10-0{1 + i % 9}T14:00:03Z", status="Closed", requested_datetime="2024-09-20T14:00:00Z")
    with pytest.raises(ingest.ClockError, match="close dates run on a different clock.*--clock auto"):
        ingest.run(client=Upstream(rows).client(), now=NOW)
    assert len(store.read_all()) == 1


def test_utc_batch_passes(data):
    data({"request_id": 1000, "requested_at": "2024-01-01T14:00:00Z"})
    assert ingest.run(client=Upstream(batch("utc")).client(), now=NOW).added == 600


# --- defect 8: failures were green


@pytest.mark.parametrize("trouble", ["down", "rejected", "empty"])
def test_upstream_failure_exits_nonzero_and_writes_nothing(data, monkeypatch, capsys, trouble):
    data({"request_id": 1000})
    before = store.read_all()
    up = Upstream([])
    if trouble == "down":
        handler = lambda sql: Response(503, text="maintenance")  # noqa: E731
    elif trouble == "rejected":
        handler = lambda sql: Response(400, text='{"error":["syntax"]}')  # noqa: E731
    else:
        handler = up
    monkeypatch.setattr(ingest, "Carto", lambda: Carto(Session(handler=handler), attempts=2, sleep=lambda s: None))
    assert cli.main(["ingest"]) == 1
    assert "Carto" in capsys.readouterr().err and store.read_all().equals(before)


def test_incomplete_history_is_kept_and_reported(data):
    data(*[{"request_id": 1000 + i} for i in range(10)])
    r = ingest.run(full=True, client=Upstream([upstream()]).client(), now=NOW)
    assert any("only 10%" in n for n in r.notes) and r.not_returned == 9 and len(store.read_all()) == 10


def test_writing_refuses_to_shrink(tmp_path):
    store.write_all(canonical(*[{} for _ in range(100)]), tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(store.ShrinkError, match="2 of 100"):
        store.write_all(canonical(*[{} for _ in range(98)]), tmp_path)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    store.write_all(canonical(*[{} for _ in range(99)]), tmp_path)


def test_diagnose_reports_labels_and_months():
    def handler(sql):
        if "LIMIT 0" in sql:
            return Response(payload={"rows": [], "fields": FIELDS})
        if "AS month" in sql:
            return Response(payload={"rows": [{"month": "2026-03", "host": "none", "n": 398}, {"month": "2026-03", "host": "new.example.org", "n": 2}]})
        if "AS updated" in sql:
            if "TRUE" in sql:
                return Response(400, text='{"error":["too large"]}')
            return Response(payload={"rows": [{"n": 7, "first": "2014-12-08", "last": "2026-12-20", "updated": "2026-12-21", "closed": "2026-12-19"}]})
        return Response(payload={"rows": [{"label": "Graffiti Removal", "n": 9, "photos": 3, "newest": "2026-05-21"}]})

    text = ingest.diagnose(Carto(Session(handler=handler)))
    assert "7 rows, filed 2014-12-08 to 2026-12-20, last update 2026-12-21, last close 2026-12-19" in text
    assert "whole table\n  no answer: CARTO rejected the query with HTTP 400" in text  # and the other answers still arrive
    assert "2026-03     398  none" in text and "2026-03       2  new.example.org" in text and "'Graffiti Removal': 9 requests" in text


# --- running unattended: one odd row must not stop a run, and a broken feed must not damage what we hold

NEW = {"cartodb_id": 2, "service_request_id": 2000, "media_url": clean.media_url("a" * 32), "requested_datetime": "2024-10-20T14:00:00Z",
       "updated_datetime": "2024-10-20T14:00:00Z", "expected_datetime": "2024-10-29T00:00:00Z", "closed_datetime": None, "status": "Open", "status_notes": None}


def go(rows, **kw):
    """Run against these rows; returns the report and what is held afterwards."""
    r = ingest.run(client=Upstream(rows).client(), now=kw.pop("now", NOW), **kw)
    return r, store.read_all().set_index("request_id")


def has_note(r, *words):
    return any(all(w in n for w in words) for n in r.notes)


@pytest.mark.parametrize("over,reason", [
    ({"media_url": "IMG_2031.jpg"}, "photo link is not a web address"),
    ({"media_url": "https://philly311.file.force.com/sfc/dist/IMG 2031.jpg"}, "photo link is not a web address"),
    ({"requested_datetime": "2024-12-20T15:00:00Z"}, "filed in the future"),
    ({"requested_datetime": "2204-10-20T15:00:00Z", "updated_datetime": None}, "filing date missing or unreadable"),
    ({"requested_datetime": "20 Oct 2024, noon"}, "filing date missing or unreadable"),
    ({"status": None}, "unknown status ''"),
    ({"status": "Cancelled"}, "unknown status 'Cancelled'"),
    ({"service_request_id": ""}, "no valid request number"),
    ({"service_request_id": "abc"}, "no valid request number"),
])
def test_an_unusable_row_is_set_aside_and_the_rest_goes_in(data, over, reason):
    data({"request_id": 1000})
    r, df = go([upstream(), upstream(**NEW), upstream(**{**NEW, "cartodb_id": 3, "service_request_id": 99, "media_url": clean.media_url("b" * 32), **over})])
    assert sorted(df.index) == [1000, 2000] and r.added == 1
    assert list(r.set_aside) == [reason] and has_note(r, "1 unusable rows were set aside", reason)
    assert validate.failures([c for c in validate.run_checks(df.reset_index(), as_of=NOW) if c.name != "row_count"]) == []


@pytest.mark.parametrize("over,blank", [
    ({"expected_datetime": "0001-01-01T00:00:00Z"}, "impossible due date"), ({"expected_datetime": "soon"}, "unreadable due date"),
    ({"status": "Closed", "closed_datetime": "2062-05-14T14:00:00Z"}, "impossible close date"),
    ({"updated_datetime": "2062-05-14T14:00:00Z"}, "impossible update date"),
])
def test_an_unusable_date_is_blanked_without_losing_the_row(data, over, blank):
    data({"request_id": 1000})
    r, df = go([upstream(), upstream(**{**NEW, **over})])
    column = {"due": "expected_at", "close": "closed_at", "update": "updated_at"}[blank.split()[1]]
    (found, n), = r.blanked.items()  # pandas 2 cannot represent the year 1, and calls it unreadable
    assert pd.isna(df[column][2000]) and n == 1 and found in (blank, blank.replace("impossible", "unreadable")) and has_note(r, found)


def test_too_many_unusable_rows_stop_the_run(data):
    data({"request_id": 1000})
    rows = [upstream(**{**NEW, "cartodb_id": i, "service_request_id": 2000 + i, "status": "Lost"}) for i in range(2, 32)]
    with pytest.raises(ingest.SuspectData, match="30 of 31 rows.*unknown status 'Lost': 30 .for example 2002, 2003, 2004"):
        go([upstream(), *rows])
    assert len(go([upstream(), *rows[:20]])[1]) == 1  # 20 are always tolerated


def test_request_numbers_may_arrive_as_decimals_in_text(data):
    data({"request_id": 1000, "status": "open"}, {"request_id": 1001, "status": "open", "requested_at": "2023-01-05T14:00:00Z"})
    old = {"requested_datetime": "2023-01-05T14:00:00Z", "closed_datetime": "2023-01-09T14:00:00Z", "updated_datetime": "2023-01-09T14:00:00Z"}
    up = Upstream([upstream(service_request_id="1000.0"), upstream(**{**NEW, "service_request_id": "2000.0"}), upstream(cartodb_id=3, service_request_id="1001.0", **old)],
                  fields={**FIELDS, "service_request_id": {"type": "string"}})
    r = ingest.run(client=up.client(), now=NOW)
    assert sorted(store.read_all().request_id) == [1000, 1001, 2000] and (r.closed, r.rechecked, r.not_returned) == (2, 1, 0)


# photo identity


@pytest.mark.parametrize("url", ["https://philly311.file.force.com/servlet/1", "https://new.example.org/1.jpg", clean.media_url("a" * 32) + "?sig=1"])
def test_a_held_photo_is_never_replaced(data, url):
    data({"request_id": 1000})
    r, df = go([upstream(media_url=url, status_notes="Other")])
    assert df.media_key[1000] == "0" * 32 and df.outcome[1000] == "Other" and r.photo_differs == 1 and has_note(r, "another photo upstream")
    assert not go([upstream(media_url=url + "2", status_notes="Other")])[0].changed


# what the filter leaves out


def test_requests_left_out_are_counted_by_reason(data):
    data({"request_id": 1000})
    more = lambda i, **over: upstream(**{**NEW, "cartodb_id": i, "service_request_id": 2000 + i, "media_url": clean.media_url(f"{i:032x}"), **over})  # noqa: E731
    rows = [upstream(), more(2, media_url=None), more(3, media_url="  "), more(4, media_url="https://new.example.org/4.jpg"), more(5, label="Graffiti Complaint")]
    r, df = go(rows)
    assert sorted(df.index) == [1000] and r.recent_upstream == 5
    assert r.left_out == {"no photo": 2, "label mentions graffiti but is not 'graffiti removal'": 1, "photo on an unknown host": 1}
    assert has_note(r, "4 of 5 recent graffiti requests", "80%", "no photo: 2") and has_note(r, "new.example.org: 1", "PHOTO_HOSTS")
    r, _ = go([upstream(), *(more(i) for i in range(10, 20)), more(2, media_url=None)])
    assert r.left_out == {"no photo": 1} and not has_note(r, "left out")  # counted, but not worth a warning


def test_label_may_differ_in_case_and_blanks():
    sql = ingest.graffiti_filter(FIELDS)
    con = pytest.importorskip("sqlite3").connect(":memory:")
    con.execute("CREATE TABLE t (n, subject, service_name)")
    con.executemany("INSERT INTO t VALUES (?,?,?)", [(1, " GRAFFITI removal ", None), (2, None, "Graffiti Removal"), (3, "Other", "Graffiti Removal"), (4, "Other", None), (5, "Graffiti", "x")])
    assert [n for n, in con.execute(f"SELECT n FROM t WHERE {sql} ORDER BY n")] == [1, 2, 3]


# versions and losses


def test_an_older_version_never_overwrites_a_newer_one(data):
    data({"request_id": 1000}, {"request_id": 1001, "status": "open", "updated_at": "2024-10-05T00:00:00Z"})
    r, df = go([
        upstream(status="Open", closed_datetime=None, updated_datetime="2024-10-01T14:00:00Z", address="ELSEWHERE"),
        upstream(cartodb_id=2, service_request_id=1001, updated_datetime="2024-10-06T14:00:00Z", closed_datetime="2024-10-06T14:00:00Z", media_url=clean.media_url(f"{1:032x}")),
    ])
    assert (df.status[1000], df.address[1000], df.status[1001]) == ("closed", "1500 MARKET ST", "closed")
    assert r.older_ignored == 1 and has_note(r, "older upstream version was ignored")


def test_nothing_reopens_without_an_update_date(data):
    data({"request_id": 1000})
    r, df = go([upstream(status="Open", closed_datetime=None, updated_datetime=None)])
    assert df.status[1000] == "closed" and r.older_ignored == 1
    r, df = go([upstream(status="Open", closed_datetime=None, updated_datetime="2024-10-20T14:00:00Z")])
    assert df.status[1000] == "open"  # a real reopening


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("empty", [False, True])
def test_an_old_copy_of_the_feed_is_named_and_does_no_damage(data, full, empty):
    data({"request_id": 1000, "requested_at": "2021-03-01T14:00:00Z", "closed_at": "2021-03-08T14:00:00Z"},
         *[{"request_id": 5000 + i, "status": "open", "requested_at": "2024-10-20T14:00:00Z"} for i in range(250)])
    before = store.read_all()
    rows = [] if empty else [upstream(**{**NEW, "requested_datetime": "2021-03-05T14:00:00Z", "updated_datetime": "2021-03-05T14:00:00Z", "expected_datetime": None})]
    rows.append(upstream(status="Open", requested_datetime="2021-03-01T14:00:00Z", updated_datetime="2021-03-01T14:00:00Z", closed_datetime=None))
    r, df = go(rows, full=full)
    assert has_note(r, "the city is serving old data: its newest graffiti request is from 2021-03-0", "2024-10-20")
    assert not has_note(r, "returned only")
    assert set(df.index) - set(before.request_id) == ({2000} if full and not empty else set())
    assert store.read_all()[lambda d: d.request_id != 2000].reset_index(drop=True).equals(before)


def test_mass_reopening_stops_the_run_unless_accepted(data):
    data(*[{"request_id": 1000 + i} for i in range(100)])
    rows = [upstream(cartodb_id=i + 1, service_request_id=1000 + i, media_url=clean.media_url(f"{i:032x}"),
                     **({"status": "Open", "closed_datetime": None, "updated_datetime": "2024-10-20T14:00:00Z"} if i < 25 else {})) for i in range(100)]
    before = store.read_all()
    with pytest.raises(ingest.SuspectData, match="reopen.*25 of 100 closed requests.*--accept-losses"):
        go(rows)
    assert store.read_all().equals(before)
    assert (go(rows, accept_losses=True)[1].status == "open").sum() == 25


def test_a_recheck_that_mostly_comes_back_empty_stops_the_run(data):
    data({"request_id": 999}, *[{"request_id": 1000 + i, "status": "open", "requested_at": "2023-01-05T14:00:00Z"} for i in range(250)])
    rows = [upstream(service_request_id=999)] + [upstream(cartodb_id=i + 2, service_request_id=1000 + i, requested_datetime="2023-01-05T14:00:00Z",
                                                              closed_datetime="2023-01-09T14:00:00Z", updated_datetime="2023-01-09T14:00:00Z") for i in range(250)]
    with pytest.raises(ingest.SuspectData, match="returned only 100 of the 250 open requests"):
        go(rows[:101])
    assert go(rows[:151])[0].closed == 150


def test_a_duration_goes_when_the_new_filing_time_makes_it_impossible(data):
    data({"request_id": 1000}, {"request_id": 1001, "closed_at": None, "days_to_close": 11, "updated_at": "2024-10-03T00:00:00Z"})
    later = {"requested_datetime": "2024-10-10T14:00:00Z", "updated_datetime": "2024-10-20T00:00:00Z", "closed_datetime": None}
    _, df = go([upstream(**later), upstream(cartodb_id=2, service_request_id=1001, media_url=clean.media_url(f"{1:032x}"), **later)])
    assert df.closed_at.isna().all() and df.days_to_close.isna().all() and (df.status == "closed").all()


def test_blank_notes_and_dates_do_not_erase_and_open_rows_carry_no_outcome(data):
    data({"request_id": 1000}, {"request_id": 1001, "status": "open", "requested_at": "2024-10-02T14:00:00Z"})
    before = store.read_all()
    r, df = go([upstream(status_notes=None, updated_datetime=None, expected_datetime=None),
                upstream(cartodb_id=2, service_request_id=1001, status="Open", status_notes="Other", requested_datetime="2024-10-02T14:00:00Z",
                         updated_datetime="2024-10-02T14:00:00Z", closed_datetime=None, media_url=clean.media_url(f"{1:032x}"))])
    assert not r.changed and store.read_all().equals(before)


def test_a_table_rebuilt_during_the_run_loses_nothing(data):
    """The new request had row number 5; by the time open requests are re-read, an old one has it."""
    data({"request_id": 1000, "status": "open", "requested_at": "2023-01-05T14:00:00Z"})
    up = Upstream([upstream(**{**NEW, "cartodb_id": 5})])

    def rebuilt(sql):
        if "IN (" in sql:
            return Response(payload={"rows": [upstream(cartodb_id=5, requested_datetime="2023-01-05T14:00:00Z")]})
        return up(sql)

    r = ingest.run(client=Carto(Session(handler=rebuilt), attempts=2, sleep=lambda s: None), now=NOW)
    assert (r.added, r.closed) == (1, 1)


# clocks, unattended


def test_new_rows_on_another_clock_are_caught_from_the_first_one(data):
    """The city slips back to wall-clock time for new rows only. The first three used to be stored 4 h off."""
    data(*[{"request_id": 1000 + i, "requested_at": f"2024-10-{i + 1:02}T14:00:00Z"} for i in range(20)])
    held = [upstream(cartodb_id=i + 1, service_request_id=1000 + i, requested_datetime=f"2024-10-{i + 1:02}T14:00:00Z", closed_datetime=None, status="Closed",
                     updated_datetime="2024-10-28T14:00:00Z", media_url=clean.media_url(f"{i:032x}")) for i in range(20)]
    new = [upstream(**{**NEW, "cartodb_id": 100 + i, "service_request_id": 3000 + i, "media_url": clean.media_url(f"{100 + i:032x}"),
                       "requested_datetime": "2024-10-30T09:00:00Z", "updated_datetime": "2024-10-30T09:00:00Z", "expected_datetime": "2024-11-06T20:00:00Z"}) for i in range(3)]
    with pytest.raises(ingest.ClockError, match="clock 'wall': 3 by due dates"):
        go(held + new)
    r, df = go(held + new, clock="auto")
    assert (df.requested_at[[3000, 3001, 3002]] == pd.Timestamp("2024-10-30T13:00:00Z")).all() and df.requested_at[1000] == pd.Timestamp("2024-10-01T14:00:00Z")
    assert r.clocks == {"utc": "20 by known requests", "wall": "3 by due dates"} and has_note(r, "Converted")


def test_trust_takes_times_as_printed_and_says_so(data):
    data({"request_id": 1000, "requested_at": "2024-01-01T14:00:00Z"})
    r, df = go(batch("wall", n=30), clock="trust")
    assert has_note(r, "CLOCK CHECK SWITCHED OFF", "30 by due dates")
    assert df.requested_at[5000] == pd.Timestamp(batch("wall", n=30)[0]["requested_datetime"])


def test_a_new_way_of_writing_due_dates_does_not_shift_a_large_batch(data):
    """Local midnight looks like the mark of a double shift. A thousand filing times say otherwise."""
    data({"request_id": 1000, "requested_at": "2024-01-01T14:00:00Z"})
    rows = [{**r, "expected_datetime": r["expected_datetime"].replace("T00", "T05")} for r in batch("utc", n=1500)]
    with pytest.raises(ingest.ClockError, match="due dates of 1,500 new requests say clock 'double'.*clearly say 'utc'.*--clock trust"):
        go(rows, clock="auto")
    assert go(rows, clock="trust")[0].added == 1500


def test_an_unexplained_shift_of_known_requests_always_stops(data):
    held = batch("utc", n=50)
    data(*[{"request_id": r["service_request_id"], "requested_at": r["requested_datetime"], "status": "open"} for r in held])
    moved = [{**r, "requested_datetime": f"{pd.Timestamp(r['requested_datetime']) + pd.Timedelta(hours=9):%Y-%m-%dT%H:%M:%SZ}"} for r in held]
    with pytest.raises(ingest.ClockError, match="50 of 50 requests we already hold now have another filing time"):
        go(moved, clock="auto")


# signs of life


def test_a_quiet_feed_still_leaves_a_date_every_twenty_days(data):
    data({"request_id": 1000})
    state = lambda: json.loads(config.STATE_JSON.read_text())  # noqa: E731
    go([upstream(status_notes="Other")])
    first = state()
    go([upstream(status_notes="Other")], now=NOW + pd.Timedelta(days=19))
    assert state() == first
    r, _ = go([upstream(status_notes="Other")], now=NOW + pd.Timedelta(days=21))
    assert not r.changed and state() == {**first, "last_checked": "2024-11-22T12:00:00Z"}


def test_failing_runs_leave_a_date_too_but_not_every_day(data):
    data({"request_id": 1000})
    go([upstream(status_notes="Other")])
    day = lambda n: ingest.heartbeat(NOW + pd.Timedelta(days=n))  # noqa: E731
    assert [day(n) for n in (5, 21, 22, 40, 42)] == [False, True, False, False, True]


def test_report_reaches_the_console_and_the_job_summary(data, monkeypatch, capsys, tmp_path):
    data({"request_id": 1000})
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    up = Upstream([upstream(media_url="https://new.example.org/1"), upstream(**{**NEW, "status": "Lost"})])
    monkeypatch.setattr(ingest, "Carto", lambda: up.client())
    assert cli.main(["ingest", "--clock", "auto"]) == 0
    out, summary = capsys.readouterr().out, (tmp_path / "summary.md").read_text()
    for text in (out, summary):
        assert "by known requests" in text and "unknown status 'Lost'" in text and "2000" in text and "left out" in text
    assert "::warning title=Ingest::" in out


def test_unavailable_is_a_carto_error():
    assert issubclass(CartoUnavailable, CartoError)


def test_scanner_and_ingest_trust_the_same_photo_hosts():
    from pipeline.vision.store import ALLOWED_HOSTS

    assert config.PHOTO_HOSTS == set(ALLOWED_HOSTS)
