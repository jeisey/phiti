"""Client for the city's CARTO SQL API. Read only."""

from __future__ import annotations

import logging
import random
import re
import time
from collections.abc import Iterator

import requests

from . import config

log = logging.getLogger("phiti.carto")
_RETRY_STATUS = {408, 425, 429}


class CartoError(RuntimeError):
    """The query can never succeed as sent (bad SQL, missing column, no access)."""


class CartoUnavailable(CartoError):
    """Upstream kept failing after every retry."""


class Carto:
    def __init__(self, session: requests.Session | None = None, url: str = config.CARTO_SQL_URL,
                 attempts: int = config.ATTEMPTS, sleep=time.sleep, rand=random.random):
        if attempts < 1:
            raise ValueError("attempts must be at least 1")
        self.session = session or requests.Session()
        self.url, self.attempts, self._sleep, self._rand = url, attempts, sleep, rand
        self.calls = 0

    def query(self, sql: str) -> dict:
        """One statement -> the parsed response. Retries what can heal, raises at once on what cannot."""
        problem = "no attempt made"
        for attempt in range(1, self.attempts + 1):
            wait = None
            try:
                self.calls += 1
                r = self.session.get(self.url, params={"q": sql}, timeout=config.TIMEOUT_S,
                                     headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"})
            except requests.RequestException as e:
                problem = f"{type(e).__name__}: {e}"
            else:
                # CARTO reports a statement timeout as a 4xx, or even inside a 200, but it is a matter of
                # load, not of the query.
                slow = r.status_code >= 400 and _overloaded(r.text)
                if r.status_code >= 500 or r.status_code in _RETRY_STATUS or slow:
                    problem = f"HTTP {r.status_code}: {_body(r)}"
                    wait = _retry_after(r)
                elif r.status_code != 200:
                    raise CartoError(f"CARTO rejected the query with HTTP {r.status_code}: {_body(r)}\nSQL: {sql[:500]}")
                else:
                    try:
                        payload = r.json()
                    except ValueError:
                        problem = f"HTTP 200 but not JSON: {_body(r)}"
                    else:
                        if not isinstance(payload, dict):
                            problem = f"unexpected response shape: {_body(r)}"
                        elif payload.get("error") and _overloaded(payload["error"]):
                            problem = f"HTTP 200 with an error: {_body(r)}"
                        elif payload.get("error"):
                            raise CartoError(f"CARTO error: {payload['error']}\nSQL: {sql[:500]}")
                        elif not isinstance(payload.get("rows"), list):
                            problem = f"response has no rows: {_body(r)}"
                        else:
                            return payload
            if attempt < self.attempts:
                if wait is None:  # exponential backoff, half fixed and half random
                    wait = min(config.BACKOFF_CAP_S, config.BACKOFF_BASE_S * 2 ** (attempt - 1)) * (0.5 + 0.5 * self._rand())
                log.warning("attempt %d/%d failed (%s); retrying in %.1fs", attempt, self.attempts, problem, wait)
                self._sleep(wait)
        raise CartoUnavailable(f"CARTO still failing after {self.attempts} attempts. Last problem: {problem}")

    def fields(self, table: str) -> dict[str, str]:
        """Column name -> CARTO type, without reading any row."""
        return {k: v.get("type", "") for k, v in self.query(f"SELECT * FROM {table} LIMIT 0").get("fields", {}).items()}

    def pages(self, table: str, columns: list[str], where: str, page_size: int = config.PAGE_SIZE) -> Iterator[list[dict]]:
        """All matching rows, walked by cartodb_id so that rows added meanwhile cannot shift a page."""
        after = 0
        while True:
            rows = self.query(
                f"SELECT {', '.join(columns)} FROM {table} WHERE ({where}) AND cartodb_id > {after} "
                f"ORDER BY cartodb_id LIMIT {page_size}"
            )["rows"]
            if rows:
                yield rows
                last = int(rows[-1]["cartodb_id"])
                if last <= after:
                    raise CartoError(f"paging did not advance past cartodb_id {after}")
                after = last
            if len(rows) < page_size:
                return


def _overloaded(message) -> bool:
    return bool(re.search(r"timeout|timed out|platform's limits|rate limit", str(message or ""), re.IGNORECASE))


def _body(r) -> str:
    """The start of a response, for messages. Of a web page (from a proxy, or for maintenance), its words."""
    text, what = r.text or "", ""
    if re.match(r"\s*<(!doctype html|html|head|body)", text, re.IGNORECASE):
        what = "a web page saying: "
        text = re.sub(r"(?is)<(script|style)\b.*?</\1>|<!--.*?-->|<[^>]*>", " ", text)
    return what + (" ".join(text.split())[:300] or "(nothing)")


def _retry_after(r) -> float | None:
    v = (r.headers or {}).get("Retry-After", "")
    return min(float(v), 300.0) if str(v).isdigit() else None
