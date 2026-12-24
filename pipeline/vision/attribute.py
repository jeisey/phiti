"""Stage 3: reads -> writers.  python -m pipeline.vision.attribute

A word on a wall becomes a writer only if it behaves like one:

1. it is not signage, an everyday word, a slur, a phone number or a plate (lexicon.py, safety.py);
2. it recurs in several different photos, at several different places, on several days. Repeats of one
   photo, or near-identical photos of one spot, count once;
3. it travels: a word seen mostly at one address is that address's sign;
4. it recurs more often than OCR noise would. Scribble makes the recogniser emit the same few short
   strings again and again (LIL, TUT, JUL). A letter-pair model fitted to all reads says how often a
   string should turn up by chance, and the bar rises with the number of photos scanned.

Misreads are then folded in (REZD -> REZO) with an edit distance that charges little for shapes OCR
confuses and full price for the rest. Long names one letter apart are taken to be one writer; short
names get no tolerance at all: REN and REM are two people.
Every hit carries a confidence; see `hit_confidence` for what goes into it and evaluate.py for
checking it against hand labels.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .imaging import hamming
from .lexicon import COMMON, SHORT, SIGN
from .safety import MARK, ascii_upper, canon, is_blocked, looks_like_plate, redact, words
from .store import VISION, Request, dumps, load_requests, load_scan, media_url, photo_index, write_atomic


@dataclass(frozen=True)
class Params:
    min_read_conf: float = 0.45
    min_len: int = 3
    max_len: int = 12
    min_photos: int = 3  # distinct sightings, after de-duplication
    min_places: int = 3
    min_days: int = 2
    street_photos: int = 8  # the same, for a word that is also a street or neighbourhood name
    street_places: int = 6
    place_m: float = 75.0
    max_place_share: float = 0.5  # more than this at one spot, and it is that spot's sign
    noise_factor: float = 2.0  # assume OCR repeats itself this much more than the noise model says
    # Flukes tolerated among all strings as likely as this one. The estimate is pessimistic, since the letter
    # pairs are learned from real names too: none of 21 names between 0.05 and 0.5 was noise when looked at.
    noise_alpha: float = 0.5
    max_variant_ratio: float = 0.34  # a misread is rarer than the name it is a misread of
    sure_variant_ratio: float = 0.1  # this much rarer, and it is a misread even if read with confidence
    max_phrase_ratio: float = 0.6  # mostly seen inside longer lines: a slogan or a sign
    max_text_ratio: float = 0.5  # mostly seen among everyday words: part of a sentence
    min_alt_len: int = 4  # a three-letter runner-up says very little
    min_alt_share: float = 0.08
    hit_floor: float = 0.5
    plain_print: float = 0.2  # lettering that looks this little like paint is signage, whatever it says
    painted: float = 0.5  # in between, one read can go either way; a name has to look painted on average


P = Params()
TRIM = ".,-'!?*#/&+: "

# ------------------------------------------------------------------ OCR-aware distance

_CLASSES = [  # (glyphs that are mistaken for each other, cost of swapping them)
    ("O0QD", 0.35), ("CG", 0.4), ("CO", 0.45), ("GO", 0.45), ("G6", 0.2), ("S5", 0.1), ("SZ", 0.45), ("Z2", 0.2), ("B8", 0.2), ("A4", 0.2), ("9G", 0.35),
    ("ILJ1", 0.35), ("TI", 0.45), ("TY", 0.45), ("T7", 0.2), ("EF", 0.4), ("EC", 0.45), ("UV", 0.35), ("VY", 0.4), ("UO", 0.45), ("RK", 0.45), ("RA", 0.45), ("PR", 0.45),
    ("PF", 0.45), ("PD", 0.45), ("BR", 0.45), ("BE", 0.45), ("HN", 0.45), ("HK", 0.45), ("MN", 0.5), ("NR", 0.5), ("WV", 0.5), ("WN", 0.5), ("KX", 0.45), ("AH", 0.45), ("LC", 0.5), ("EL", 0.5), ("UJ", 0.5),
]  # fmt: skip
SUB: dict[tuple[str, str], float] = {}
for _g, _c in _CLASSES:
    for _a in _g:
        for _b in _g:
            if _a != _b:
                SUB[_a, _b] = min(_c, SUB.get((_a, _b), 1.0))


def distance(a: str, b: str) -> float:
    """Weighted edit distance: small for shapes OCR confuses, 1 per unrelated change."""

    def gap(s: str, i: int) -> float:
        if (i > 0 and s[i] == s[i - 1]) or (i + 1 < len(s) and s[i] == s[i + 1]):
            return 0.35  # SEEN / SEN
        if s[i] in "IL1J" and i in (0, len(s) - 1):
            return 0.6  # a stray stroke or drip beside the name
        return 1.0

    d = [0.0]
    for j in range(len(b)):
        d.append(d[-1] + gap(b, j))
    for i, x in enumerate(a):
        prev, d[0] = d[0], d[0] + gap(a, i)
        for j, y in enumerate(b):
            cur = min(d[j + 1] + gap(a, i), d[j] + gap(b, j), prev + (0.0 if x == y else SUB.get((x, y), 1.0)))
            prev, d[j + 1] = d[j + 1], cur
    return d[-1]


def tolerance(n: int) -> float:
    """How far a misread may be from a name of length n. Nothing at all for three letters."""
    return 0.0 if n <= 3 else 0.45 if n == 4 else 0.6 if n == 5 else 1.0 if n <= 7 else 1.4


def _deletes(s: str, depth: int) -> set[str]:
    out, level = {s}, {s}
    for _ in range(depth):
        level = {t[:i] + t[i + 1 :] for t in level for i in range(len(t))}
        out |= level
    return out


class NameIndex:
    """Finds names within tolerance of a string without comparing against every name."""

    def __init__(self, names: Iterable[str]):
        self.by: dict[str, list[str]] = defaultdict(list)
        for n in names:
            self.add(n)

    def add(self, name: str) -> None:
        for d in _deletes(name, self._depth(name)):
            self.by[d].append(name)

    @staticmethod
    def _depth(s: str) -> int:
        return 0 if len(s) <= 3 else 1 if len(s) <= 5 else 2

    def near(self, s: str) -> list[tuple[float, str]]:
        """[(distance, name)] nearest first, excluding s itself."""
        found = {n for d in _deletes(s, self._depth(s)) for n in self.by.get(d, ())} - {s}
        out = []
        for n in found:
            c = distance(s, n)
            if c <= tolerance(min(len(n), len(s))):
                out.append((c, n))
        return sorted(out)


# ------------------------------------------------------------------ reads -> occurrences


@dataclass(slots=True)
class Occ:
    key: str
    raw: str
    conf: float
    box: list[float]
    on_sign: bool  # next to, but not on, a line of signage
    n_words: int  # words on the same line
    in_text: bool = False  # another line right next to it has an everyday word
    alt: bool = False  # not the winning reading of this paint, one of the runners-up
    paint: float | None = None  # how painted the lettering looks, if the image model has looked


def street_words(requests: Iterable[Request]) -> frozenset[str]:
    """Every word used in an address or neighbourhood name in the data."""
    skip = {"THE", "AND"}
    out = set()
    for text in {r.address for r in requests} | {r.neighborhood for r in requests}:
        out |= {canon(w) for w in re.findall(r"[A-Za-z]{3,}", text)} - skip
    return frozenset(out)


def _sub_box(box: list[float], n: int, start: int, end: int, aspect: float) -> list[float]:
    """The part of a line's box that a word covers, by character position. aspect = photo w/h."""
    x, y, w, h = box
    a, b = start / n, end / n
    if h > 1.6 * w * aspect:  # a tall line reads top to bottom (see Ocr._crop)
        return [x, round(y + a * h, 4), w, round((b - a) * h, 4)]
    return [round(x + a * w, 4), y, round((b - a) * w, 4), h]


