"""NOAA's station file: units, unusable values, and runs that must not damage what is held."""

import gzip

import pandas as pd
import pytest
import requests

from pipeline import config, download, validate, weather

STATION = config.WEATHER_STATION


def noaa(*rows, station=STATION, header=False) -> bytes:
    """(day, element, value[, quality flag]) as NOAA's file has it."""
    lines = [f"{station},{d},{e},{v},,{q[0] if q else ''},W,2400" for d, e, v, *q in rows]
    return ("\n".join([",".join(weather.GHCN)] * header + lines) + "\n").encode()


def day(d, **over):
    v = {"TMAX": 244, "TMIN": 39, "PRCP": 254, "SNOW": 0, "SNWD": 0, "AWND": 36, "WSF5": 143, **over}
    return [(d, e, x) for e, x in v.items() if x is not None]


def test_values_come_back_as_the_station_reported_them():
    df, dropped = weather.parse(noaa(*day("20240301"), *day("20240302", TMAX=-44, TMIN=-155, PRCP=3, SNOW=236, AWND=36, WSF5=None)))
    assert dropped == 0 and list(df.columns) == weather.COLUMNS
    assert df.iloc[0].tolist() == [pd.Timestamp("2024-03-01"), 76, 39, 1.0, 0, 0, 8.1, 32]
    assert df.iloc[1, 1:6].tolist() == [24, 4, 0.01, 9.3, 0] and pd.isna(df.gust_mph[1])


def test_plain_and_gzipped_files_read_the_same():
    rows = day("20240301")
    a, b = weather.parse(noaa(*rows, header=True))[0], weather.parse(gzip.compress(noaa(*rows)))[0]
    pd.testing.assert_frame_equal(a, b)


def test_unusable_values_are_blank_not_wrong():
    df, dropped = weather.parse(noaa(
        ("20131231", "TMAX", 100), ("20240301", "TOBS", 5),  # too early, and an element we do not keep: neither counts
        *day("20240301", PRCP=None, SNOW=None), ("20240301", "PRCP", 9000, "X"), ("20240301", "SNOW", -9999),
        *day("20240302", WSF5=9000), *day("20240303", TMAX=0, TMIN=100)))  # fmt: skip
    assert dropped == 5
    assert df.date.dt.strftime("%m%d").tolist() == ["0301", "0302", "0303"]
    assert df.precip_in.isna().tolist() == [True, False, False] and pd.isna(df.gust_mph[1])
    assert pd.isna(df.high_f[2]) and pd.isna(df.low_f[2])  # a high below the low: neither can be trusted


@pytest.mark.parametrize("raw, message", [(noaa(*day("20240301"), station="USW00014739"), "expected station"), (b"<html>busy</html>\n", "columns")])
def test_the_wrong_file_is_refused(raw, message):
    with pytest.raises(weather.WeatherError, match=message):
        weather.parse(raw)


def many(n, **over):
    return [r for d in pd.date_range("2024-01-01", periods=n) for r in day(f"{d:%Y%m%d}", **over)]


def test_a_run_adds_revises_and_never_loses(tmp_path):
    csv = tmp_path / "weather" / "daily.csv"
    first = weather.run(csv, fetch=lambda url: noaa(*many(60)))
    assert (first.days, first.added, first.revised, first.changed) == (60, 60, 0, True)
    assert not weather.run(csv, fetch=lambda url: noaa(*many(60))).changed
    # One day is revised, one loses its rain, one vanishes, one is new.
    rows = [r for r in many(61) if r[0] != "20240110" and r[:2] != ("20240105", "PRCP")]
    rows = [(d, e, 508) if (d, e) == ("20240103", "PRCP") else (d, e, v) for d, e, v in rows]
    r = weather.run(csv, fetch=lambda url: noaa(*rows))
    held = weather.read(csv).set_index("date")
    assert (r.days, r.added, r.revised, r.newest_day) == (61, 1, 1, "2024-03-01")
    assert held.precip_in[["2024-01-03", "2024-01-05", "2024-01-10"]].tolist() == [2, 1, 1]


def test_an_implausible_file_changes_nothing(tmp_path):
    csv = tmp_path / "daily.csv"
    weather.run(csv, fetch=lambda url: noaa(*many(100)))
    before = csv.read_bytes()
    for raw, message in [(noaa(*many(50)), "covers only"), (noaa(*many(100, TMAX=300)), "not a normal revision"), (noaa(("20130101", "TMAX", 1)), "no days")]:
        with pytest.raises(weather.WeatherError, match=message):
            weather.run(csv, fetch=lambda url, raw=raw: raw)
    assert csv.read_bytes() == before


def test_site_payload_lines_up_with_the_sites_day_zero():
    df, _ = weather.parse(noaa(*day("20140102", TMAX=-44, TMIN=-155, SNOW=236), *day("20140104", WSF5=None)))
    p = weather.site_payload(df)
    assert (p["n"], p["hi"], p["lo"]) == (4, [None, 24, None, 76], [None, 4, None, 39])
    assert (p["rain"], p["snow"], p["gust"]) == ([None, 100, None, 100], [None, 93, None, 0], [None, 32, None, None])


def test_checks():
    good = weather.read()
    newest = pd.Timestamp("2026-12-26T12:00Z")
    assert all(c.ok for c in validate.weather_checks(good, newest))
    found = {c.name: c.ok for c in validate.weather_checks(pd.concat([good[good.date.dt.year != 2020], good.tail(1)]), newest + pd.Timedelta(days=90))}
    assert found == {"weather_one_row_per_day": False, "weather_complete": False, "weather_current": False}


def test_committed_weather_knows_the_blizzard_and_the_seasons():
    df = weather.read().set_index("date")
    assert df.snow_in["2016-01-23"] == 19.4 and df.snow_in.idxmax() == pd.Timestamp("2016-01-23")
    monthly = df.high_f.groupby(df.index.month).mean()
    assert monthly.idxmax() == 7 and monthly.idxmin() == 1


class Answers:
    def __init__(self, *answers):
        self.left = list(answers)

    def get(self, url, **kw):
        a = self.left.pop(0)
        if isinstance(a, Exception):
            raise a
        r = requests.Response()
        r.status_code, r._content = a, b"file"
        return r


def test_download_waits_out_a_busy_host_and_gives_up_on_a_wrong_address():
    naps = []
    assert download.get("https://x", Answers(503, requests.ConnectionError("reset"), 200), sleep=naps.append) == b"file"
    assert naps == [4, 8]
    with pytest.raises(download.DownloadError, match="404"):
        download.get("https://x", Answers(404), sleep=naps.append)
    with pytest.raises(download.DownloadError, match="after 2 attempts"):
        download.get("https://x", Answers(500, 500), attempts=2, sleep=naps.append)
