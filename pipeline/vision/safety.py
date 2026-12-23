"""Text normalisation, and everything that must never be shown (contract section 5).

Blocked terms are kept as salted digests in blocked_terms.txt so the repository does not carry a
plain-text list of slurs. The digests hide the words from readers and search engines; they are not
meant to resist somebody determined to brute-force them. To extend the list, put one term per line in
a file OUTSIDE the repository and run:

    python -m pipeline.vision.safety --add /path/to/terms.txt
"""

from __future__ import annotations

import argparse
import hashlib
import re
import unicodedata
from collections.abc import Collection
from functools import lru_cache
from pathlib import Path

TERMS_FILE = Path(__file__).with_name("blocked_terms.txt")
_SALT = b"phiti-blocked-terms-v1"

# ------------------------------------------------------------------ normalisation

_LEET = str.maketrans({"0": "O", "1": "I", "3": "E", "5": "S", "7": "T", "$": "S", "@": "A", "!": "I", "|": "I"})
_LEET_WIDE = str.maketrans({"4": "A", "6": "G", "8": "B", "9": "G", "2": "Z"})


def ascii_upper(text: str) -> str:
    d = unicodedata.normalize("NFKD", text)
    return "".join(c for c in d if not unicodedata.combining(c)).upper()


def canon(token: str) -> str:
    """Key under which spellings of a name are counted together: REZ0, rezo, R.E.Z.O, REZOOO -> REZO.

    Digits become the letters they stand in for only when the token also has a letter; pure numbers
    stay numbers. 4, 6 and 8 are letters only in front of another letter (6E6I -> GEGI), because at
    the end writers use them as numbers (COPE2, SEEN8), as they do two or more final digits (MS13).
    """
    t = re.sub(r"[^A-Z0-9$@!|]", "", ascii_upper(token))
    if any(c.isalpha() for c in t):
        head, tail = re.fullmatch(r"(.*?)(\d{2,})?", t).groups()
        head = re.sub(r"[468](?=[A-Z0-9])", lambda m: "AGB"["468".index(m[0])], head.translate(_LEET))
        t = head + (tail or "")
    t = re.sub(r"[^A-Z0-9]", "", t)
    return re.sub(r"(.)\1{2,}", r"\1\1", t)


def words(text: str) -> list[str]:
    """Split a read into words; a full stop, dash or apostrophe inside a word does not split it."""
    return [w for w in re.split(r"[\s,/&+*?#:]+", text) if re.search(r"\w", w)]


# ------------------------------------------------------------------ blocked terms


def _digest(s: str) -> str:
    return hashlib.blake2b(s.encode(), digest_size=6, key=_SALT).hexdigest()


def _forms(token: str) -> set[str]:
    t = ascii_upper(token)
    raw = re.sub(r"[^A-Z0-9]", "", t)
    out = {raw} if raw.isdigit() else set()
    if not raw.isdigit():
        for s in (t.translate(_LEET), t.translate(_LEET).translate(_LEET_WIDE), t.replace("1", "L").translate(_LEET).translate(_LEET_WIDE)):
            s = re.sub(r"[^A-Z]", "", s)
            out.add(re.sub(r"(.)\1{2,}", r"\1\1", s))
            one = re.sub(r"(.)\1+", r"\1", s)
            if len(one) >= 5:
                out.add(one)
    return out - {""}


@lru_cache(maxsize=1)
def _terms() -> tuple[frozenset[str], frozenset[str], tuple[int, ...]]:
    whole, part, lengths = set(), set(), set()
    for line in TERMS_FILE.read_text().splitlines():
        if line and not line.startswith("#"):
            kind, n, h = line.split()
            whole.add(h)
            if kind == "p":
                part.add(h)
                lengths.add(int(n))
    return frozenset(whole), frozenset(part), tuple(sorted(lengths))


@lru_cache(maxsize=200_000)
def is_blocked(token: str) -> bool:
    """True for a slur or hate term, including leet spellings, inflections and longer words around one."""
    whole, part, lengths = _terms()
    for f in _forms(token):
        if _digest(f) in whole or (f.endswith("S") and _digest(f[:-1]) in whole):
            return True
        for n in lengths:
            if n >= len(f):
                break
            if any(_digest(f[i : i + n]) in part for i in range(len(f) - n + 1)):
                return True
    return False