def _near(a: list[float], b: list[float]) -> bool:
    """Two lines that look like the same piece of signage: close together and of similar size."""
    ha, hb = a[3], b[3]
    if max(ha, hb) > 3 * max(1e-6, min(ha, hb)):
        return False
    gap_y = max(a[1], b[1]) - min(a[1] + ha, b[1] + hb)
    gap_x = max(a[0], b[0]) - min(a[0] + a[2], b[0] + b[2])
    return gap_y < 1.5 * max(ha, hb) and gap_x < 1.0 * max(ha, hb)


def _is_sign(r: dict, p: Params) -> bool:
    """Is this read a sign? Something redacted (a phone number, address or plate) makes it one."""
    shop = any(canon(w) in SIGN for w in words(r["t"]))
    return MARK in r["t"] or (r["g"] < (p.painted if shop else p.plain_print) if "g" in r else shop)


def occurrences(row: dict, p: Params = P) -> dict[str, Occ]:
    """Candidate names in one photo: best occurrence per canonical spelling."""
    if row.get("st") != "ok":
        return {}
    aspect = row.get("w", 4) / max(1, row.get("h", 3))
    signs, rest = [], []
    for r in row.get("reads", ()):
        r = {**r, "t": redact(r["t"])}  # already done by the scanner; repeated so newer rules reach old scans
        (signs if _is_sign(r, p) else rest).append(r)
    out: dict[str, Occ] = {}
    plain = [r for r in rest if any(canon(w) in COMMON and len(canon(w)) >= 3 for w in words(r["t"]))]
    for r in rest:
        if r["c"] < p.min_read_conf:
            continue
        in_text = any(r is not s and _near(r["b"], s["b"]) for s in plain)
        on_sign = "g" not in r and any(_near(r["b"], s["b"]) for s in signs)  # paint next to print is still paint
        for text, box in names_in_line(r["t"], r["b"], aspect):
            t = canon(text)
            if not p.min_len <= len(t) <= p.max_len or not usable(text, t):
                continue
            if t not in out or out[t].conf < r["c"]:
                out[t] = Occ(row["k"], text, r["c"], box, on_sign, len(words(r["t"])), in_text, paint=r.get("g"))
    return out


