"""TLEs of the Iridium NEXT constellation, used only for the radar display.

Kept in a cache file of their own (not the satellite database) so that dozens of
satellites do not appear in the satellite list.  CelesTrak blocks clients that
ask too often, so the cache is reused for a day and a failed attempt is not
repeated for two hours.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import httpx

from data.omm import celestrak_to_tle_text

logger = logging.getLogger(__name__)

URL = "https://celestrak.org/NORAD/elements/gp.php?GROUP=iridium-NEXT&FORMAT=JSON"
MAX_AGE_S = 24 * 3600
RETRY_AFTER_S = 2 * 3600


def cache_path() -> Path:
    """Default cache file, next to the database."""
    from data.database import get_db_path

    return get_db_path().parent / "iridium_next.tle"


def parse_tle_text(text: str) -> list[tuple[str, str, str]]:
    """Return (name, line1, line2) for every element set in three-line TLE text."""
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    return [
        (lines[i - 1].strip(), lines[i], lines[i + 1])
        for i in range(1, len(lines) - 1)
        if lines[i].startswith("1 ") and lines[i + 1].startswith("2 ")
    ]


def _age(path: Path) -> float:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return float("inf")


def load_iridium_tles(path: Path | None = None) -> list[tuple[str, str, str]]:
    """Return the constellation's TLEs, downloading them when the cache is old.

    Blocking (network); call from a worker thread.  Falls back to an old cache,
    and to an empty list when there is none.
    """
    path = path or cache_path()
    attempt = path.with_suffix(".attempt")
    if _age(path) > MAX_AGE_S and _age(attempt) > RETRY_AFTER_S:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            attempt.touch()
            response = httpx.get(URL, timeout=30.0, follow_redirects=True)
            response.raise_for_status()
            text = celestrak_to_tle_text(response.text)
            if not parse_tle_text(text):
                raise ValueError("no element sets in the reply")
            path.write_text(text, encoding="utf-8")
        except (httpx.HTTPError, OSError, ValueError) as exc:
            logger.warning("Iridium TLE download failed: %s", exc)
    try:
        return parse_tle_text(path.read_text(encoding="utf-8"))
    except OSError:
        return []
