"""Untrusted bytes -> an upright, size-limited BGR array, plus the perceptual hash."""

from __future__ import annotations

import io
import warnings

import cv2
import numpy as np
from PIL import Image, ImageFile

MAX_BYTES = 30 * 1024 * 1024
MAX_PIXELS = 60_000_000
FORMATS = ("JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF")
Image.init()  # Image.open(formats=...) fails on formats whose plugin has not been loaded yet
WORK_SIDE = 960


class BadImage(Exception):
    """`code` is stored in the scan row so failures can be counted by cause."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


_T = Image.Transpose
UPRIGHT = {2: _T.FLIP_LEFT_RIGHT, 3: _T.ROTATE_180, 4: _T.FLIP_TOP_BOTTOM, 5: _T.TRANSPOSE,
           6: _T.ROTATE_270, 7: _T.TRANSVERSE, 8: _T.ROTATE_90}  # fmt: skip


def decode(data: bytes, side: int = WORK_SIDE) -> tuple[np.ndarray, int, int]:
    """Return (BGR uint8 with long side <= side, original width, original height), EXIF-upright.

    Boxes measured on the result are therefore in the coordinates a browser shows the photo in.
    A photo cut off part way through is still used if at least half of it decoded.
    """
    if not data:
        raise BadImage("empty")
    if len(data) > MAX_BYTES:
        raise BadImage("too-big")
    if data[:512].lstrip()[:1] == b"<":
        raise BadImage("html")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            im, w, h, orient = _open(data, side)
            try:
                im.load()
            except OSError:
                im = _load_truncated(data, side)
            if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
                im = im.convert("RGBA")
                im = Image.alpha_composite(Image.new("RGBA", im.size, (255, 255, 255, 255)), im)
            im = im.convert("RGB")
            if orient in UPRIGHT:
                im = im.transpose(UPRIGHT[orient])
                if orient >= 5:
                    w, h = h, w
            if max(im.size) > side:
                im.thumbnail((side, side), Image.Resampling.BICUBIC, reducing_gap=2.0)
    except BadImage:
        raise
    except Image.DecompressionBombError as e:
        raise BadImage("too-many-pixels") from e
    except Exception as e:  # PIL raises a wide variety of types on hostile input
        raise BadImage("decode") from e
    return np.ascontiguousarray(np.asarray(im)[:, :, ::-1]), w, h


def _open(data: bytes, side: int):
    im = Image.open(io.BytesIO(data), formats=FORMATS)
    w, h = im.size
    if w * h > MAX_PIXELS:
        raise BadImage("too-many-pixels")
    if min(w, h) < 16:
        raise BadImage("too-small")
    orient = im.getexif().get(0x0112, 1)  # animated files: PIL starts on, and we keep, frame 0
    im.draft("RGB", (side, side))  # JPEG: decode at a reduced size when that is enough
    return im, w, h, orient


def _load_truncated(data: bytes, side: int) -> Image.Image:
    old, ImageFile.LOAD_TRUNCATED_IMAGES = ImageFile.LOAD_TRUNCATED_IMAGES, True
    try:
        im = _open(data, side)[0]
        im.load()
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = old
    g = np.asarray(im.convert("L"), np.float32)
    rows = np.where(g.std(1) > 1.0)[0]  # the undecoded part is flat grey
    if len(rows) == 0 or rows.max() < 0.5 * g.shape[0]:
        raise BadImage("truncated")
    return im


def cut_out(bgr: np.ndarray, box: list[float], margin: float = 0.35) -> np.ndarray | None:
    """The part of the picture around a read, with some of the surface it is on."""
    h, w = bgr.shape[:2]
    x0, y0, x1, y1 = box[0] * w, box[1] * h, (box[0] + box[2]) * w, (box[1] + box[3]) * h
    m = margin * min(x1 - x0, y1 - y0)
    out = bgr[max(0, int(y0 - m)) : int(y1 + m), max(0, int(x0 - m)) : int(x1 + m)]
    return out if min(out.shape[:2]) >= 8 else None


def dhash(bgr: np.ndarray) -> str:
    """64-bit difference hash, 16 hex digits."""
    g = cv2.resize(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (9, 8), interpolation=cv2.INTER_AREA)
    bits = (g[:, 1:] > g[:, :-1]).flatten()
    return f"{int(''.join('1' if b else '0' for b in bits), 2):016x}"


def hamming(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()
