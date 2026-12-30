"""Plain file downloads from public sources, with patience for hosts that are busy or briefly down."""

from __future__ import annotations

import logging
import time

import requests

from . import config

log = logging.getLogger("phiti.download")


class DownloadError(RuntimeError):
    """The file could not be fetched."""


def get(url: str, session: requests.Session | None = None, attempts: int = 4, sleep=time.sleep) -> bytes:
    """The whole file. Retries what can heal and gives up at once on what cannot, such as a wrong address."""
    session, problem = session or requests.Session(), "no attempt made"
    for attempt in range(1, attempts + 1):
        try:
            r = session.get(url, timeout=config.TIMEOUT_S, headers={"User-Agent": config.USER_AGENT})
        except requests.RequestException as e:
            problem = f"{type(e).__name__}: {e}"
        else:
            if r.status_code == 200:
                return r.content
            problem = f"HTTP {r.status_code}"
            if r.status_code < 500 and r.status_code not in (408, 425, 429):
                raise DownloadError(f"{url}: {problem}")
        if attempt < attempts:
            wait = min(config.BACKOFF_CAP_S, config.BACKOFF_BASE_S * 2**attempt)
            log.warning("attempt %d/%d for %s failed (%s); retrying in %.0fs", attempt, attempts, url, problem, wait)
            sleep(wait)
    raise DownloadError(f"{url}: still failing after {attempts} attempts. Last problem: {problem}")
