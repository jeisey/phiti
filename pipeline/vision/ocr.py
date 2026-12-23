"""Reads words off a photo with the PP-OCRv6 "small" ONNX weights that ship inside the rapidocr wheel.

We run the two networks directly instead of going through RapidOCR's pipeline because handstyles need
things the stock pipeline does not do:

* detection at two scales: a mailbox tag is 40 px tall, a fill-in is the whole frame;
* neighbouring boxes joined into a line, since hand-spaced letters are often detected one at a time;
* each crop read ten times with small changes of margin, slant and tilt, and the readings put to a
  vote. The winner's confidence is how much the readings agree, which tracks being right far better
  than the network's own score (that is above 0.9 even for nonsense). Runners-up are kept in `a`:
  the right name is often second, and attribution can recognise it there once the name is known;
* decoding restricted to letters and digits, with upper/lower/accented/Greek/Cyrillic look-alikes
  folded together. The recogniser knows 18,708 characters and otherwise reads a scrawl as CJK.

Each of these was kept on a measured trade; see "What each part of the OCR buys" in the README.
"""

from __future__ import annotations

import importlib.util
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

KEEP = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .,-&'!?#*+/:@$"
# Capitals from other alphabets that are drawn the same as a Latin letter.
LOOKALIKE = dict(zip("АВЕЗКМНОРСТУХІЈЅΑΒΕΖΗΙΚΜΝΟΡΤΥΧ", "ABE3KMHOPCTYXIJSABEZHIKMNOPTYX", strict=True))


@dataclass(frozen=True)
class OcrConfig:
    scales: tuple[int, ...] = (640, 384)  # long side, px, of each detection pass
    # How each crop is re-read. mN: margin of N x the detector's padding unit; sN: slanted by N;
    # rN: tilted by N degrees; narrow: squeezed horizontally; inv: negative. The first is read
    # alone; the rest only when that reading is not already certain.
    views: tuple[str, ...] = ("m1.1", "m0.8", "m0.5", "s-0.3", "s-0.15", "s0.15", "r-6", "r6", "narrow", "inv")
    join: bool = True
    bin_thresh: float = 0.3
    box_thresh: float = 0.4
    max_boxes: int = 20
    certain: float = 0.985  # printed signs reach this on the first look; skip the other views
    min_conf: float = 0.20
    max_reads: int = 12
    max_alts: int = 4
    rec_width: int = 480  # cap on recogniser input width (height is 48)
    rec_batch: int = 8


def model_dir() -> Path:
    spec = importlib.util.find_spec("rapidocr")
    if spec is None or not spec.origin:
        raise RuntimeError("rapidocr is not installed: pip install -r pipeline/vision/requirements.txt")
    return Path(spec.origin).parent / "models"


def _session(path: Path, threads: int):
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.intra_op_num_threads = threads
    so.inter_op_num_threads = 1
    so.log_severity_level = 3
    so.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(path), so, providers=["CPUExecutionProvider"])


# ------------------------------------------------------------------ geometry


def order_quad(p: np.ndarray) -> np.ndarray:
    """Corners as TL, TR, BR, BL."""
    p = p[np.argsort(p[:, 0], kind="stable")]
    left, right = p[:2][np.argsort(p[:2, 1])], p[2:][np.argsort(p[2:, 1])]
    return np.float32([left[0], right[0], right[1], left[1]])


