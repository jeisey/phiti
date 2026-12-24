"""Ablate OCR settings on SYNTHETIC photos (tests/vision/synth.py). Not part of the test run.

    python -m tests.vision.bench_ocr /tmp/synth [config ...]
"""

import csv
import multiprocessing as mp
import re
import sys
import time
from pathlib import Path

import cv2

from pipeline.vision.ocr import Ocr, OcrConfig

ONE = ("m1.1",)
CONFIGS = {
    "stock-like": OcrConfig(scales=(960,), views=("m1.7",), join=False),
    "960+512 1 view": OcrConfig(scales=(960, 512), views=ONE),
    "640+384 1 view": OcrConfig(views=ONE),
    "default": OcrConfig(),
    "default 768": OcrConfig(scales=(768, 384)),
    "default 960": OcrConfig(scales=(960, 512)),
}
_state = {}


def lev(a, b):
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        p, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            p, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, p + (x != y))
    return d[-1]


LEET = str.maketrans("01357", "OIEST")


def toks(reads, cmin=0.0, alts=False):
    out = set()
    for r in reads:
        if r["c"] >= cmin:
            t = r["t"].upper().translate(LEET)
            out.add(re.sub("[^A-Z0-9]", "", t))
            out |= {re.sub("[^A-Z0-9]", "", w) for w in t.split()}
            if alts:
                out |= {re.sub("[^A-Z0-9]", "", a.upper().translate(LEET)) for a, _ in r.get("a", ())}
    return out - {""}


def _init(name):
    cv2.setNumThreads(1)
    _state["o"] = Ocr(CONFIGS[name], threads=1)


def _one(path):
    img = cv2.imread(path)
    s = max(img.shape[:2])
    if s > 960:
        img = cv2.resize(img, None, fx=960 / s, fy=960 / s, interpolation=cv2.INTER_AREA)
    t = time.perf_counter()
    r = _state["o"].read(img)
    return r, time.perf_counter() - t


def main():
    root = Path(sys.argv[1])
    rows = list(csv.DictReader(open(root / "labels.csv")))
    names = sys.argv[2:] or list(CONFIGS)
    print(f"{'config':16} top-1  @.6  +alts  near  | easy  hard | junk/none false reads@.6 | ms/photo/core")
    for name in names:
        with mp.get_context("spawn").Pool(4, _init, (name,)) as pool:
            res = pool.map(_one, [str(root / f"{r['media_key']}.jpg") for r in rows], chunksize=4)
        ex = ex6 = exa = near = n = 0
        split = {"easy": [0, 0], "hard": [0, 0]}
        fa = nneg = 0
        for r, (reads, _) in zip(rows, res, strict=True):
            labels = [x for x in r["labels"].split("|") if x]
            t3, t6, ta = toks(reads), toks(reads, 0.6), toks(reads, alts=True)
            for lab in labels:
                n += 1
                hit = lab in t3
                ex += hit
                ex6 += lab in t6
                exa += lab in ta
                near += hit or any(lev(lab, t) <= 1 and len(lab) > 3 for t in ta)
                s = split["easy" if float(r["difficulty"]) < 0.5 else "hard"]
                s[0] += hit
                s[1] += 1
            if r["kind"] in ("junk", "none"):
                nneg += 1
                fa += any(len(t) > 2 for t in t6)
        ms = 1000 * sum(t for _, t in res) / len(res)
        e, h = split["easy"], split["hard"]
        print(f"{name:16} {ex/n:.3f} {ex6/n:.3f} {exa/n:.3f} {near/n:.3f} | {e[0]/e[1]:.3f} {h[0]/h[1]:.3f} | {fa}/{nneg} | {ms:.0f}", flush=True)


if __name__ == "__main__":
    main()
