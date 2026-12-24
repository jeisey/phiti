import json
import random

import pytest

from pipeline.vision.attribute import NameIndex, NoiseModel, Overrides, attribute, canon, distance, load_overrides, lookalikes, names_in_line, to_json
from pipeline.vision.lexicon import COMMON, SIGN
from pipeline.vision.safety import scrub


def names(res):
    return {w.name: w for w in res.writers}


def wall(city, photo, spec, **kw):
    """spec: list of (read, count). Each sighting gets its own corner and day."""
    owner, rows = {}, {}
    n = 0
    for text, count in spec:
        part = city(count, start=n, **kw)
        n += count
        owner |= part
        rows |= {k: photo(k, text) for k in part}
    return rows, owner


# ------------------------------------------------------------------ recurrence


def test_a_name_that_travels_is_a_writer(city, photo):
    rows, owner = wall(city, photo, [("REZO", 6)])
    w = names(attribute(rows, owner))["REZO"]
    assert w.slug == "rezo" and len(w.hits) == 6
    for _, conf, box in w.hits:
        assert 0.5 <= conf <= 1 and len(box) == 4 and box[2] > 0 and box[3] > 0


def test_a_name_seen_twice_is_not(city, photo):
    rows, owner = wall(city, photo, [("REZO", 2)])
    assert not attribute(rows, owner).writers


def test_one_address_is_a_sign_not_a_writer(city, photo):
    rows, owner = wall(city, photo, [("NOVAKS", 9)], spread=0.0)
    res = attribute(rows, owner)
    assert not res.writers and "place" in res.rejected["NOVAKS"][0]


def test_one_day_is_not_enough(city, photo):
    rows, owner = wall(city, photo, [("REZO", 5)], at="2020-05-05")
    assert attribute(rows, owner).rejected["REZO"][0] == "one day only"


def test_near_identical_photos_of_a_spot_count_once(city, photo):
    owner = city(5, spread=0.0)
    rows = {k: photo(k, "REZO", ph=f"{0xABCDEF0123456789 ^ (1 << i):016x}") for i, k in enumerate(owner)}
    assert not attribute(rows, owner).writers
    # The same upload filed at five addresses is still one sighting.
    owner = city(5)
    rows = {k: photo(k, "REZO", ph="abcdef0123456789") for k in owner}
    assert not attribute(rows, owner).writers


# ------------------------------------------------------------------ merging


def test_misreads_fold_into_the_name(city, photo):
    rows, owner = wall(city, photo, [("REZO", 12), ("REZ0", 3), (("REZD", 0.7), 2)])
    w = names(attribute(rows, owner))
    assert list(w) == ["REZO"] and len(w["REZO"].hits) == 17
    assert ("REZ0", 3) in w["REZO"].variants


@pytest.mark.parametrize("a, b", [("REN", "REM"), ("OVA", "DVA"), ("SEEN", "SEEK"), ("KAOS", "KAPS"), ("MOSK", "MOSH")])
def test_similar_names_stay_apart(city, photo, a, b):
    rows, owner = wall(city, photo, [(a, 9), (b, 7)])
    w = names(attribute(rows, owner))
    assert {canon(a), canon(b)} <= set(w)
    assert len(w[a].hits) == 9 and len(w[b].hits) == 7


def test_long_names_one_letter_apart_are_one_writer(city, photo):
    rows, owner = wall(city, photo, [("RUGXADI", 9), ("RUGRADI", 8), ("GIISRU", 6), ("GISRU", 6)])
    w = names(attribute(rows, owner))
    assert set(w) == {"RUGXADI", "GIISRU"} and len(w["RUGXADI"].hits) == 17
    res = attribute(rows, owner, overrides=Overrides(split={("RUGRADI", "RUGXADI")}))
    assert {"RUGXADI", "RUGRADI"} <= set(names(res)) and [(a.name, b.name) for a, b in lookalikes(res.writers)] == [("RUGXADI", "RUGRADI")]


def test_three_letter_names_never_absorb_a_neighbour(city, photo):
    rows, owner = wall(city, photo, [("REN", 30), ("REM", 1), ("RFN", 1), ("REH", 2)])
    assert len(names(attribute(rows, owner))["REN"].hits) == 30


def test_a_read_between_two_names_goes_to_neither(city, photo):
    rows, owner = wall(city, photo, [("COREX", 9), ("DOREX", 8), (("OOREX", 0.6), 1)])
    w = names(attribute(rows, owner))
    assert sorted(len(x.hits) for x in w.values()) == [8, 9]


