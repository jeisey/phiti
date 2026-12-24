"""Stories about writers, from data/lore/philly_graffiti_lore.json, for the writers found on photos.

An entry belongs to a writer when one of its names is the writer's name, apart from case, spaces and
punctuation. Look-alike spellings do not count: the dictionary says they prove nothing. Two people can use
the same name, so data/lore/matches.csv holds what a person decided:

    writer,entry,note
    ACB,,why the entry of that name is somebody else
    LOWLVL,Low Level,how we know the two are one writer
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from .vision import safety

DICTIONARY, MATCHES = "philly_graffiti_lore.json", "matches.csv"

# What to call each site in a citation. One that is not here is cited by its address.
PUBLICATIONS = {
    "phillygraff.blogspot.com": "215 GRAFF photo blog", "streetsdept.com": "Streets Dept", "graffiti.org": "Art Crimes",
    "bombingscience.com": "Bombing Science", "francoischastanet.com": "Philadelphia Handstyles, François Chastanet",
    "streetartnyc.org": "Street Art NYC", "complex.com": "Complex", "inquirer.com": "The Philadelphia Inquirer",
    "billypenn.com": "Billy Penn", "muralarts.org": "Mural Arts Philadelphia", "whyy.org": "WHYY",
    "paradigmarts.org": "Paradigm Gallery", "spraydaily.com": "Spray Daily", "hiddencityphila.org": "Hidden City",
    "sticker.museum": "Sticker Museum", "flickr.com": "Flickr", "phillyvoice.com": "PhillyVoice",
    "penntoday.upenn.edu": "Penn Today", "icaphila.org": "ICA Philadelphia", "blog.vandalog.com": "Vandalog",
    "axios.com": "Axios Philadelphia", "reddit.com": "Reddit", "sprayplanet.com": "Spray Planet",
    "unitedstreetart.org": "United Street Art", "artnet.com": "Artnet", "juxtapoz.com": "Juxtapoz",
    "ownersmag.com": "Owners", "phillymag.com": "Philadelphia Magazine", "phillyfreepress.org": "Philly Free Press",
    "youtube.com": "YouTube", "whitehotmagazine.com": "Whitehot Magazine", "cbsnews.com": "CBS News Philadelphia",
    "philadelphianeighborhoods.com": "Philadelphia Neighborhoods", "thephiladelphiacitizen.org": "The Philadelphia Citizen",
    "fox29.com": "FOX 29", "cleveland.com": "Cleveland.com", "archenemyarts.com": "Arch Enemy Arts",
    "urban-nation.com": "Urban Nation", "exhibits.haverford.edu": "Haverford College",
}
_BLOG = "phillygraff.blogspot.com"
_POST = re.compile(r"\bThe ((?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4}) post\b")


def key(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", safety.ascii_upper(name))


def _host(url: str) -> str:
    return urlsplit(url).netloc.removeprefix("www.")


def _year(url: str) -> str | None:
    """The year of publication, where the address gives it: /2018/06/25/… or …-20230422.html."""
    m = re.search(r"/((?:19|20)\d\d)/\d\d(?:/|$)", url) or re.search(r"[-/]((?:19|20)\d\d)[01]\d[0-3]\d(?=[._])", url)
    return m and m[1]


class Lore:
    def __init__(self, book: dict, matches: list[dict]):
        self.entries: dict[str, dict] = book.get("artists", {})
        # Pages whose own address would give a writer's identity away are cited by title instead.
        self.titles = {x["url"]: (x["locator"].split(". ")[0].rstrip("."), x["date"][:4]) for x in book.get("source_locators", [])}
        self.index: dict[str, str] = {}
        for names in (lambda k, a: [k], lambda k, a: a["name_variants"]):  # a writer's own entry beats an alias in another
            for k, a in self.entries.items():
                for name in names(k, a):
                    self.index.setdefault(key(name), k)
        for m in matches:
            if m["entry"] and m["entry"] not in self.entries:
                raise ValueError(f"{MATCHES}: there is no entry called {m['entry']!r}")
            self.index[key(m["writer"])] = m["entry"]
        self.index.pop("", None)

    @classmethod
    def load(cls, root: Path) -> "Lore":
        book, matches = Path(root) / DICTIONARY, Path(root) / MATCHES
        rows = []
        if matches.exists():
            with matches.open(encoding="utf-8-sig", newline="") as f:
                rows = [{k: (r.get(k) or "").strip() for k in ("writer", "entry")} for r in csv.DictReader(f)]
        return cls(json.loads(book.read_text(encoding="utf-8")) if book.exists() else {}, rows)

    def cite(self, url: str) -> dict:
        title, year = self.titles.get(url) or (PUBLICATIONS.get(_host(url), _host(url)), _year(url))
        return {"t": title, "u": url} | ({"y": year} if year else {})

    def of(self, writer: str) -> dict | None:
        """What the site shows for a writer, or None (docs/DATA_CONTRACT.md, writers.json)."""
        name = self.index.get(key(writer))
        if not name:
            return None
        e = self.entries[name]
        story = e["lore"]
        if "215 GRAFF" not in story and any(_host(u) == _BLOG for u in e["sources"]):
            story = _POST.sub(r"215 GRAFF’s \1 post", story, count=1)  # on its own page, "The June 4, 2011 post" of what?
        out = {"story": story, "sources": [self.cite(u) for u in e["sources"]]}
        if m := e["tag_meaning"]:
            out["meaning"] = {"kind": m["kind"], "text": m["explanation"], "src": m["source_numbers"]}
        aka = {key(n): n for n in [name, *e["name_variants"]] if key(n) != key(writer)}
        if aka:
            out["aka"] = list(aka.values())
        return out
