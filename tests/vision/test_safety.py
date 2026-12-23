import pytest

from pipeline.vision.safety import TERMS_FILE, canon, is_blocked, looks_like_plate, redact, scrub


@pytest.mark.parametrize(
    "raw, want",
    [("REZ0", "REZO"), ("rezo", "REZO"), ("R.E.Z.O", "REZO"), ("REZOOOO", "REZOO"), ("K1D", "KID"), ("5TAR", "STAR"), ("7AG", "TAG"),
     ("3GO", "EGO"), ("Señor", "SENOR"), ("COPE2", "COPE2"), ("SEEN8", "SEEN8"), ("MS13", "MS13"), ("6E6I", "GEGI"), ("K4OS", "KAOS"), ("8ORN", "BORN"), ("V!BE", "VIBE"), ("1234", "1234"), ("", ""), ("!!", "")],
)  # fmt: skip
def test_canon(raw, want):
    assert canon(raw) == want


@pytest.mark.parametrize(
    "raw, want",
    [
        ("CALL 215-555-0142 NOW", "CALL NOW"), ("(215) 555 0142", ""), ("555-0142", ""), ("me@example.com HI", "HI"),
        ("www.example.com", ""), ("https://example.com/x REZO", "REZO"), ("EXAMPLE.COM", ""), ("@rezo_215 REZO", "REZO"),
        ("1531 S 7TH ST", ""), ("100 E CHELTEN AVE", ""), ("ABC 1234", ""), ("KZT-0417", ""), ("19147", ""), ("REZO 99", "REZO 99"),
    ],
)  # fmt: skip
def test_scrub_personal_data(raw, want):
    assert scrub(raw) == want


@pytest.mark.parametrize(
    "text, reject, want",
    [
        ("REZ0 WAS HERE", {"REZO"}, "WAS HERE"),
        ("R E Z O KILROY", {"REZO"}, "KILROY"), ("KILROY RE ZO", {"REZO"}, "KILROY"), ("KILROY R E Z 0 WAS", {"REZO"}, "KILROY WAS"),
        ("BIG REZO LIVES", {"BIGREZO"}, "LIVES"), ("B I G REZO LIVES", {"BIGREZO"}, "LIVES"),
        ("BIG REZO LIVES", {"REZO"}, "BIG LIVES"), ("BIG REZO LIVES", {"BIGREZO", "BIG"}, "LIVES"),
        ("REZOE LIVES", {"REZO", "REZOE"}, "LIVES"), ("REZO1 KAOS", {"REZO"}, "KAOS"), ("REZO-KAOS", {"REZO"}, "KAOS"), ("R.E.Z.O", {"REZO"}, ""),
        # Words that merely contain the letters, or share some of them, stay.
        ("BIG DREZON LIVES", {"REZO", "BIGREZO"}, "BIG DREZON LIVES"), ("REZ OPEN", {"REZO"}, "REZ OPEN"), ("REZO", {"KAOS"}, "REZO"),
        ("BIG KAOS REZO", {"BIGREZO"}, "BIG KAOS REZO"),
    ],
)  # fmt: skip
def test_scrub_removes_rejected_names(text, reject, want):
    assert scrub(text, reject=reject) == want


def test_plates():
    assert looks_like_plate("ABC1234") and looks_like_plate("12-AB 345")
    assert not looks_like_plate("COPE2") and not looks_like_plate("REZO")


def test_blocked_terms(blocked):
    for bad in ("BLORGEN", "blorgen", "BL0RG3N", "BLORGENS", "BLOOORGEN", "XXBLORGENXX", "8LORGEN", "BLORCEN", "B.L.O.R.G.E.N", "ZIB", "Z1B", "ZIBS"):
        assert is_blocked(bad), bad
    for ok in ("REZO", "ZIBBY", "BLOG", "ORGEN", "GAZIBO"):
        assert not is_blocked(ok), ok


def test_blocked_terms_are_scrubbed(blocked):
    assert scrub("REZO BLORGEN 99") == "REZO 99"
    assert scrub("B L O R G E N") == ""
    assert scrub("REZO BLO RGEN WAS HERE") == "REZO WAS HERE"


def test_shipped_term_list_is_digests_only():
    lines = [ln for ln in TERMS_FILE.read_text().splitlines() if not ln.startswith("#")]
    assert len(lines) > 500
    for ln in lines:
        kind, n, digest = ln.split()
        assert kind in "pw" and int(n) >= 2 and len(digest) == 12 and int(digest, 16) >= 0


def test_shipped_term_list_spares_ordinary_words():
    for w in "REZO KAOS TIGER BIGGER DIGGER COOKIE BIKES SPICE MARKET GIRARD PASSYUNK SCHUYLKILL WYNNEFIELD NIGHT COOL RACCOON HOMES".split():
        assert not is_blocked(w), w


def test_redaction_happens_before_anything_is_stored(blocked):
    from pipeline.vision.scan import clean_reads

    assert redact("CALL 215-555-0142 NOW") == "CALL [] NOW" and redact("REZO.") == "REZO." and redact("ABC 1234") == "[]"
    r = clean_reads([{"t": "BLORGEN REZO", "c": 0.9, "b": [0, 0, 1, 1], "a": [["BLORGEN", 0.3], ["REZD", 0.2], ["555-0142", 0.1]]}])
    assert r[0]["t"] == "[] REZO" and r[0]["a"] == [["REZD", 0.2]]
    assert scrub(r[0]["t"]) == "REZO"
