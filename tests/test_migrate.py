"""The one-off migration: on made-up rows always, and on the real history when the clone has it."""

import subprocess

import pandas as pd
import pytest
from helpers import legacy, legacy_frame

from pipeline import clean, config, migrate_legacy, store


def by_id(df):
    return df.set_index("request_id")


def test_migration_repairs_and_accounts_for_every_row():
    key = [clean.media_url(f"{i:032x}") for i in range(20)]
    old = legacy_frame(
        legacy(service_request_id="1", zipcode="1914", media_url=key[1]),  # truncated, original known
        legacy(service_request_id="2", closed_datetime="", time_to_close="2500", media_url=key[2]),  # close date destroyed
        legacy(service_request_id="3", status="Open", status_notes="Issue Resolved", media_url=key[3]),  # close date of another request
        legacy(service_request_id="4", status_notes="Not Resolved", media_url=key[4]),
        legacy(service_request_id="5", status="Open", closed_datetime="", requested_datetime="2024-08-16 09:42:40+00:00",
               updated_datetime="2024-08-17T10:13:34Z", expected_datetime="2024-08-26T20:00:00Z", media_url=key[5]),
        legacy(service_request_id="5", requested_datetime="2024-08-16 13:42:40+00:00", closed_datetime="2024-08-21 14:55:03+00:00",
               updated_datetime="2024-08-21T14:55:19Z", expected_datetime="2024-08-27T00:00:00Z", cartodb_id="9", media_url=key[5]),
        legacy(service_request_id="6", lat="", lon="", media_url=key[4]),
    )
    first = pd.concat([
        old.iloc[[0]].assign(zipcode="19140"),
        old.iloc[[1]].assign(closed_datetime="53:19.0", time_to_close="11"),
        legacy_frame(legacy(service_request_id="7", zipcode="", closed_datetime="10/3/2019 10:00", media_url=key[7])),
    ], ignore_index=True)
    resets = legacy_frame(
        legacy(service_request_id="8", media_url=key[8]), legacy(service_request_id="9", media_url=""), legacy(service_request_id="1"))
    df, report = migrate_legacy.migrate(old, first, resets)
    r = by_id(df)

    assert sorted(r.index) == [1, 2, 3, 4, 5, 6, 7, 8]
    assert report["duplicate_requests_removed"] == 1 and report["recovered_blank_zip"] == 1 and report["recovered_reset"] == 1
    assert (r.zipcode[1], r.area[1]) == ("19140", "North Philly")
    assert pd.isna(r.closed_at[2]) and r.days_to_close[2] == 11  # not 2500, which is the distance to export day
    assert r.status[3] == "open" and pd.isna(r.closed_at[3]) and pd.isna(r.days_to_close[3]) and r.outcome[3] == ""
    assert r.outcome[4] == ""
    assert r.status[5] == "closed" and r.requested_at[5] == pd.Timestamp("2024-08-16T13:42:40Z") and r.days_to_close[5] == 5.05
    assert pd.isna(r.lat[6]) and r.neighborhood[6] == "" and r.photo_group[6] == 4
    assert r.requested_at[4] == pd.Timestamp("2019-10-01T14:00:00Z")


# ---------------------------------------------------------------------------- against real history


def _have_history() -> bool:
    return all(
        subprocess.run(["git", "-C", str(config.ROOT), "cat-file", "-e", f"{rev}:graffiti.csv"], capture_output=True).returncode == 0
        for rev in migrate_legacy.SOURCES.values()
    )


@pytest.fixture(scope="module")
def real():
    if not _have_history():
        pytest.skip("needs the full git history")
    raw = {k: migrate_legacy.load_source(k) for k in migrate_legacy.SOURCES}
    df, report = migrate_legacy.migrate(**raw)
    return raw, df, report


def test_real_rows_reconcile(real):
    raw, df, rep = real
    ids = set(df.request_id)
    assert len(raw["legacy"]) == 99_795 and set(raw["legacy"].service_request_id.astype(int)) <= ids
    assert rep["duplicate_requests_removed"] == 12 and rep["recovered_blank_zip"] == 1_445 and rep["recovered_reset"] == 208
    assert len(df) == 99_795 - 12 + 1_445 + 208 == 101_436
    assert rep["media_urls_repaired"] == 4 and not df.media_key.str.contains(r"\s").any()
    assert rep["zips_truncated"] == 3_977 and rep["zips_unresolved"] <= 1
    assert (df.photo_group != df.request_id).sum() == rep["photo_reuse_rows"] > 2_368


