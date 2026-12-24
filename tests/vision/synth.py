"""Synthetic "311 photo" renderer, used ONLY to exercise and benchmark the scanner.

Nothing here is real graffiti and nothing it produces may be written to data/ or site-data/.
Font files are optional: `fetch_fonts()` pulls open-licensed handwriting/brush fonts from npm into a
directory you choose. Without fonts the renderer falls back to OpenCV's vector (Hershey) fonts so the
test-suite needs no network and commits no font files.

    python -m tests.vision.synth --fonts /tmp/fonts --out /tmp/synth --n 200 --seed 1

Writes JPEGs plus labels.csv (media_key, labels, kind, difficulty).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import subprocess
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

TAG_FONTS = [
    "sedgwick-ave-display", "sedgwick-ave", "permanent-marker", "rock-salt", "rubik-wet-paint",
    "rubik-spray-paint", "covered-by-your-grace", "reenie-beanie", "finger-paint", "caveat-brush",
    "knewave", "barrio", "protest-revolution", "protest-guerrilla", "frijole", "bangers", "mr-dafoe",
    "nothing-you-could-do", "zeyada", "gochi-hand", "kolker-brush", "shadows-into-light",
    "just-me-again-down-here", "loved-by-the-king", "slackey", "new-rocker", "east-sea-dokdo",
    "long-cang", "rubik-bubbles", "chewy",
]
SIGN_FONTS = ["roboto", "oswald", "bebas-neue", "overpass"]
SIGNS = [
    "NO PARKING", "NO TRESPASSING", "PRIVATE PROPERTY", "FOR RENT", "FIRE HYDRANT", "LOADING ZONE",
    "CHECKS CASHED", "TOW AWAY ZONE", "OPEN 24 HOURS", "CORNER DELI", "US MAIL", "STOP", "ONE WAY",
    "BEER TO GO", "WE BUY HOUSES", "AUTO REPAIR",
]


def fetch_fonts(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    if not (dest / "package.json").exists():
        subprocess.run(["npm", "init", "-y"], cwd=dest, check=True, stdout=subprocess.DEVNULL)
    pkgs = [f"@fontsource/{f}" for f in TAG_FONTS + SIGN_FONTS]
    subprocess.run(["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund", *pkgs], cwd=dest, check=True)
    return dest


def find_fonts(root: Path | None, names: list[str]) -> list[str]:
    if root is None:
        return []
    out = []
    for name in names:
        out += sorted(str(p) for p in Path(root).rglob(f"{name}-latin-[47]00-normal.woff"))[:1]
    return out


# ------------------------------------------------------------------ surfaces


def _noise(rng, h, w, scale):
    small = rng.normal(0, 1, (max(2, h // scale), max(2, w // scale))).astype(np.float32)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)


def surface(rng, w, h, kind=None):
    kind = kind or rng.choice(["brick", "concrete", "metal", "paint", "siding", "dark"])
    base = {
        "brick": (60, 75, 135), "concrete": (150, 155, 158), "metal": (120, 122, 118),
        "paint": tuple(int(v) for v in rng.integers(90, 235, 3)), "siding": (190, 200, 205), "dark": (50, 48, 45),
    }[kind]
    img = np.ones((h, w, 3), np.float32) * np.array(base, np.float32)
    if kind == "brick":
        bh = int(rng.integers(22, 46))
        bw = int(bh * 2.6)
        for r, y in enumerate(range(0, h, bh)):
            for x in range(-bw + (r % 2) * bw // 2, w, bw):
                shade = rng.normal(0, 14)
                cv2.rectangle(img, (x, y), (x + bw, y + bh), tuple(float(b + shade) for b in base), -1)
                cv2.rectangle(img, (x, y), (x + bw, y + bh), (150.0, 155.0, 160.0), max(1, bh // 10))
    elif kind == "siding":
        step = int(rng.integers(30, 70))
        for y in range(0, h, step):
            cv2.line(img, (0, y), (w, y), (120.0, 125.0, 130.0), 3)
    elif kind == "metal":
        step = int(rng.integers(12, 30))
        for y in range(0, h, step):
            cv2.line(img, (0, y), (w, y), (95.0, 97.0, 93.0), 2)
    img += _noise(rng, h, w, 60)[..., None] * 9 + _noise(rng, h, w, 6)[..., None] * 5
    img += rng.normal(0, 4, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8), kind


# ------------------------------------------------------------------ lettering


def _letter_mask(rng, text, font_path, size, jitter):
    """White-on-black mask with per-letter jitter (baseline, tilt, scale)."""
    pad = int(size * 0.6)
    if font_path is None:
        face = int(rng.choice([cv2.FONT_HERSHEY_SCRIPT_COMPLEX, cv2.FONT_HERSHEY_DUPLEX, cv2.FONT_HERSHEY_TRIPLEX]))
        fs = size / 28.0
        th = max(2, int(size * 0.09))
        (tw, tht), bl = cv2.getTextSize(text, face, fs, th)
        m = np.zeros((tht + bl + 2 * pad, tw + 2 * pad), np.uint8)
        cv2.putText(m, text, (pad, pad + tht), face, fs, 255, th, cv2.LINE_AA)
        return m
    glyphs = []
    x = 0.0
    for ch in text:
        s = max(12, int(size * (1 + rng.normal(0, 0.10) * jitter)))
        f = ImageFont.truetype(font_path, s)
        g = Image.new("L", (int(s * 2.2), int(s * 2.4)), 0)
        ImageDraw.Draw(g).text((s * 0.5, s * 0.4), ch, font=f, fill=255)
        g = g.rotate(float(rng.normal(0, 6) * jitter), resample=Image.BICUBIC)
        glyphs.append((np.asarray(g), x, float(rng.normal(0, 0.06) * size * jitter), s))
        adv = f.getlength(ch) if ch != " " else s * 0.35
        x += adv * (1 - 0.06 * jitter * rng.random())
    W = int(x + size * 2.6)
    H = int(size * 3.2)
    m = np.zeros((H, W), np.uint8)
    for g, gx, gy, _s in glyphs:
        x0, y0 = int(gx), max(0, int(gy + size * 0.3))
        h, w = min(g.shape[0], H - y0), min(g.shape[1], W - x0)
        if h > 0 and w > 0:
            m[y0 : y0 + h, x0 : x0 + w] = np.maximum(m[y0 : y0 + h, x0 : x0 + w], g[:h, :w])
    return m


def _elastic(rng, m, amp, scale):
    h, w = m.shape
    dx = _noise(rng, h, w, scale) * amp
    dy = _noise(rng, h, w, scale) * amp
    xx, yy = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    return cv2.remap(m, xx + dx, yy + dy, cv2.INTER_LINEAR)


def _flourish(rng, m, size):
    """Underlines, halos, arrows and drips: the things that wreck OCR on real tags."""
    ys, xs = np.where(m > 100)
    if len(xs) == 0:
        return m
    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    th = max(2, int(size * 0.07))
    if rng.random() < 0.35:
        pts = np.array([[x0, y1 + size * 0.18], [(x0 + x1) / 2, y1 + size * rng.uniform(0.05, 0.4)], [x1, y1 + size * 0.1]])
        t = np.linspace(0, 1, 40)[:, None]
        curve = (1 - t) ** 2 * pts[0] + 2 * t * (1 - t) * pts[1] + t**2 * pts[2]
        cv2.polylines(m, [curve.astype(np.int32)], False, 255, th, cv2.LINE_AA)
    if rng.random() < 0.15:
        cv2.ellipse(m, (int((x0 + x1) / 2), int(y0)), (int(size * 0.35), int(size * 0.1)), 0, 0, 360, 255, th)
    if rng.random() < 0.4:
        for _ in range(int(rng.integers(1, 6))):
            i = int(rng.integers(len(xs)))
            cv2.line(m, (int(xs[i]), int(ys[i])), (int(xs[i]), int(min(m.shape[0] - 1, ys[i] + size * rng.uniform(0.2, 0.9)))), 255, max(1, th // 2), cv2.LINE_AA)
    return m


def _crop(m, pad=4):
    ys, xs = np.where(m > 40)
    if len(xs) == 0:
        return m
    return m[max(0, ys.min() - pad) : ys.max() + pad, max(0, xs.min() - pad) : xs.max() + pad]


def paint(rng, img, text, font_path, difficulty, width_frac=None, color=None, flourish=True, centre=None):
    """Composite `text` on `img`. difficulty 0 (neat) .. 1 (wild). Returns normalised bbox."""
    H, W = img.shape[:2]
    size = 150
    m = _letter_mask(rng, text, font_path, size, 0.3 + 1.2 * difficulty)
    if difficulty > 0:
        m = _elastic(rng, m, amp=size * 0.07 * difficulty, scale=int(size * 0.55))
    if flourish:
        m = _flourish(rng, m.copy(), size)
    m = _crop(m)
    h, w = m.shape
    shear = rng.normal(0, 0.22 * difficulty)
    persp = 0.12 * difficulty + 0.02
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = src + np.float32([[rng.normal(0, persp) * w * 0.5, rng.normal(0, persp) * h] for _ in range(4)])
    dst[:2, 0] += shear * h
    ang = np.deg2rad(rng.normal(0, 10 * difficulty))
    dst = dst @ np.float32([[np.cos(ang), np.sin(ang)], [-np.sin(ang), np.cos(ang)]])
    dst -= dst.min(0)
    bw, bh = dst.max(0)
    target = (width_frac or rng.uniform(0.22, 0.75)) * W
    s = min(target / bw, 0.8 * H / bh)
    dst *= s
    bw, bh = dst.max(0)
    if centre is None:
        ox, oy = rng.uniform(0.02 * W, max(0.03 * W, W - bw - 4)), rng.uniform(0.02 * H, max(0.03 * H, H - bh - 4))
    else:
        ox, oy = centre[0] * W - bw / 2, centre[1] * H - bh / 2
    M = cv2.getPerspectiveTransform(src, np.float32(dst + [ox, oy]))
    mask = cv2.warpPerspective(m, M, (W, H), flags=cv2.INTER_AREA).astype(np.float32) / 255
    if color is None:
        dark_bg = img.mean() < 110
        palette = [(240, 240, 240), (200, 230, 250), (180, 120, 230), (90, 220, 240)] if dark_bg else [
            (20, 20, 20), (20, 20, 20), (30, 30, 160), (140, 40, 30), (245, 245, 245), (60, 110, 30)]
        color = palette[int(rng.integers(len(palette)))]
    ys, xs = np.where(mask > 0.3)
    box = [0, 0, 0, 0] if len(xs) == 0 else [xs.min() / W, ys.min() / H, (xs.max() - xs.min()) / W, (ys.max() - ys.min()) / H]
    if difficulty > 0.5:  # patchy, over-sprayed paint
        mask *= np.clip(0.85 + 0.25 * _noise(rng, H, W, 40), 0.35, 1)
        mask = np.maximum(mask, 0.25 * cv2.GaussianBlur(mask, (0, 0), 7))
    out = img.astype(np.float32) * (1 - mask[..., None]) + np.array(color, np.float32) * mask[..., None]
    return np.clip(out, 0, 255).astype(np.uint8), [round(float(v), 4) for v in box]


def scribble(rng, img):
    H, W = img.shape[:2]
    n = int(rng.integers(6, 22))
    c = rng.uniform(0.25, 0.75, 2) * [W, H]
    pts = c + np.cumsum(rng.normal(0, 0.055, (n, 2)), 0) * W
    t = np.linspace(0, n - 1, n * 14)
    k = np.arange(n)
    curve = np.stack([np.interp(t, k, pts[:, 0]), np.interp(t, k, pts[:, 1])], 1)
    curve = cv2.GaussianBlur(curve.astype(np.float32), (1, 21), 6)
    cv2.polylines(img, [curve.astype(np.int32)], False, tuple(int(v) for v in rng.integers(0, 90, 3)), int(rng.integers(3, 12)), cv2.LINE_AA)
    return img


def finish(rng, img, difficulty, quality=None) -> bytes:
    """Camera: exposure, vignette, motion/defocus blur, sensor noise, JPEG."""
    x = img.astype(np.float32)
    x *= rng.uniform(0.65, 1.2)
    grad = np.linspace(rng.uniform(0.6, 1), 1, img.shape[1], dtype=np.float32)
    x *= grad[None, :, None]
    if rng.random() < 0.3 + 0.5 * difficulty:
        x = cv2.GaussianBlur(x, (0, 0), 0.6 + 1.4 * difficulty * rng.random())
    x += rng.normal(0, 3 + 5 * difficulty, x.shape)
    im = Image.fromarray(np.clip(x, 0, 255).astype(np.uint8)[..., ::-1])
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=int(quality or rng.integers(55, 90)))
    return buf.getvalue()


def make_photo(rng, *, tags=(), sign=None, junk=0, difficulty=0.5, fonts=(), sign_fonts=(), size=(1024, 768)):
    w, h = size if rng.random() < 0.6 else size[::-1]
    img, _ = surface(rng, w, h)
    boxes = []
    for _ in range(junk):
        img = scribble(rng, img)
    if sign:
        f = sign_fonts[int(rng.integers(len(sign_fonts)))] if sign_fonts else None
        plate = np.array([245, 245, 245] if rng.random() < 0.6 else [40, 40, 170])
        cx, cy = rng.uniform(0.3, 0.7), rng.choice([0.14, 0.86])
        fr = rng.uniform(0.2, 0.45)
        x0, x1 = int((cx - fr / 2 - 0.02) * w), int((cx + fr / 2 + 0.02) * w)
        y0, y1 = int((cy - 0.05) * h), int((cy + 0.05) * h)
        cv2.rectangle(img, (x0, y0), (x1, y1), tuple(int(v) for v in plate), -1)
        ink = (20, 20, 20) if plate.mean() > 150 else (250, 250, 250)
        img, _ = paint(rng, img, sign, f, 0.0, width_frac=fr, color=ink, flourish=False, centre=(cx, cy))
    for t in tags:
        f = fonts[int(rng.integers(len(fonts)))] if fonts else None
        img, b = paint(rng, img, t, f, difficulty)
        boxes.append((t, b))
    return finish(rng, img, difficulty), boxes


def random_name(rng, lo=3, hi=7) -> str:
    """Pronounceable-ish invented names; deliberately not the names of real writers."""
    c, v = "BCDFGHKLMNPRSTVWXZ", "AEIOU"
    n = int(rng.integers(lo, hi + 1))
    s = ""
    use_v = rng.random() < 0.3
    while len(s) < n:
        s += str(rng.choice(list(v if use_v else c)))
        use_v = not use_v if rng.random() < 0.85 else use_v
    return s


def key_of(i, seed) -> str:
    return hashlib.md5(f"synthetic-{seed}-{i}".encode()).hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fonts", type=Path)
    ap.add_argument("--fetch-fonts", action="store_true")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    if a.fetch_fonts:
        fetch_fonts(a.fonts)
    fonts, sfonts = find_fonts(a.fonts, TAG_FONTS), find_fonts(a.fonts, SIGN_FONTS)
    rng = np.random.default_rng(a.seed)
    a.out.mkdir(parents=True, exist_ok=True)
    with open(a.out / "labels.csv", "w", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(["media_key", "labels", "kind", "difficulty"])
        for i in range(a.n):
            u = rng.random()
            d = float(np.round(rng.uniform(0.1, 1.0), 2))
            kind = "tag" if u < 0.7 else "none" if u < 0.8 else "sign" if u < 0.9 else "junk"
            tags = [random_name(rng) for _ in range(1 if rng.random() < 0.75 else 2)] if kind == "tag" else []
            sign = str(rng.choice(SIGNS)) if kind == "sign" or (kind == "tag" and rng.random() < 0.15) else None
            data, _ = make_photo(rng, tags=tags, sign=sign, junk=int(kind == "junk") * 2, difficulty=d, fonts=fonts, sign_fonts=sfonts)
            k = key_of(i, a.seed)
            (a.out / f"{k}.jpg").write_bytes(data)
            wr.writerow([k, "|".join(tags), kind, d])


if __name__ == "__main__":
    main()
