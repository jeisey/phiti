"""The writers' dictionary: who gets a story, how it is cited, and that the committed files hold together."""

import csv
import json

import pytest

from pipeline import config
from pipeline.lore import Lore

BLOG = "https://phillygraff.blogspot.com/2011/06/one-two.html"


def entry(name, lore="A story.", variants=(), sources=(BLOG,), meaning=None):
    return {"tagger_name": name, "name_variants": list(variants), "record_type": "photo", "lore": lore, "tag_meaning": meaning, "sources": list(sources)}


def book(*entries, **extra):
    return {"artists": {e["tagger_name"]: e for e in entries}, **extra}


def test_matches_names_and_listed_variants_but_never_lookalikes():
    lore = Lore(book(entry("ShamCow!"), entry("Low Level"), entry("REW", variants=["NEW"]), entry("Banjax", variants=["Rew"])), [])
    assert lore.of("SHAMCOW")["story"] == "A story."
    assert lore.of("NEW")["aka"] == ["REW"] and lore.of("REW")["aka"] == ["NEW"]  # its own entry, not Banjax's variant
    assert lore.of("LOWLVL") is None and lore.of("SHAMCOWS") is None and lore.of("") is None


def test_a_person_can_break_or_make_a_match(tmp_path):
    (tmp_path / "philly_graffiti_lore.json").write_text(json.dumps(book(entry("ACB"), entry("Low Level"))), encoding="utf-8")
    (tmp_path / "matches.csv").write_text("writer,entry,note\nACB,,somebody else\nLOWLVL,Low Level,same person\n", encoding="utf-8")
    lore = Lore.load(tmp_path)
    assert lore.of("ACB") is None and lore.of("LOWLVL")["aka"] == ["Low Level"]
    (tmp_path / "matches.csv").write_text("writer,entry,note\nLOWLVL,Low Lvel,typo\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Low Lvel"):
        Lore.load(tmp_path)


def test_no_dictionary_is_no_lore(tmp_path):
    assert Lore.load(tmp_path / "none").of("ACB") is None


def test_story_makes_sense_away_from_the_dictionary():
    lore = Lore(book(
        entry("ONE", "The June 4, 2011 post lists ONE with TWO. The June 5, 2011 post does too."),
        entry("TWO", "A 215 GRAFF page. The June 4, 2011 post lists TWO."),
        entry("SIX", "The June 4, 2011 post lists SIX.", sources=["https://streetsdept.com/2011/06/04/six/"]),
    ), [])  # fmt: skip
    assert lore.of("ONE")["story"] == "215 GRAFF’s June 4, 2011 post lists ONE with TWO. The June 5, 2011 post does too."
    assert lore.of("TWO")["story"] == "A 215 GRAFF page. The June 4, 2011 post lists TWO."
    assert lore.of("SIX")["story"] == "The June 4, 2011 post lists SIX."


def test_citations():
    page = "https://www.juxtapoz.com/news/magazine/"
    lore = Lore(book(source_locators=[{"url": page, "date": "2017-02-27", "locator": "Juxtapoz, Never One Day. The interview."}]), [])
    assert lore.cite(BLOG) == {"t": "215 GRAFF photo blog", "u": BLOG, "y": "2011"}
    assert lore.cite("https://www.inquirer.com/arts/irregular-20230422.html")["y"] == "2023"
    assert lore.cite("https://www.paradigmarts.org/blogs/news/99309191-streetsdeptturns5") == {"t": "Paradigm Gallery", "u": "https://www.paradigmarts.org/blogs/news/99309191-streetsdeptturns5"}
    assert lore.cite("https://example.org/a")["t"] == "example.org"
    assert lore.cite(page) == {"t": "Juxtapoz, Never One Day", "u": page, "y": "2017"}


def test_committed_dictionary_is_complete():
    lore = Lore.load(config.LORE_DIR)
    assert len(lore.entries) > 600
    for name, e in lore.entries.items():
        assert e["tagger_name"] == name and e["lore"].strip() and e["sources"], name
        assert all(u.startswith(("https://", "http://")) for u in e["sources"]), name
        if m := e["tag_meaning"]:
            assert m["kind"] in {"firsthand", "reported", "motif", "community"} and m["explanation"].strip(), name
            assert all(1 <= n <= len(e["sources"]) for n in m["source_numbers"]), name


def test_committed_site_carries_the_lore():
    """Every writer with an entry has it, and those a person ruled out do not."""
    lore = Lore.load(config.LORE_DIR)
    writers = json.loads((config.SITE_DIR / "writers.json").read_text(encoding="utf-8"))["writers"]
    assert {w["name"]: w.get("lore") for w in writers} == {w["name"]: lore.of(w["name"]) for w in writers}
    assert sum("lore" in w for w in writers) >= 10
    with (config.LORE_DIR / "matches.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            assert r["note"].strip(), f"say why: {r}"
