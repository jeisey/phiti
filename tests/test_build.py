"""Site payload: round trip, determinism, and vision data that is absent, partial or complete."""

import json
import os
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest
from helpers import canonical

from pipeline import build_site, clean, config, dev_fixtures, store, validate

AS_OF = pd.Timestamp("2026-12-23T00:00:00Z")


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def load(root, name):
    return json.loads((root / name.split("?")[0]).read_text(encoding="utf-8"))


@pytest.fixture
def small(tmp_path):
    """Seven requests over two years; 1003 reuses the photo of 1001."""
    df = canonical(
        {"requested_at": "2024-12-31T23:30:00Z", "closed_at": "2025-01-01T23:30:00Z", "address": "Café & 2ND ST"},
        {"requested_at": "2025-01-01T04:30:00Z", "status": "open"},  # still 2024 in Philadelphia
        {"requested_at": "2025-01-01T05:30:00Z", "closed_at": None},
        {"requested_at": "2025-01-02T14:00:00Z", "closed_at": "2025-01-02T15:12:00Z", "media_key": f"{1:032x}"},
        {"requested_at": "2025-01-03T14:00:00Z", "closed_at": None, "days_to_close": 11, "media_key": "s:55be74848de01-369.jpg", "zipcode": ""},
        {"requested_at": "2025-01-03T14:00:00Z", "closed_at": "2025-01-05T14:00:00Z", "lat": None, "lon": None, "media_key": "u:https://example.com/x?a=1"},
        {"requested_at": "2025-01-04T14:00:00Z", "closed_at": "2025-01-05T14:00:00Z", "outcome": ""},
    )
    store.write_all(df, tmp_path / "requests")
    return tmp_path


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    """(folder, manifest) of the committed data, built once because it takes a while. Only read it."""
    out = tmp_path_factory.mktemp("real")
    return out, build_site.build(out, as_of=AS_OF)


def build(root, vision=None, out="site"):
    return build_site.build(root / out, root / "requests", vision or root / "none", as_of=AS_OF, state_path=root / "none.json", takedowns=root / "takedowns.csv")


def assert_round_trip(site, requests_dir):
    """Decode every shard and compare each column with the canonical CSV."""
    m = load(site, "manifest.json")
    assert [e["y"] for e in m["years"]] == sorted(store.partitions(requests_dir)) and sum(e["n"] for e in m["years"]) == m["total"]
    for e in m["years"]:
        want = store.read_partition(requests_dir / f"{e['y']}.csv")
        got = build_site.decode_requests(load(site, e["requests"]), m)
        assert len(got) == len(want)
        for c in ("request_id", "status", "outcome", "zipcode", "neighborhood", "address", "media_key", "photo_group"):
            assert got[c].tolist() == want[c].tolist(), (e["y"], c)
        local = want.requested_at.dt.tz_convert(config.LOCAL_TZ).dt.tz_localize(None).dt.floor("min")
        assert (got.local_minute.to_numpy() == local.to_numpy()).all()
        want["days_to_close"] = build_site.spread_days(want)
        for c, tol in (("days_to_close", 0.0501), ("lat", 0.51e-5), ("lon", 0.51e-5)):
            assert (got[c].isna() == want[c].isna()).all() and (got[c] - want[c]).abs().fillna(0).max() <= tol, (e["y"], c)
        areas = [m["areas"][m["zip_area"][z]] if z >= 0 else "Unknown" for z in load(site, e["requests"])["z"]]
        assert areas == want.area.tolist()


def test_round_trip_small(small):
    m = build(small)
    assert [(e["y"], e["n"]) for e in m["years"]] == [(2024, 2), (2025, 5)]
    assert_round_trip(small / "site", small / "requests")
    y24, y25 = load(small / "site", "requests/2024.json"), load(small / "site", "requests/2025.json")
    assert y24["c"] == [10, -1]
    assert y25["c"] == [-2, 0, 114, 20, 10]  # undated, 72 minutes, 11 whole days (see spread_days), 2 days, 1 day
    assert y25["g"] == [[1, 1001]]
    assert (m["open"], m["closed"], m["closed_undated"], m["photos"]) == (1, 6, 1, 6)


