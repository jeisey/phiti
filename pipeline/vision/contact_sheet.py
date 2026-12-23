"""Grids of real photos with what the scanner read and who it credited, for checking by eye.

    python -m pipeline.vision.contact_sheet --sample 48 --out /tmp/sheets            # random photos
    python -m pipeline.vision.contact_sheet --writer rezo --out /tmp/sheets          # one writer's hits
    python -m pipeline.vision.contact_sheet --keys-file keys.txt --out /tmp/sheets

Green box: read credited to a writer. Yellow: read, not credited. Next to the sheets it writes
to-label.csv, in the format evaluate.py takes: fill in `labels` (names separated by |, blank if
nothing is legible). `--blind` leaves the machine's answers off the picture so labels are not biased.
Sheets are for checking only; keep them out of the repository.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import ssl
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .imaging import BadImage, decode
from .scan import UA, Fetcher
from .store import VISION, load_scan
from .taxonomy import THEMES

CELL, PHOTO_H, TEXT_H = 420, 330, 74


async def fetch_all(keys: list[str], cache: Path | None) -> dict[str, bytes]:
    import aiohttp

    sem, out = asyncio.Semaphore(6), {}
    conn = aiohttp.TCPConnector(ssl=ssl.create_default_context())
    async with aiohttp.ClientSession(headers={"User-Agent": UA}, connector=conn, trust_env=True, timeout=aiohttp.ClientTimeout(total=60)) as s:
        f = Fetcher(s, cache, retries=2)

        async def one(k):
            async with sem:
                st, body = await f.get(k)
                if st == "ok":
                    out[k] = body

        await asyncio.gather(*(one(k) for k in keys))
    return out


def cell(n: int, key: str, data: bytes | None, row: dict | None, credits: list[tuple[str, float, list[float]]], blind: bool = False) -> Image.Image:
    im = Image.new("RGB", (CELL, PHOTO_H + TEXT_H), (24, 24, 26))
    d = ImageDraw.Draw(im)
    small, big = ImageFont.load_default(13), ImageFont.load_default(16)
    if data is None:
        d.text((10, 10), "photo not available", fill="white", font=big)
    else:
        try:
            ph = Image.fromarray(decode(data)[0][:, :, ::-1])
            ph.thumbnail((CELL - 6, PHOTO_H - 6))
            ox, oy = (CELL - ph.width) // 2, 3
            im.paste(ph, (ox, oy))
            if not blind:
                for boxes, colour in ([r["b"] for r in (row or {}).get("reads", ())], "yellow"), ([b for _, _, b in credits], "lime"):
                    for x, y, w, h in boxes:
                        d.rectangle([ox + x * ph.width, oy + y * ph.height, ox + (x + w) * ph.width, oy + (y + h) * ph.height], outline=colour, width=2)
        except BadImage as e:
            d.text((10, 10), f"cannot decode: {e.code}", fill="white", font=big)
    y = PHOTO_H + 2
    d.text((6, y), f"#{n}  {key[:12]}", fill=(150, 150, 155), font=small)
    if not blind:
        who = ", ".join(f"{name} {c:.2f}" for name, c, _ in credits) or "-"
        d.text((6, y + 16), who[:46], fill="lime" if credits else (150, 150, 155), font=big)
        reads = "  ".join(f"{r['t']}:{r['c']:.2f}" for r in (row or {}).get("reads", ()))
        d.text((6, y + 36), ("read " + reads)[:64], fill="yellow", font=small)
        th = (row or {}).get("th") or {}
        tags = [t.id for t in THEMES if th.get(t.id, 0) >= t.threshold]
        d.text((6, y + 54), f"q {row['q']:.2f}  {' '.join(tags)}"[:64] if row and "q" in row else "", fill=(170, 200, 255), font=small)
    return im


def sheets(items: list[tuple], out: Path, cols: int = 4, per_sheet: int = 16) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for s in range(0, len(items), per_sheet):
        part = items[s : s + per_sheet]
        rows = -(-len(part) // cols)
        sh = Image.new("RGB", (cols * CELL, rows * (PHOTO_H + TEXT_H)))
        for i, it in enumerate(part):
            sh.paste(cell(s + i + 1, *it), ((i % cols) * CELL, (i // cols) * (PHOTO_H + TEXT_H)))
        paths.append(out / f"sheet-{s // per_sheet + 1:02d}.jpg")
        sh.save(paths[-1], quality=85)
    return paths


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--writer", help="slug of a writer")
    ap.add_argument("--keys-file", type=Path)
    ap.add_argument("--sample", type=int, default=48)
    ap.add_argument("--only", choices=("credited", "read", "unread"), help="sample from these photos")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--cache-dir", type=Path)
    ap.add_argument("--blind", action="store_true")
    a = ap.parse_args(argv)
    scan = load_scan()
    path = VISION / "writers.json"
    writers = json.loads(path.read_text())["writers"] if path.exists() else []
    credits: dict[str, list] = {}
    for w in writers:
        for k, c, b in w["hits"]:
            credits.setdefault(k, []).append((w["name"], c, b))
    if a.writer:
        w = next((w for w in writers if w["slug"] == a.writer), None)
        if w is None:
            ap.error(f"no writer with slug '{a.writer}'")
        keys = [h[0] for h in sorted(w["hits"], key=lambda h: h[1])]  # least certain first
    elif a.keys_file:
        keys = [ln.strip() for ln in a.keys_file.read_text().splitlines() if ln.strip()]
    else:
        keys = sorted(k for k, r in scan.items() if r["st"] == "ok")
        if a.only:
            keys = [k for k in keys if {"credited": k in credits, "read": bool(scan[k]["reads"]) and k not in credits, "unread": not scan[k]["reads"]}[a.only]]
        random.Random(a.seed).shuffle(keys)
    keys = keys[: a.sample] if a.sample else keys
    data = asyncio.run(fetch_all(keys, a.cache_dir))
    for p in sheets([(k, data.get(k), scan.get(k), credits.get(k, []), a.blind) for k in keys], a.out):
        print(p)
    with open(a.out / "to-label.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["media_key", "labels", "sheet_number"])
        w.writerows([k, "", i] for i, k in enumerate(keys, 1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