def runners_up(row: dict, p: Params = P) -> dict[str, Occ]:
    """Names that came second or lower in the vote. Too noisy to discover a writer with, but good
    evidence once the name is known from elsewhere."""
    aspect = row.get("w", 4) / max(1, row.get("h", 3))
    out: dict[str, Occ] = {}
    for r in row.get("reads", ()):
        n_words = len(words(r["t"]))
        if n_words > 2 or _is_sign(r, p):
            continue
        weak = [[r["t"], r["c"]]] if r["c"] < p.min_read_conf else []  # the views hardly agreed on this one
        for text, share in [*weak, *r.get("a", ())]:
            for w, box in names_in_line(text, r["b"], aspect):
                t = canon(w)
                if p.min_alt_len <= len(t) <= p.max_len and share >= p.min_alt_share and usable(w, t) and (t not in out or out[t].conf < share):
                    out[t] = Occ(row["k"], w, share, box, False, n_words, True)
    return out


def names_in_line(raw: str, box: list[float], aspect: float = 4 / 3) -> list[tuple[str, list[float]]]:
    """Split a line into candidate names, each with its own box."""
    ws = words(raw)
    if len(ws) > 1 and sum(len(canon(w)) for w in ws) / len(ws) < 2.5:
        return [("".join(w.strip(TRIM) for w in ws), box)]  # hand-spaced letters: "R E Z O", "RE ZO"
    spans, pos = [], 0
    for w in ws:
        i = raw.index(w, pos)
        pos = i + len(w)
        spans.append((w.strip(TRIM), i, pos))
    if len(ws) == 2 and canon(ws[1]) in ("ONE", "1", "I") and len(canon(ws[0])) >= 3:
        return [(spans[0][0], box)]  # "SEGA ONE" and "SEGA 1" are both SEGA
    if len(spans) == 1:
        return [(spans[0][0], box)]
    return [(w, _sub_box(box, len(raw), i, j, aspect)) for w, i, j in spans]


def usable(raw: str, t: str) -> bool:
    if t.isdigit() or sum(c.isdigit() for c in t) >= 3 or looks_like_plate(raw) or is_blocked(raw) or is_blocked(t):
        return False
    letters = {c for c in t if c.isalpha()}
    # Bricks, rails and blinds read as rows of strokes: III, HHH, LIIL, TITI.
    return len(letters) >= 2 and not (len(t) <= 5 and letters <= set("ILJT"))


# ------------------------------------------------------------------ evidence


def metres(a: Request, b: Request) -> float:
    if a.lat is None or b.lat is None:
        return 0.0 if a.address and a.address == b.address else math.inf
    dy = (a.lat - b.lat) * 111_320
    dx = (a.lon - b.lon) * 111_320 * math.cos(math.radians(a.lat))
    return math.hypot(dx, dy)


@dataclass(slots=True)
class Evidence:
    """How often, where and when a name was seen, with repeats collapsed."""

    photos: int = 0
    places: int = 0
    days: int = 0
    place_share: float = 0.0
    sign_share: float = 0.0
    phrase_share: float = 0.0
    text_share: float = 0.0
    paint: float = 1.0  # how painted it looks, in the middle one of its sightings
    conf: float = 0.0
    chance: float = 0.0  # sightings expected from OCR noise alone
    flukes: float = 0.0  # strings this likely that luck alone would show this often (NoiseModel.flukes)
    sightings: list[list[str]] = field(default_factory=list)


def group_sightings(keys: Iterable[str], owner: dict[str, Request], ph: dict[str, str], p: Params = P) -> tuple[list[list[str]], list[int]]:
    """Collapse repeats. Returns (sightings as lists of media keys, place number of each sighting).

    Two photos are one sighting when they are near-identical and of the same spot, or identical
    anywhere (the same upload filed under two requests).
    """
    ks = sorted((k for k in keys if k in owner), key=lambda k: (owner[k].at, k))
    place_of: dict[str, int] = {}
    centres: list[str] = []
    cells: dict[tuple, list[int]] = defaultdict(list)
    step = p.place_m / 111_320 * 1.35  # degrees; > place_m in both axes at this latitude
    for k in ks:
        r = owner[k]
        if r.lat is None:
            near = cells.setdefault(("addr", r.address), [])
        else:
            cy, cx = int(r.lat / step), int(r.lon / step)
            near = [i for dy in (-1, 0, 1) for dx in (-1, 0, 1) for i in cells.get((cy + dy, cx + dx), ())]
        hit = min((i for i in near if metres(owner[centres[i]], r) <= p.place_m), key=lambda i: metres(owner[centres[i]], r), default=None)
        if hit is None:
            hit = len(centres)
            centres.append(k)
            cells[("addr", r.address) if r.lat is None else (cy, cx)].append(hit)
        place_of[k] = hit
    out: list[list[str]] = []
    where: list[int] = []
    by_place: dict[int, list[int]] = defaultdict(list)
    exact: dict[str, int] = {}
    for k in ks:
        h, pl = ph.get(k), place_of[k]
        i = exact.get(h) if h else None
        if i is None and h:
            i = next((j for j in by_place[pl] if any(hamming(h, ph[m]) <= 10 for m in out[j] if ph.get(m))), None)
        if i is None:
            i = len(out)
            out.append([])
            where.append(pl)
            by_place[pl].append(i)
        out[i].append(k)
        if h and 8 <= int(h, 16).bit_count() <= 56:  # blank walls can share a hash by accident
            exact.setdefault(h, i)
    return out, where