def test_real_zip_repair_agrees_with_the_original_export(real):
    """Hide the truth for every tenth address and see what geography alone makes of the stumps."""
    from pipeline import geo

    o = raw = real[0]["original"].copy()
    o["lat"], o["lon"] = clean.clean_coords(raw.lat, raw.lon)
    o = o[clean.is_full_zip(o.zipcode) & o.lat.notna()]
    hidden = o.address.map(lambda a: sum(a.encode()) % 10 == 0)
    test = o[hidden & o.zipcode.str.endswith("0")]
    known = set(migrate_legacy.load_zip_area())
    voter = geo.ZipVoter(o.lat[~hidden], o.lon[~hidden], o.zipcode[~hidden])
    got = geo.repair_zips(test.zipcode.str.rstrip("0"), test.lat, test.lon, voter, known)
    assert len(test) > 200 and (got == test.zipcode).mean() > 0.98


def test_real_durations_are_measured_to_the_close_and_not_to_export_day(real):
    o = real[0]["original"]
    o = o[o.status == "Closed"]
    req = clean.parse_printed(o.requested_datetime)
    lost = o.closed_datetime.str.fullmatch(r"\d+:\d+\.\d").astype(bool)
    days = o.time_to_close.astype(int)
    closed = clean.parse_printed(o.closed_datetime[~lost])
    assert ((closed - req[~lost]).dt.days == days[~lost]).mean() > 0.999
    to_export = (pd.Timestamp("2023-08-25") - req[lost]).dt.days
    assert ((to_export - days[lost]).abs() <= 1).mean() < 0.01
    # The city's own last-update stamp, where it still shows the minute the close date lost.
    upd = clean.parse_printed(o.updated_datetime[lost])
    minute = o.closed_datetime[lost].str.split(":").str[0].astype(int)
    same = (upd.dt.minute == minute) & ~upd.dt.date.astype(str).isin(["2022-03-12", "2022-03-17", "2023-02-15"])
    gap = (upd - req[lost]).dt.total_seconds()[same] / 86400
    assert same.sum() > 4_000 and gap.between(days[lost][same] - 0.25, days[lost][same] + 1).mean() > 0.98


def test_real_clock_conversion_puts_ids_and_times_back_in_step(real):
    raw, _, _ = real
    t = migrate_legacy.transform(raw["legacy"])
    x = pd.DataFrame({"id": t.request_id, "at": t.requested_at, "printed": clean.parse_printed(raw["legacy"].requested_datetime)})
    x = x[x.id > 16_000_000].sort_values("id", kind="stable")
    late = lambda s: int(((s.cummax() - s) > pd.Timedelta(hours=1)).sum())  # noqa: E731
    assert late(x.printed) > 0 and late(x["at"]) == 0


def test_real_closes_of_the_wall_clock_year_were_already_utc(real):
    o = real[0]["legacy"]
    t = migrate_legacy.transform(o)
    closed, requested = clean.parse_printed(o.closed_datetime), clean.parse_printed(o.requested_datetime)
    job = o.updated_datetime.str.contains("T") & (o.status == "Closed") & closed.notna()
    wall = job & (t.clock == "wall")
    gap = (closed - requested).dt.total_seconds() / 3600
    assert wall.sum() == 2_522 and gap[wall].min() >= 4 and (gap[~wall & closed.notna() & (o.status == "Closed")] < 3.9).mean() > 0.02
    assert (t.closed_at[wall] >= t.requested_at[wall]).all()
    # The detector used on live data comes to the same verdict on its own, and to no other anywhere else.
    found = clean.close_clock(closed[job], t.updated_at[job], t.clock[job])
    big = closed[wall].dt.to_period("Q").map(closed[wall].dt.to_period("Q").value_counts()) >= 50
    assert set(found[wall[job]][big]) == {"utc"} and (found[~wall[job]] == t.clock[job][~wall[job]]).all()


def test_committed_partitions_still_hold_every_migrated_request(real):
    assert set(real[1].request_id) <= set(store.read_all().request_id)
