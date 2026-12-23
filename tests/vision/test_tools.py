"""evaluate.py and contact_sheet.py: the tools a person uses to check the scanner."""

import csv
import json

import cv2
import numpy as np
import pytest
from PIL import Image

from pipeline.vision import contact_sheet, evaluate
from pipeline.vision.scan import cache_path


def hit(k, c):
    return [k, c, [0.1, 0.1, 0.5, 0.2]]


def writer(name, *hits):
    return {"slug": name.lower(), "name": name, "variants": [], "hits": [list(h) for h in hits]}


def test_score_separates_wrong_writer_from_wrong_spelling(photo, tmp_path):
    f = tmp_path / "labels.csv"
    f.write_text("media_key,labels,sheet_number\na,REZO|kaos,1\nb,RUGXADI,2\nc,,3\nd,REN,4\nnever-scanned,REZO,5\n")
    labels = evaluate.read_labels(f)
    assert labels["a"] == {"REZO", "KAOS"} and labels["c"] == set()
    scan = {"a": photo("a", ("REZD", 0.8, ("REZO", 0.3))), "b": photo("b", "RUGRADI"), "c": photo("c", "REZO"), "d": photo("d", "REM")}
    said = {"writers": [writer("REZO", hit("a", 0.9), hit("c", 0.6), hit("never-scanned", 0.9)), writer("RUGRADI", hit("b", 0.8)), writer("REM", hit("d", 0.8))]}
    s = evaluate.score(labels, said, scan)
    assert s["photos"] == 4 and s["names_on_walls"] == 4 and s["of_which_known_writers"] == 2
    # REZO on `a` is right; RUGRADI for RUGXADI is the right writer misspelt; REM for REN is wrong; `c` has no name at all.
    low, high = s["attribution"]["0.5"], s["attribution"]["0.75"]
    assert (low["hits"], low["precision"], low["precision_exact_spelling"]) == (4, 0.5, 0.25)
    assert (high["hits"], high["precision"], high["recall_known_writers"]) == (3, 0.667, 1.0)
    assert s["ocr"] == {"exact_first_read": 0.0, "exact_any_read": 0.25, "within_tolerance": 0.5}
    assert [(k, n) for k, n, *_ in evaluate.mistakes(labels, said)] == [("d", "REM"), ("c", "REZO")]


def test_score_with_nothing_attributed(photo):
    s = evaluate.score({"a": {"REZO"}}, {"writers": []}, {"a": photo("a")})
    assert s["attribution"]["0.5"]["precision"] is None and s["attribution"]["0.5"]["recall_all_names"] == 0


def test_calibration_corrects_overconfidence():
    rng = np.random.default_rng(0)
    z = rng.uniform(0, 4, 2000)  # the scanner says 50% to 98%
    truth = rng.random(2000) < 1 / (1 + np.exp(-(0.5 * z - 0.5)))
    slope, offset = evaluate.fit_platt(list(zip(z, truth, strict=True)))
    assert slope == pytest.approx(0.5, abs=0.1) and offset == pytest.approx(-0.5, abs=0.2)
    assert evaluate.fit_platt([]) == (1.0, 0.0)


def test_contact_sheet(photo, tmp_path, monkeypatch):
    """Runs from cached photos only. One is missing (a key with no URL) and one is not an image."""
    cache = tmp_path / "photos"
    bodies = {"a" * 32: cv2.imencode(".jpg", np.full((300, 400, 3), 90, np.uint8))[1].tobytes(), "b" * 32: b"not an image"}
    for k, body in bodies.items():
        p = cache_path(cache, k)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)
    keys = [*bodies, "../nope"]
    rows = {k: photo(k, "REZO") for k in keys}
    monkeypatch.setattr(contact_sheet, "load_scan", lambda: rows)
    monkeypatch.setattr(contact_sheet, "VISION", tmp_path)
    (tmp_path / "writers.json").write_text(json.dumps({"writers": [writer("REZO", *(hit(k, 0.9) for k in keys))]}))
    size = (4 * contact_sheet.CELL, contact_sheet.PHOTO_H + contact_sheet.TEXT_H)

    def green(path):
        im = np.asarray(Image.open(path).convert("RGB")).astype(int)
        assert im.shape[1::-1] == size
        return ((im[..., 1] > 180) & (im[..., 0] < 90) & (im[..., 2] < 90)).sum()

    base = ["--sample", "10", "--cache-dir", str(cache)]
    assert contact_sheet.main([*base, "--writer", "rezo", "--out", str(tmp_path / "s1")]) == 0
    assert green(tmp_path / "s1/sheet-01.jpg") > 200
    with open(tmp_path / "s1/to-label.csv", newline="") as fh:
        assert {r["media_key"] for r in csv.DictReader(fh)} == set(keys)
    # --blind must not give the machine's answer away
    assert contact_sheet.main([*base, "--blind", "--out", str(tmp_path / "s2")]) == 0
    assert green(tmp_path / "s2/sheet-01.jpg") == 0
    with pytest.raises(SystemExit):
        contact_sheet.main([*base, "--writer", "nobody", "--out", str(tmp_path / "s3")])
