"""Themes learned from photos labelled by hand.

The image model already ranks photos by theme well; what it does not know is where "yes" starts, and
gates or fences it confuses. So each theme gets its own straight-line rule on top of the model's
vector: it starts from the theme's text prompts and is corrected by the labels, more so the more
labels there are.

`theme_labels.jsonl` holds the labels together with each photo's vector, so `python -m
pipeline.vision.embed teach` needs neither photos nor network. One line per photo:
{"k": media key, "e": vector, "y": {"brick": 1, "gate": 0}}; a theme that is missing was not judged.
"""

import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
LABELS = HERE / "theme_labels.jsonl"
WEIGHTS = HERE / "theme_probe.npz"
RIDGE = 0.001
PRECISION_FIRST = 0.36  # beta² of the F-score the cut is chosen by: a wrong theme hurts more than a missing one


def average_precision(y: np.ndarray, z: np.ndarray) -> float:
    y = y[np.argsort(-z, kind="stable")]
    return float((np.cumsum(y) / np.arange(1, len(y) + 1))[y > 0].mean())


def fit(x: np.ndarray, y: np.ndarray, prior: np.ndarray, ridge: float = RIDGE, steps: int = 400) -> tuple[np.ndarray, float]:
    """Logistic regression, both classes weighing the same, that pays only for leaving `prior`'s direction."""
    mean = x.mean(0)
    x = x - mean
    unit = 3 / max(1e-9, (x @ prior).std())
    f = np.c_[x @ prior * unit, x]
    reg = np.r_[1e-4, np.full(x.shape[1], ridge)]
    sw = np.where(y > 0, 0.5 / y.sum(), 0.5 / (len(y) - y.sum()))
    step = 1 / (0.75 * (sw[:, None] * f * f).sum(0).max() + 0.3)
    w, v, b = np.zeros(f.shape[1]), np.zeros(f.shape[1]), 0.0
    for _ in range(steps):
        err = sw * (1 / (1 + np.exp(-(f @ w + b))) - y)
        v = 0.9 * v - step * (f.T @ err + reg * w)
        w += v
        b -= 2 * err.sum()
    full = w[1:] + w[0] * unit * prior
    return full, float(b - mean @ full)


def held_out(x: np.ndarray, y: np.ndarray, prior: np.ndarray, rng: np.random.Generator, folds: int = 5, rounds: int = 2) -> np.ndarray:
    """Every photo scored by rules that never saw its label."""
    z = np.zeros(len(y))
    for _ in range(rounds):
        part = np.empty(len(y), int)
        for c in (0, 1):
            ix = rng.permutation(np.where(y == c)[0])
            part[ix] = np.arange(len(ix)) % folds
        for k in range(folds):
            w, b = fit(x[part != k], y[part != k], prior)
            z[part == k] += (x[part == k] @ w + b) / rounds
    return z


def best_cut(y: np.ndarray, z: np.ndarray) -> tuple[float, int, int]:
    """Where to say yes: (score, how many of those above it are right, how many are above it)."""
    o = np.argsort(-z)
    right, n = np.cumsum(y[o]), np.arange(1, len(y) + 1)
    f = (1 + PRECISION_FIRST) * right / (n + PRECISION_FIRST * y.sum())
    i = int(f.argmax())
    return float(z[o[i : i + 2]].mean()), int(right[i]), i + 1


def train(priors: dict[str, np.ndarray], labels: Path = LABELS) -> tuple[dict[str, np.ndarray], list[dict]]:
    """Weights per theme (the last number is the offset; 0 is the cut) and how each did on held-out photos."""
    from .scan import unpack_vec

    rows = [json.loads(line) for line in Path(labels).read_text().splitlines()]
    vecs = np.stack([unpack_vec(r["e"]) for r in rows]).astype(np.float64)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
    out, report = {}, []
    for theme, prior in priors.items():
        at = [i for i, r in enumerate(rows) if theme in r["y"]]
        y = np.array([float(rows[i]["y"][theme]) for i in at])
        if y.sum() < 5:
            continue
        z = held_out(vecs[at], y, prior, np.random.default_rng(3))
        cut, right, shown = best_cut(y, z)
        w, b = fit(vecs[at], y, prior)
        out[theme] = np.append(w, b - cut).astype(np.float32)
        report.append({"theme": theme, "labelled": len(at), "yes": int(y.sum()), "ap": round(average_precision(y, z), 2), "shown": shown, "right": right})
    return out, report


def load(path: Path = WEIGHTS) -> dict[str, np.ndarray]:
    if not Path(path).exists():
        return {}
    with np.load(path, allow_pickle=False) as z:
        return {k: z[k] for k in z.files}


def save(weights: dict[str, np.ndarray], path: Path = WEIGHTS) -> None:
    np.savez_compressed(path, **weights)
