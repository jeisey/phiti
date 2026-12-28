"""Stage 1: photos -> shard files. Resumable, sharded, and safe against bad photos.

    python -m pipeline.vision.scan --limit 500 --sample stratified      # a trial run on this machine
    python -m pipeline.vision.scan --shard 3/20 --max-minutes 330       # one job of a matrix
    python -m pipeline.vision.scan --plan --shards 20                   # what is left to do, as JSON

A shard file holds contract rows (section 2) plus `e`, the raw image embedding as base64 float16,
which `merge` projects and strips. Every finished batch is flushed, so a killed job loses at most a
few photos and re-running the same command continues where it stopped.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import multiprocessing as mp
import os
import random
import signal
import ssl
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import quote, urlsplit

import numpy as np

from . import SCAN_VERSION
from .store import ROOT, VISION, Request, dumps, load_requests, load_scan, media_url, photo_index, read_jsonl

UA = "graffiti-photo-scanner/1.0"
MAX_TRIES = 15  # scheduled runs give up on a photo that keeps failing after this many scans (five weeks)
MAX_REFUSALS = 5  # stop asking a photo host for the rest of the run once it has refused this many in a row
RELAY = "https://wsrv.nl/?output=jpg&q=100&url="  # public image cache, asked when a host refuses this machine
WORK_DIR = ROOT / ".scan"

# ------------------------------------------------------------------ what to scan


def shard_of(key: str, n: int) -> int:
    """Stable 1-based shard for a key. Independent of the list, so every key lands in exactly one."""
    return int.from_bytes(hashlib.blake2b(key.encode(), digest_size=8).digest(), "big") % n + 1


def parse_shard(text: str) -> tuple[int, int]:
    i, n = (int(v) for v in text.split("/"))
    if not 1 <= i <= n:
        raise argparse.ArgumentTypeError("--shard is i/n with 1 <= i <= n")
    return i, n


def parse_years(text: str | None) -> set[int] | None:
    """'2019,2021-2023' -> {2019, 2021, 2022, 2023}; blank -> None (all years)."""
    if not text or not text.strip():
        return None
    out: set[int] = set()
    for part in text.replace(" ", "").split(","):
        a, _, b = part.partition("-")
        out |= set(range(int(a), int(b or a) + 1))
    return out


def needs_scan(row: dict | None, have_clip: bool, rescan: str = "none") -> bool:
    if row is None or row.get("mv") != SCAN_VERSION or rescan == "all":
        return True
    if row["st"] == "error":
        return rescan == "errors" or row.get("tr", 1) < MAX_TRIES
    if row["st"] == "gone":
        return rescan == "gone"
    return have_clip and "th" not in row


def ordered(keys: Iterable[str], owner: dict[str, Request], sample: str) -> list[str]:
    """Newest first, or round-robin over (year, area) so a small limit still covers the whole map."""
    ks = sorted(keys, key=lambda k: (owner[k].at, k), reverse=True)
    if sample != "stratified":
        return ks
    strata: dict[tuple, list[str]] = defaultdict(list)
    for k in ks:
        strata[(owner[k].year, owner[k].area)].append(k)
    rng = random.Random(311)
    groups = [strata[s] for s in sorted(strata)]
    for g in groups:
        rng.shuffle(g)
    rng.shuffle(groups)
    out = []
    while groups:
        out += [g.pop() for g in groups]
        groups = [g for g in groups if g]
    return out


def select(owner: dict[str, Request], done: dict[str, dict], *, have_clip: bool, years=None, only=None, sample="newest",
           limit=0, rescan="none") -> list[str]:  # fmt: skip
    """The keys still to scan, before sharding. Deterministic, so all shards agree on the list."""
    keys = [
        k for k, r in owner.items()
        if (years is None or r.year in years) and (only is None or k in only) and needs_scan(done.get(k), have_clip, rescan)
    ]
    out = ordered(keys, owner, sample)
    return out[:limit] if limit else out


# ------------------------------------------------------------------ analysis (runs in child processes)


class Analyzer:
    """Decode + OCR + hash + CLIP for a small batch. One per worker process."""

    def __init__(self, ocr_threads: int = 1, clip_dir: str | None = None, scales: tuple[int, ...] | None = None):
        import cv2

        from .ocr import Ocr, OcrConfig

        cv2.setNumThreads(ocr_threads)
        self.ocr = Ocr(OcrConfig(scales=scales) if scales else None, threads=ocr_threads)
        self.clip = self.scorer = None
        if clip_dir:
            from .clip import ImageEncoder, text_vectors
            from .taxonomy import Scorer

            self.clip = ImageEncoder(Path(clip_dir), threads=ocr_threads)
            self.scorer = Scorer(text_vectors(Path(clip_dir)))

    def __call__(self, batch: list[tuple[str, bytes]]) -> list[dict]:
        from .imaging import BadImage, decode, dhash

        rows, images, at = [], [], []
        for key, data in batch:
            try:
                img, w, h = decode(data)
                row = {"k": key, "st": "ok", "mv": SCAN_VERSION, "w": w, "h": h, "ph": dhash(img), "reads": clean_reads(self.ocr.read(img))}
                images.append(img)
                at.append(len(rows))
            except BadImage as e:
                row = error_row(key, e.code)
            except Exception as e:  # noqa: BLE001 - one odd photo must not take the shard down
                row = error_row(key, f"crash:{type(e).__name__}")
            rows.append(row)
        if self.clip is not None and images:
            vecs = self.clip.encode(images)
            for i, (th, q), v in zip(at, self.scorer.rows(vecs), vecs, strict=True):
                rows[i].update(th=th, q=q, e=pack_vec(v))
            self._painted_or_printed([(img, r) for i, img in zip(at, images, strict=True) for r in rows[i]["reads"]])
        return rows

    def _painted_or_printed(self, reads: list[tuple[np.ndarray, dict]], step: int = 8) -> None:
        """Shop signs are read far better than graffiti, so each read is marked as one or the other."""
        from .imaging import cut_out

        crops = [(r, c) for img, r in reads if sum(ch.isalpha() for ch in r["t"]) >= 2 and (c := cut_out(img, r["b"])) is not None]
        for lo in range(0, len(crops), step):
            part = crops[lo : lo + step]
            for (r, _), g in zip(part, self.scorer.painted(self.clip.encode([c for _, c in part])), strict=True):
                r["g"] = round(float(g), 2)


def clean_reads(reads: list[dict]) -> list[dict]:
    """Take personal data and slurs out of the reads before they leave this process."""
    from .safety import redact

    for r in reads:
        r["t"] = redact(r["t"])
        if "a" in r:
            r["a"] = [a for a in r["a"] if redact(a[0]) == a[0]]
    return reads


def error_row(key: str, code: str) -> dict:
    return {"k": key, "st": "error", "mv": SCAN_VERSION, "er": code}


def pack_vec(v: np.ndarray) -> str:
    return base64.b64encode(np.asarray(v, np.float16).tobytes()).decode()


def unpack_vec(s: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(s), np.float16).astype(np.float32)


def _child(conn, factory, args) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the parent decides when to stop
    try:
        fn = factory(*args)
        conn.send(("ready", None))
    except Exception as e:  # noqa: BLE001
        conn.send(("failed", repr(e)))
        return
    while True:
        try:
            batch = conn.recv()
        except (EOFError, OSError):
            return
        conn.send(("rows", fn(batch)))


class Worker:
    """A child process that survives native crashes and hangs: it is replaced and the batch is retried
    one photo at a time, so only the photo at fault is marked as an error."""

    def __init__(self, factory=Analyzer, args=(), per_photo_timeout: float = 90.0):
        self.factory, self.args, self.timeout = factory, args, per_photo_timeout
        self.proc = self.conn = None

    def start(self) -> None:
        ctx = mp.get_context("spawn")
        self.conn, child = ctx.Pipe()
        self.proc = ctx.Process(target=_child, args=(child, self.factory, self.args), daemon=True)
        self.proc.start()
        child.close()
        kind, detail = self.conn.recv() if self.conn.poll(300) else ("failed", "worker did not start in 300 s")
        if kind != "ready":
            self.stop()
            raise RuntimeError(f"worker failed to start: {detail}")

    def stop(self) -> None:
        if self.conn is not None:
            self.conn.close()
        if self.proc is not None:
            self.proc.join(0.2)
            if self.proc.is_alive():
                self.proc.kill()
                self.proc.join()
        self.proc = self.conn = None

    def _try(self, batch) -> list[dict] | None:
        try:
            if self.proc is None:
                self.start()
            self.conn.send(batch)
            if self.conn.poll(self.timeout * len(batch)):
                return self.conn.recv()[1]
        except (EOFError, OSError):
            pass
        self.stop()
        return None

    def run(self, batch: list[tuple[str, bytes]]) -> list[dict]:
        rows = self._try(batch)
        if rows is not None:
            return rows
        if len(batch) == 1:
            return [error_row(batch[0][0], "worker-crash")]
        return [r for item in batch for r in self.run([item])]


# ------------------------------------------------------------------ download


def cache_path(root: Path, key: str) -> Path:
    h = hashlib.sha1(key.encode()).hexdigest()  # keys can hold odd characters; hash them for the filesystem
    return Path(root) / h[:2] / h


class Fetcher:
    """Polite async downloads: bounded concurrency, backoff that honours Retry-After, size cap."""

    def __init__(self, session, cache: Path | None = None, retries: int = 4, backoff: float = 1.0):
        self.s, self.cache, self.retries, self.backoff = session, cache, retries, backoff

    async def get(self, key: str) -> tuple[str, bytes | str]:
        """('ok', bytes) | ('gone', reason) | ('error', reason) | ('refused', reason)"""
        from .imaging import MAX_BYTES

        path = cache_path(self.cache, key) if self.cache else None
        if path is not None and path.exists():
            return "ok", path.read_bytes()
        url = media_url(key)
        if url is None:
            return "gone", "bad-url"
        why = "net"
        for attempt in range(self.retries):
            wait = self.backoff * 2**attempt * (0.5 + random.random())
            try:
                async with self.s.get(url, allow_redirects=False) as r:
                    if r.status == 200:
                        data = bytearray()
                        async for chunk in r.content.iter_chunked(1 << 16):
                            data += chunk
                            if len(data) > MAX_BYTES:
                                return "error", "too-big"
                        if path is not None:
                            path.parent.mkdir(parents=True, exist_ok=True)
                            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
                            tmp.write_bytes(data)
                            os.replace(tmp, path)
                        return "ok", bytes(data)
                    why = f"http-{r.status}"
                    if r.status in (404, 410):
                        return "gone", why
                    if r.status == 403:
                        # S3 answers 403 for a deleted object. Any other 403 is the host refusing this
                        # machine's address (CloudFront's "Request blocked"): nothing to do with the photo.
                        body = await r.content.read(2048)
                        return ("gone" if b"AccessDenied" in body or b"NoSuchKey" in body else "refused"), why
                    if r.status != 429 and r.status < 500:
                        return "error", why
                    ra = r.headers.get("Retry-After", "")
                    wait = max(wait, min(60.0, float(ra))) if ra.isdigit() else wait
            except (TimeoutError, asyncio.TimeoutError):
                why = "timeout"
            except (OSError, self._client_error()) as e:
                why = f"net:{type(e).__name__}"
            if attempt + 1 < self.retries:
                await asyncio.sleep(wait)
        return "error", why

    async def relay(self, key: str) -> tuple[str, bytes | str]:
        """The same photo through wsrv.nl: ('ok', bytes) | ('refused', reason).

        The host often refuses wsrv.nl too, and what wsrv.nl reports is hearsay, so no failure here is ever
        taken as a fact about the photo. One try each: asking again gave the same answer every time.
        """
        from .imaging import MAX_BYTES

        try:
            async with self.s.get(RELAY + quote(media_url(key) or "", safe=""), allow_redirects=False) as r:
                data = await r.content.read(MAX_BYTES + 1) if r.status == 200 else b""
                while r.status == 200 and len(data) <= MAX_BYTES and (more := await r.content.read(1 << 16)):
                    data += more
                return ("ok", data) if 0 < len(data) <= MAX_BYTES else ("refused", f"relay-{r.status}")
        except (OSError, TimeoutError, asyncio.TimeoutError, self._client_error()):
            return "refused", "relay-net"

    @staticmethod
    def _client_error():
        import aiohttp

        return aiohttp.ClientError


class TooManyFailures(RuntimeError):
    pass


async def run(keys: list[str], out: Path, workers: list[Worker], *, prev: dict[str, dict], batch: int = 4, concurrency: int = 8,
              cache: Path | None = None, max_minutes: float = 0, stop: asyncio.Event | None = None, fetcher=None,
              give_up_after: int = 100, refused: dict[str, list[str]] | None = None,
              log=lambda s: print(s, file=sys.stderr, flush=True)) -> Counter:  # fmt: skip
    """Fetch and analyse `keys`, appending rows to `out`. Returns counts by status.

    `refused` is filled with host -> photos it would not give this machine, nor wsrv.nl. They get no row, so
    they stay pending and keep all their tries: the next run's machine may well be let in.
    """
    import aiohttp

    stop = stop or asyncio.Event()
    todo = iter(keys)
    queue: asyncio.Queue = asyncio.Queue(maxsize=max(2 * batch * len(workers), concurrency))
    counts: Counter = Counter()
    reasons: Counter = Counter()
    t0 = time.monotonic()
    streak = 0
    failed = False
    refused = {} if refused is None else refused
    in_a_row: Counter = Counter()  # refusals per host since it last gave us a photo
    closed: set[str] = set()  # hosts not asked again in this run
    served: set[str] = set()
    relayed = 0
    loop = asyncio.get_running_loop()
    out.parent.mkdir(parents=True, exist_ok=True)
    _repair_tail(out)
    fh = open(out, "a", encoding="utf-8")  # noqa: SIM115 - closed in finally

    def emit(rows: list[dict]) -> None:
        nonlocal streak
        for r in rows:
            if r["st"] == "error":
                old = prev.get(r["k"])
                r["tr"] = 1 + (old.get("tr", 1) if old and old["st"] == "error" and old.get("mv") == SCAN_VERSION else 0)
            if r.get("er"):
                reasons[r["er"]] += 1
            counts[r["st"]] += 1
            fh.write(dumps(r) + "\n")
        fh.flush()

    def should_stop() -> bool:
        return stop.is_set() or bool(max_minutes and time.monotonic() - t0 > max_minutes * 60)

    async def download(f) -> None:
        nonlocal streak, failed, relayed
        for key in todo:
            if should_stop():
                return
            host = urlsplit(media_url(key) or "").netloc
            st, body = ("refused", "") if host in closed else await f.get(key)
            if st == "refused":
                in_a_row[host] += 1
                if in_a_row[host] >= MAX_REFUSALS:
                    closed.add(host)
                st, body = await f.relay(key)
                if st == "ok":
                    relayed += 1
                    await queue.put((key, body))
                else:
                    refused.setdefault(host, []).append(key)
                continue
            if st == "ok":
                streak = in_a_row[host] = 0
                served.add(host)
                await queue.put((key, body))
                continue
            streak = streak + 1 if st == "error" else 0
            emit([{"k": key, "st": st, "mv": SCAN_VERSION, "er": body}])
            if streak >= give_up_after:
                failed = True
                stop.set()
                return

    async def analyse(w: Worker) -> None:
        end = False
        while not end:
            items = [await queue.get()]
            while len(items) < batch and items[-1] is not None and not queue.empty():
                items.append(queue.get_nowait())
            if items[-1] is None:
                end = True
                items.pop()
            if items:
                emit(await loop.run_in_executor(None, w.run, items))

    async def progress() -> None:
        while True:
            await asyncio.sleep(30)
            n, dt = sum(counts.values()), time.monotonic() - t0
            log(f"{n}/{len(keys)}  {n / dt:.2f}/s  eta {(len(keys) - n) / max(n / dt, 1e-6) / 60:.0f} min  {dict(counts)}")

    async def go(f) -> None:
        tick = asyncio.create_task(progress())
        try:
            async with asyncio.TaskGroup() as tg:
                an = [tg.create_task(analyse(w)) for w in workers]
                downs = [tg.create_task(download(f)) for _ in range(concurrency)]
                await asyncio.gather(*downs)
                for _ in an:
                    await queue.put(None)
        finally:
            tick.cancel()

    try:
        if fetcher is not None:
            await go(fetcher)
        else:
            timeout = aiohttp.ClientTimeout(total=90, connect=15, sock_read=30)
            conn = aiohttp.TCPConnector(limit=concurrency, ssl=ssl.create_default_context())
            async with aiohttp.ClientSession(headers={"User-Agent": UA}, timeout=timeout, connector=conn, trust_env=True) as s:
                await go(Fetcher(s, cache))
        # A host that let us in and refused only a few photos has something against those photos.
        for host in [h for h in refused if h in served and h not in closed]:
            emit([{"k": k, "st": "error", "mv": SCAN_VERSION, "er": "http-403"} for k in refused.pop(host)])
    finally:
        fh.close()
        for w in workers:
            w.stop()
    if relayed:
        log(f"{relayed} photos came through wsrv.nl because their host refused this machine")
    if reasons:
        log(f"not scanned, by cause: {dict(reasons.most_common(12))}")
    if failed:
        raise TooManyFailures(f"{give_up_after} downloads in a row failed; stopping (last causes: {dict(reasons.most_common(3))})")
    return counts


def _repair_tail(path: Path) -> None:
    """Cut a half-written last line left by a killed process, so appending cannot corrupt a new row."""
    if not path.exists() or path.stat().st_size == 0:
        return
    with open(path, "rb+") as fh:
        fh.seek(-1, os.SEEK_END)
        if fh.read(1) == b"\n":
            return
        fh.seek(0)
        data = fh.read()
        fh.truncate(data.rfind(b"\n") + 1)


# ------------------------------------------------------------------ command line


def summary(title: str, body: dict) -> None:
    print(json.dumps(body))
    if p := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(p, "a") as fh:
            fh.write(f"**{title}** " + ", ".join(f"{k}: {v}" for k, v in body.items()) + "\n\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--shard", type=parse_shard, default=(1, 1), metavar="i/n")
    ap.add_argument("--limit", type=int, default=0, help="at most this many photos over ALL shards (0 = no limit)")
    ap.add_argument("--years", help="e.g. 2023 or 2019,2021-2023")
    ap.add_argument("--sample", choices=("newest", "stratified"), default="newest")
    ap.add_argument("--keys-file", type=Path, help="scan only the media keys in this file, one per line")
    ap.add_argument("--rescan", choices=("none", "errors", "gone", "all"), default="none")
    ap.add_argument("--out", type=Path, default=WORK_DIR, help="folder for shard files (default .scan/)")
    ap.add_argument("--cache-dir", type=Path, help="keep downloaded photos here and reuse them")
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--concurrency", type=int, default=8, help="simultaneous downloads")
    ap.add_argument("--batch", type=int, default=4, help="photos per worker call")
    ap.add_argument("--max-minutes", type=float, default=0, help="stop cleanly after this long")
    ap.add_argument("--no-clip", action="store_true", help="OCR only; leave themes for a later run")
    ap.add_argument("--scales", type=lambda t: tuple(int(v) for v in t.split(",")), help="detection sizes for a trial, e.g. 960,512 (slower, finds smaller text)")
    ap.add_argument("--plan", action="store_true", help="print the pending count and a job matrix, scan nothing")
    ap.add_argument("--shards", type=int, default=20, help="with --plan: most jobs to use")
    ap.add_argument("--per-shard", type=int, default=250, help="with --plan: do not start a job for fewer photos than this")
    a = ap.parse_args(argv)

    owner = photo_index(load_requests())
    if not owner:
        ap.error("no photos found in data/requests; run the data pipeline first")
    clip_dir = None
    if not a.no_clip:
        from .clip import ModelUnavailable, ensure_model, text_vectors

        try:
            clip_dir = ensure_model()
            text_vectors(clip_dir)  # computed once here, read from the cache by every worker
        except ModelUnavailable as e:
            print(f"image model unavailable, scanning without themes: {e}", file=sys.stderr)

    done = load_scan(VISION / "scan")
    only = {ln.strip() for ln in a.keys_file.read_text().splitlines() if ln.strip()} if a.keys_file else None
    todo = select(owner, done, have_clip=clip_dir is not None, years=parse_years(a.years), only=only, sample=a.sample,
                  limit=a.limit, rescan=a.rescan)  # fmt: skip
    if a.plan:
        n = min(a.shards, 256, -(-len(todo) // a.per_shard)) if todo else 0
        summary("Scan plan", {"photos": len(owner), "pending": len(todo), "shards": n, "matrix": [f"{i}/{n}" for i in range(1, n + 1)]})
        return 0

    i, n = a.shard
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / ".gitignore").write_text("*\n")
    path = a.out / f"shard-{i:03d}-of-{n:03d}.jsonl"
    here = {r["k"]: r for r in read_jsonl(path)}
    mine = [k for k in todo if shard_of(k, n) == i and needs_scan(here.get(k), clip_dir is not None)]
    print(f"shard {i}/{n}: {len(mine)} photos to scan, {len(here)} already in {path.name}, themes {'on' if clip_dir else 'off'}", file=sys.stderr)
    workers = [Worker(args=(1, str(clip_dir) if clip_dir else None, a.scales)) for _ in range(max(1, min(a.workers, len(mine))))]

    async def go():
        stop = asyncio.Event()
        for s in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(s, stop.set)
        return await run(mine, path, workers, prev={**done, **here}, batch=a.batch, concurrency=a.concurrency, cache=a.cache_dir,
                         max_minutes=a.max_minutes, stop=stop, refused=refused)  # fmt: skip

    t0 = time.monotonic()
    refused: dict[str, list[str]] = {}
    try:
        counts = asyncio.run(go()) if mine else Counter()
    except TooManyFailures as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for host, ks in refused.items():
        print(f"{'::warning title=Photos not scanned::' if os.environ.get('GITHUB_ACTIONS') else 'warning: '}{len(ks)} photos are still waiting: "
              f"{host} refused this machine. The next run tries again, usually from another one.", flush=True)  # fmt: skip
    total = sum(counts.values())
    summary(f"Shard {i}/{n}", {"scanned": total, **counts, "refused": sum(map(len, refused.values())), "left": len(mine) - total, "seconds": round(time.monotonic() - t0)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
