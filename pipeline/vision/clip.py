"""CLIP image and text encoders on onnxruntime: optional, and pinned once fetched.

The weights are not in the repository. `ensure_model()` downloads them from huggingface.co the first
time, resolves the branch to a commit, and records that commit plus the SHA-256 of every file in
models.lock.json. From then on exactly those bytes are accepted. When the host cannot be reached the
scan still runs and simply leaves out `th`, `q` and the embedding; rows without `th` are picked up
again by the next run that has the model.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from . import taxonomy
from .store import write_atomic

LOCK = Path(__file__).with_name("models.lock.json")
UA = "graffiti-photo-scanner/1.0"


@dataclass(frozen=True)
class ClipSpec:
    repo: str = "Xenova/clip-vit-base-patch32"
    vision: str = "onnx/vision_model_quantized.onnx"
    text: str = "onnx/text_model_quantized.onnx"
    tokenizer: str = "tokenizer.json"
    size: int = 224
    mean: tuple[float, float, float] = (0.48145466, 0.4578275, 0.40821073)
    std: tuple[float, float, float] = (0.26862954, 0.26130258, 0.27577711)

    @property
    def files(self) -> tuple[str, ...]:
        return (self.vision, self.text, self.tokenizer)


SPEC = ClipSpec()


class ModelUnavailable(Exception):
    pass


def default_cache() -> Path:
    return Path(os.environ.get("PHITI_MODEL_CACHE") or Path.home() / ".cache" / "phiti-models")


def _get(url: str, dest: Path | None = None):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - https URL built below
            if dest is None:
                return r.read()
            h = hashlib.sha256()
            with open(dest, "wb") as fh:
                while chunk := r.read(1 << 20):
                    h.update(chunk)
                    fh.write(chunk)
            return h.hexdigest()
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise ModelUnavailable(f"{url}: {e}") from e


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def ensure_model(spec: ClipSpec = SPEC, cache: Path | None = None, lock: Path = LOCK, offline: bool = False) -> Path:
    """Folder holding verified model files, downloading them if needed. Raises ModelUnavailable."""
    cache = cache or default_cache()
    locked = json.loads(lock.read_text()) if lock.exists() else {}
    entry = locked.get(spec.repo, {})
    rev = entry.get("revision")
    if not rev:
        if offline:
            raise ModelUnavailable("model has never been fetched and offline=True")
        rev = json.loads(_get(f"https://huggingface.co/api/models/{spec.repo}"))["sha"]
    folder = cache / spec.repo.replace("/", "--") / rev
    known = dict(entry.get("files", {}))
    for name in spec.files:
        path = folder / name
        if path.exists() and known.get(name) and _sha256(path) == known[name]:
            continue
        if offline:
            raise ModelUnavailable(f"{name} is not in the cache")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}")
        try:
            digest = _get(f"https://huggingface.co/{spec.repo}/resolve/{rev}/{name}", tmp)
            if known.get(name, digest) != digest:
                raise RuntimeError(f"{spec.repo}/{name}: checksum differs from models.lock.json, refusing to use it")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        known[name] = digest
    new = {"revision": rev, "files": known}
    if new != entry:
        locked[spec.repo] = new
        write_atomic(lock, json.dumps(locked, indent=2, sort_keys=True) + "\n")
    return folder


# ------------------------------------------------------------------ encoders


def preprocess(bgr: np.ndarray, spec: ClipSpec = SPEC) -> np.ndarray:
    """Pad to square on the mean colour, not centre-crop: tags are often near the edge of the frame."""
    s = spec.size
    h, w = bgr.shape[:2]
    r = s / max(h, w)
    nh, nw = max(1, round(h * r)), max(1, round(w * r))
    # Limit padding to a third of the frame; beyond that crop the long side a little instead.
    if min(nh, nw) < s * 2 // 3:
        r = (s * 2 // 3) / min(h, w)
        nh, nw = max(1, round(h * r)), max(1, round(w * r))
    x = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA if r < 1 else cv2.INTER_CUBIC)
    y0, x0 = max(0, (nh - s) // 2), max(0, (nw - s) // 2)
    x = x[y0 : y0 + s, x0 : x0 + s, ::-1].astype(np.float32) / 255
    x = (x - np.float32(spec.mean)) / np.float32(spec.std)
    out = np.zeros((s, s, 3), np.float32)  # zero is the mean colour after normalisation
    t, left = (s - x.shape[0]) // 2, (s - x.shape[1]) // 2
    out[t : t + x.shape[0], left : left + x.shape[1]] = x
    return out.transpose(2, 0, 1)


def _unit(v: np.ndarray) -> np.ndarray:
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


def _embedding_output(sess) -> str:
    names = [o.name for o in sess.get_outputs()]
    for want in ("image_embeds", "text_embeds"):
        if want in names:
            return want
    raise RuntimeError(f"model has no image_embeds/text_embeds output, only {names}")


class ImageEncoder:
    def __init__(self, folder: Path, spec: ClipSpec = SPEC, threads: int = 1):
        from .ocr import _session

        self.spec = spec
        self.sess = _session(Path(folder) / spec.vision, threads)
        self.out = _embedding_output(self.sess)

    def encode(self, images: list[np.ndarray]) -> np.ndarray:
        x = np.stack([preprocess(im, self.spec) for im in images])
        return _unit(self.sess.run([self.out], {"pixel_values": x})[0].astype(np.float32))


def encode_text(folder: Path, prompts: list[str], spec: ClipSpec = SPEC, threads: int = 4) -> np.ndarray:
    from tokenizers import Tokenizer

    from .ocr import _session

    tok = Tokenizer.from_file(str(Path(folder) / spec.tokenizer))
    tok.no_padding()
    tok.enable_truncation(77)
    sess = _session(Path(folder) / spec.text, threads)
    out, inputs = _embedding_output(sess), {i.name for i in sess.get_inputs()}
    vecs = []
    for p in prompts:  # one at a time: no padding, so no attention-mask differences between exports
        ids = np.array([tok.encode(p).ids], np.int64)
        feed = {"input_ids": ids}
        if "attention_mask" in inputs:
            feed["attention_mask"] = np.ones_like(ids)
        vecs.append(sess.run([out], feed)[0][0])
    return _unit(np.array(vecs, np.float32))


def text_vectors(folder: Path, spec: ClipSpec = SPEC) -> np.ndarray:
    """Embeddings of taxonomy.prompt_list(), cached next to the model."""
    path = Path(folder) / f"prompts-{taxonomy.prompts_id()}.npy"
    if path.exists():
        return np.load(path, allow_pickle=False)
    vecs = encode_text(folder, taxonomy.prompt_list(), spec)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.npy")
    np.save(tmp, vecs)
    os.replace(tmp, path)
    return vecs


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch and verify the image model.")
    ap.add_argument("--cache", type=Path)
    ap.add_argument("--required", action="store_true", help="exit 1 if the model cannot be fetched")
    a = ap.parse_args()
    try:
        folder = ensure_model(cache=a.cache)
        text_vectors(folder)
    except ModelUnavailable as e:
        print(f"image model unavailable, scans will skip themes: {e}", file=sys.stderr)
        return int(a.required)
    print(folder)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
