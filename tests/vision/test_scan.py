"""Scanning: hostile photos, crashes, resuming, sharding, downloads."""

import asyncio
import io
import json
import os
import signal
import time

import numpy as np
import pytest
from PIL import Image

from pipeline.vision import SCAN_VERSION, scan
from pipeline.vision.imaging import BadImage, decode, dhash, hamming
from pipeline.vision.merge import SuspiciousScan, merge
from pipeline.vision.store import better, load_scan, media_url, photo_index, read_jsonl, write_scan


def picture(w=320, h=240, fmt="JPEG", exif=None, seed=0):
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, (12, 16, 3), np.uint8)
    im = Image.fromarray(small).resize((w, h), Image.BICUBIC)
    buf = io.BytesIO()
    kw = {}
    if exif:
        e = Image.Exif()
        e[0x0112] = exif
        kw["exif"] = e
    im.save(buf, fmt, **kw)
    return buf.getvalue()


# ------------------------------------------------------------------ photos are untrusted


@pytest.mark.parametrize(
    "data, code",
    [
        (b"", "empty"), (b"<!DOCTYPE html><html>nope</html>", "html"), (b"\n <?xml version='1.0'?><Error/>", "html"),
        (b"\xff\xd8\xff" + os.urandom(500), "decode"), (os.urandom(4000), "decode"), (picture()[:300], "decode"),
        (picture(8, 8, "PNG"), "too-small"),
    ],
)  # fmt: skip
def test_bad_photos_have_a_reason(data, code):
    with pytest.raises(BadImage) as e:
        decode(data)
    assert e.value.code in (code, "truncated")


def test_decompression_bomb_is_refused_before_decoding():
    im = Image.new("1", (20_000, 20_000))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    t = time.perf_counter()
    with pytest.raises(BadImage) as e:
        decode(buf.getvalue())
    assert e.value.code == "too-many-pixels" and time.perf_counter() - t < 0.5


def test_photo_cut_off_late_is_used_and_early_is_not():
    data = picture(1200, 900)
    img, w, h = decode(data[: int(len(data) * 0.8)])
    assert (w, h) == (1200, 900) and img.shape[2] == 3
    with pytest.raises(BadImage):
        decode(data[: int(len(data) * 0.2)])


def test_exif_rotation_gives_upright_pixels_and_size():
    im = Image.new("RGB", (400, 200), "black")
    im.paste("red", (0, 0, 100, 200))  # left quarter red as stored
    e = Image.Exif()
    e[0x0112] = 6  # shown rotated 90 degrees clockwise: the left edge becomes the top
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=e)
    img, w, h = decode(buf.getvalue())
    assert (w, h) == (200, 400) and img.shape[:2] == (400, 200)
    assert img[20, 100, 2] > 200 and img[380, 100, 2] < 60


@pytest.mark.parametrize("fmt", ["PNG", "WEBP", "GIF", "BMP"])
def test_other_formats(fmt):
    assert decode(picture(fmt=fmt))[0].shape == (240, 320, 3)


def test_animation_uses_the_first_frame():
    a, b = Image.new("RGB", (64, 64), "white"), Image.new("RGB", (64, 64), "black")
    buf = io.BytesIO()
    a.save(buf, "GIF", save_all=True, append_images=[b])
    assert decode(buf.getvalue())[0].mean() > 250


def test_large_photos_are_shrunk_and_dhash_is_stable():
    big, small = decode(picture(3000, 2000))[0], decode(picture(900, 600))[0]
    assert max(big.shape) == 960
    assert hamming(dhash(big), dhash(small)) <= 4 and hamming(dhash(big), dhash(decode(picture(seed=5))[0])) > 10


# ------------------------------------------------------------------ URLs


def test_media_urls():
    assert media_url("0" * 32) == "https://d17aqltn7cihbm.cloudfront.net/uploads/large_" + "0" * 32
    assert media_url("s:Z8om-369.jpg").endswith("/27412/requests/Z8om-369.jpg")
    assert media_url("s:../../x y.jpg") == "https://d21tc4b3k3r3vo.cloudfront.net/uploads/27412/requests/..%2F..%2Fx%20y.jpg"
    assert media_url("u:https://philly311.file.force.com/servlet/x")
    for bad in ("u:http://d17aqltn7cihbm.cloudfront.net/x", "u:https://evil.test/x", "u:https://169.254.169.254/latest", "u:https://a@d17aqltn7cihbm.cloudfront.net/x", "u:file:///etc/passwd", "zz", "u:https://[bad", ""):
        assert media_url(bad) is None, bad


# ------------------------------------------------------------------ choosing and sharding


