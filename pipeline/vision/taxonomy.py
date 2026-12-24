"""What a photo shows: themes and an interest score, from CLIP image vectors.

Raw CLIP similarities say which of two photos looks more like "a brick wall", not whether either is one.
So a theme read off the picture is shown only once it has been taught where to say yes, from photos
labelled by hand (probe.py). Its prompts are the starting point for that.

Political and memorial graffiti look like any other: only the words tell. Those two come from what was
read (`WORDS`), not from the picture.

Hearts, skulls, crowns, animals and faces were tried and dropped: on real photos the model's best
guesses were parked cars and door handles.

The ORDER of THEMES is the bit order of the site's theme mask: append, never reorder.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import numpy as np

from . import probe
from .safety import canon, words

LOGIT_SCALE = 100.0  # CLIP's trained temperature
STORE_MIN = 0.10  # scores below this are left out of the scan row
SHOW = 0.5  # shown on the site at or above this
SHARPNESS = 3.0  # how fast a theme's score moves away from 0.5 on either side of its cut


@dataclass(frozen=True)
class Theme:
    id: str
    label: str
    group: str
    prompts: tuple[str, ...]


THEMES: tuple[Theme, ...] = (
    # -- style
    Theme("tag", "Tag", "style", (
        "a graffiti tag, a name scrawled in marker or spray paint",
        "a quick one-color graffiti signature on a wall",
        "handwritten graffiti tags covering a surface")),
    Theme("throwup", "Throw-up", "style", (
        "a graffiti throw-up with big bubble letters",
        "large outlined and filled-in bubble letters spray painted on a wall")),
    Theme("mural", "Piece / mural", "style", (
        "an elaborate colorful graffiti piece with many colors",
        "a detailed painted street art mural",
        "a wildstyle graffiti masterpiece")),
    Theme("sticker", "Sticker / poster", "style", (
        "stickers stuck on a pole or sign",
        "a wheatpaste poster or paper flyer glued to a wall",
        "a sticker slap with writing on it")),
    # -- surface
    Theme("brick", "Brick wall", "surface", ("graffiti on a red brick wall", "a photo of a brick wall")),
    Theme("concrete", "Concrete / stone", "surface", ("graffiti on a gray concrete wall", "graffiti on a stone or stucco wall")),
    Theme("door", "Door", "surface", ("graffiti on a door", "a photo of a front door of a building")),
    Theme("gate", "Roll-down gate", "surface", ("graffiti on a roll-down metal security gate of a store", "a closed corrugated metal shutter")),
    Theme("window", "Window", "surface", ("graffiti on a glass window", "scratched or painted writing on a storefront window")),
    Theme("fence", "Fence", "surface", ("graffiti on a wooden fence", "graffiti on a metal fence or railing")),
    Theme("pole", "Pole / sign", "surface", ("graffiti on a street light pole", "graffiti on the back of a street sign", "a utility pole with writing on it")),
    Theme("box", "Mailbox / utility box", "surface", ("graffiti on a blue mailbox", "graffiti on a metal utility cabinet on the sidewalk", "a tagged newspaper box or trash can")),
    Theme("bridge", "Bridge / overpass", "surface", ("graffiti on a bridge or highway overpass", "graffiti under a railroad viaduct")),
    Theme("vehicle", "Vehicle", "surface", ("graffiti on a truck or van", "graffiti on a train car or a trailer")),
    Theme("ground", "Ground", "surface", ("graffiti on the sidewalk", "spray paint on the ground, street or steps")),
    # -- content
    Theme("political", "Political", "content", ()),
    Theme("memorial", "Memorial", "content", ()),
)  # fmt: skip

# Interest: 0 = nothing to look at, 1 = worth a click.
QUALITY: dict[str, tuple[tuple[str, ...], float]] = {
    "piece": (("an elaborate colorful graffiti piece", "a beautiful detailed street art mural", "an impressive wildstyle graffiti masterpiece"), 1.0),
    "throwup": (("bold graffiti bubble letters filled with color", "a large two-color graffiti throw-up"), 0.75),
    "clean_tag": (("a clean stylish graffiti tag with flowing letters", "a crisp graffiti signature in a skilled handstyle"), 0.55),
    "scribble": (("an illegible messy scribble on a wall", "a few random lines of spray paint", "a sloppy scrawl in marker"), 0.2),
    "blank": (("a blank wall with nothing on it", "a wall that has been painted over", "a photo of an ordinary building"), 0.05),
    "bad_photo": (("a very blurry out of focus photo", "a dark underexposed photo", "a screenshot of a document or map"), 0.0),
}

# Is this piece of lettering painted by hand, or printed on a sign? Asked of the cut-out around each read.
PAINTED = ("graffiti letters spray painted on a surface", "a graffiti tag in marker", "handwritten scrawl on a wall", "graffiti lettering",
           "a name scribbled with a paint marker")  # fmt: skip
PRINTED = ("printed text on a sign", "a printed store sign", "a street sign with printed letters", "a printed label or sticker",
           "typeset text on a poster", "a logo with printed letters", "a license plate")  # fmt: skip

assert len(THEMES) <= 24
assert len({t.id for t in THEMES}) == len(THEMES)


def prompt_list() -> list[str]:
    """All distinct prompts, in a stable order."""
    seen: dict[str, None] = {}
    for t in THEMES:
        seen.update(dict.fromkeys(t.prompts))
    for ps, _ in QUALITY.values():
        seen.update(dict.fromkeys(ps))
    seen.update(dict.fromkeys(PAINTED + PRINTED))
    return list(seen)


def prompts_id() -> str:
    return hashlib.sha256("\n".join(prompt_list()).encode()).hexdigest()[:12]


def manifest_themes() -> list[dict]:
    return [{"id": t.id, "label": t.label, "group": t.group} for t in THEMES]


WORDS = {
    "political": frozenset(map(canon, """ACAB BLM ANTIFA FASCISM FASCIST FASCISTS RACISM RACIST RACISTS NAZI NAZIS CAPITALISM CAPITALIST SOCIALISM
        COMMUNISM ANARCHY COLONIALISM IMPERIALISM GENOCIDE INTIFADA ZIONISM ZIONIST ZIONISTS PALESTINE GAZA ISRAEL IDF UKRAINE MAGA TRUMP BIDEN
        OBAMA KAMALA KRASNER EVICTION EVICTIONS LANDLORD LANDLORDS GENTRIFICATION GENTRIFIERS DEFUND ABOLISH COPS POLICE REVOLUTION
        REVOLT RESIST SOLIDARITY PATRIARCHY FEMINIST FEMINISM ABORTION""".split())),
    "memorial": frozenset({canon("RIP")}),
}  # fmt: skip


def from_words(reads: list[dict]) -> set[str]:
    """Themes that the painted words give away. A campaign poster or a police sign is not graffiti."""
    said = {canon(w) for r in reads if r["c"] >= 0.6 and r.get("g", 0) >= 0.5 for w in words(r["t"])}
    text = " ".join(r["t"].upper() for r in reads if r.get("g", 0) >= 0.5)
    out = {theme for theme, vocabulary in WORDS.items() if said & vocabulary}
    return out | {"memorial"} if "REST IN PEACE" in text else out


def themes_of(row: dict) -> set[str]:
    """Themes confident enough to show for a scan row."""
    th = row.get("th") or {}
    return {t.id for t in THEMES if t.id not in WORDS and th.get(t.id, 0.0) >= SHOW} | from_words(row.get("reads") or [])


def theme_mask(row: dict) -> int:
    """Bit i set when THEMES[i] is shown."""
    shown = themes_of(row)
    return sum(1 << i for i, t in enumerate(THEMES) if t.id in shown)


def _softmax(z: np.ndarray) -> np.ndarray:
    z = z - z.max(-1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(-1, keepdims=True)


class Scorer:
    """Scores L2-normalised image vectors, given the text vectors of `prompt_list()`."""

    def __init__(self, text_vecs: np.ndarray, taught: dict[str, np.ndarray] | None = None):
        vec = dict(zip(prompt_list(), text_vecs, strict=True))

        def mean(ps):
            v = np.mean([vec[p] for p in ps], 0)
            return v / max(1e-9, float(np.linalg.norm(v)))

        self.prompt = {t.id: mean(t.prompts) for t in THEMES if t.prompts}
        self.taught = probe.load() if taught is None else taught
        self.quality = np.stack([mean(ps) for ps, _ in QUALITY.values()])
        self.weights = np.array([w for _, w in QUALITY.values()])
        self.lettering = np.stack([vec[p] for p in PAINTED + PRINTED])

    def priors(self) -> dict[str, np.ndarray]:
        """What sets each theme apart from the others of its group, as far as the text model knows."""
        out = {}
        for t in THEMES:
            others = [self.prompt[o.id] for o in THEMES if o.group == t.group and o.id != t.id and o.prompts]
            if t.prompts and others:
                v = self.prompt[t.id] - np.mean(others, 0)
                out[t.id] = v / np.linalg.norm(v)
        return out

    def theme_probs(self, x: np.ndarray) -> np.ndarray:
        """(n, dim) unit vectors -> (n, len(THEMES)); 0.5 is the line. A theme nobody has taught stays 0."""
        out = np.zeros((len(x), len(THEMES)))
        for i, t in enumerate(THEMES):
            if (w := self.taught.get(t.id)) is not None:
                out[:, i] = 1 / (1 + np.exp(-SHARPNESS * (x @ w[:-1] + w[-1])))
        return out

    def interest(self, x: np.ndarray) -> np.ndarray:
        # Softer temperature than the themes: this is a ranking, so avoid saturating at the class weights.
        return _softmax(0.5 * LOGIT_SCALE * x @ self.quality.T) @ self.weights

    def painted(self, x: np.ndarray) -> np.ndarray:
        """0 = printed, 1 = painted, for cut-outs of lettering."""
        return _softmax(LOGIT_SCALE * x @ self.lettering.T)[:, : len(PAINTED)].sum(1)

    def rows(self, x: np.ndarray) -> list[tuple[dict[str, float], float]]:
        """Contract-shaped (th, q) per image."""
        p, q = self.theme_probs(x), self.interest(x)
        return [
            ({t.id: round(float(v), 2) for t, v in zip(THEMES, row, strict=True) if v >= STORE_MIN}, round(float(qi), 3))
            for row, qi in zip(p, q, strict=True)
        ]