def weigh(occ: dict[str, Occ], owner: dict[str, Request], ph: dict[str, str], p: Params = P) -> Evidence:
    sight, where = group_sightings(occ, owner, ph, p)
    n = len(sight)
    if not n:
        return Evidence()
    per_place = Counter(where)
    first = [occ[s[0]] for s in sight]
    return Evidence(
        photos=n, places=len(per_place), days=len({owner[s[0]].at[:10] for s in sight}),
        place_share=max(per_place.values()) / n, sign_share=sum(o.on_sign for o in first) / n,
        phrase_share=sum(o.n_words >= 3 for o in first) / n, text_share=sum(o.in_text for o in first) / n, conf=sum(o.conf for o in first) / n, sightings=sight,
        paint=statistics.median([o.paint for o in first if o.paint is not None] or [1.0]),
    )  # fmt: skip


class NoiseModel:
    """How many times would OCR noise alone produce this string?

    A letter-pair model over every candidate read, conditioned on length, leaving out the string's
    own occurrences. Strings made of the recogniser's favourite strokes get a high expectation.
    """

    def __init__(self, counts: dict[str, int]):
        self.n = counts
        self.pair: Counter = Counter()
        self.ctx: Counter = Counter()
        self.uni: Counter = Counter()
        self.len: Counter = Counter()
        for t, c in counts.items():
            self.len[len(t)] += c
            for a, b in zip("^" + t, t, strict=False):
                self.pair[a, b] += c
                self.ctx[a] += c
                self.uni[b] += c
        self.total = sum(self.uni.values())

    def expected(self, t: str) -> float:
        own = self.n.get(t, 0)
        op, oc, ou = Counter(zip("^" + t, t, strict=False)), Counter(("^" + t)[:-1]), Counter(t)
        e = float(max(0, self.len[len(t)] - own))
        for a, b in zip("^" + t, t, strict=False):
            pu = (self.uni[b] - own * ou[b] + 0.5) / (self.total - own * len(t) + 18)
            e *= (self.pair[a, b] - own * op[a, b] + 3 * pu) / (self.ctx[a] - own * oc[a] + 3)
        return e

    def flukes(self, t: str, seen: int, factor: float = 1.0) -> float:
        """How many strings about as likely as `t` would be seen this often by luck, over the whole city?

        With N reads of this length and an expectation of e each, there are about N/e such strings,
        and each reaches `seen` with a Poisson tail probability. This is what makes "three sightings"
        convincing among 1,000 photos and worthless among 100,000.
        """
        e = max(1e-12, factor * self.expected(t))
        if seen <= e:
            return math.inf
        n = max(1, self.len[len(t)] - self.n.get(t, 0))
        log_tail = -e + seen * math.log(e) - math.lgamma(seen + 1) - math.log1p(-e / (seen + 1))
        return n / e * math.exp(min(50.0, log_tail))


# ------------------------------------------------------------------ human corrections


@dataclass
class Overrides:
    merge: dict[str, str] = field(default_factory=dict)
    rename: dict[str, str] = field(default_factory=dict)
    reject: set[str] = field(default_factory=set)
    split: set[tuple[str, str]] = field(default_factory=set)  # (name, target); target "" = from everything
    drop: set[tuple[str, str]] = field(default_factory=set)  # (name, photo key, photo URL or 311 request number)

    def forbids(self, a: str, b: str) -> bool:
        return (a, b) in self.split or (b, a) in self.split or (a, "") in self.split


def load_overrides(path: Path = VISION / "overrides.csv") -> Overrides:
    o = Overrides()
    if not Path(path).exists():
        return o
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for i, r in enumerate(csv.DictReader(fh), 2):
            act, name, target = ((r.get(c) or "").strip() for c in ("action", "name", "target"))
            act, key = act.lower(), canon(name)
            if not act or act.startswith("#"):
                continue
            if not key or (act in ("merge", "rename", "drop") and not canon(target)):
                raise ValueError(f"{path}:{i}: '{act}' needs a name" + (" and a target" if act in ("merge", "rename", "drop") else ""))
            if act == "merge":
                o.merge[key] = canon(target)
            elif act == "rename":
                o.rename[key] = target.strip()
            elif act == "reject":
                o.reject.add(key)
            elif act == "split":
                o.split.add((key, canon(target)))
            elif act == "drop":
                o.drop.add((key, target))
            else:
                raise ValueError(f"{path}:{i}: unknown action '{act}' (merge, rename, reject, split, drop)")
    for k in list(o.merge):  # follow chains a->b->c, refuse loops
        seen, t = {k}, o.merge[k]
        while t in o.merge:
            if t in seen:
                raise ValueError(f"{path}: merge loop at '{t}'")
            seen.add(t)
            t = o.merge[t]
        o.merge[k] = t
    return o


# ------------------------------------------------------------------ writers


