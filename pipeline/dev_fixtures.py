"""Fake vision data for working on the site before real scans exist.

    python -m pipeline.dev_fixtures /some/dir/outside/the/repo

Writes a complete site payload to the given directory: real requests, but every writer, word, theme,
score and similarity in it is invented. Writers are called FAKE-001 and so on, and the words are lorem
ipsum, so nobody can take it for a finding. The fakes go through the same build code as real scans.
Refuses to write inside the repository.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

from . import build_site, config, store

LOREM = "lorem ipsum dolor sit amet consectetur adipiscing elit sed eiusmod tempor magna aliqua veniam quis nostrud".split()
STYLE = {"tag": 0.62, "throwup": 0.13, "mural": 0.04, "sticker": 0.09, "stencil": 0.03}
UNSCANNED_YEARS = {2014}  # exercises a year without vision files


def fake_vision(root: Path, seed: int = 311, n_writers: int = 120, scanned_share: float = 0.7) -> None:
    from .vision import taxonomy

    rng = np.random.default_rng(seed)
    df = store.read_all()
    df["year"] = store.local_year(df.requested_at)
    df = df[(df.photo_group == df.request_id) & ~df.year.isin(UNSCANNED_YEARS)].drop_duplicates("media_key")
    df = df[rng.random(len(df)) < scanned_share].reset_index(drop=True)
    n = len(df)
    gone = rng.random(n) < 0.04
    lat, lon = df.lat.fillna(39.95).to_numpy(), df.lon.fillna(-75.16).to_numpy()
    day = (df.requested_at - df.requested_at.min()).dt.days.to_numpy()

    # Writers: long-tailed output, a home turf, an active period.
    sizes = np.maximum(3, (900 / np.arange(1, n_writers + 1) ** 0.95 * rng.uniform(0.7, 1.3, n_writers)).astype(int))
    hits: dict[int, list] = {}
    writers = []
    for w, size in enumerate(rng.permutation(sizes)):
        home, start = rng.integers(n), rng.integers(0, day.max() - 200)
        span, reach = rng.integers(200, 3500), rng.choice([0.006, 0.015, 0.05])
        p = np.exp(-np.hypot(lat - lat[home], (lon - lon[home]) * 0.77) / reach)
        p *= (day >= start) & (day <= start + span) & ~gone
        if (p > 1e-9).sum() < 3:
            continue
        pick = rng.choice(n, size=min(size, int((p > 1e-9).sum())), replace=False, p=p / p.sum())
        name = f"FAKE-{w + 1:03d}"
        rows = []
        for i in sorted(int(i) for i in pick):
            bw, bh = rng.uniform(0.15, 0.6), rng.uniform(0.08, 0.35)
            box = [round(float(v), 3) for v in (rng.uniform(0, 1 - bw), rng.uniform(0, 1 - bh), bw, bh)]
            conf = round(float(np.clip(rng.beta(6, 2), 0.5, 0.99)), 2)
            rows.append([df.media_key[i], conf, box])
            hits.setdefault(i, []).append(w)
        writers.append({"slug": name.lower(), "name": name, "variants": [[name, len(rows)], [f"FAK3-{w + 1:03d}", 2]], "hits": rows})

    ids = [t.id for t in taxonomy.THEMES]
    groups = {t.id: t.group for t in taxonomy.THEMES}
    styles = [i for i in ids if i in STYLE]
    p_style = np.array([STYLE[i] for i in styles] + [1 - sum(STYLE[i] for i in styles)])
    surfaces = [i for i in ids if groups[i] == "surface"]
    content = [i for i in ids if groups[i] == "content"]
    p_surface = rng.dirichlet(np.ones(len(surfaces)) * 3) if surfaces else []
    base = rng.normal(size=(n_writers + 40, 96))
    lines: dict[int, list[str]] = {}
    vecs = np.empty((n, 96), dtype=np.int8)
    for i in range(n):
        key, mine = df.media_key[i], hits.get(i, [])
        v = base[mine[0] if mine else n_writers + rng.integers(40)] + rng.normal(scale=0.9, size=96)
        vecs[i] = np.round(v / np.linalg.norm(v) * 127)
        if gone[i]:
            row = {"k": key, "st": "gone", "mv": "fake"}
        else:
            th = {}
            if (s := rng.choice(len(p_style), p=p_style)) < len(styles):
                th[styles[s]] = round(float(rng.uniform(0.5, 0.98)), 2)
            if surfaces and rng.random() < 0.8:
                th[surfaces[rng.choice(len(surfaces), p=p_surface)]] = round(float(rng.uniform(0.5, 0.95)), 2)
            if content and rng.random() < 0.06:
                th[str(rng.choice(content))] = round(float(rng.uniform(0.5, 0.9)), 2)
            lift = 0.35 if "mural" in th else 0.15 if "throwup" in th else 0.0
            words = ["FAKE"] * bool(mine) + [str(x).upper() for x in rng.choice(LOREM, rng.integers(0, 4))]
            row = {
                "k": key, "st": "ok", "mv": "fake", "w": 1024, "h": 768,
                "reads": [{"t": t, "c": 0.8, "b": [0.1, 0.1, 0.3, 0.1]} for t in words],
                "th": th, "q": round(float(np.clip(rng.beta(2.2, 4) + lift, 0, 1)), 3),
            }
        lines.setdefault(int(df.year[i]), []).append(json.dumps(row))
    for y, rows in lines.items():
        store.atomic_write(root / "scan" / f"{y}.jsonl", ("\n".join(rows) + "\n").encode())
        at = np.flatnonzero((df.year == y).to_numpy() & ~gone)
        (root / "emb").mkdir(parents=True, exist_ok=True)
        np.savez_compressed(root / "emb" / f"{y}.npz", keys=df.media_key.to_numpy()[at].astype(str), vecs=vecs[at])
    store.atomic_write(root / "writers.json", json.dumps({"v": 1, "generated": "2026-06-01T00:00:00Z", "writers": writers}).encode())


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    dest = Path(argv[0]).resolve()
    if dest == config.ROOT or config.ROOT in dest.parents:
        print(f"refusing to write fake data inside the repository: {dest}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        fake_vision(Path(tmp))
        if dest.exists():
            shutil.rmtree(dest)
        m = build_site.build(out=dest, vision_dir=Path(tmp))
    (dest / "FAKE_DATA.txt").write_text("Everything under vision/, similar/ and writers.json here is invented.\n")
    print(f"fake payload in {dest}: {m['coverage']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
