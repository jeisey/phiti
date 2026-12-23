"""How good is it? Compares writers.json and the raw reads with hand labels.

    python -m pipeline.vision.evaluate labels.csv [--fit]

labels.csv has `media_key,labels`: the names a person can read in the photo, separated by |, or empty
when there is no legible name. Empty rows matter: they are what precision is measured on. Make a
labelling sheet with contact_sheet.py.

"precision" counts a credit as right when it is the right writer give or take one letter, since a writer
whose name is consistently misread is one `rename` away from correct; "precision_exact_spelling" does not.

--fit writes data/vision/calibration.json so that a confidence of 0.8 is right about 80% of the time
on the labelled photos. It needs at least 40 labelled hits.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

from .attribute import distance, load_calibration, tolerance
from .ocr import similarity
from .safety import canon, words
from .store import VISION, load_scan, write_atomic

FLOORS = (0.5, 0.75)


def read_labels(path: Path) -> dict[str, set[str]]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        out = {}
        for r in csv.DictReader(fh):
            out[r["media_key"].strip()] = {canon(x) for x in (r.get("labels") or "").split("|") if canon(x)}
        return out


def names_of(writer: dict) -> set[str]:
    """Spellings that count as this writer when a person labels a photo."""
    return {canon(writer["name"])}


def read_names(row: dict, alts: bool = True) -> set[str]:
    out = set()
    for r in row.get("reads", ()):
        for t in [r["t"], *([a[0] for a in r.get("a", ())] if alts else [])]:
            out |= {canon(w) for w in words(t)} | {canon(t)}
    return out - {""}


def close(name: str, wanted: set[str]) -> bool:
    """The right writer, allowing one wrong letter in names of four or more."""
    return name in wanted or any(min(len(name), len(x)) >= 4 and edits(name, x) <= 1 for x in wanted)


def edits(a: str, b: str) -> int:
    return round((1 - similarity(a, b)) * max(len(a), len(b)))


def score(labels: dict[str, set[str]], attribution: dict, scan: dict[str, dict]) -> dict:
    known = set().union(*(names_of(w) for w in attribution["writers"])) if attribution["writers"] else set()
    hits: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for w in attribution["writers"]:
        for k, c, _ in w["hits"]:
            if k in labels:
                hits[k].append((canon(w["name"]), c))
    scanned = [k for k in labels if scan.get(k, {}).get("st") == "ok"]
    pairs = [(c, close(n, labels[k]), n in labels[k]) for k in scanned for n, c in hits[k]]
    n_true = sum(len(labels[k]) for k in scanned)
    # Names on the wall that recur enough to have become writers; the rest are out of reach by design.
    n_known = sum(any(close(w, {x}) for w in known) for k in scanned for x in labels[k])
    out: dict = {
        "photos": len(scanned), "names_on_walls": n_true, "of_which_known_writers": n_known,
        "ocr": {
            "exact_first_read": _ratio(sum(len(labels[k] & read_names(scan[k], False)) for k in scanned), n_true),
            "exact_any_read": _ratio(sum(len(labels[k] & read_names(scan[k])) for k in scanned), n_true),
            "within_tolerance": _ratio(
                sum(any(distance(x, y) <= tolerance(min(len(x), len(y))) for y in read_names(scan[k])) for k in scanned for x in labels[k]), n_true),
        },
        "attribution": {}, "reliability": [],
    }  # fmt: skip
    for f in FLOORS:
        tp = sum(ok for c, ok, _ in pairs if c >= f)
        exact = sum(ok for c, _, ok in pairs if c >= f)
        n = sum(c >= f for c, _, _ in pairs)
        out["attribution"][str(f)] = {
            "hits": n, "precision": _ratio(tp, n), "precision_low95": _wilson_low(tp, n), "precision_exact_spelling": _ratio(exact, n),
            "recall_known_writers": _ratio(tp, n_known), "recall_all_names": _ratio(tp, n_true),
        }  # fmt: skip
    for lo in (0.5, 0.6, 0.7, 0.8, 0.9):
        b = [(c, ok) for c, ok, _ in pairs if lo <= c < lo + 0.1 or (lo == 0.9 and c >= 1)]
        if b:
            out["reliability"].append({"stated": round(sum(c for c, _ in b) / len(b), 2), "actual": _ratio(sum(ok for _, ok in b), len(b)), "hits": len(b)})
    return out


def mistakes(labels: dict[str, set[str]], attribution: dict, limit: int = 20) -> list[tuple[str, str, float, list[str]]]:
    bad = [(k, w["name"], c, sorted(labels[k])) for w in attribution["writers"] for k, c, _ in w["hits"] if k in labels and not close(canon(w["name"]), labels[k])]
    return sorted(bad, key=lambda b: -b[2])[:limit]


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 3) if b else None


def _wilson_low(k: int, n: int, z: float = 1.96) -> float | None:
    """Lower end of the 95% interval: what the precision could plausibly be given this few labels."""
    if not n:
        return None
    p = k / n
    return round((p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / (1 + z * z / n), 3)


def fit_platt(pairs: list[tuple[float, bool]], prior: tuple[float, float] = (1.0, 0.0), strength: float = 4.0) -> tuple[float, float]:
    """Slope and offset mapping log-odds to outcomes, pulled gently towards `prior` when labels are few."""
    import numpy as np

    z, y = np.array([p[0] for p in pairs], float), np.array([p[1] for p in pairs], float)
    th, pr = np.array(prior, float), np.array(prior, float)
    x = np.stack([z, np.ones_like(z)], 1)
    for _ in range(100):
        p = 1 / (1 + np.exp(-np.clip(x @ th, -30, 30)))
        grad = x.T @ (p - y) + strength * (th - pr)
        hess = (x * (p * (1 - p))[:, None]).T @ x + strength * np.eye(2)
        step = np.linalg.solve(hess, grad)
        th -= step
        if np.abs(step).max() < 1e-8:
            break
    return float(max(0.05, th[0])), float(th[1])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("labels", type=Path)
    ap.add_argument("--writers", type=Path, default=VISION / "writers.json")
    ap.add_argument("--fit", action="store_true", help="write calibration.json, then re-run attribute")
    ap.add_argument("--min-precision", type=float, help="exit 1 if precision at 0.75 is below this")
    a = ap.parse_args(argv)
    labels, attribution, scan = read_labels(a.labels), json.loads(a.writers.read_text()), load_scan()
    res = score(labels, attribution, scan)
    print(json.dumps(res, indent=1))
    for k, name, c, want in mistakes(labels, attribution):
        print(f"wrong: {k} said {name} ({c}), label {want or 'nothing legible'}")
    if a.fit:
        slope, offset = load_calibration()
        pairs = []
        for w in attribution["writers"]:
            for k, c, _ in w["hits"]:
                if k in labels:
                    p = min(max(c, 0.01), 0.99)  # the chance-discount is small for real writers; ignored here
                    pairs.append(((math.log(p / (1 - p)) - offset) / slope, close(canon(w["name"]), labels[k])))
        if len(pairs) < 40:
            print(f"only {len(pairs)} labelled hits; --fit needs 40")
            return 1
        slope, offset = fit_platt(pairs)
        write_atomic(VISION / "calibration.json", json.dumps({"slope": round(slope, 4), "offset": round(offset, 4), "labelled_hits": len(pairs)}) + "\n")
        print(f"calibration.json: slope {slope:.2f}, offset {offset:+.2f}. Re-run: python -m pipeline.vision.attribute")
    prec = res["attribution"]["0.75"]["precision"]
    if a.min_precision and (prec is None or prec < a.min_precision):
        print(f"precision {prec} is below {a.min_precision}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
