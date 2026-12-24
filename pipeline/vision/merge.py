"""Stage 2: fold shard files into data/vision/scan/YYYY.jsonl and data/vision/emb/YYYY.npz.

    python -m pipeline.vision.merge .scan/

Safe to repeat: merging the same shards twice changes nothing, and a failed re-scan never replaces a
good row, so a job that loses a race to push can reset, merge again and retry.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

from . import embed
from .scan import clean_reads, unpack_vec
from .store import VISION, better, load_requests, load_scan, photo_index, read_jsonl, write_scan


class SuspiciousScan(RuntimeError):
    pass


def merge(paths: list[Path], vision: Path = VISION, owner=None, *, force: bool = False) -> dict:
    owner = photo_index(load_requests()) if owner is None else owner
    rows = load_scan(vision / "scan")
    vecs: dict[str, np.ndarray] = {}
    seen: Counter = Counter()
    fresh: dict[str, dict] = {}
    for path in paths:
        for r in read_jsonl(path):
            if r["k"] in owner and better(r, fresh.get(r["k"])):
                fresh[r["k"]] = r
    changed = 0
    for k, r in fresh.items():
        seen[r["st"]] += 1
        e = r.pop("e", None)
        if better(r, rows.get(k)):
            changed += rows.get(k) != r
            rows[k] = r
            if e:
                vecs[k] = unpack_vec(e)
    n = sum(seen.values())
    # A CDN outage or block can look like a mass deletion. Do not record it as one.
    if not force and n >= 200 and seen["gone"] > 0.6 * n:
        raise SuspiciousScan(f"{seen['gone']} of {n} photos reported gone; check the photo host, then re-run with --force if it is real")
    for r in rows.values():  # terms blocked since a photo was scanned leave the public files too
        if r.get("reads"):
            clean_reads(r["reads"])
    counts = write_scan(rows, owner, vision / "scan")
    if vecs:
        embed.add(vecs, owner, vision)
    return {"merged": n, "changed": changed, **seen, "embedded": len(vecs), "total": sum(counts.values())}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("shards", type=Path, nargs="+", help="shard files, or folders searched for shard-*.jsonl")
    ap.add_argument("--force", action="store_true", help="accept a scan in which most photos are gone")
    a = ap.parse_args(argv)
    paths = [f for p in a.shards for f in (sorted(p.rglob("shard-*.jsonl")) if p.is_dir() else [p])]
    if not paths:
        print("no shard files found", file=sys.stderr)
        return 1
    try:
        print(json.dumps(merge(paths, force=a.force)))
    except SuspiciousScan as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