def test_distance_prefers_confusable_shapes():
    assert distance("REZO", "REZD") < 0.5 < distance("REZO", "REZK")
    assert distance("SEEN", "SEN") < 0.5
    assert distance("REZO", "REZO") == 0
    assert NameIndex(["REN"]).near("REM") == []
    assert NameIndex(["CORNER"]).near("CORMER")[0][1] == "CORNER"


def test_name_is_shown_as_written(city, photo):
    rows, owner = wall(city, photo, [("WUUUP", 6), ("R3ZO", 4), ("REZO", 3)])
    w = {x.slug: x.name for x in attribute(rows, owner).writers}
    assert w == {"wuup": "WUUUP", "rezo": "REZO"}


def test_two_word_name_is_one_writer(city, photo):
    rows, owner = wall(city, photo, [("CORM VEXO", 6)])
    w = names(attribute(rows, owner))
    assert list(w) == ["CORM VEXO"] and w["CORM VEXO"].slug == "corm-vexo"


def test_splitting_a_line():
    one = lambda t: [n for n, _ in names_in_line(t, [0, 0, 0.4, 0.1])]  # noqa: E731
    assert one("R E Z O") == ["REZO"] and one("SEGA ONE") == ["SEGA"] and one("REZO KAOS") == ["REZO", "KAOS"]
    (_, a), (_, b) = names_in_line("REZO KAOS", [0.1, 0.2, 0.45, 0.1])
    assert a[0] == 0.1 and a[0] + a[2] < b[0] and b[0] + b[2] == pytest.approx(0.55, abs=1e-3)


# ------------------------------------------------------------------ noise and signage


def test_favourite_noise_strings_are_not_names():
    counts = {"REZO": 6, "JUL": 6, "JULU": 5, "LUL": 9, "ULU": 8, "JLU": 7, "LUJ": 9, "UJL": 8, "LJU": 7, "ULJ": 9, "JUJ": 6, "LUU": 8}
    m = NoiseModel(counts)
    assert m.expected("JUL") > 1 > m.expected("REZO")


def test_noise_does_not_become_names_when_there_is_a_lot_of_it(city, photo):
    """Sixty thousand random scraps from a machine with strong letter habits, and a few real names."""
    rng = random.Random(1)
    letters = "AEILOUJRTNSC"
    owner = city(20_000, spread=0.0005)
    rows = {k: photo(k, *("".join(rng.choices(letters, weights=range(12, 0, -1), k=rng.choice((3, 4, 5)))) for _ in range(3))) for k in owner}
    for name, n in (("VEXOK", 12), ("REZO", 20), ("BUSK", 15)):
        for k in rng.sample(sorted(owner), n):
            rows[k] = photo(k, name)
    got = names(attribute(rows, owner))
    assert {"VEXOK", "REZO", "BUSK"} <= set(got) and len(got) <= 5


@pytest.mark.parametrize("text", ["NO PARKING", "PARKING", "FOR RENT", "MARIOS PIZZA", "215-555-0142", "ABC1234", "19123", "III", "LIIL", "HH"])
def test_signage_and_junk_never_become_writers(city, photo, text):
    rows, owner = wall(city, photo, [(text, 20)])
    assert not attribute(rows, owner).writers


def test_street_name_signs(city, photo):
    rows, owner = wall(city, photo, [("GIRARD", 12)], address="1200 W GIRARD AVE")
    assert not attribute(rows, owner, frozenset({"GIRARD"})).writers
    rows, owner = wall(city, photo, [("GIRARD", 12)])  # far from Girard Ave: somebody writes it
    assert names(attribute(rows, owner, frozenset({"GIRARD"})))


def test_common_words_are_not_writers_unless_a_person_says_so(city, photo):
    assert "GHOST" not in COMMON | SIGN and "PEACE" in COMMON
    rows, owner = wall(city, photo, [("PEACE", 40), ("ONE WAY", 30), ("GHOST", 5)])
    assert set(names(attribute(rows, owner))) == {"GHOST"}
    assert set(names(attribute(rows, owner, overrides=Overrides(rename={"PEACE": "Peace"})))) == {"GHOST", "Peace"}


