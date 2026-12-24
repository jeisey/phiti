"""Image embeddings, themes and similarity (against a stub with CLIP's input/output shapes), and the
OCR engine on rendered text (needs the rapidocr wheel; no network)."""

import json

import cv2
import numpy as np
import pytest

from pipeline.vision import clip, embed, probe, taxonomy
from pipeline.vision.scan import Analyzer, pack_vec, unpack_vec

# ------------------------------------------------------------------ taxonomy


def test_taxonomy_is_well_formed():
    ids = [t.id for t in taxonomy.THEMES]
    assert len(ids) == len(set(ids)) <= 24 and {t.group for t in taxonomy.THEMES} == {"style", "surface", "content"}
    assert taxonomy.manifest_themes()[0] == {"id": "tag", "label": "Tag", "group": "style"}
    assert taxonomy.theme_mask({"th": {"tag": 0.9, "brick": 0.2, "fence": 0.5}}) == 1 | 1 << ids.index("fence")
    assert taxonomy.theme_mask({}) == 0


def test_political_and_memorial_come_from_the_words():
    def shown(text, g=0.9, c=0.9, th=None):
        return taxonomy.themes_of({"th": th or {}, "reads": [{"t": text, "c": c, "g": g, "b": [0, 0, 1, 1]}]})

    assert shown("FREE PALESTINE") == {"political"} == shown("A.C.A.B.")
    assert shown("R.I.P. KADA") == {"memorial"} == shown("REST IN PEACE JO")
    assert shown("POLICE PARKING", g=0.1) == set() == shown("REZO", th={"political": 0.99, "memorial": 0.99})
    assert shown("TRIP") == set() == shown("RIP", c=0.3)


def unit(x):
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


def test_a_theme_is_quiet_until_it_has_been_taught():
    prompts = taxonomy.prompt_list()
    text = unit(np.random.default_rng(0).normal(size=(len(prompts), 512)) * 0.3 + 1.0)
    at = {p: i for i, p in enumerate(prompts)}
    img = text[[at[taxonomy.THEMES[0].prompts[0]]]]
    assert taxonomy.Scorer(text, {}).rows(img)[0][0] == {}
    toward = np.append(img[0] * 10, -9.0)  # yes for vectors within about 0.9 of this one
    assert taxonomy.Scorer(text, {"tag": toward}).rows(img)[0][0] == {"tag": 0.95}
    s = taxonomy.Scorer(text, {})
    good, bad = (text[[at[taxonomy.QUALITY[k][0][0]]]] for k in ("piece", "blank"))
    assert s.interest(good)[0] > s.interest(bad)[0]


def test_teaching_finds_the_line_and_is_measured_on_photos_it_did_not_see(tmp_path):
    rng = np.random.default_rng(1)
    common, brick = unit(rng.normal(size=512)), unit(rng.normal(size=512))
    yes = np.arange(200) % 4 == 0
    x = unit(common + 0.25 * yes[:, None] * brick + 0.02 * rng.normal(size=(200, 512)))
    rows = [{"k": str(i), "y": {"brick": int(y), **({"gate": 1} if i < 3 else {})}, "e": pack_vec(v)} for i, (y, v) in enumerate(zip(yes, x, strict=True))]
    labels = tmp_path / "labels.jsonl"
    labels.write_text("\n".join(json.dumps(r) for r in rows))
    weights, report = probe.train({"brick": unit(brick + 0.5 * unit(rng.normal(size=512))), "gate": common}, labels)
    assert list(weights) == ["brick"]  # three examples of a gate teach nothing
    assert report[0]["yes"] == 50 and report[0]["ap"] > 0.95 and report[0]["right"] >= 0.9 * report[0]["shown"]
    probe.save(weights, tmp_path / "w.npz")
    w = probe.load(tmp_path / "w.npz")["brick"]
    fresh = unit(common + 0.25 * yes[:, None] * brick + 0.02 * rng.normal(size=(200, 512)))
    assert ((fresh @ w[:-1] + w[-1] > 0) == yes).mean() > 0.95


def test_the_shipped_rules_come_from_the_shipped_labels():
    taught, ids = probe.load(), {t.id for t in taxonomy.THEMES}
    asked = {t for line in probe.LABELS.read_text().splitlines() for t in json.loads(line)["y"]}
    assert set(taught) == asked == ids - set(taxonomy.WORDS)
    assert all(w.shape == (513,) and np.isfinite(w).all() for w in taught.values())