def test_every_key_is_in_exactly_one_shard():
    keys = [f"{i:032x}" for i in range(5000)] + [f"s:file-{i}.jpg" for i in range(500)]
    n = 20
    parts = [{k for k in keys if scan.shard_of(k, n) == i} for i in range(1, n + 1)]
    assert sum(map(len, parts)) == len(keys) and set().union(*parts) == set(keys)
    assert min(map(len, parts)) > 0.7 * len(keys) / n


def test_what_needs_scanning():
    ok = {"k": "a", "st": "ok", "mv": SCAN_VERSION, "reads": []}
    need = scan.needs_scan
    assert need(None, True) and need({**ok, "mv": "0"}, True)
    assert need(ok, True) and not need(ok, False)  # themes missing, and a model is now available
    assert not need({**ok, "th": {}}, True) and need({**ok, "th": {}}, True, "all")
    err = {"k": "a", "st": "error", "mv": SCAN_VERSION}
    assert need(err, True) and not need({**err, "tr": scan.MAX_TRIES}, True) and need({**err, "tr": 99}, True, "errors")
    gone = {"k": "a", "st": "gone", "mv": SCAN_VERSION}
    assert not need(gone, True) and need(gone, True, "gone")


def test_selection(city):
    owner = city(400)
    kw = dict(have_clip=False)
    newest = scan.select(owner, {}, limit=10, **kw)
    assert [owner[k].at for k in newest] == sorted((r.at for r in owner.values()), reverse=True)[:10]
    strat = scan.select(owner, {}, sample="stratified", limit=8, **kw)
    assert len({owner[k].year for k in strat}) == len({r.year for r in owner.values()})
    assert strat == scan.select(dict(reversed(owner.items())), {}, sample="stratified", limit=8, **kw)
    assert {owner[k].year for k in scan.select(owner, {}, years={2021}, **kw)} == {2021}
    assert scan.parse_years("2019, 2021-2023") == {2019, 2021, 2022, 2023} and scan.parse_years("") is None


# ------------------------------------------------------------------ running a shard


def echo_factory(*_):
    """Stands in for the real analyser: some payloads crash or hang the process."""

    def fn(batch):
        out = []
        for k, data in batch:
            if data == b"segfault":
                os.kill(os.getpid(), signal.SIGKILL)
            if data == b"hang":
                time.sleep(60)
            out.append({"k": k, "st": "ok", "mv": SCAN_VERSION, "reads": [], "ph": "0" * 16})
        return out

    return fn


class FakeFetcher:
    def __init__(self, data):
        self.data = data

    async def get(self, key):
        await asyncio.sleep(0)
        return self.data[key]

    async def relay(self, key):
        await asyncio.sleep(0)
        return self.data.get(("relay", key), ("refused", "relay-404"))


def go(keys, out, data, workers=2, prev=None, **kw):
    ws = [scan.Worker(echo_factory, (), per_photo_timeout=1.5) for _ in range(workers)]
    return asyncio.run(scan.run(list(keys), out, ws, prev=prev or {}, fetcher=FakeFetcher(data), log=lambda s: None, **kw))


def test_one_bad_photo_does_not_stop_a_shard(tmp_path):
    keys = [f"{i:032x}" for i in range(24)]
    data = {k: ("ok", b"x") for k in keys}
    data[keys[3]] = ("ok", b"segfault")
    data[keys[9]] = ("ok", b"hang")
    data[keys[12]] = ("gone", "http-404")
    data[keys[15]] = ("error", "timeout")
    counts = go(keys, tmp_path / "s.jsonl", data)
    rows = {r["k"]: r for r in read_jsonl(tmp_path / "s.jsonl")}
    assert set(rows) == set(keys) and dict(counts) == {"ok": 20, "error": 3, "gone": 1}
    assert rows[keys[3]]["er"] == rows[keys[9]]["er"] == "worker-crash" and rows[keys[15]]["tr"] == 1


def test_repeated_errors_are_counted(tmp_path):
    k = "0" * 32
    prev = {k: {"k": k, "st": "error", "mv": SCAN_VERSION, "tr": 2}}
    go([k], tmp_path / "s.jsonl", {k: ("error", "timeout")}, prev=prev)
    assert next(read_jsonl(tmp_path / "s.jsonl"))["tr"] == 3


def test_killed_job_resumes_without_loss_or_repeats(tmp_path):
    out = tmp_path / "s.jsonl"
    keys = [f"{i:032x}" for i in range(20)]
    data = {k: ("ok", b"x") for k in keys}
    go(keys[:8], out, data)
    with open(out, "a") as fh:
        fh.write('{"k":"' + keys[8] + '","st":"ok","mv')  # killed in the middle of a line
    here = {r["k"]: r for r in read_jsonl(out)}
    assert len(here) == 8
    go([k for k in keys if scan.needs_scan(here.get(k), False)], out, data)
    got = [json.loads(ln)["k"] for ln in out.read_text().splitlines()]
    assert sorted(got) == keys


