"""Files and tables: request rows, photo URLs, scan JSONL."""

from __future__ import annotations

import csv
import json
import os
import re
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
# Tests and trial runs point this at a scratch folder so they can never touch the real data.
DATA = Path(os.environ.get("PHITI_DATA_DIR") or ROOT / "data")
REQUESTS = DATA / "requests"
VISION = DATA / "vision"

CDN_NEW = "https://d17aqltn7cihbm.cloudfront.net/uploads/large_"
CDN_OLD = "https://d21tc4b3k3r3vo.cloudfront.net/uploads/27412/requests/"
# Photo URLs come from a public, user-fed API. Only ever fetch from the hosts the city uses.
ALLOWED_HOSTS = {"d17aqltn7cihbm.cloudfront.net", "d21tc4b3k3r3vo.cloudfront.net", "philly311.file.force.com"}
_HEX = re.compile(r"[0-9a-f]{32}\Z")

csv.field_size_limit(10_000_000)


def media_url(key: str) -> str | None:
    """media_key -> photo URL, or None when it is malformed or not on an allowed host."""
    if _HEX.match(key):
        return CDN_NEW + key
    if key.startswith("s:") and len(key) > 2:
        return CDN_OLD + quote(key[2:].strip(), safe="-_.~")
    if key.startswith("u:"):
        try:
            p = urlsplit(key[2:])
            ok = p.scheme == "https" and p.hostname in ALLOWED_HOSTS and p.port in (None, 443) and "@" not in p.netloc
        except ValueError:
            return None
        return key[2:] if ok else None
    return None


@dataclass(slots=True)
class Request:
    id: int
    year: int
    key: str
    group: int
    at: str  # ISO timestamp with offset
    lat: float | None
    lon: float | None
    address: str
    zipcode: str
    neighborhood: str
    area: str


def load_requests(folder: Path = REQUESTS) -> list[Request]:
    """Every canonical request that has a photo, in file order (contract section 1)."""
    out = []
    for path in sorted(Path(folder).glob("[0-9][0-9][0-9][0-9].csv")):
        year = int(path.stem)
        with open(path, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if not r["media_key"]:
                    continue
                out.append(
                    Request(
                        int(r["request_id"]), year, r["media_key"], int(r["photo_group"] or r["request_id"]),
                        r["requested_at"], float(r["lat"]) if r["lat"] else None, float(r["lon"]) if r["lon"] else None,
                        r["address"], r["zipcode"], r["neighborhood"], r["area"],
                    )
                )
    return out


def photo_index(requests: Iterable[Request]) -> dict[str, Request]:
    """media_key -> the request that owns the photo (the first to use it; decides the year partition)."""
    own: dict[str, Request] = {}
    for r in requests:
        cur = own.get(r.key)
        if cur is None or (r.id == r.group and cur.id != cur.group) or (
            (r.id == r.group) == (cur.id == cur.group) and (r.at, r.id) < (cur.at, cur.id)
        ):
            own[r.key] = r
    return own


# ------------------------------------------------------------------ JSON lines


def read_jsonl(path: Path) -> Iterator[dict]:
    """Yield rows; a torn line (the process was killed mid-write) is skipped, not fatal."""
    if not Path(path).exists():
        return
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("k"), str) and row.get("st") in ("ok", "gone", "error"):
                yield row


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def write_atomic(path: Path, data: str | bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data.encode() if isinstance(data, str) else data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_scan(folder: Path = VISION / "scan") -> dict[str, dict]:
    """media_key -> scan row, over all years."""
    return {r["k"]: r for p in sorted(Path(folder).glob("[0-9]*.jsonl")) for r in read_jsonl(p)}


def better(new: dict, old: dict | None) -> bool:
    """Should `new` replace `old`? A failed re-scan never wipes out a good earlier result."""
    if old is None:
        return True
    if new["st"] == "error" and old["st"] != "error":
        return False
    if new["st"] == "ok" and old["st"] == "ok" and new.get("mv") == old.get("mv") and "th" in old and "th" not in new:
        return False
    return True


def write_scan(rows: dict[str, dict], owner: dict[str, Request], folder: Path = VISION / "scan") -> dict[int, int]:
    """Write per-year files sorted by key. Rows whose photo is no longer in the request data are dropped."""
    by_year: dict[int, list[dict]] = {}
    for k, r in rows.items():
        if k in owner:
            by_year.setdefault(owner[k].year, []).append(r)
    for y, rs in by_year.items():
        rs.sort(key=lambda r: r["k"])
        write_atomic(Path(folder) / f"{y}.jsonl", "".join(dumps(r) + "\n" for r in rs))
    return {y: len(rs) for y, rs in sorted(by_year.items())}