# ------------------------------------------------------------------ personal data

_PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.\-]*)?(?:\(?\d{3}\)?[\s.\-]*)?\d{3}[\s.\-]*\d{4}(?!\d)")
_EMAIL = re.compile(r"\S+\s*@\s*\S+\.\S+")
_URL = re.compile(r"(?:https?:?/*\S+)|(?:\bwww\.?\S*)|(?:\b[\w\-]+\s?\.\s?(?:com|org|net|gov|edu|info|biz|co|io|us|tv|me|app|shop)\b\S*)", re.I)
_HANDLE = re.compile(r"(?:^|\s)[@#]\w+")
_ADDRESS = re.compile(
    r"\b\d{1,5}[A-Z]?\s+(?:[NSEW]\.?\s+|NORTH\s+|SOUTH\s+|EAST\s+|WEST\s+)?[\w'.]+(?:\s+[\w'.]+)?\s+"
    r"(?:ST|STREET|AVE?|AVENUE|RD|ROAD|BLVD|LN|LANE|DR|DRIVE|PL|PLACE|CT|COURT|WAY|TER|TERRACE|PIKE|SQ)\b\.?",
    re.I,
)  # fmt: skip


def looks_like_plate(token: str) -> bool:
    """US plates: 5-8 letters and digits with at least two of each, e.g. ABC1234, KZT-0417, 12AB345."""
    t = re.sub(r"[^A-Z0-9]", "", ascii_upper(token))
    d = sum(c.isdigit() for c in t)
    return 5 <= len(t) <= 8 and d >= 3 and len(t) - d >= 1


def scrub(text: str, reject: Collection[str] = ()) -> str:
    """Remove phone numbers, emails, URLs, handles, street addresses, plates, long numbers and slurs.

    `reject` holds names a person has asked to have removed, in `canon` form. They are found however
    the words were split: "R E Z O", "RE ZO", "REZO-KAOS", and two-word names such as "BIG REZO".
    """
    for rx in (_EMAIL, _URL, _ADDRESS, _PHONE, _HANDLE):
        text = rx.sub(" ", text)
    toks = words(text)
    # "ABC 1234" is a plate read as two words; "1531 S" is the start of an address.
    drop = set()
    for i, (a, b) in enumerate(zip(toks, toks[1:], strict=False)):
        ca, cb = re.sub(r"\W", "", a), re.sub(r"\W", "", b)
        if ca.isalpha() and 2 <= len(ca) <= 3 and cb.isdigit() and 3 <= len(cb) <= 5:
            drop |= {i, i + 1}
        elif ca.isdigit() and 3 <= len(ca) <= 4 and cb.isalpha() and 2 <= len(cb) <= 3:
            drop |= {i, i + 1}
    keep = [
        t for i, t in enumerate(toks)
        if i not in drop and sum(c.isdigit() for c in t) < 4 and not looks_like_plate(t) and not is_blocked(t)
    ]
    keep = _without_spaced_out(keep)
    return " ".join(_without_names(keep, reject) if reject else keep)


def _without_names(toks: list[str], reject: Collection[str]) -> list[str]:
    """Drop every run of neighbouring words that together spell a rejected name, and nothing else."""

    def rejected(raw: str) -> bool:
        # REZO1 and REZO are the same writer; canon() would turn that 1 into a letter.
        return canon(raw) in reject or (raw.endswith("1") and canon(raw[:-1]) in reject)

    longest = max(map(len, reject)) + 2
    out: list[str] = []
    i = 0
    while i < len(toks):
        run, end = "", 0
        for j in range(i, len(toks)):
            run += toks[j]
            if len(re.sub(r"\W", "", run)) > 2 * longest:
                break
            if rejected(run):
                end = j + 1  # keep going: prefer the longest name that starts here
        if end:
            i = end
            continue
        parts = [p for p in re.split(r"[-._']+", toks[i]) if p]
        if len(parts) > 1 and len(left := _without_names(parts, reject)) < len(parts):
            out += left
        else:
            out.append(toks[i])
        i += 1
    return out