def test_outage_stops_the_shard(tmp_path):
    keys = [f"{i:032x}" for i in range(500)]
    with pytest.raises(scan.TooManyFailures):
        go(keys, tmp_path / "s.jsonl", {k: ("error", "net") for k in keys}, give_up_after=50)
    assert sum(1 for _ in read_jsonl(tmp_path / "s.jsonl")) < 80


NEW, OLD = "https://d290exp2w7b7sm.cloudfront.net/images/", "https://d17aqltn7cihbm.cloudfront.net/uploads/large_"


def test_a_host_that_refuses_us_is_left_for_later(tmp_path):
    """As on GitHub in December 2026: the newest 200 photos are refused, the older ones behind them are not."""
    new, old = [f"u:{NEW}{i}.jpg" for i in range(200)], [f"{i:032x}" for i in range(20)]
    asked, refused = [], {}

    class Spy(dict):
        def __getitem__(self, k):
            asked.append(k)
            return super().__getitem__(k)

    data = Spy({**{k: ("refused", "http-403") for k in new}, **{k: ("ok", b"x") for k in old}})
    prev = {k: {"k": k, "st": "error", "mv": scan.SCAN_VERSION, "er": "http-403", "tr": 1} for k in new}
    counts = go(new + old, tmp_path / "s.jsonl", data, prev=prev, refused=refused, give_up_after=50)
    assert counts == {"ok": 20}  # no failure, and nothing written that would use up a try
    assert {r["k"] for r in read_jsonl(tmp_path / "s.jsonl")} == set(old)
    assert {h: sorted(ks) for h, ks in refused.items()} == {"d290exp2w7b7sm.cloudfront.net": sorted(new)}
    assert len([k for k in asked if k in prev]) < 20  # it stops knocking


def test_refused_photos_go_through_the_relay(tmp_path):
    ks = [f"u:{NEW}{i}.jpg" for i in range(40)]
    refused = {}
    data = {k: ("refused", "http-403") for k in ks} | {("relay", k): ("ok", b"x") for k in ks[::2]}
    counts = go(ks, tmp_path / "s.jsonl", data, refused=refused)
    assert counts == {"ok": 20} and {r["k"] for r in read_jsonl(tmp_path / "s.jsonl")} == set(ks[::2])
    assert sorted(refused["d290exp2w7b7sm.cloudfront.net"]) == sorted(ks[1::2])


def test_a_single_refused_photo_counts_as_a_try(tmp_path):
    ks = [f"{i:032x}" for i in range(12)]
    refused = {}
    data = {k: ("ok", b"x") for k in ks} | {ks[5]: ("refused", "http-403")}
    counts = go(ks, tmp_path / "s.jsonl", data, refused=refused)
    assert counts == {"ok": 11, "error": 1} and not refused


def test_time_limit_stops_cleanly(tmp_path):
    keys = [f"{i:032x}" for i in range(50)]
    counts = go(keys, tmp_path / "s.jsonl", {k: ("ok", b"x") for k in keys}, max_minutes=1e-9)
    assert sum(counts.values()) == 0


# ------------------------------------------------------------------ downloads, against a local server