class Pieces:
    """Recognises what is left of an ordinary word when its edge is worn, cut off or misread: REE is
    FREE, ARKING is PARKING, and DONOT or FREEGAZA are two such words read as one."""

    def __init__(self, rows: Iterable[dict]):
        self.seen: Counter = Counter()  # ordinary word -> photos it is on, painted or printed
        for r in rows:
            self.seen.update({canon(w) for x in r.get("reads", ()) for w in words(x["t"])} & (COMMON | SIGN))

    def of(self, t: str, photos: int) -> str | None:
        for i in range(2, len(t) - 1):
            if t[:i] in COMMON | SIGN | SHORT and t[i:] in COMMON | SIGN and len(t) - i >= 3:
                return f"{t[:i]} {t[i:]}"
        near = [w for w, n in self.seen.items() if n >= photos and w != t and (t in w or (len(t) >= 5 and distance(t, w) <= tolerance(len(t))))]
        return max(near, key=lambda w: self.seen[w], default=None)


@dataclass
class Writer:
    name: str
    slug: str
    variants: list[tuple[str, int]]
    hits: list[tuple[str, float, list[float]]]
    evidence: Evidence


@dataclass
class Result:
    writers: list[Writer]
    coverage: dict[str, int]
    rejected: dict[str, tuple[str, Evidence]]  # name -> why it is not a writer, for tuning
    hidden: list[str] = field(default_factory=list)  # every spelling tied to a name a person rejected


def _follows(a: Occ, b: Occ) -> bool:
    """Is `b` the word after `a`: to its right on the same line, or on the line below?"""
    (ax, ay, aw, ah), (bx, by, bw, bh) = a.box, b.box
    if not _near(a.box, b.box):
        return False
    dx, dy = (bx + bw / 2) - (ax + aw / 2), (by + bh / 2) - (ay + ah / 2)
    return dy > 0 if abs(dy) > 0.5 * max(ah, bh) else dx > 0


def fold_compounds(photos: dict[str, dict[str, Occ]], p: Params) -> dict[str, str]:
    """Names of two words (CORN BREAD) are one writer when the halves are nearly always seen together,
    side by side or one above the other. A half seen alone, its partner unread, is that writer too."""
    single: Counter = Counter(t for occ in photos.values() for t in occ)
    pairs: Counter = Counter()
    for occ in photos.values():
        often = [(t, o) for t, o in occ.items() if single[t] >= p.min_photos]
        pairs.update((a, b) for a, x in often for b, y in often if a != b and _follows(x, y))
    names: dict[str, str] = {}
    used: set[str] = set()
    likely = NameIndex(t for t in single if t not in COMMON and t not in SIGN)
    for (a, b), n in sorted(pairs.items(), key=lambda x: (-x[1], x[0])):
        t = a + b
        if n < p.min_photos or n < 0.6 * max(single[a], single[b]) or len(t) > p.max_len + 6 or (a in COMMON and b in COMMON) or used & {a, b}:
            continue
        used |= {a, b}
        # PRAIS and DOBLEC are PRAISE and DOBLER with a letter lost, so they are this writer too.
        slips = {h: {h} | {u for _, u in likely.near(h) if single[u] <= p.max_variant_ratio * single[h]} for h in (a, b)}
        for k, occ in photos.items():
            x, y = (max(found, key=lambda o: o.conf) if (found := [o for u in slips[h] if (o := occ.pop(u, None))]) else None for h in (a, b))
            if x and y:
                (ax, ay, aw, ah), (bx, by, bw, bh) = x.box, y.box
                left, top = min(ax, bx), min(ay, by)
                box = [left, top, round(max(ax + aw, bx + bw) - left, 4), round(max(ay + ah, by + bh) - top, 4)]
                occ[t] = Occ(k, f"{x.raw} {y.raw}", max(x.conf, y.conf), box, x.on_sign and y.on_sign, 1, x.in_text and y.in_text, paint=None if x.paint is None or y.paint is None else (x.paint + y.paint) / 2)
            elif (o := x or y) and (a if x else b) not in COMMON | SIGN:  # BIG alone is not BIG REZO
                occ[t] = Occ(k, f"{a} {b}", 0.8 * o.conf, o.box, o.on_sign, o.n_words, o.in_text, paint=o.paint)
        names[t] = f"{a} {b}"
    return names