MARK = "[]"  # stands where something was removed; OCR never produces brackets


def redact(text: str) -> str:
    """The same removals as `scrub`, leaving MARK behind. Applied before a read is written anywhere,
    because the scan files are public too. The mark still tells attribution "this line was a sign"."""
    keep = scrub(text).split()
    out, i = [], 0
    for w in words(text):
        if i < len(keep) and w == keep[i]:
            out.append(w)
            i += 1
        elif not out or out[-1] != MARK:
            out.append(MARK)
    return " ".join(out) if MARK in out else text


def _without_spaced_out(toks: list[str]) -> list[str]:
    """Drop a blocked term spread over neighbouring short words ("X Y Z", "XY ZZY")."""
    for size in range(2, min(9, len(toks)) + 1):
        for i in range(len(toks) - size + 1):
            part = toks[i : i + size]
            if max(map(len, part)) <= 4 and is_blocked("".join(part)):
                return _without_spaced_out(toks[:i] + toks[i + size :])
    return toks


# ------------------------------------------------------------------ maintenance

# Ordinary words one confusable letter away from a blocked term.
_HARMLESS = {"BIGGER", "DIGGER", "RIGGER", "TIGER", "NICER", "SPIN", "SPIT", "COOL", "CORN", "COIN", "HOOK", "COOK", "ROOK", "BOOK", "LOOK", "CHUNK",
             "CHICK", "CLINK", "THINK", "BIKE", "BIKES", "LIKE", "LIKES", "HIKE", "DIKE", "SPICE", "SPIDER", "BAGS", "RAGS", "TAGS", "FOG", "SPECK", "HOME",
             "HOMES", "PORE", "COOKIE", "COOKIES", "COOKY", "TRANCE", "NEGRO", "PIKE", "POOR", "ROOF", "PROOF", "HOOF", "GOOF", "KIKI", "KITE", "SPIKE", "NAZARETH", "NAVI"}  # fmt: skip
_CONFUSABLE = {"G": "C6QO", "I": "LJTY", "N": "MH", "R": "PKA", "A": "RH", "E": "FC", "O": "QD", "K": "XH", "F": "PE", "C": "GO", "S": "Z", "T": "IY", "D": "O", "H": "N"}


def digest_lines(terms: list[str]) -> set[str]:
    """Digest every term plus the spellings an OCR slip would produce (whole-word matches only)."""
    out = set()
    harmless = set().union(*map(_forms, _HARMLESS))
    for term in terms:
        for f in _forms(term):
            out.add(f"{'p' if len(f) >= 5 else 'w'} {len(f)} {_digest(f)}")
            if len(f) >= 5 and f.isalpha():
                for i, c in enumerate(f):
                    for alt in _CONFUSABLE.get(c, ""):
                        spellings = _forms(f[:i] + alt + f[i + 1 :])
                        if not spellings & harmless:
                            out |= {f"w {len(v)} {_digest(v)}" for v in spellings if len(v) >= 5}
    parts = {ln[2:] for ln in out if ln[0] == "p"}
    return {ln for ln in out if ln[0] == "p" or ln[2:] not in parts}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--add", type=Path, required=True, metavar="FILE", help="plain-text terms, one per line (keep it out of git)")
    a = ap.parse_args()
    old = [ln for ln in TERMS_FILE.read_text().splitlines() if ln and ln[0] != "#"] if TERMS_FILE.exists() else []
    lines = set(old) | digest_lines([t.strip() for t in a.add.read_text().splitlines() if t.strip()])
    parts = {ln[2:] for ln in lines if ln[0] == "p"}
    lines = sorted(ln for ln in lines if ln[0] == "p" or ln[2:] not in parts)
    head = "# Salted digests of blocked terms: <p|w> <length> <digest>. p = also inside longer words. See safety.py.\n"
    TERMS_FILE.write_text(head + "\n".join(lines) + "\n")
    print(f"{len(lines)} digests in {TERMS_FILE.name}")


if __name__ == "__main__":
    main()
