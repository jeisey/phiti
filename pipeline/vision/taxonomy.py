"""What a photo shows: themes and an interest score, from CLIP image/text similarity.

Each theme has a few prompts; their text embeddings are averaged. A theme's score is a softmax
against the prompts it could be confused with, never a raw cosine (raw CLIP cosines for unrelated
prompts all sit around 0.2 and are not comparable between prompts):

* style, surface: one softmax per group, including a neutral class that is not reported;
* content: each theme on its own against the neutral class, since a photo can show several.

`bias` shifts a theme's logit. CLIP over-fires on some prompts; after the first real scan, look at
`python -m pipeline.vision.embed report` and set biases there rather than rewriting prompts blind.

Political and memorial graffiti look like any other: only the words tell. Those two come from what was
read (`WORDS`), not from the picture.

The ORDER of THEMES is the bit order of the site's theme mask: append, never reorder.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import numpy as np

from .safety import canon, words

LOGIT_SCALE = 100.0  # CLIP's trained temperature
STORE_MIN = 0.10  # scores below this are left out of the scan row


@dataclass(frozen=True)
class Theme:
    id: str
    label: str
    group: str
    prompts: tuple[str, ...]
    bias: float = 0.0
    threshold: float = 0.5  # shown on the site at or above this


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
    Theme("stencil", "Stencil", "style", (
        "a stencil graffiti, an image sprayed through a cut-out stencil",
        "a small stenciled spray paint design")),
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
    Theme("face", "Face / character", "content", ("a painted cartoon character or face", "a drawing of a face on a wall")),
    Theme("heart", "Heart", "content", ("a heart shape drawn on a wall", "a painted love heart")),
    Theme("skull", "Skull", "content", ("a drawing of a skull on a wall", "a painted skull and bones")),
    Theme("crown", "Crown", "content", ("a crown symbol drawn above a graffiti tag", "a drawing of a crown")),
    Theme("animal", "Animal", "content", ("a painting of an animal on a wall", "a drawing of a bird, cat or dog in graffiti")),
    Theme("political", "Political", "content", ("a political slogan spray painted on a wall", "protest graffiti with a political message", "an anarchy symbol spray painted on a wall")),
    Theme("memorial", "Memorial", "content", ("rest in peace memorial graffiti", "R.I.P. written on a wall with a name and dates")),
)  # fmt: skip

NEUTRAL: dict[str, tuple[str, ...]] = {
    "style": ("a clean wall with no graffiti", "a photo of a street or a building", "a blurry photo of nothing in particular", "a freshly painted blank surface"),
    "surface": ("a photo", "a close-up photo of writing", "a photo of a street", "a dark blurry photo"),
    "content": ("a graffiti tag of plain letters", "a photo of a wall", "scribbled illegible writing on a wall", "a photo of a street"),
}  # fmt: skip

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
    for ps in NEUTRAL.values():
        seen.update(dict.fromkeys(ps))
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
    return {t.id for t in THEMES if t.id not in WORDS and th.get(t.id, 0.0) >= t.threshold} | from_words(row.get("reads") or [])


def theme_mask(row: dict) -> int:
    """Bit i set when THEMES[i] is shown."""
    shown = themes_of(row)
    return sum(1 << i for i, t in enumerate(THEMES) if t.id in shown)


def _softmax(z: np.ndarray) -> np.ndarray:
    z = z - z.max(-1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(-1, keepdims=True)


class Scorer:
    """Scores L2-normalised image vectors against the text vectors of `prompt_list()`."""

    def __init__(self, text_vecs: np.ndarray):
        vec = dict(zip(prompt_list(), text_vecs, strict=True))

        def mean(ps):
            v = np.mean([vec[p] for p in ps], 0)
            return v / max(1e-9, float(np.linalg.norm(v)))

        self.theme = np.stack([mean(t.prompts) for t in THEMES])
        self.bias = np.array([t.bias for t in THEMES])
        self.neutral = {g: np.stack([vec[p] for p in ps]) for g, ps in NEUTRAL.items()}
        self.quality = np.stack([mean(ps) for ps, _ in QUALITY.values()])
        self.weights = np.array([w for _, w in QUALITY.values()])
        self.lettering = np.stack([vec[p] for p in PAINTED + PRINTED])

    def theme_probs(self, x: np.ndarray) -> np.ndarray:
        """(n, dim) unit vectors -> (n, len(THEMES)) probabilities."""
        out = np.zeros((len(x), len(THEMES)))
        z = LOGIT_SCALE * x @ self.theme.T + self.bias
        for g in ("style", "surface"):
            cols = [i for i, t in enumerate(THEMES) if t.group == g]
            nz = LOGIT_SCALE * x @ self.neutral[g].T
            out[:, cols] = _softmax(np.concatenate([z[:, cols], nz], 1))[:, : len(cols)]
        nz = LOGIT_SCALE * x @ self.neutral["content"].T
        for i, t in enumerate(THEMES):
            if t.group == "content":
                out[:, i] = _softmax(np.concatenate([z[:, [i]], nz], 1))[:, 0]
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