def attribute(rows: dict[str, dict], owner: dict[str, Request], streets: frozenset[str] = frozenset(),
              overrides: Overrides | None = None, p: Params = P, calib: tuple[float, float] = (1.0, 0.0)) -> Result:  # fmt: skip
    ov = overrides or Overrides()
    rows = {k: r for k, r in rows.items() if k in owner}
    ph = {k: r["ph"] for k, r in rows.items() if r.get("ph")}
    photos = {k: occurrences(r, p) for k, r in rows.items() if r["st"] == "ok"}
    readable = sum(1 for o in photos.values() if o)
    compound = fold_compounds(photos, p)

    # Rejecting a spelling beats merging it: its photos then count for nobody.
    alias = {a: b for a, b in ov.merge.items() if a not in ov.reject}
    # HELROCH renamed to HELROCK: photos where it was read right belong to it as well. But a tag that spells
    # an ordinary word (a rename to CAMERA) does not get every sign with that word.
    for a, shown in ov.rename.items():
        if (b := canon(shown)) != a and b not in ov.rename and b not in ov.reject and b not in alias and b not in COMMON | SIGN:
            alias = {k: a if t == b else t for k, t in alias.items()} | {b: a}
    by_name: dict[str, dict[str, Occ]] = defaultdict(dict)
    for k, occ in photos.items():
        for t, o in occ.items():
            t = alias.get(t, t)
            if k not in by_name[t] or by_name[t][k].conf < o.conf:
                by_name[t][k] = o
    second: dict[str, dict[str, Occ]] = defaultdict(dict)  # name -> photos where it was a runner-up
    for k, r in rows.items():
        if r["st"] == "ok":
            for t, o in runners_up(r, p).items():
                second[alias.get(t, t)][k] = o
    ev = {t: weigh(o, owner, ph, p) if len(o) > 1 else Evidence(1, 1, 1, 1.0, conf=next(iter(o.values())).conf) for t, o in by_name.items()}
    noise = NoiseModel({t: e.photos for t, e in ev.items()})
    trusted = set(alias.values()) | set(ov.rename)  # a person has vouched for these names
    soft = streets - trusted
    never = (COMMON | SIGN) - trusted
    pieces = Pieces(rows.values())

    # Names seen most first; each either starts a cluster or is folded into an earlier, bigger one.
    roots: dict[str, list[str]] = {}
    index = NameIndex(())
    for t in sorted(by_name, key=lambda t: (-ev[t].photos, -ev[t].conf, t)):
        home = None
        if t not in soft and t not in never and t not in trusted and t not in ov.reject:
            home = _home(t, index, ev, ov, p)
        if home:
            roots[home].append(t)
        elif home is None and (ev[t].photos >= 2 or t in trusted or t in ov.reject):
            roots[t] = []
            if t not in soft and t not in never:
                index.add(t)

    writers, rejected, hidden = [], {}, set(ov.reject)
    for t, members in roots.items():
        occ = dict(by_name[t])
        spelled = {k: t for k in occ}
        for m in members:
            for k, o in by_name[m].items():
                if k not in occ:
                    occ[k], spelled[k] = o, m
        chosen = ov.rename.get(t) or compound.get(t)
        wrong = {x for n, x in ov.drop if n in (t, canon(chosen or t))}
        wrong = {k for k in {*occ, *second.get(t, ())} if wrong & {k, str(owner[k].id), media_url(k)}} if wrong else set()
        occ = {k: o for k, o in occ.items() if k not in wrong}
        if not occ:
            continue
        e = weigh(occ, owner, ph, p)
        e.chance = noise.expected(t)
        e.flukes = noise.flukes(t, ev[t].photos, p.noise_factor)
        name = chosen or _display(t, by_name[t].values())
        why = _refuse(t, e, ev[t], t in soft, t in trusted, p)
        if t in ov.reject or canon(name) in ov.reject:
            why = "rejected by hand"
            hidden |= {t, canon(name), *members}
        elif t in streets and not why and _on_own_street(t, e, owner) > 0.3:
            why = "street sign"
        elif t in never:
            why = "common word"
        elif not why and t not in trusted and (whole := pieces.of(t, e.photos)):
            why = f"piece of {whole}"
        if why:
            rejected[t] = (why, e)
            continue
        for k, o in second.get(t, {}).items():
            if k not in occ and k not in wrong:
                occ[k], spelled[k] = o, t
        hits = []
        for k, o in occ.items():
            also = second[t][k].conf if spelled[k] != t and k in second.get(t, {}) else 0.0
            c = hit_confidence(o, t, spelled[k], e, t in soft, near=_has_neighbour(k, occ, owner), also=also, calib=calib)
            if c >= p.hit_floor:
                hits.append((k, round(c, 2), o.box))
        kept, _ = group_sightings([h[0] for h in hits], owner, ph, p)
        if len(kept) < p.min_photos and t not in trusted:
            rejected[t] = ("too few confident reads", e)
            continue
        forms = Counter(ascii_form(occ[k].raw) for k, _, _ in hits)
        variants = [(v, n) for v, n in sorted(forms.items(), key=lambda x: (-x[1], x[0])) if v != name.upper() and v and not is_blocked(v)][:8]
        writers.append(Writer(name, chosen or t, variants, sorted(hits), e))

    writers.sort(key=lambda w: (-w.evidence.photos, w.name))
    for w in reversed(writers[1:]):
        if (other := _same_paint(w, writers[: writers.index(w)])) and w.slug not in trusted:
            rejected[w.slug] = (f"same paint as {other}", w.evidence)
            writers.remove(w)
    used: set[str] = set()
    for w in writers:
        base = re.sub(r"[^a-z0-9]+", "-", ascii_upper(w.slug).lower()).strip("-") or "writer"
        w.slug = next(s for s in (base, *(f"{base}-{i}" for i in range(2, 10_000))) if s not in used)
        used.add(w.slug)
    status = Counter(r["st"] for r in rows.values())
    coverage = {
        "photos": len(owner), "scanned": status["ok"], "gone": status["gone"], "readable": readable,
        "attributed": len({k for w in writers for k, _, _ in w.hits}),
    }  # fmt: skip
    hidden |= {a for a, b in ov.merge.items() if b in hidden}
    return Result(writers, coverage, rejected, sorted(hidden))