@pytest.mark.parametrize("text, whole", [("REE", "FREE"), ("ARKING", "PARKING"), ("PALESTIN", "PALESTINE")])
def test_worn_ordinary_words_are_not_names(city, photo, text, whole):
    rows, owner = wall(city, photo, [(text, 8), (whole, 20)])
    res = attribute(rows, owner)
    assert not res.writers and res.rejected[text][0] == f"piece of {whole}"
    # Where the whole word is not around, there is no reason to doubt the name.
    rows, owner = wall(city, photo, [(text, 8)])
    assert text in names(attribute(rows, owner))


@pytest.mark.parametrize("text", ["DONOT", "FREEGAZA", "GOBIRDS"])
def test_two_ordinary_words_read_as_one_are_not_a_name(city, photo, text):
    rows, owner = wall(city, photo, [(text, 8)])
    assert not attribute(rows, owner).writers


def test_first_names_need_a_person_to_vouch_for_them(city, photo):
    rows, owner = wall(city, photo, [("ANDREW", 20), ("REZO", 5)])
    assert set(names(attribute(rows, owner))) == {"REZO"}
    assert set(names(attribute(rows, owner, overrides=Overrides(rename={"ANDREW": "ANDREW"})))) == {"ANDREW", "REZO"}


def test_a_word_in_a_sentence_over_several_lines_is_not_a_name(city, photo):
    """Nobody's name should be lifted out of a message about them."""
    owner = city(6)
    line = lambda t, y: {"t": t, "c": 0.95, "b": [0.2, y, 0.3, 0.1], "g": 0.9}  # noqa: E731
    rows = {k: {**photo(k, "X"), "reads": [line("SMEDLEY", 0.3), line("THEY LIKE", 0.42), line("NOTHING", 0.54)]} for k in owner}
    res = attribute(rows, owner)
    assert not res.writers and "part of a sentence" in {why for why, _ in res.rejected.values()}
    # An everyday word in a two-line name is not a sentence.
    rows = {k: {**photo(k, "X"), "reads": [line("BIG", 0.3), line("SMEDLEY", 0.42)]} for k in owner}
    assert list(names(attribute(rows, owner))) == ["BIG SMEDLEY"]


def test_blocked_term_never_becomes_a_writer(city, photo, blocked):
    rows, owner = wall(city, photo, [("BLORGEN", 9), ("BL0RGEN", 9)])
    assert not attribute(rows, owner).writers


# ------------------------------------------------------------------ runners-up


def test_runner_up_needs_an_established_name(city, photo):
    alt = (("PEZQ", 0.5, ("REZO", 0.35)), 4)
    rows, owner = wall(city, photo, [alt])
    assert "REZO" not in names(attribute(rows, owner))
    rows, owner = wall(city, photo, [("REZO", 20), alt])
    hits = names(attribute(rows, owner))["REZO"].hits
    assert len(hits) > 20 and all(len(b) == 4 for _, _, b in hits)


# ------------------------------------------------------------------ corrections


def test_overrides(city, photo, tmp_path):
    rows, owner = wall(city, photo, [("REZO", 9), ("KAOS", 7), ("VEXA", 6), ("VEXAR", 2)])
    f = tmp_path / "overrides.csv"
    f.write_text("action,name,target,note\nreject,kaos,,a shop\nmerge,VEXA,REZO,same hand\nrename,REZO,Rezo One,\n")
    w = names(attribute(rows, owner, overrides=load_overrides(f)))
    assert "Rezo One" in w and "KAOS" not in w and "VEXA" not in w
    assert len(w["Rezo One"].hits) >= 15 and w["Rezo One"].slug == "rezo-one"


def test_rejected_name_takes_its_misreadings_with_it(city, photo, tmp_path):
    """Contract section 3: `hidden` lists every spelling tied to a rejected name, so that scrub can
    remove them all from the words shown on photos."""
    f = tmp_path / "overrides.csv"
    f.write_text("action,name,target,note\nreject,Rezo,,\nmerge,REZOE,REZO,\n")
    rows, owner = wall(city, photo, [("REZO", 12), (("REZD", 0.7), 2), ("REZOE", 3), ("KAOS", 6)])
    res = attribute(rows, owner, overrides=load_overrides(f))
    assert set(names(res)) == {"KAOS"} and res.hidden == ["REZD", "REZO", "REZOE"]
    assert json.loads(to_json(res))["hidden"] == res.hidden
    for text in ("REZOE LIVES", "REZD LIVES", "R E Z O LIVES", "REZ0 LIVES"):
        assert scrub(text, reject=set(res.hidden)) == "LIVES"
    # Without a rejection there is nothing to hide, and the key is left out.
    assert "hidden" not in json.loads(to_json(attribute(rows, owner)))