@pytest.fixture
def server(monkeypatch):
    aiohttp = pytest.importorskip("aiohttp")
    from aiohttp import web

    seen = {}

    async def handle(req):
        k = req.path.strip("/")
        if k == "relay":  # like wsrv.nl: fetches the address it is given, and answers 404 for any trouble
            k = req.query["url"].rsplit("/", 1)[1]
            return web.Response(body={"ok": b"JPEG", "huge": b"x" * 200_000}[k]) if k in ("ok", "huge") else web.Response(status=404, text="{}")
        seen[k] = seen.get(k, 0) + 1
        if k == "ok":
            return web.Response(body=b"JPEG")
        if k == "flaky":
            return web.Response(body=b"JPEG") if seen[k] >= 3 else web.Response(status=503, headers={"Retry-After": "0"})
        if k == "s3-missing":
            return web.Response(status=403, text="<Error><Code>AccessDenied</Code></Error>")
        if k == "huge":
            return web.Response(body=b"x" * 200_000)
        return web.Response(status={"missing": 404, "blocked": 403, "broken": 500, "moved": 302}[k])

    async def fetch(*keys, cache=None):
        app = web.Application()
        app.router.add_get("/{k}", handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        monkeypatch.setattr(scan, "media_url", lambda k: f"http://127.0.0.1:{port}/{k}")
        async with aiohttp.ClientSession() as s:
            f = scan.Fetcher(s, cache, backoff=0.001)
            res = {k: await f.get(k) for k in keys}
            monkeypatch.setattr(scan, "RELAY", f"http://127.0.0.1:{port}/relay?url=")
            res |= {("relay", k): await f.relay(k) for k in keys}
        await runner.cleanup()
        return res, dict(seen)

    return lambda *k, **kw: asyncio.run(fetch(*k, **kw))


def test_downloads(server, tmp_path, monkeypatch):
    monkeypatch.setattr("pipeline.vision.imaging.MAX_BYTES", 100_000)
    res, seen = server("ok", "flaky", "missing", "s3-missing", "blocked", "broken", "moved", "huge", cache=tmp_path)
    assert res["ok"] == res["flaky"] == ("ok", b"JPEG")
    assert res["missing"][0] == res["s3-missing"][0] == "gone"
    assert [res[k][0] for k in ("broken", "moved", "huge")] == ["error"] * 3
    assert res["blocked"] == ("refused", "http-403")
    assert res["relay", "ok"] == ("ok", b"JPEG")
    assert {res["relay", k][0] for k in ("missing", "blocked", "broken", "huge")} == {"refused"}  # never "gone"
    assert seen["flaky"] == 3 and seen["broken"] == 4 and seen["blocked"] == seen["missing"] == 1
    res, seen2 = server("ok", cache=tmp_path)
    assert res["ok"] == ("ok", b"JPEG") and seen2["ok"] == 1  # second time from the disk cache


# ------------------------------------------------------------------ merging shards


def test_merge_is_repeatable_and_never_loses_good_rows(tmp_path, city):
    owner = city(200)
    keys = sorted(owner)
    ok = {k: {"k": k, "st": "ok", "mv": "1", "reads": [], "th": {"tag": 0.5}, "q": 0.3} for k in keys}
    a, b = tmp_path / "shard-001-of-002.jsonl", tmp_path / "shard-002-of-002.jsonl"
    a.write_text("".join(json.dumps(ok[k]) + "\n" for k in keys[:150]))
    b.write_text("".join(json.dumps({"k": k, "st": "error", "mv": "1", "er": "timeout", "tr": 1}) + "\n" for k in keys[100:200]) + '{"k":"torn')
    v = tmp_path / "vision"
    merge([a, b], v, owner)
    first = {p.name: p.read_bytes() for p in (v / "scan").iterdir()}
    rows = load_scan(v / "scan")
    assert sum(r["st"] == "ok" for r in rows.values()) == 150 and len(rows) == 200
    merge([b, a], v, owner)
    assert first == {p.name: p.read_bytes() for p in (v / "scan").iterdir()}
    for p in (v / "scan").glob("*.jsonl"):
        ks = [r["k"] for r in read_jsonl(p)]
        assert ks == sorted(ks) and all(owner[k].year == int(p.stem) for k in ks)


def test_a_term_blocked_later_leaves_the_rows_already_saved(tmp_path, city, blocked):
    owner = city(2)
    a, b = sorted(owner)
    row = lambda k, t: {"k": k, "st": "ok", "mv": "1", "reads": [{"t": t, "c": 0.9, "b": [0, 0, 1, 1], "a": [["BLORGEN", 0.3], ["REZO", 0.2]]}]}  # noqa: E731
    v = tmp_path / "vision"
    write_scan({a: row(a, "BLORGEN WAS HERE")}, owner, v / "scan")
    shard = tmp_path / "shard-001-of-001.jsonl"
    shard.write_text(json.dumps(row(b, "REZO")) + "\n")
    merge([shard], v, owner)
    rows = load_scan(v / "scan")
    assert rows[a]["reads"][0]["t"] == "[] WAS HERE" and rows[b]["reads"][0]["t"] == "REZO"
    assert all(r["reads"][0]["a"] == [["REZO", 0.2]] for r in rows.values())


def test_mass_disappearance_is_not_believed(tmp_path, city):
    owner = city(300)
    f = tmp_path / "shard-001-of-001.jsonl"
    f.write_text("".join(json.dumps({"k": k, "st": "gone", "mv": "1", "er": "http-404"}) + "\n" for k in owner))
    with pytest.raises(SuspiciousScan):
        merge([f], tmp_path / "v", owner)
    assert merge([f], tmp_path / "v", owner, force=True)["gone"] == 300


def test_better():
    ok, themed, err = {"st": "ok", "mv": "1"}, {"st": "ok", "mv": "1", "th": {}}, {"st": "error", "mv": "1"}
    assert better(ok, None) and better(themed, ok) and not better(ok, themed) and not better(err, ok) and better(ok, err)


def test_photo_owner_is_the_first_request(city):
    a, b = city(2).values()
    b.key, b.group, b.at = a.key, a.id, "2019-01-01T00:00:00-05:00"
    assert photo_index([b, a])[a.key].id == a.id