def _same_paint(w: Writer, bigger: list[Writer]) -> str | None:
    """The better-known writer already credited for most of the very paint this name was read from.
    DOBLE next to PRAISE DOBLER is a misreading of it, not a second person."""
    for b in bigger:
        at = {k: box for k, _, box in b.hits}
        if 2 * sum(k in at and _overlap(box, at[k]) > 0.5 for k, _, box in w.hits) > len(w.hits):
            return b.name
    return None


def _overlap(a: list[float], b: list[float]) -> float:
    """Share of the smaller box that lies inside the other."""
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0.0, w) * max(0.0, h) / max(1e-9, min(a[2] * a[3], b[2] * b[3]))


def _display(t: str, occ: Iterable[Occ]) -> str:
    """How the name is written on walls: the most common form without look-alike digits, so REZO not
    REZ0, but WUUUP rather than its key WUUP. The slug stays with the key, so links are stable."""
    forms = Counter(re.sub(r"[^A-Z0-9]", "", ascii_form(o.raw)) for o in occ)
    plain = {f: n for f, n in forms.items() if f and canon(f) == t and not set(f) & set("01357")}
    return min(plain, key=lambda f: (-plain[f], f), default=t)


def lookalikes(writers: list[Writer]) -> list[tuple[Writer, Writer]]:
    """Pairs kept apart that differ by one letter, bigger writer first: for a person to decide."""
    seen: dict[str, list[Writer]] = defaultdict(list)
    pairs = {}
    for w in sorted(writers, key=lambda w: -len(w.hits)):
        c = canon(w.name)
        for d in _deletes(c, 1):
            for v in seen[d]:
                # Short names are only worth asking about when the letters look alike: MEL and MEI.
                if min(len(c), len(canon(v.name))) > 3 or distance(c, canon(v.name)) <= 0.5:
                    pairs[v.slug, w.slug] = (v, w)
            seen[d].append(w)
    return sorted(pairs.values(), key=lambda p: -len(p[1].hits))


def ascii_form(raw: str) -> str:
    return re.sub(r"\s+", " ", raw).strip().upper()


def _same_name(a: str, b: str, cost: float) -> bool:
    """Spellings so close that two different writers is the less likely story, however often each is
    read: long names one letter apart, or medium ones that differ only by a doubled letter. A writer
    whose X always looks like an R otherwise shows up as two people."""
    n = min(len(a), len(b))
    return (n >= 6 and cost <= 1.0) or (n >= 5 and cost <= 0.35 and len(a) != len(b))


def _home(t: str, index: NameIndex, ev: dict[str, Evidence], ov: Overrides, p: Params) -> str | None:
    """The established name `t` is a misread of. '' means it could be either of two: use it for neither."""
    e = ev[t]
    near = []
    for cost, r in index.near(t):
        if ov.forbids(t, r):
            continue
        if _same_name(t, r, cost):
            near.append((cost, r))
            continue
        if e.photos > p.max_variant_ratio * ev[r].photos:
            continue
        # A string that keeps turning up and is read just as surely as the bigger name is a name itself.
        if e.photos >= 5 and e.photos > p.sure_variant_ratio * ev[r].photos and e.conf > ev[r].conf - 0.02:
            continue
        near.append((cost, r))
    if not near:
        return None
    if len(near) > 1 and near[1][0] - near[0][0] < 0.15 and ev[near[0][1]].photos < 5 * ev[near[1][1]].photos:
        return ""
    return near[0][1]


def _refuse(t: str, e: Evidence, own: Evidence, soft: bool, trusted: bool, p: Params) -> str | None:
    """Why this is not a writer, or None if it is."""
    if trusted:
        return None
    if e.photos < p.min_photos or own.photos < 2:
        return "too few photos"
    if e.places < p.min_places:
        return "too few places"
    if e.days < p.min_days:
        return "one day only"
    if e.place_share > p.max_place_share:
        return "mostly at one address"
    if e.sign_share > 0.5:
        return "sits with signage"
    if e.paint < p.painted:
        return "looks printed"
    if e.phrase_share > p.max_phrase_ratio:
        return "part of longer text"
    if e.text_share > p.max_text_ratio:
        return "part of a sentence"
    if soft and (e.photos < p.street_photos or e.places < p.street_places):
        return "street name"
    if e.flukes > p.noise_alpha:
        return "no more common than OCR noise"
    return None


def _on_own_street(t: str, e: Evidence, owner: dict[str, Request]) -> float:
    """Share of sightings of a street's name that are on that street or in that neighbourhood."""
    at = [owner[s[0]] for s in e.sightings]
    return sum(t in {canon(w) for w in re.findall(r"[A-Za-z]+", f"{r.address} {r.neighborhood}")} for r in at) / max(1, len(at))