# ------------------------------------------------------------------ embedding backend on a stub


@pytest.fixture(scope="module")
def stub(tmp_path_factory):
    pytest.importorskip("onnx")
    pytest.importorskip("tokenizers")
    from .stub_clip import build

    return build(tmp_path_factory.mktemp("clip"))


def test_preprocess_keeps_the_whole_frame():
    img = np.zeros((300, 400, 3), np.uint8)
    img[:, :20] = (0, 0, 255)  # a red strip at the left edge survives (centre-crop would lose it)
    x = clip.preprocess(img)
    assert x.shape == (3, 224, 224) and x.dtype == np.float32
    assert x[0, 112, 2] > 1.5 and x[2, 112, 2] < 0
    assert clip.preprocess(np.zeros((100, 2000, 3), np.uint8)).shape == (3, 224, 224)


def test_analyzer_with_the_image_model(stub):
    a = Analyzer(1, str(stub))
    ok, buf = cv2.imencode(".jpg", np.random.default_rng(0).integers(0, 255, (300, 400, 3), np.uint8))
    rows = a([("a" * 32, buf.tobytes()), ("b" * 32, b"not a photo"), ("c" * 32, buf.tobytes())])
    assert [r["st"] for r in rows] == ["ok", "error", "ok"]
    for r in (rows[0], rows[2]):
        assert isinstance(r["th"], dict) and 0 <= r["q"] <= 1 and unpack_vec(r["e"]).shape == (512,)
        json.dumps(r)
    assert "e" not in rows[1] and list(stub.glob("prompts-*.npy"))


def test_missing_model_is_not_fatal(tmp_path, monkeypatch):
    def no_network(*_a, **_k):
        raise clip.ModelUnavailable("blocked")

    monkeypatch.setattr(clip, "_get", no_network)
    with pytest.raises(clip.ModelUnavailable):
        clip.ensure_model(cache=tmp_path, lock=tmp_path / "lock.json")
    row = Analyzer(1, None)([("a" * 32, cv2.imencode(".jpg", np.zeros((64, 64, 3), np.uint8))[1].tobytes())])[0]
    assert row["st"] == "ok" and "th" not in row and "q" not in row and "e" not in row


def test_model_is_pinned_on_first_fetch_and_verified_after(tmp_path, monkeypatch):
    import hashlib

    served = {n: f"bytes of {n}".encode() for n in clip.SPEC.files}
    calls = []

    def get(url, dest=None):
        calls.append(url)
        if dest is None:
            return json.dumps({"sha": "c0ffee"}).encode()
        assert "/resolve/c0ffee/" in url
        body = next(v for k, v in served.items() if url.endswith(k))
        dest.write_bytes(body)
        return hashlib.sha256(body).hexdigest()

    monkeypatch.setattr(clip, "_get", get)
    lock = tmp_path / "lock.json"
    folder = clip.ensure_model(cache=tmp_path / "a", lock=lock)
    entry = json.loads(lock.read_text())[clip.SPEC.repo]
    assert entry["revision"] == "c0ffee" and set(entry["files"]) == set(clip.SPEC.files)
    n = len(calls)
    assert clip.ensure_model(cache=tmp_path / "a", lock=lock, offline=True) == folder and len(calls) == n
    served[clip.SPEC.vision] = b"something else"
    with pytest.raises(RuntimeError, match="checksum"):
        clip.ensure_model(cache=tmp_path / "b", lock=lock)
    (folder / clip.SPEC.vision).write_bytes(b"tampered")
    with pytest.raises(clip.ModelUnavailable):
        clip.ensure_model(cache=tmp_path / "a", lock=lock, offline=True)


# ------------------------------------------------------------------ stored vectors


def test_vectors_survive_packing():
    v = unit(np.random.default_rng(0).normal(size=512)).astype(np.float32)
    assert np.abs(unpack_vec(pack_vec(v)) - v).max() < 1e-3