def test_round_trip_of_the_real_data(real):
    assert_round_trip(real[0], config.REQUESTS_DIR)


def test_same_inputs_give_identical_files(small):
    dev = small / "vision"
    fake(small, dev)
    build(small, dev, "a")
    df = store.read_all(small / "requests")
    store.write_all(df.sample(frac=1, random_state=3), small / "requests")  # row order in must not matter
    build(small, dev, "b")
    assert tree(small / "a") == tree(small / "b")
    before = {p: p.stat().st_mtime_ns for p in (small / "a").rglob("*.json")}
    build(small, dev, "a")
    assert {p: p.stat().st_mtime_ns for p in (small / "a").rglob("*.json")} == before  # nothing rewritten


def test_canonical_csv_round_trips(small):
    before = tree(small / "requests")
    store.write_all(store.read_all(small / "requests"), small / "requests")
    assert tree(small / "requests") == before


def test_whole_days_are_spread_the_same_way_everywhere():
    df = canonical({"closed_at": None, "days_to_close": 4}, {"closed_at": None, "days_to_close": 4}, {"closed_at": None})
    assert build_site.median_days(df) == 4.4
    exact = canonical({"closed_at": "2025-01-05T12:00:00-05:00"})
    assert build_site.spread_days(exact).tolist() == exact.days_to_close.tolist()
    assert build_site.median_days(canonical({"status": "open"})) is None


# ----------------------------------------------------------------------------------------- vision


def fake(root, dest, **scan):
    """Hand-made vision data: 1000 and 1001 read, 1002 gone, 1005 failed, the rest not scanned."""
    k = [f"{i:032x}" for i in range(7)]
    rows = {
        2024: [
            {"k": k[0], "st": "ok", "mv": "1", "ph": "0" * 16, "reads": [{"t": "REZO 215-555-0100", "c": 0.9, "b": [0, 0, 1, 1]}], "th": {"tag": 0.9}, "q": 1.0},
            {"k": k[1], "st": "ok", "mv": "1", "ph": "0" * 16, "reads": [{"t": "Rezo", "c": 0.9, "b": [0, 0, 1, 1]}, {"t": "KUPS", "c": 0.9, "b": [0, 0, 1, 1]}], "th": {"tag": 0.2}, "q": 0.42},
        ],
        2025: [{"k": k[2], "st": "gone", "mv": "1"}, {"k": "u:https://example.com/x?a=1", "st": "error", "mv": "1"}],
    }
    for y, r in rows.items():
        store.atomic_write(dest / "scan" / f"{y}.jsonl", "".join(json.dumps(x) + "\n" for x in r).encode())
    box = [0.1, 0.2, 0.3, 0.4]
    store.atomic_write(dest / "writers.json", json.dumps({"v": 1, "generated": "2026-06-01T00:00:00Z", "writers": [
        {"slug": "kups", "name": "KUPS", "variants": [], "hits": [[k[1], 0.6, box]]},
        {"slug": "rezo", "name": "REZO", "variants": [["REZ0", 4]], "hits": [[k[0], 0.92, box], [k[1], 0.8, [0.5, 0.5, 0.5, 0.5004]], [k[2], 0.9, box], [k[4], 0.3, box]]},
        {"slug": "nope", "name": "NOPE", "variants": [], "hits": [[k[0], 0.9, box]]},
    ]}).encode())
    store.atomic_write(dest / "overrides.csv", b"action,name,target,note\nreject,Nope,,\n")
    vec = np.zeros((3, 96), dtype=np.int8)
    vec[0, 0], vec[1, 0], vec[2, 1] = 127, 120, 127
    (dest / "emb").mkdir(parents=True, exist_ok=True)
    np.savez_compressed(dest / "emb" / "2024.npz", keys=np.array([k[0], k[1]]), vecs=vec[:2])
    np.savez_compressed(dest / "emb" / "2025.npz", keys=np.array([k[6], "f" * 32]), vecs=vec[1:])