def quad_bbox(q: np.ndarray) -> tuple[float, float, float, float]:
    x0, y0 = q.min(0)
    x1, y1 = q.max(0)
    return float(x0), float(y0), float(x1), float(y1)


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def overlap_min(a, b) -> float:
    """Intersection over the smaller box."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    m = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / m if m > 0 else 0.0


def quads_from_map(prob: np.ndarray, cfg: OcrConfig) -> list[tuple[np.ndarray, float]]:
    """Tight text quads (normalised 0-1) from a DBNet probability map. DBNet predicts a shrunken core
    of each word; `grow` adds the margin back."""
    h, w = prob.shape
    mask = (prob > cfg.bin_thresh).astype(np.uint8)
    mask = cv2.dilate(mask, np.ones((2, 2), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:100]:
        (cx, cy), (bw, bh), ang = cv2.minAreaRect(c)
        if min(bw, bh) < 3:
            continue
        x, y, cw, ch = cv2.boundingRect(c)
        fill = np.zeros((ch, cw), np.uint8)
        cv2.fillPoly(fill, [c - [x, y]], 1)
        score = float(cv2.mean(prob[y : y + ch, x : x + cw], fill)[0])
        if score < cfg.box_thresh:
            continue
        q = order_quad(cv2.boxPoints(((cx, cy), (bw, bh), ang)))
        out.append((np.float32(q / [w, h]), score))
    return out


def grow(q: np.ndarray, m: float, w: int, h: int) -> np.ndarray:
    """Push a normalised quad outwards by m * area / perimeter, measured in pixels of a w x h image."""
    p = q * [w, h]
    a, b = np.linalg.norm(p[1] - p[0]), np.linalg.norm(p[3] - p[0])
    d = a * b * m / (2 * (a + b) + 1e-6)
    ux, uy = (p[1] - p[0]) / max(a, 1e-6), (p[3] - p[0]) / max(b, 1e-6)
    p = np.array([p[0] - d * (ux + uy), p[1] + d * (ux - uy), p[2] + d * (ux + uy), p[3] - d * (ux - uy)])
    return np.clip(p / [w, h], 0, 1).astype(np.float32)


def join_lines(quads: list[tuple[np.ndarray, float]], aspect: float) -> list[tuple[np.ndarray, float]]:
    """Extra candidates that span neighbouring boxes of similar height on one line."""
    boxes = sorted(((quad_bbox(q), s) for q, s in quads), key=lambda t: t[0][0])
    used, out = [False] * len(boxes), []
    for i, (a, s) in enumerate(boxes):
        if used[i]:
            continue
        cur, n, scores = list(a), 1, [s]
        for j in range(i + 1, len(boxes)):
            b, sj = boxes[j]
            ha, hb = cur[3] - cur[1], b[3] - b[1]
            v = min(cur[3], b[3]) - max(cur[1], b[1])
            gap = (b[0] - cur[2]) * aspect  # in units of image height
            if used[j] or v < 0.5 * min(ha, hb) or max(ha, hb) > 2.2 * min(ha, hb) or gap > 0.7 * max(ha, hb):
                continue
            if overlap_min(cur, b) > 0.6:
                continue
            cur = [min(cur[0], b[0]), min(cur[1], b[1]), max(cur[2], b[2]), max(cur[3], b[3])]
            used[j] = True
            n += 1
            scores.append(sj)
        if n > 1:
            x0, y0, x1, y1 = cur
            out.append((np.float32([[x0, y0], [x1, y0], [x1, y1], [x0, y1]]), float(np.mean(scores))))
    return out


# ------------------------------------------------------------------ engine


class Ocr:
    def __init__(self, cfg: OcrConfig | None = None, threads: int = 1, models: Path | None = None):
        self.cfg = cfg or OcrConfig()
        root = models or model_dir()
        self.det = _session(next(iter(sorted(root.glob("*det*.onnx")))), threads)
        self.rec = _session(next(iter(sorted(root.glob("*rec*.onnx")))), threads)
        self._build_charset(self.rec.get_modelmeta().custom_metadata_map["character"].splitlines())

    def _build_charset(self, chars: list[str]) -> None:
        """Columns of the recogniser output to read, grouped by the character they fold to."""
        table = ["<blank>", *chars, " "]
        groups: dict[str, list[int]] = {c: [] for c in KEEP}
        for i, ch in enumerate(table[1:], 1):
            base = LOOKALIKE.get(ch.upper(), ch) if len(ch) == 1 else ch
            if len(base) == 1 and base not in groups:
                d = unicodedata.normalize("NFKD", base)
                base = d[0].upper() if d and ord(d[0]) < 128 and d[0].isalnum() else base.upper()
            if base in groups:
                groups[base].append(i)
        self.symbols = [""] + [c for c in KEEP if groups[c]]
        cols = [[0]] + [groups[c] for c in KEEP if groups[c]]
        self.cols = np.concatenate([np.array(c) for c in cols])
        self.starts = np.cumsum([0] + [len(c) for c in cols[:-1]])

    # -- detection

    def _detect(self, img: np.ndarray, side: int) -> list[tuple[np.ndarray, float]]:
        h, w = img.shape[:2]
        r = min(1.5, side / max(h, w))  # the oldest photos are only ~370 px wide
        nh, nw = (max(32, int(round(d * r / 32)) * 32) for d in (h, w))
        x = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if r < 1 else cv2.INTER_LINEAR)
        x = (x.astype(np.float32) / 127.5 - 1).transpose(2, 0, 1)[None]
        return quads_from_map(self.det.run(None, {"x": x})[0][0, 0], self.cfg)

    # -- crops

    def _crop(self, img: np.ndarray, quad: np.ndarray) -> np.ndarray | None:
        h, w = img.shape[:2]
        q = quad * [w, h]
        cw = max(np.linalg.norm(q[0] - q[1]), np.linalg.norm(q[3] - q[2]))
        ch = max(np.linalg.norm(q[0] - q[3]), np.linalg.norm(q[1] - q[2]))
        if cw < 6 or ch < 6:
            return None
        tall = ch > 1.6 * cw
        s = 48 / (cw if tall else ch)
        tw, th = max(8, int(cw * s)), max(8, int(ch * s))
        tw, th = min(tw, 2 * self.cfg.rec_width), min(th, 2 * self.cfg.rec_width)
        # Downscale ratio can be large for wall-sized pieces; pre-shrink so the warp does not alias.
        if s < 0.5:
            img = cv2.resize(img, (max(1, int(w * 2 * s)), max(1, int(h * 2 * s))), interpolation=cv2.INTER_AREA)
            q = q * [img.shape[1] / w, img.shape[0] / h]
        M = cv2.getPerspectiveTransform(np.float32(q), np.float32([[0, 0], [tw, 0], [tw, th], [0, th]]))
        crop = cv2.warpPerspective(img, M, (tw, th), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        return cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE) if tall else crop

    def _view(self, img: np.ndarray, tight: np.ndarray, name: str) -> np.ndarray | None:
        h, w = img.shape[:2]
        if name[0] == "m":
            return self._crop(img, grow(tight, float(name[1:]), w, h))
        crop = self._crop(img, grow(tight, 1.1, w, h))
        if crop is None:
            return None
        h, w = crop.shape[:2]
        if name[0] == "s":
            k = float(name[1:])
            M = np.float32([[1, k, max(0.0, -k * h)], [0, 1, 0]])
            return cv2.warpAffine(crop, M, (int(w + abs(k) * h), h), borderMode=cv2.BORDER_REPLICATE)
        if name[0] == "r":
            M = cv2.getRotationMatrix2D((w / 2, h / 2), float(name[1:]), 1)
            return cv2.warpAffine(crop, M, (w, h), borderMode=cv2.BORDER_REPLICATE)
        if name == "narrow":
            return cv2.resize(crop, (max(8, int(w * 0.75)), h), interpolation=cv2.INTER_AREA)
        if name == "inv":
            return 255 - crop
        raise ValueError(name)

    # -- recognition

    def recognise(self, crops: list[np.ndarray]) -> list[tuple[str, float]]:
        out: list[tuple[str, float]] = [("", 0.0)] * len(crops)
        widths = [int(np.clip(np.ceil(48 * c.shape[1] / c.shape[0]), 16, self.cfg.rec_width)) for c in crops]
        order = np.argsort(widths, kind="stable")
        for s in range(0, len(order), self.cfg.rec_batch):
            idx = order[s : s + self.cfg.rec_batch]
            W = max(64, int(np.ceil(max(widths[i] for i in idx) / 32) * 32))
            x = np.zeros((len(idx), 3, 48, W), np.float32)
            for n, i in enumerate(idx):
                r = cv2.resize(crops[i], (widths[i], 48), interpolation=cv2.INTER_LINEAR)
                x[n, :, :, : widths[i]] = r.astype(np.float32).transpose(2, 0, 1) / 127.5 - 1
            p = self.rec.run(None, {"x": x})[0]
            p = np.add.reduceat(p[:, :, self.cols], self.starts, axis=2)
            best, conf = p.argmax(2), p.max(2)
            for n, i in enumerate(idx):
                b = best[n]
                keep = b != 0
                keep[1:] &= b[1:] != b[:-1]
                if keep.any():
                    t = "".join(self.symbols[j] for j in b[keep]).strip()
                    out[i] = (" ".join(t.split()), float(conf[n][keep].mean()))
        return out

    # -- public

    def read(self, img: np.ndarray) -> list[dict]:
        """`img` is upright BGR. Returns contract-shaped reads, best first."""
        cfg = self.cfg
        H, W = img.shape[:2]
        found: list[tuple[np.ndarray, float]] = []
        for side in cfg.scales:
            found += self._detect(img, side)
        tights: list[np.ndarray] = []
        padded: list[tuple[np.ndarray, float]] = []
        for q, s in sorted(found, key=lambda t: -t[1]):
            g = grow(q, 1.4, W, H)
            if all(iou(quad_bbox(g), quad_bbox(u)) < 0.75 for u, _ in padded):
                tights.append(q)
                padded.append((g, s))
        if cfg.join and len(padded) > 1:
            for q, s in join_lines(padded, W / H):
                tights.append(grow(q, -0.9, W, H))  # the joined box already includes the margin
                padded.append((q, s))
        if not tights:
            return []
        size = [(b[2] - b[0]) * (b[3] - b[1]) for b in (quad_bbox(q) for q, _ in padded)]
        pick = sorted(range(len(tights)), key=lambda i: -size[i])[: cfg.max_boxes]

        looks: dict[int, list[tuple[str, float]]] = {}
        crops = [(i, c) for i in pick if (c := self._view(img, tights[i], cfg.views[0])) is not None]
        for (i, _), r in zip(crops, self.recognise([c for _, c in crops]), strict=True):
            looks[i] = [r]
        more = [
            (i, c) for i, rs in looks.items() if rs[0][1] < cfg.certain or sum(ch.isalnum() for ch in rs[0][0]) < 3
            for v in cfg.views[1:] if (c := self._view(img, tights[i], v)) is not None
        ]
        for (i, _), r in zip(more, self.recognise([c for _, c in more]), strict=True):
            looks[i].append(r)

        reads = []
        for i, rs in looks.items():
            t, c, alts = vote(rs, cfg.max_alts)
            if t and c >= cfg.min_conf:
                # `bb` decides what overlaps what; `out` is the closer outline that the site draws.
                reads.append({"t": t, "c": c, "bb": quad_bbox(padded[i][0]), "out": quad_bbox(grow(tights[i], 0.9, W, H)), "a": alts})
        out = []
        for r in suppress(reads)[: cfg.max_reads]:
            x0, y0, x1, y1 = r["out"]
            row = {"t": r["t"], "c": round(r["c"], 3), "b": [round(v, 4) for v in (x0, y0, x1 - x0, y1 - y0)]}
            if r["a"]:
                row["a"] = [[t, round(c, 2)] for t, c in r["a"]]
            out.append(row)
        return out


def _bare(t: str) -> str:
    return "".join(ch for ch in t if ch.isalnum())


def similarity(a: str, b: str) -> float:
    """1 - edit distance / longer length."""
    if a == b:
        return 1.0
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (x != y))
    return 1 - d[-1] / max(len(a), len(b), 1)


def vote(looks: list[tuple[str, float]], max_alts: int = 4) -> tuple[str, float, list[tuple[str, float]]]:
    """Combine several readings of one crop: (text, agreement 0-1, [(other reading, its share)]).

    Each reading is scored by how well all readings support it, near-matches counting in part.
    """
    n = len(looks)
    seen = [(t, _bare(t), c) for t, c in looks if _bare(t)]
    if not seen:
        return "", 0.0, []
    weight: dict[str, float] = {}
    shown: dict[str, tuple[float, str]] = {}
    for t, k, c in seen:
        weight[k] = weight.get(k, 0.0) + c
        shown[k] = max(shown.get(k, (0.0, "")), (c, t))
    support = {k: sum(w * similarity(k, j) ** 2 for j, w in weight.items()) / n for k in weight}
    order = sorted(weight, key=lambda k: (-support[k], -weight[k], k))
    alts = sorted(((shown[k][1], weight[k] / n) for k in order[1:] if len(k) > 1), key=lambda a: -a[1])[:max_alts]
    return shown[order[0]][1], support[order[0]], alts


def _rank(text: str, conf: float) -> float:
    """Prefer confident reads, but let a longer read beat a slightly surer fragment."""
    return conf * min(1.0, 0.55 + 0.15 * len(_bare(text)))


def suppress(reads: list[dict]) -> list[dict]:
    """Drop reads that cover the same paint as a better read."""
    out: list[dict] = []
    for r in sorted(reads, key=lambda r: -_rank(r["t"], r["c"])):
        if all(iou(r["bb"], k["bb"]) < 0.45 and overlap_min(r["bb"], k["bb"]) < 0.7 for k in out):
            out.append(r)
    return out
