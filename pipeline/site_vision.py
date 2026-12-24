"""Turns data/vision/* into the vision part of the site payload. Every input is optional."""

from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd

from . import config
from .vision import safety, taxonomy

MIN_CONF = 0.5
TOP_HOODS, TOP_WITH, TOP_PHOTOS, TOP_SIMILAR = 8, 6, 12, 8
_B36 = "0123456789abcdefghijklmnopqrstuvwxyz"


class VisionData:
    def __init__(self, scan: dict[str, dict], attribution: dict, emb: tuple[np.ndarray, np.ndarray] | None, rejected: set[str]):
        self.scan, self.emb = scan, emb
        # Only photos that were scanned and can still be looked at count for anything on the site.
        self.visible = {k for k, r in scan.items() if r["st"] == "ok"}
        self.generated: str | None = attribution.get("generated")
        # Names a person asked to have removed, and every misreading of them attribution knows about.
        # The attribution may be older than overrides.csv, so rejected writers are dropped here as well.
        self.hidden = ({safety.canon(x) for x in rejected} | set(attribution.get("hidden", []))) - {""}
        self.writers = []
        for w in attribution.get("writers", []):
            if safety.canon(w["name"]) in self.hidden or safety.canon(w["slug"]) in self.hidden:
                self.hidden |= {safety.canon(v[0]) for v in w.get("variants", [])} - {""}
            else:
                self.writers.append(w)

    @classmethod
    def load(cls, root: Path) -> "VisionData":
        root = Path(root)
        scan: dict[str, dict] = {}
        for p in sorted((root / "scan").glob("[0-9]*.jsonl")):
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    scan[row["k"]] = row
        w = root / "writers.json"
        attribution = json.loads(w.read_text(encoding="utf-8")) if w.exists() else {}
        keys, vecs = [], []
        for p in sorted((root / "emb").glob("[0-9]*.npz")):
            with np.load(p, allow_pickle=False) as z:
                keys.append(z["keys"])
                vecs.append(z["vecs"])
        rejected = set()
        o = root / "overrides.csv"
        if o.exists():
            with o.open(encoding="utf-8-sig", newline="") as f:  # Excel adds a byte order mark
                rejected = {
                    (r.get("name") or "").strip()
                    for r in csv.DictReader(f) if (r.get("action") or "").strip().lower() == "reject"
                }
        return cls(scan, attribution, (np.concatenate(keys), np.concatenate(vecs)) if keys else None, rejected)

    # ------------------------------------------------------------------------------------ manifest

    def themes(self) -> list[dict]:
        if not self.scan:
            return []
        return taxonomy.manifest_themes()

    def coverage(self, df: pd.DataFrame) -> dict:
        keys = set(df.media_key)
        rows = [r for k, r in self.scan.items() if k in keys]
        attributed = {h[0] for w in self.writers for h in w["hits"] if h[1] >= MIN_CONF} & keys & self.visible
        return {
            "photos": len(keys),
            "scanned": sum(r["st"] == "ok" for r in rows),
            "gone": sum(r["st"] == "gone" for r in rows),
            "readable": sum(bool(self.lettering(r)) for r in rows),
            "attributed": len(attributed),
        }

    # ----------------------------------------------------------------------------- per-year shards

    @staticmethod
    def lettering(scan_row: dict) -> list[dict]:
        """The reads worth showing: painted, not printed, and more than a guess."""
        return [r for r in scan_row.get("reads", []) if r.get("g", 1) >= 0.5 and r["c"] >= 0.4]

    def words_read(self, scan_row: dict) -> str:
        """The words read off a photo, without anything that must not be shown or searched for."""
        toks = safety.scrub(" ".join(x["t"] for x in self.lettering(scan_row)), reject=self.hidden).split()
        # scrub() compares single words; a hidden name can also be spread over several ("N O P E").
        longest = max(map(len, self.hidden), default=0)
        i = 0
        while i < len(toks):
            for j in range(i + 2, min(i + longest, len(toks)) + 1):
                if safety.canon("".join(toks[i:j])) in self.hidden:
                    del toks[i:j]
                    i = max(i - longest, -1)  # what is now side by side may spell it again
                    break
            i += 1
        return " ".join(toks)

    def site_shard(self, part: pd.DataFrame, hits: dict[str, list]) -> dict | None:
        """vision/YYYY.json, or None if no photo of that year has been looked at."""
        rows = [self.scan.get(k) for k in part.media_key]
        if not any(r and r["st"] in ("ok", "gone") for r in rows):
            return None
        s, q, w, b, k, words = [], [], [], [], [], []
        for i, (key, r) in enumerate(zip(part.media_key, rows)):
            state = {"ok": "1", "gone": "2"}.get(r["st"], "0") if r else "0"
            s.append(state)
            interest = r.get("q") if state == "1" else None
            q.append("-" if interest is None else _B36[round(min(max(interest, 0.0), 1.0) * 35)])
            if state != "1":
                continue
            for writer, conf, box in hits.get(key, ()):
                w += [i, writer, round(conf * 100)]
                b += box
            if mask := taxonomy.theme_mask(r):
                k += [i, mask]
            text = self.words_read(r).lower()
            if text:
                words += [i, text]
        return {"s": "".join(s), "q": "".join(q), "w": w, "b": b, "k": k, "r": words}

    # ------------------------------------------------------------------------------------- writers

    def site_writers(self, df: pd.DataFrame, years: list[int], hood_ix: dict[str, int], data_through: pd.Timestamp):
        """writers.json entries in rank order, plus {media_key: [(writerIdx, conf, box)]}."""
        owner = df[df.photo_group == df.request_id].drop_duplicates("media_key").set_index("media_key")
        local = owner.requested_at.dt.tz_convert(config.LOCAL_TZ)
        info = {
            key: (int(y), int(r), h, d.date().isoformat())
            for key, y, r, h, d in zip(owner.index, owner._year, owner._row, owner.neighborhood, local)
        }
        found = []
        for w in self.writers:
            best: dict[str, tuple[float, list]] = {}
            for key, conf, box in w["hits"]:
                if conf >= MIN_CONF and key in info and key in self.visible and conf > best.get(key, (0, None))[0]:
                    best[key] = (float(conf), box)
            if best:
                found.append((w, best))
        if not found:
            return [], {}

        through = data_through.tz_convert(config.LOCAL_TZ).date()
        stats = []
        for w, best in found:
            where = [info[k] for k in best]
            dates = sorted(x[3] for x in where)
            stats.append({
                "n": len(best), "first": dates[0], "last": dates[-1], "months": len({d[:7] for d in dates}),
                "hoods": Counter(x[2] for x in where if x[2]), "years": Counter(x[0] for x in where),
                "age": max((through - pd.Timestamp(dates[-1]).date()).days, 0),
            })
        max_n, max_months = max(s["n"] for s in stats), max(s["months"] for s in stats)
        max_hoods = max(len(s["hoods"]) for s in stats)
        entries = []
        for (w, best), s in zip(found, stats):
            parts = {
                "ups": math.log1p(s["n"]) / math.log1p(max_n),
                "spread": math.log1p(len(s["hoods"])) / math.log1p(max_hoods) if max_hoods else 0.0,
                "run": s["months"] / max_months,
                "fresh": math.exp(-s["age"] / 365),
            }
            score = 100 * (0.45 * parts["ups"] + 0.25 * parts["spread"] + 0.20 * parts["run"] + 0.10 * parts["fresh"])
            entries.append((round(score, 1), w, best, s, parts))
        entries.sort(key=lambda e: (-e[0], -e[3]["n"], e[1]["slug"]))

        hits: dict[str, list] = defaultdict(list)
        for i, (_, _, best, _, _) in enumerate(entries):
            for key, (conf, box) in best.items():
                hits[key].append((i, conf, [min(max(round(v * 1000), 0), 1000) for v in box]))
        together: dict[int, Counter] = defaultdict(Counter)
        for shared in hits.values():
            for (a, *_), (c, *_) in combinations(shared, 2):
                together[a][c] += 1
                together[c][a] += 1

        def ranked(counter, limit):
            return [[k, n] for k, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]]

        out = []
        for i, (score, w, best, s, parts) in enumerate(entries):
            photos = sorted(best, key=lambda k: (-(best[k][0] * (0.4 + (self.scan.get(k, {}).get("q") or 0))), k))
            out.append({
                "slug": w["slug"], "name": w["name"], "rank": i + 1, "score": score,
                "parts": {k: round(v, 2) for k, v in parts.items()},
                "n": s["n"], "first": s["first"], "last": s["last"], "months": s["months"],
                "years": [s["years"].get(y, 0) for y in years],
                "hoods": ranked({hood_ix[h]: n for h, n in s["hoods"].items()}, TOP_HOODS),
                "variants": [v[0] for v in w.get("variants", []) if safety.canon(v[0]) not in self.hidden],
                "with": ranked(together[i], TOP_WITH),
                "top": [list(info[k][:2]) for k in photos[:TOP_PHOTOS]],
            })
        return out, dict(hits)

    # ------------------------------------------------------------------------------------- similar

    def nearest_photos(self, df: pd.DataFrame) -> dict[int, dict]:
        """similar/YYYY.json payloads: the visually closest other photos for every embedded photo."""
        if self.emb is None:
            return {}
        first = df[df.photo_group == df.request_id].drop_duplicates("media_key").set_index("media_key")
        keys, vecs = self.emb
        use = np.array([k in first.index for k in keys], dtype=bool)
        keys, vecs = keys[use], vecs[use].astype(np.float32)
        order = np.argsort(keys, kind="stable")
        keys, vecs = keys[order], vecs[order]
        if len(keys) < 2:
            return {}
        years, rows = first.loc[keys, "_year"].to_numpy(), first.loc[keys, "_row"].to_numpy()
        want = min(TOP_SIMILAR, len(keys) - 1)
        near: dict[str, list] = {}
        # int8 products summed over 96 dims stay below 2**24, so float32 arithmetic here is exact and
        # the result does not depend on the CPU or BLAS that ran it.
        for lo in range(0, len(keys), 2048):
            sims = vecs[lo:lo + 2048] @ vecs.T
            sims[np.arange(len(sims)), np.arange(lo, lo + len(sims))] = -np.inf
            cut = -np.partition(-sims, want - 1, axis=1)[:, want - 1]
            for j, row in enumerate(sims):
                cand = np.flatnonzero(row >= cut[j])
                cand = cand[np.lexsort((cand, -row[cand]))][:want]
                near[keys[lo + j]] = [[int(years[c]), int(rows[c])] for c in cand]
        out = {}
        for y, part in df.groupby("_year"):
            s = [[int(r), *near[k]] for r, k in zip(part._row, part.media_key) if k in near]
            if s:
                out[int(y)] = {"n": len(part), "s": s}
        return out