def test_without_vision_data(small):
    m = build(small)
    assert not any("vision" in e or "similar" in e for e in m["years"])
    assert load(small / "site", "writers.json") == {"v": 1, "writers": []}
    assert m["themes"] == [] and m["coverage"] == {"photos": 6, "scanned": 0, "gone": 0, "readable": 0, "attributed": 0}


def test_partial_vision_data(small):
    fake(small, small / "vision")
    m = build(small, small / "vision")
    site = small / "site"
    v24, v25 = load(site, "vision/2024.json"), load(site, "vision/2025.json")
    assert (v24["s"], v24["q"]) == ("11", "zf")
    assert v24["w"] == [0, 0, 92, 1, 0, 80, 1, 1, 60]
    assert v24["b"] == [100, 200, 300, 400, 500, 500, 500, 500, 100, 200, 300, 400]
    assert v24["k"] == [0, 1] and v24["r"] == [0, "rezo", 1, "rezo kups"]
    # 1003 reuses the photo of 1001, so it shows the same writers; 1005 failed and counts as not scanned.
    assert v25["s"] == "21000" and v25["w"] == [1, 0, 80, 1, 1, 60]
    assert m["coverage"] == {"photos": 6, "scanned": 2, "gone": 1, "readable": 2, "attributed": 2}
    w = load(site, "writers.json")["writers"]
    assert [x["name"] for x in w] == ["REZO", "KUPS"] and [x["rank"] for x in w] == [1, 2]
    assert w[0]["n"] == 2 and w[0]["years"] == [2, 0] and w[0]["with"] == [[1, 1]] and w[0]["top"][0] == [2024, 0]
    assert w[0]["parts"]["ups"] == w[0]["parts"]["spread"] == w[0]["parts"]["run"] == 1 and w[0]["variants"] == ["REZ0"]
    assert 90 < w[0]["score"] <= 100
    s24, s25 = load(site, "similar/2024.json"), load(site, "similar/2025.json")
    assert s24["s"][0] == [0, [2024, 1], [2025, 4]] and s24["n"] == 2
    assert [r[0] for r in s25["s"]] == [1, 4]


@pytest.mark.parametrize("stale_attribution", [True, False])
def test_a_rejected_name_appears_nowhere(small, stale_attribution):
    vision, k = small / "vision", [f"{i:032x}" for i in range(7)]
    fake(small, vision)
    reads = ["NOPE", "N0PE rezo", "N O P E", "no pe kups", "NOPPE", "Sad Boy", "SADBOY", "nn oo pp ee"]
    row = {"k": k[0], "st": "ok", "mv": "1", "ph": "0" * 16, "q": 1.0,
           "reads": [{"t": t, "c": 0.9, "b": [0, 0, 1, 1], "a": [["NOPE", 0.3]]} for t in reads]}
    other = {"k": k[1], "st": "ok", "mv": "1", "ph": "0" * 16, "reads": [], "q": 0.5}
    store.atomic_write(vision / "scan" / "2024.jsonl", (json.dumps(row) + "\n" + json.dumps(other) + "\n").encode())
    w = json.loads((vision / "writers.json").read_text())
    w["writers"][1]["variants"].append(["NOPPE", 1])
    if stale_attribution:  # written before the override, so it still credits the name
        w["writers"][2]["variants"] = [["NOPPE", 2]]
    else:
        del w["writers"][2]
        w["hidden"] = ["NOPE", "NOPPE", "SADBOY"]
    store.atomic_write(vision / "writers.json", json.dumps(w).encode())
    # As Excel would save it.
    store.atomic_write(vision / "overrides.csv", b"\xef\xbb\xbfaction,name,target,note\r\nReject,Nope,,\r\nreject,Sad Boy,,\r\n")
    build(small, vision)
    site = small / "site"
    assert load(site, "vision/2024.json")["r"] == [0, "rezo kups nn oo pp ee"]
    everything = "".join(p.read_text().upper() for p in site.rglob("*.json"))
    for name in ("NOPE", "N0PE", "N O P E", "NOPPE", "SAD BOY", "SADBOY"):
        assert name not in everything, name
    writers = load(site, "writers.json")
    assert "hidden" not in writers and [x["name"] for x in writers["writers"]] == ["REZO", "KUPS"]