def test_projection_is_frozen_and_keeps_neighbours(tmp_path, city):
    owner = city(1200)
    keys = sorted(owner)
    rng = np.random.default_rng(0)
    centres = rng.normal(size=(60, 512))
    which = rng.integers(0, 60, 1200)
    x = unit(centres[which] + 0.5 * rng.normal(size=(1200, 512)) + 2.0).astype(np.float32)
    raw = dict(zip(keys, x, strict=True))
    assert not embed.add({k: raw[k] for k in keys[:50]}, owner, tmp_path) and not (tmp_path / "emb").exists()
    assert embed.add({k: raw[k] for k in keys[:900]}, owner, tmp_path)
    proj = (tmp_path / "projection.npz").read_bytes()
    assert embed.add({k: raw[k] for k in keys[900:]}, owner, tmp_path) and proj == (tmp_path / "projection.npz").read_bytes()
    small = {}
    for y in {r.year for r in owner.values()}:
        part = embed.load(tmp_path / "emb" / f"{y}.npz")
        assert list(part) == sorted(part) and all(owner[k].year == y for k in part)
        small |= part
    assert set(small) == set(keys)
    v = np.stack([small[k] for k in keys])
    assert v.dtype == np.int8 and v.shape == (1200, 96)
    of = dict(zip(keys, which, strict=True))
    near = embed.neighbours(keys, v, {})
    assert np.mean([of[k] == of[j] for k in keys for j, _ in near[k]]) > 0.95


def test_neighbours_leave_out_the_same_photo_group():
    keys = list("abcdef")
    v = np.array([[1, 0], [1, 0], [0.99, 0.1], [0, 1], [0.1, 1], [-1, 0]], np.float32)
    n = embed.neighbours(keys, v, {"a": 1, "b": 1, "c": 2}, k=3)
    assert [k for k, _ in n["a"]] == ["c", "e", "d"] and "a" not in dict(n["b"])


# ------------------------------------------------------------------ OCR


@pytest.fixture(scope="module")
def ocr():
    pytest.importorskip("rapidocr")
    from pipeline.vision.ocr import Ocr

    return Ocr(threads=2)


def wall(text="", size=(768, 1024), org=(260, 420), scale=5, colour=(20, 20, 20)):
    rng = np.random.default_rng(0)
    img = np.clip(rng.normal(170, 8, (*size, 3)), 0, 255).astype(np.uint8)
    if text:
        cv2.putText(img, text, org, cv2.FONT_HERSHEY_DUPLEX, scale, colour, 14, cv2.LINE_AA)
    return img


def test_ocr_reads_a_plain_tag_where_it_is(ocr):
    reads = ocr.read(wall("REZO"))
    r = reads[0]
    assert r["t"] == "REZO" and r["c"] > 0.8
    x, y, w, h = r["b"]
    (tw, th), _ = cv2.getTextSize("REZO", cv2.FONT_HERSHEY_DUPLEX, 5, 14)
    assert abs(x - 260 / 1024) < 0.05 and abs(w - tw / 1024) < 0.08
    assert y < (420 - th / 2) / 768 < y + h and all(0 <= v <= 1 for v in r["b"])


def test_ocr_is_quiet_on_a_blank_wall(ocr):
    assert ocr.read(wall()) == []


def test_boxes_are_in_upright_coordinates(ocr):
    """End to end: a sideways-stored photo with an EXIF tag gives a box on the photo as displayed."""
    import io

    from PIL import Image

    upright = wall("REZO", org=(60, 180), scale=4)
    stored = cv2.rotate(upright, cv2.ROTATE_90_COUNTERCLOCKWISE)  # what a phone held sideways writes
    e = Image.Exif()
    e[0x0112] = 6
    buf = io.BytesIO()
    Image.fromarray(stored[:, :, ::-1]).save(buf, "JPEG", quality=92, exif=e)
    row = Analyzer(2, None)([("a" * 32, buf.getvalue())])[0]
    assert (row["w"], row["h"]) == (1024, 768)
    r = row["reads"][0]
    assert r["t"] == "REZO" and r["b"][0] < 0.12 and r["b"][1] < 0.2


def test_vote():
    from pipeline.vision.ocr import vote

    t, c, alts = vote([("REZO", 0.9), ("REZO", 0.8), ("REZD", 0.9), ("PEZQ", 0.7), ("", 0.0)])
    assert t == "REZO" and 0.4 < c < 0.8 and alts[0][0] == "REZD"
    assert vote([("REZO", 1.0)] * 3)[1] == pytest.approx(1.0) and vote([("", 0), ("--", 0.9)]) == ("", 0.0, [])
