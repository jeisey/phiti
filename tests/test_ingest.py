"""Ingest against a pretend CARTO table that understands the handful of queries we send."""

import re

import pandas as pd
import pytest
from helpers import canonical, upstream
from test_carto import Response, Session
from test_clean import printed_batch

from pipeline import clean, cli, config, ingest, store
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
        rows = [r for r in self.rows if r["cartodb_id"] > int(re.search(r"cartodb_id > (\d+)", sql)[1])]
        if m := re.search(r"service_request_id IN \(([^)]*)\)", sql):
            rows = [r for r in rows if r["service_request_id"] in {int(x.strip(" '")) for x in m[1].split(",")}]
        else:
            rows = [r for r in rows if r["media_url"]]
            if m := re.search(r"requested_datetime >= '([^']+)'(?: OR updated_datetime >= '([^']+)')?", sql):
                rows = [r for r in rows if r["requested_datetime"] >= m[1] or (m[2] and r["updated_datetime"] >= m[2])]
        rows = sorted(rows, key=lambda r: r["cartodb_id"])[: int(re.search(r"LIMIT (\d+)", sql)[1])]
        return Response(payload={"rows": rows})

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
    data({"request_id": 1000, "cartodb_id": 77, "status": "open"})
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
    assert not any("IN (" in q or "requested_datetime >=" in q for q in up.sql)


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
    assert "subject = 'Graffiti Removal' OR service_name = 'Graffiti Removal'" in both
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
    with pytest.raises(ingest.ClockError, match="look like 'wall'.*--clock auto"):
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
    assert "only 10%" in r.notes[0] and r.not_returned == 9 and len(store.read_all()) == 10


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
            return Response(payload={"rows": [{"month": "2026-03", "n": 400, "photos": 2, "cloudfront": 0}]})
        return Response(payload={"rows": [{"label": "Graffiti Removal", "n": 9, "photos": 3, "newest": "2026-05-21"}]})

    text = ingest.diagnose(Carto(Session(handler=handler)))
    assert "2026-03: 400 requests, 2 with a photo" in text and "'Graffiti Removal': 9 requests" in text


def test_unavailable_is_a_carto_error():
    assert issubclass(CartoUnavailable, CartoError)