def test_files_of_a_vanished_scan_are_removed(small):
    fake(small, small / "vision")
    build(small, small / "vision")
    build(small)
    assert not list((small / "site" / "vision").glob("*")) and not list((small / "site" / "similar").glob("*"))


def test_hashes_in_the_manifest_match_the_files(small):
    import hashlib

    fake(small, small / "vision")
    m = build(small, small / "vision")
    refs = [v for e in m["years"] for v in e.values() if isinstance(v, str)] + list(m["files"].values())
    assert len(refs) == 10
    for r in refs:
        name, h = r.split("?h=")
        assert hashlib.sha256((small / "site" / name).read_bytes()).hexdigest().startswith(h)


def test_without_weather_or_census_figures(small):
    """Both are extras: the site leaves their charts out and everything else still builds."""
    m = build(small)
    assert set(m["files"]) == {"writers", "neighborhoods", "weather", "hood_stats"}
    none = dict(weather_csv=small / "none.csv", hood_stats=small / "none.csv")
    bare = build_site.build(out=small / "bare", requests_dir=small / "requests", vision_dir=small / "novision", as_of=AS_OF, state_path=small / "none.json", **none)
    assert set(bare["files"]) == {"writers", "neighborhoods"}
    assert not (small / "bare" / "weather.json").exists() and not any(c["name"].startswith(("weather", "census")) for c in bare["quality"]["checks"])


def test_fixture_generator_refuses_the_repository(capsys):
    for bad in (config.ROOT, config.SITE_DIR, config.VISION_DIR / "x"):
        assert dev_fixtures.main([str(bad)]) == 2
    assert "refusing" in capsys.readouterr().err


# ------------------------------------------------------------------------------------- validation


def checks(df, as_of=AS_OF):
    return {c.name: c for c in validate.run_checks(df, as_of=as_of)}


def test_checks_catch_the_old_defects():
    good = canonical({}, {"status": "open"})
    ok = checks(good)
    bad = good.copy()
    bad.loc[0, "zipcode"], bad.loc[0, "days_to_close"], bad.loc[1, "days_to_close"], bad.loc[0, "media_key"] = "1914", 800.0, 5.0, "u:https://a b"
    bad["request_id"] = 1000
    got = checks(bad)
    for name in ("zip_five_digits", "days_to_close_not_imputed", "open_has_no_close_date", "media_key_valid", "request_id_unique"):
        assert ok[name].ok and not got[name].ok and got[name].severity == validate.ERROR, name


def test_shifted_clock_is_caught():
    rng = np.random.default_rng(1)
    p = clean.HOURLY_REQUESTS / clean.HOURLY_REQUESTS.sum()
    n = 1200
    local = pd.Timestamp("2024-01-08") + pd.to_timedelta(rng.integers(0, 60, n), "D") + pd.to_timedelta(rng.choice(24, n, p=p), "h")
    true = pd.Series(local).dt.tz_localize(config.LOCAL_TZ).dt.tz_convert("UTC")
    df = canonical(*[{"requested_at": t, "status": "open"} for t in true])
    assert checks(df)["clock_consistent"].ok
    df["requested_at"] -= pd.Timedelta(hours=5)
    c = checks(df)["clock_consistent"]
    assert not c.ok and c.severity == validate.WARN and "2024Q1" in c.detail  # due dates still fine: one witness against the other
    df["expected_at"] -= pd.Timedelta(hours=5)
    c = checks(df)["clock_consistent"]
    assert not c.ok and c.severity == validate.ERROR and "2024Q1" in c.detail
    df["requested_at"] += pd.Timedelta(hours=5)  # only the due dates are odd: no reason for alarm
    assert checks(df)["clock_consistent"].ok


def test_an_evening_of_reports_is_not_a_shifted_clock():
    """300 requests filed between 9 and 11 pm used to stop validation, as would have happened in January 2018."""
    df = canonical(*[{"requested_at": pd.Timestamp("2018-01-20T02:00Z") + pd.Timedelta(minutes=i % 120), "status": "open"} for i in range(300)])
    scores = clean.clock_scores(df.requested_at.dt.tz_localize(None))
    assert max(scores, key=scores.get) != "utc" and checks(df)["clock_consistent"].ok