def _has_neighbour(key: str, occ: dict[str, Occ], owner: dict[str, Request], within: float = 1500.0) -> bool:
    a = owner[key]
    return any(k != key and 0 < metres(a, owner[k]) <= within for k in occ)


def hit_confidence(o: Occ, name: str, spelled: str, e: Evidence, soft: bool, near: bool, also: float = 0.0, calib: tuple[float, float] = (1.0, 0.0)) -> float:
    """Probability that this photo really shows this name.

    Log-odds from: how far the readings of the crop agreed, how far the spelling is from the name,
    whether the exact name was a runner-up (`also`), how long the name is (long names are hard to hit
    by accident), how much support it has, whether signage is adjacent and whether the writer is
    active nearby. Then scaled down by the share of sightings that noise alone would explain. `calib`
    is a Platt (slope, offset) fitted on hand labels by evaluate.py --fit.
    """
    z = hit_logit(o, name, spelled, e, soft, near, also)
    pr = 1 / (1 + math.exp(-(calib[0] * z + calib[1])))
    return pr * max(0.0, 1 - e.chance / max(1, e.photos))


def features(o: Occ, name: str, spelled: str, e: Evidence, soft: bool, near: bool, also: float = 0.0) -> dict[str, float]:
    return {
        "exact": float(not o.alt and spelled == name),
        "misread": float(not o.alt and spelled != name),
        "alt": float(o.alt),
        "agreement": 0.0 if o.alt else min(o.conf, 1.0) - 0.7,
        "alt_share": min(o.conf, 0.6) if o.alt else min(also, 0.6),
        "distance": distance(spelled, name) if spelled != name else 0.0,
        "length": float(min(len(name), 7) - 4),
        "support": math.log(max(1, e.photos) / 3),
        "on_sign": float(o.on_sign),
        "in_phrase": float(o.n_words >= 3),
        "street_word": float(soft),
        "nearby": float(near),
    }


# Set by hand, not learned. A fit on two small synthetic cities (tests/vision/population.py) agreed on
# the direction of agreement, alt_share, distance, length and on_sign and could not settle the rest.
# They decide the ORDER of hits; calibration.json, from real labels, sets the scale.
WEIGHTS = {
    "exact": 1.6, "misread": 0.9, "alt": -0.4, "agreement": 4.0, "alt_share": 4.0, "distance": -2.0, "length": 0.45,
    "support": 0.35, "on_sign": -1.2, "in_phrase": -0.6, "street_word": -0.8, "nearby": 0.3,
}  # fmt: skip


def hit_logit(o: Occ, name: str, spelled: str, e: Evidence, soft: bool, near: bool, also: float = 0.0) -> float:
    return sum(WEIGHTS[k] * v for k, v in features(o, name, spelled, e, soft, near, also).items())


# ------------------------------------------------------------------ command line


def load_calibration(path: Path = VISION / "calibration.json") -> tuple[float, float]:
    if not Path(path).exists():
        return (1.0, 0.0)
    c = json.loads(Path(path).read_text())
    return float(c["slope"]), float(c["offset"])


def to_json(res: Result, now: str | None = None) -> str:
    """Contract section 3, one writer per line so diffs stay readable."""
    top = {"v": 1, "generated": now or datetime.now(UTC).isoformat(timespec="seconds"), "coverage": res.coverage}
    if res.hidden:
        top["hidden"] = res.hidden
    head = dumps(top)
    ws = [dumps({"slug": w.slug, "name": w.name, "variants": w.variants, "hits": w.hits}) for w in res.writers]
    return head[:-1] + ',"writers":[\n' + ",\n".join(ws) + "\n]}\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=VISION / "writers.json")
    ap.add_argument("--explain", metavar="NAME", help="say what happened to a name and stop")
    ap.add_argument("--report", type=int, default=0, metavar="N", help="also list the N best-supported names that were turned down")
    a = ap.parse_args(argv)
    rows = load_scan()
    if not rows:
        print("nothing scanned yet; data/vision/scan is empty", file=sys.stderr)
        return 0
    reqs = load_requests()
    res = attribute(rows, photo_index(reqs), street_words(reqs), load_overrides(), calib=load_calibration())
    if a.explain:
        t = canon(a.explain)
        for w in res.writers:
            if t == canon(w.name) or any(canon(v) == t for v, _ in w.variants):
                print(w.name, w.slug, w.variants, w.evidence, sep="\n")
                return 0
        print(res.rejected.get(t, "never read twice, or filtered as signage/blocked"))
        return 0
    write_atomic(a.out, to_json(res))
    print(json.dumps({"writers": len(res.writers), **res.coverage}))
    if a.report:
        for t, (why, e) in sorted(res.rejected.items(), key=lambda x: -x[1][1].photos)[: a.report]:
            print(f"  {t:14} {e.photos:5} photos {e.places:4} places  chance {e.chance:7.2f}  {why}")
        for x, y in lookalikes(res.writers)[: a.report]:
            print(f"  same writer? {x.name} ({len(x.hits)}) and {y.name} ({len(y.hits)}): if so, add  merge,{y.name},{x.name},  to overrides.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
