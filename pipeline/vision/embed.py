"""Image vectors for "more like this", small enough to live in git.

CLIP vectors (512 floats) are centred, projected onto their first 96 principal components, scaled to
unit length and stored as int8: 9 MB for the whole city instead of 200 MB. The projection is fitted
once, on the first scan with at least MIN_FIT vectors, and then frozen in data/vision/projection.npz,
so vectors from different weeks stay comparable.

    python -m pipeline.vision.embed report                 # how often each theme fires
    python -m pipeline.vision.embed teach                  # teach the themes from theme_labels.jsonl
    python -m pipeline.vision.embed rescore .scan/         # apply that to photos scanned before, no photos needed
    python -m pipeline.vision.embed check .scan/           # how faithful the 96-d vectors are
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

from .store import VISION, Request, load_requests, load_scan, photo_index, read_jsonl, write_atomic, write_scan

DIM = 96
SCALE = 256.0  # unit vectors have components well under 0.5, so this uses the int8 range fully
MIN_FIT = 500


def _unit(x: np.ndarray) -> np.ndarray:
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-9)


def fit(x: np.ndarray, dim: int = DIM) -> tuple[np.ndarray, np.ndarray]:
    """(mean, components) by eigen-decomposition; signs fixed so the result is reproducible."""
    mean = x.mean(0)
    _, v = np.linalg.eigh(np.cov((x - mean).T.astype(np.float64)))
    c = v[:, ::-1][:, :dim].T
    c *= np.sign(c[np.arange(len(c)), np.abs(c).argmax(1)])[:, None]
    return mean.astype(np.float32), c.astype(np.float32)


def project(x: np.ndarray, mean: np.ndarray, comps: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(_unit((x - mean) @ comps.T) * SCALE), -127, 127).astype(np.int8)


def _save(path: Path, **arrays) -> None:
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    write_atomic(path, buf.getvalue())


def load(path: Path) -> dict[str, np.ndarray]:
    if not path.exists():
        return {}
    with np.load(path, allow_pickle=False) as z:
        return dict(zip(z["keys"].tolist(), z["vecs"], strict=True))


def add(vecs: dict[str, np.ndarray], owner: dict[str, Request], vision: Path = VISION) -> bool:
    """Project raw vectors and merge them into emb/YYYY.npz. False if there are too few to fit on yet."""
    proj = vision / "projection.npz"
    keys = [k for k in sorted(vecs) if k in owner]
    if not keys:
        return False
    x = np.stack([vecs[k] for k in keys])
    if proj.exists():
        with np.load(proj, allow_pickle=False) as z:
            mean, comps = z["mean"].astype(np.float32), z["comps"].astype(np.float32)
    else:
        if len(keys) < MIN_FIT:
            print(f"only {len(keys)} vectors: not enough to fit a projection (need {MIN_FIT}), similarity skipped", file=sys.stderr)
            return False
        mean, comps = fit(x)
        _save(proj, mean=mean, comps=comps)
    if comps.shape[1] != x.shape[1]:
        raise ValueError(f"projection expects {comps.shape[1]}-d vectors, got {x.shape[1]}: the image model changed. Delete {proj} and emb/, then re-scan")
    small = project(x, mean, comps)
    years: dict[int, dict[str, np.ndarray]] = {}
    for k, v in zip(keys, small, strict=True):
        years.setdefault(owner[k].year, {})[k] = v
    for y, new in years.items():
        path = vision / "emb" / f"{y}.npz"
        rows = {k: v for k, v in {**load(path), **new}.items() if k in owner}
        ks = sorted(rows)
        _save(path, keys=np.array(ks), vecs=np.stack([rows[k] for k in ks]))
    return True


def neighbours(keys: list[str], vecs: np.ndarray, group: dict[str, int], k: int = 8, block: int = 2048) -> dict[str, list[tuple[str, float]]]:
    """Nearest photos by cosine, leaving out the photo's own group. The site builder has its own copy of
    this over request rows; this one serves evaluation and the contact sheets."""
    x = _unit(np.asarray(vecs, np.float32))
    g = np.array([group.get(a, i - len(keys)) for i, a in enumerate(keys)])
    out = {}
    m = min(k + 8, len(keys))
    for s in range(0, len(keys), block):
        sim = x[s : s + block] @ x.T
        sim[g[s : s + block, None] == g[None, :]] = -2
        top = np.argpartition(-sim, m - 1, axis=1)[:, :m]
        for i, idx in enumerate(top):
            idx = sorted((j for j in idx if sim[i, j] > -2), key=lambda j: (-sim[i, j], keys[j]))[:k]
            out[keys[s + i]] = [(keys[j], round(float(sim[i, j]), 3)) for j in idx]
    return out


# ------------------------------------------------------------------ command line


def _raw(paths: list[Path]) -> dict[str, np.ndarray]:
    from .scan import unpack_vec

    files = [f for p in paths for f in (sorted(p.rglob("shard-*.jsonl")) if p.is_dir() else [p])]
    return {r["k"]: unpack_vec(r["e"]) for f in files for r in read_jsonl(f) if r.get("e")}


def report() -> None:
    from .taxonomy import THEMES, themes_of

    rows = [r for r in load_scan().values() if "th" in r]
    if not rows:
        print("no photo has theme scores yet")
        return
    hits: Counter = Counter()
    for r in rows:
        hits.update(themes_of(r))
    print(f"{len(rows)} photos with themes")
    for t in THEMES:
        print(f"  {t.group:8} {t.id:10} {hits[t.id]:7}  {hits[t.id] / len(rows):6.1%}")
    q = np.array([r["q"] for r in rows])
    print("  interest percentiles", {p: round(float(np.percentile(q, p)), 2) for p in (5, 25, 50, 75, 95, 99)})


def rescore(paths: list[Path]) -> None:
    """Recompute th and q from the raw vectors kept in shard files, after editing taxonomy.py."""
    from .clip import ensure_model, text_vectors
    from .taxonomy import Scorer

    raw, rows = _raw(paths), load_scan()
    keys = [k for k in raw if k in rows and rows[k]["st"] == "ok"]
    if not keys:
        print("no raw vectors found; pass the folder holding shard-*.jsonl", file=sys.stderr)
        return
    for k, (th, q) in zip(keys, Scorer(text_vectors(ensure_model())).rows(_unit(np.stack([raw[k] for k in keys]))), strict=True):
        rows[k].update(th=th, q=q)
    write_scan(rows, photo_index(load_requests()))
    print(json.dumps({"rescored": len(keys)}))


def teach() -> None:
    """Teach the themes from theme_labels.jsonl. Counts are for photos held out of the fitting."""
    from . import probe
    from .clip import ensure_model, text_vectors
    from .taxonomy import Scorer

    weights, report = probe.train(Scorer(text_vectors(ensure_model()), {}).priors())
    probe.save(weights)
    for r in report:
        print(f"  {r['theme']:9} {r['labelled']:4} labelled, {r['yes']:3} yes   ap {r['ap']:.2f}   says yes {r['shown']:3} times, right {r['right']:3}")


def check(paths: list[Path], sample: int = 2000) -> None:
    raw = _raw(paths)
    keys = sorted(raw)[:sample]
    if len(keys) < 20:
        print("not enough raw vectors to compare", file=sys.stderr)
        return
    full = np.stack([raw[k] for k in keys])
    with np.load(VISION / "projection.npz", allow_pickle=False) as z:
        small = project(full, z["mean"], z["comps"])
    a, b = neighbours(keys, full, {}), neighbours(keys, small, {})
    same = np.mean([len({x for x, _ in a[k]} & {x for x, _ in b[k]}) / max(1, len(a[k])) for k in keys])
    print(f"top-8 neighbours shared between full and stored vectors: {same:.1%} over {len(keys)} photos")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("report", "rescore", "check", "teach"))
    ap.add_argument("shards", type=Path, nargs="*")
    a = ap.parse_args()
    {"report": lambda: report(), "rescore": lambda: rescore(a.shards), "check": lambda: check(a.shards), "teach": lambda: teach()}[a.what]()


if __name__ == "__main__":
    main()
