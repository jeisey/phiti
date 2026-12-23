"""A SYNTHETIC city: invented writers with their own handstyle and territory, one-off names, scribble,
blank walls and signage, rendered to photos with a matching requests table. For measuring attribution
end to end. Writes only to the folder you name, never to data/.

    python -m tests.vision.population --fonts /tmp/fonts --out /tmp/pop --photos 1200
    export PHITI_DATA_DIR=/tmp/pop/data
    python -m pipeline.vision.scan --cache-dir /tmp/pop/photos --out /tmp/pop/scan --no-clip
    python -m pipeline.vision.merge /tmp/pop/scan && python -m pipeline.vision.attribute
    python -m pipeline.vision.evaluate /tmp/pop/labels.csv
"""

from __future__ import annotations

import argparse
import csv
import multiprocessing as mp
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from pipeline.vision.scan import cache_path

from .synth import SIGN_FONTS, SIGNS, TAG_FONTS, find_fonts, key_of, make_photo, random_name

COLS = ["request_id", "cartodb_id", "status", "outcome", "requested_at", "closed_at", "updated_at", "expected_at", "days_to_close",
        "address", "zipcode", "neighborhood", "area", "lat", "lon", "media_key", "photo_group"]  # fmt: skip
STREETS = ["GIRARD AVE", "FRANKFORD AVE", "S BROAD ST", "MARKET ST", "N 5TH ST", "BALTIMORE AVE", "SNYDER AVE", "LEHIGH AVE"]
SHOPS = ["MARIOS PIZZA", "LUCKY NAILS", "KIMS LAUNDROMAT", "ACE HARDWARE", "NOVAK TIRES", "SORRENTO"]


def plan(rng, n: int, n_writers: int) -> list[dict]:
    names: list[str] = []
    while len(names) < n_writers:
        x = random_name(rng)
        if x not in names:
            names.append(x)
    weight = 1 / np.arange(1, n_writers + 1) ** 0.8
    weight /= weight.sum()
    home = rng.uniform([39.90, -75.25], [40.05, -75.05], (n_writers, 2))
    style = rng.integers(0, len(TAG_FONTS), n_writers)
    shop_at = rng.uniform([39.92, -75.20], [40.02, -75.10], (len(SHOPS), 2))
    out = []
    for i in range(n):
        u, tags, fonts, sign, kind = rng.random(), [], [], None, ""
        pos = rng.uniform([39.90, -75.25], [40.05, -75.05])
        if u < 0.45:
            kind = "writer"
            ws = rng.choice(n_writers, 1 if rng.random() < 0.8 else 2, replace=False, p=weight)
            tags, fonts = [names[w] for w in ws], [int(style[w]) for w in ws]
            pos = home[ws[0]] + rng.normal(0, 0.012, 2)
        elif u < 0.65:
            kind, tags, fonts = "one-off", [random_name(rng, 2, 7)], [int(rng.integers(len(TAG_FONTS)))]
        elif u < 0.75:
            kind = "scribble"
        elif u < 0.85:
            kind = "blank"
        else:
            kind = "sign"
            if rng.random() < 0.5:
                j = int(rng.integers(len(SHOPS)))
                sign, pos = SHOPS[j], shop_at[j] + rng.normal(0, 0.0001, 2)
        if kind == "sign" and not sign or (kind == "writer" and rng.random() < 0.15):
            sign = str(rng.choice(SIGNS))
        out.append(dict(i=i, kind=kind, tags=tags, fonts=fonts, sign=sign, pos=pos, difficulty=float(rng.uniform(0.1, 0.9)), seed=int(rng.integers(1 << 31))))
    return out


def _render(job) -> None:
    d, key, folder, fonts, sfonts = job
    rng = np.random.default_rng(d["seed"])
    data = None
    if len(d["tags"]) <= 1:
        f = [fonts[d["fonts"][0]]] if d["tags"] and fonts else fonts
        data, _ = make_photo(rng, tags=d["tags"], sign=d["sign"], junk=2 * (d["kind"] == "scribble"), difficulty=d["difficulty"], fonts=f, sign_fonts=sfonts)
    else:  # two writers on one wall: keep each one's own handstyle
        order = iter(d["fonts"])

        class Pick:  # make_photo indexes `fonts` once per tag
            def __len__(self):
                return 1

            def __getitem__(self, _):
                return fonts[next(order)] if fonts else None

        data, _ = make_photo(rng, tags=d["tags"], sign=d["sign"], difficulty=d["difficulty"], fonts=Pick(), sign_fonts=sfonts)
    p = cache_path(folder, key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fonts", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--photos", type=int, default=1200)
    ap.add_argument("--writers", type=int, default=40)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    fonts, sfonts = find_fonts(a.fonts, TAG_FONTS), find_fonts(a.fonts, SIGN_FONTS)
    plans = plan(rng, a.photos, a.writers)
    t0 = datetime(2021, 1, 1, 12, tzinfo=timezone(timedelta(hours=-5)))
    rows: dict[int, list] = {}
    labels = []
    for d in plans:
        at = t0 + timedelta(minutes=int(rng.integers(0, 3 * 365 * 1440)))
        key, rid = key_of(d["i"], a.seed), 10_000_000 + d["i"]
        lat, lon = d["pos"]
        addr = f"{int(rng.integers(100, 6000))} {STREETS[int(rng.integers(len(STREETS)))]}"
        rows.setdefault(at.year, []).append([rid, rid, "open", "", at.isoformat(), "", "", "", "", addr, "19125", "Fishtown", "River Wards", f"{lat:.6f}", f"{lon:.6f}", key, rid])
        labels.append([key, "|".join(d["tags"]), d["kind"], round(d["difficulty"], 2)])
    (a.out / "data" / "requests").mkdir(parents=True, exist_ok=True)
    for y, rs in rows.items():
        with open(a.out / "data" / "requests" / f"{y}.csv", "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(COLS)
            w.writerows(sorted(rs, key=lambda r: (r[4], r[0])))
    with open(a.out / "labels.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["media_key", "labels", "kind", "difficulty"])
        w.writerows(labels)
    with mp.get_context("spawn").Pool() as pool:
        pool.map(_render, [(d, key_of(d["i"], a.seed), a.out / "photos", fonts, sfonts) for d in plans], chunksize=8)


if __name__ == "__main__":
    main()