def test_rejecting_two_word_renamed_and_merged_names(city, photo):
    rows, owner = wall(city, photo, [("BIG REZO", 6), ("KAOS", 6)])
    res = attribute(rows, owner, overrides=Overrides(reject={"BIGREZO"}))
    assert set(names(res)) == {"KAOS"} and "BIGREZO" in res.hidden
    res = attribute(rows, owner, overrides=Overrides(rename={"KAOS": "Kaos One"}, reject={"KAOSONE"}))
    assert "Kaos One" not in names(res) and {"KAOS", "KAOSONE"} <= set(res.hidden)
    # Rejecting only the spelling that was merged in: its photos go, the writer stays.
    rows, owner = wall(city, photo, [("REZO", 6), ("VEXA", 5)])
    res = attribute(rows, owner, overrides=Overrides(merge={"VEXA": "REZO"}, reject={"VEXA"}))
    assert len(names(res)["REZO"].hits) == 6 and res.hidden == ["VEXA"]


def test_dropping_single_photos(city, photo, tmp_path):
    rows, owner = wall(city, photo, [("REZO", 7), ("KAOS", 4)])
    mine = [k for k, r in rows.items() if r["reads"][0]["t"] == "REZO"]
    f = tmp_path / "overrides.csv"
    f.write_text(f"action,name,target,note\ndrop,REZO,{owner[mine[0]].id},a poster\ndrop,Rezo,https://d17aqltn7cihbm.cloudfront.net/uploads/large_{mine[1]},\n")
    w = names(attribute(rows, owner, overrides=load_overrides(f)))
    assert {k for k, _, _ in w["REZO"].hits} == set(mine[2:]) and len(w["KAOS"].hits) == 4
    # Too few left, or nothing: not a writer any more.
    assert "REZO" not in names(attribute(rows, owner, overrides=Overrides(drop={("REZO", k) for k in mine})))
    res = attribute(rows, owner, overrides=Overrides(drop={("REZO", k) for k in mine[:5]}))
    assert "REZO" not in names(res)


def test_a_renamed_misreading_takes_in_the_right_spelling(city, photo):
    rows, owner = wall(city, photo, [("HELROCH", 6), ("HELROCK", 5), ("HEGROCK", 4), ("COMERA", 6), ("CAMERA", 9)])
    o = Overrides(rename={"HELROCH": "HELROCK", "COMERA": "CAMERA"}, merge={"HEGROCK": "HELROCK"})
    w = attribute(rows, owner, overrides=o).writers
    assert sorted((x.name, len(x.hits)) for x in w) == [("CAMERA", 6), ("HELROCK", 15)]  # the nine are signs


def test_split_keeps_a_variant_out(city, photo):
    rows, owner = wall(city, photo, [("REZO", 12), (("REZD", 0.7), 2)])
    assert len(names(attribute(rows, owner))["REZO"].hits) == 14
    o = Overrides(split={("REZD", "REZO")})
    assert len(names(attribute(rows, owner, overrides=o))["REZO"].hits) == 12


def test_bad_overrides_are_reported(tmp_path):
    f = tmp_path / "overrides.csv"
    for body in ("merge,REZO,,", "drop,REZO,,", "explode,REZO,,", "merge,A1B,C1D,\nmerge,C1D,A1B,"):
        f.write_text("action,name,target,note\n" + body + "\n")
        with pytest.raises(ValueError):
            load_overrides(f)


# ------------------------------------------------------------------ output


def test_output_matches_the_contract(city, photo):
    rows, owner = wall(city, photo, [("REZO", 6), ("KAOS", 5)])
    gone = next(iter(city(1, start=50)))
    owner |= city(2, start=50)
    rows[gone] = {"k": gone, "st": "gone", "mv": "1"}
    res = attribute(rows, owner)
    d = json.loads(to_json(res, now="2026-01-01T00:00:00+00:00"))
    assert d["v"] == 1 and d["coverage"] == {"photos": 13, "scanned": 11, "gone": 1, "readable": 11, "attributed": 11}
    for w in d["writers"]:
        assert set(w) == {"slug", "name", "variants", "hits"}
        for k, c, b in w["hits"]:
            assert k in owner and 0.5 <= c <= 1 and all(0 <= v <= 1 for v in b) and b[2] > 0 and b[3] > 0
    assert to_json(attribute(rows, owner), now="x") == to_json(attribute(dict(reversed(rows.items())), owner), now="x")


