import datetime as dt

import pytest

from pipeline.vision import safety
from pipeline.vision.store import Request


@pytest.fixture
def city():
    """city(n) -> {key: Request}: n photos, each on its own corner and its own day."""

    def make(n, *, start=0, at=None, lat=39.95, lon=-75.16, spread=0.01, address=None):
        out = {}
        for i in range(start, start + n):
            k = f"{i:032x}"
            day = at or (dt.date(2020, 1, 1) + dt.timedelta(days=3 * i)).isoformat()
            out[k] = Request(i + 1, int(day[:4]), k, i + 1, f"{day}T12:00:00-05:00", lat + spread * (i % 7), lon + spread * (i // 7), address or f"{100 + i} ELM ST", "19123", "", "")
        return out

    return make


@pytest.fixture
def photo():
    """photo(key, "REZO", ("STAR", 0.9), ...) -> scan row with one read per argument."""

    def make(key, *texts, ph=None, box=None):
        reads = []
        for j, t in enumerate(texts):
            text, conf, *alts = t if isinstance(t, tuple) else (t, 0.93)
            r = {"t": text, "c": conf, "b": box or [0.1, round(0.05 + 0.3 * j, 2), 0.4, 0.1]}
            if alts:
                r["a"] = [list(a) for a in alts]
            reads.append(r)
        ph = ph or f"{hash(('ph', key)) & (1 << 64) - 1:016x}"
        return {"k": key, "st": "ok", "mv": "1", "w": 1024, "h": 768, "ph": ph, "reads": reads}

    return make


# A made-up word stands in for a slur, so the tests carry none.
@pytest.fixture
def blocked(monkeypatch, tmp_path):
    f = tmp_path / "terms.txt"
    f.write_text("\n".join(sorted(safety.digest_lines(["blorgen", "zib"]))))
    monkeypatch.setattr(safety, "TERMS_FILE", f)
    safety._terms.cache_clear()
    safety.is_blocked.cache_clear()
    yield
    safety._terms.cache_clear()
    safety.is_blocked.cache_clear()