def test_bulk_close_at_night_is_no_reason_to_stop():
    day = [{"requested_at": "2024-01-02T14:00:00Z", "closed_at": pd.Timestamp("2024-01-03T15:00Z") + pd.Timedelta(days=i % 60, hours=i % 5)} for i in range(200)]
    night = [{"requested_at": "2023-01-02T14:00:00Z", "closed_at": pd.Timestamp("2024-05-02T06:30Z") + pd.Timedelta(seconds=i)} for i in range(500)]
    assert checks(canonical(*day, *night))["closes_in_working_hours"].ok
    c = checks(canonical(*[{**r, "closed_at": r["closed_at"] - pd.Timedelta(hours=5)} for r in day]))["closes_in_working_hours"]
    assert not c.ok and c.severity == validate.WARN


def test_freshness_is_an_error_that_can_be_deferred():
    df = canonical({"requested_at": "2026-05-21T21:07:23Z", "closed_at": None})
    fresh, stale = (list(checks(df, pd.Timestamp(t)).values()) for t in ("2026-05-30T00:00Z", "2026-12-23T00:00Z"))
    names = lambda c, **k: {x.name for x in validate.failures(c, **k)}  # noqa: E731
    assert "freshness" not in names(fresh) and "freshness" in names(stale) and "freshness" not in names(stale, allow_stale=True)
    # The text does not depend on the day it is read, so rebuilds stay identical.
    later = checks(df, pd.Timestamp("2027-02-01T00:00Z"))["freshness"].detail
    assert later == next(c.detail for c in stale if c.name == "freshness") and "2026-05-21" in later


def test_freshness_warns_first_and_fails_later():
    df = canonical({"requested_at": "2026-05-21T21:07:23Z", "closed_at": None})
    on = lambda t: checks(df, pd.Timestamp(t))["freshness"]  # noqa: E731
    assert on("2026-06-01T00:00Z").ok
    assert not on("2026-06-10T00:00Z").ok and on("2026-06-10T00:00Z").severity == validate.WARN
    assert not on("2026-07-10T00:00Z").ok and on("2026-07-10T00:00Z").severity == validate.ERROR


def test_committed_data_passes_every_error_check():
    found = validate.run_checks(store.read_all())
    assert validate.failures(found, allow_stale=True) == []


def test_the_headline_median_is_the_one_the_browser_computes(real):
    out, m = real
    c = pd.concat([pd.Series(load(out, e["requests"])["c"]) for e in m["years"]])
    assert m["median_days"] == pytest.approx(c[c >= 0].median() / 10, abs=0.051)


def test_a_trial_folder_keeps_every_path_away_from_the_real_data(tmp_path):
    code = "from pipeline import config as c; from pipeline.vision import store as v; print(*[c.REQUESTS_DIR, c.VISION_DIR, c.SITE_DIR, c.STATE_JSON, v.REQUESTS, v.VISION], sep='\\n')"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=config.ROOT,
                         env={**os.environ, "PHITI_DATA_DIR": str(tmp_path)}).stdout.split()  # fmt: skip
    assert len(out) == 6 and all(p.startswith(str(tmp_path)) for p in out)


def test_a_takedown_removes_the_photo_wherever_it_was_used(small):
    before = build(small)
    (small / "takedowns.csv").write_text("request_id,note\n1003,someone can be recognized\n,\n", encoding="utf-8")
    after = build(small, out="less")
    ids = [i for e in after["years"] for i in build_site.decode_requests(load(small / "less", e["requests"]), after).request_id]
    assert before["total"] == 7 and ids == [1000, 1002, 1004, 1005, 1006]  # 1001 sent the same photo as 1003
    assert clean.pack_media(f"{1:032x}") not in "".join(p.read_text(encoding="utf-8") for p in (small / "less").rglob("*.json"))
    (small / "takedowns.csv").write_text("request_id,note\n999,typo\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no such request: 999"):
        build(small, out="less")


def test_the_committed_takedowns_name_real_requests():
    df = store.read_all()
    assert len(build_site.without_takedowns(df, config.TAKEDOWNS_CSV)) <= len(df)