# ------------------------------------------------------------------ paint and print


def test_print_and_shop_words_are_never_writers(city, photo):
    def marked(text, n, g):
        rows, owner = wall(city, photo, [(text, n)])
        for r in rows.values():
            for x in r["reads"]:
                x["g"] = g
        return names(attribute(rows, owner))

    assert list(marked("MASSAGE", 30, 0.08)) == []  # not in any word list, but plainly a sign
    assert list(marked("REZO", 6, 0.93)) == ["REZO"]
    assert "CASH" in SIGN and list(marked("CASH", 12, 0.95)) == []  # however painted it looks
    assert list(marked("LOVE", 40, 0.99)) == []


def test_neat_lettering_counts_when_the_name_looks_painted_on_the_whole(city, photo):
    def seen(*looks):
        rows, owner = wall(city, photo, [("REZO", len(looks))])
        for r, g in zip(rows.values(), looks, strict=True):
            r["reads"][0]["g"] = g
        return attribute(rows, owner)

    w = names(seen(0.9, 0.8, 0.7, 0.6, 0.4, 0.3, 0.1))
    assert len(w["REZO"].hits) == 6  # the last one is plainly a sign
    res = seen(0.9, 0.6, 0.45, 0.4, 0.3, 0.3, 0.25)
    assert not res.writers and res.rejected["REZO"][0] == "looks printed"


def test_a_name_on_two_lines_is_one_writer(city, photo):
    owner = city(9)
    rows = {}
    for i, k in enumerate(owner):
        a, b = {"t": "PRAZE", "c": 0.95, "b": [0.2, 0.30, 0.3, 0.1], "g": 0.9}, {"t": "DOBLIN", "c": 0.95, "b": [0.2, 0.42, 0.35, 0.1], "g": 0.9}
        rows[k] = {**photo(k, "X"), "reads": [b, a] if i < 7 else [b]}  # twice the first word was not read
    w = names(attribute(rows, owner))
    assert list(w) == ["PRAZE DOBLIN"] and len(w["PRAZE DOBLIN"].hits) == 9
    whole = max(w["PRAZE DOBLIN"].hits, key=lambda h: h[2][3])[2]
    assert whole[1] == 0.3 and whole[3] == pytest.approx(0.22)  # the box covers both lines


def test_misread_halves_of_a_two_word_name_are_the_same_writer(city, photo):
    owner = city(24)
    line = lambda t, y: {"t": t, "c": 0.95, "b": [0.2, y, 0.3, 0.1], "g": 0.9}  # noqa: E731
    rows = {k: {**photo(k, "X"), "reads": [line("PRAZE", 0.3), line("DOBLIN" if i < 20 else "DOBLIH", 0.42)]} for i, k in enumerate(owner)}
    w = names(attribute(rows, owner))
    assert list(w) == ["PRAZE DOBLIN"] and len(w["PRAZE DOBLIN"].hits) == 24


def test_two_names_read_from_the_same_paint_are_one_writer(city, photo):
    owner = city(30)
    at = lambda t, x, w: {"t": t, "c": 0.95, "b": [x, 0.3, w, 0.1], "g": 0.9}  # noqa: E731
    def seen(second):  # noqa: E306
        rows = {k: {**photo(k, "X"), "reads": [at("KAVEXOR", 0.1, 0.4), *([second] if i < 8 else [])]} for i, k in enumerate(owner)}
        return attribute(rows, owner)
    res = seen(at("XORAB", 0.35, 0.14))
    assert list(names(res)) == ["KAVEXOR"] and res.rejected["XORAB"][0] == "same paint as KAVEXOR"
    assert set(names(seen(at("XORAB", 0.55, 0.14)))) == {"KAVEXOR", "XORAB"}  # beside it: two people


def test_two_writers_who_share_some_walls_stay_two(city, photo):
    owner = city(12)
    left, right = {"t": "REZO", "c": 0.95, "b": [0.1, 0.3, 0.2, 0.1], "g": 0.9}, {"t": "KAVEX", "c": 0.95, "b": [0.32, 0.3, 0.2, 0.1], "g": 0.9}
    rows = {k: {**photo(k, "X"), "reads": [left, right] if i < 4 else [left if i % 2 else right]} for i, k in enumerate(owner)}
    assert sorted(names(attribute(rows, owner))) == ["KAVEX", "REZO"]
