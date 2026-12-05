"""Automatic telemetry frame upload to the SatNOGS DB.

Posts each decoded telemetry frame to ``https://db.satnogs.org/api/telemetry/``
using the SiDS (Simple Downlink Sharing Convention): one form-urlencoded HTTP
POST per frame, authenticated with the user's permanent SatNOGS DB API key
(``Authorization: Token <key>``).

The POSTs run on a single background worker thread draining a queue so they
never block frame decoding or the UI. Failures are logged to ``fbsat59.log``
and dropped -- there is no retry, matching the fire-and-forget style of
``comms.log_broadcast``.

Settings live in ``app_settings`` under the ``satnogs_upload_settings`` key
(JSON: ``{"enabled": bool, "api_key": str}``). The station callsign and
location are read fresh from ``app_settings`` on every submit (keys
``callsign`` and ``observer_location``) so a settings change needs no restart.

Reference implementation: SkyRoof's ``SatnogsUploader.cs`` (VE3NEA/SkyRoof,
GPL-3.0).
"""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime

import httpx

from data import norad_alias

logger = logging.getLogger(__name__)

# Production SatNOGS DB telemetry endpoint (SiDS). The db-dev staging server
# exists only to test the SatNOGS platform itself and must not be used.
SATNOGS_TELEMETRY_URL = "https://db.satnogs.org/api/telemetry/"
SATNOGS_SATELLITES_URL = "https://db.satnogs.org/api/satellites/"

SATNOGS_UPLOAD_SETTINGS_KEY = "satnogs_upload_settings"

_HTTP_TIMEOUT_S = 15.0
# A long pass of a chatty beacon is a few hundred frames; cap the backlog so a
# stalled network cannot grow the queue without bound.
_QUEUE_MAXSIZE = 2000

SatnogsUploadSettings = dict[str, bool | str]

# (api_key, form_fields) -> (http_status, response_body)
PostFn = Callable[[str, dict[str, str]], tuple[int, str]]

# Called on the worker thread once a submission has been answered (or has failed):
# (accepted, http_status, body). http_status is 0 when there was no HTTP answer at
# all (network error); body is then the error text.
ResultFn = Callable[[bool, int, str], None]

# (api_key, norad_id) -> does the SatNOGS DB list a satellite with this norad_cat_id?
# None = could not be determined (network error).
LookupFn = Callable[[str, int], bool | None]


# --------------------------------------------------------------------------- #
# Settings (app_settings JSON blob, same pattern as comms.log_broadcast)
# --------------------------------------------------------------------------- #


def load_satnogs_upload_settings(conn: sqlite3.Connection) -> SatnogsUploadSettings:
    """Load SatNOGS upload preferences from app_settings.

    Returns a dict with keys ``enabled`` (bool) and ``api_key`` (str).
    """
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?",
        (SATNOGS_UPLOAD_SETTINGS_KEY,),
    ).fetchone()
    settings: SatnogsUploadSettings = {"enabled": False, "api_key": ""}
    if row and row[0]:
        try:
            stored = json.loads(str(row[0]))
            if isinstance(stored, dict):
                settings.update(stored)
        except (ValueError, TypeError):
            pass
    return settings


def save_satnogs_upload_settings(conn: sqlite3.Connection, settings: SatnogsUploadSettings) -> None:
    """Persist SatNOGS upload preferences to app_settings."""
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value, updated_at)"
        " VALUES (?, ?, CURRENT_TIMESTAMP)",
        (SATNOGS_UPLOAD_SETTINGS_KEY, json.dumps(settings)),
    )
    conn.commit()


def get_station_callsign(conn: sqlite3.Connection) -> str:
    """Return the saved station callsign (trimmed), or '' if unset."""
    row = conn.execute("SELECT value FROM app_settings WHERE key = 'callsign'").fetchone()
    return str(row[0]).strip() if row and row[0] else ""


def get_station_latlon(conn: sqlite3.Connection) -> tuple[float, float] | None:
    """Return ``(latitude_deg, longitude_deg)`` from the saved observer
    location, or ``None`` if no valid location is stored.
    """
    row = conn.execute("SELECT value FROM app_settings WHERE key = 'observer_location'").fetchone()
    if not row or not row[0]:
        return None
    try:
        data = json.loads(str(row[0]))
        return float(data["latitude_deg"]), float(data["longitude_deg"])
    except (ValueError, TypeError, KeyError):
        return None


# --------------------------------------------------------------------------- #
# SiDS field builder
# --------------------------------------------------------------------------- #


def _client_version() -> str:
    try:
        from fbsat59._version import __version__  # noqa: PLC0415

        return f"FBSAT59 {__version__}"
    except Exception:  # noqa: BLE001
        return "FBSAT59"


def satnogs_norad_candidates(conn: sqlite3.Connection, norad: int) -> list[int]:
    """NORAD ids the SatNOGS DB may know satellite *norad* by, best first.

    A satellite this app has migrated from a provisional (>= 90000) id to its real
    one is often still filed under the provisional id in the SatNOGS DB;
    ``satellites.satnogs_source_id`` records that id. The real id comes after it,
    then any other number of a satellite SatNOGS renumbered in place.
    """
    candidates: list[int] = []
    try:
        row = conn.execute(
            "SELECT satnogs_source_id FROM satellites WHERE norad_cat_id = ?", (norad,)
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row is not None and row[0]:
        candidates.append(int(row[0]))
    candidates.extend(n for n in norad_alias.all_ids(norad) if n not in candidates)
    return candidates


def upload_blocker(conn: sqlite3.Connection, force: bool = False) -> str | None:
    """Why an upload can not be made right now, or None if it can.

    One of ``"disabled"`` (the footer switch is off), ``"no_api_key"``,
    ``"no_callsign"`` or ``"no_location"``. *force* is for a send the user asked
    for explicitly: it ignores the automatic-upload switch but still needs the
    key, callsign and location.
    """
    settings = load_satnogs_upload_settings(conn)
    if not force and not settings.get("enabled"):
        return "disabled"
    if not str(settings.get("api_key", "")).strip():
        return "no_api_key"
    if not get_station_callsign(conn):
        return "no_callsign"
    if get_station_latlon(conn) is None:
        return "no_location"
    return None


def build_submission(
    conn: sqlite3.Connection,
    raw_frame: bytes | str,
    norad: int,
    received_at: datetime,
    force: bool = False,
) -> tuple[str, dict[str, str]] | None:
    """Build ``(api_key, sids_form_fields)`` for *raw_frame*.

    Returns ``None`` when a prerequisite is missing: upload disabled (unless
    *force*, see upload_blocker()), no API key, no callsign, or no saved
    location. The API key is returned separately from the form so it is never
    written to a log line.

    *raw_frame* is the frame as received (full AX.25 frame without the FCS);
    it is hex-encoded into the ``frame`` field (a ``str`` is already hex digits and is sent
    as it is, e.g. a CW block of an odd digit count). *received_at* is coerced to
    UTC for the ``timestamp`` field.
    """
    if upload_blocker(conn, force) is not None:
        return None
    settings = load_satnogs_upload_settings(conn)
    api_key = str(settings.get("api_key", "")).strip()
    callsign = get_station_callsign(conn)
    latlon = get_station_latlon(conn)
    assert latlon is not None  # upload_blocker() checked
    lat, lon = latlon

    ts = received_at.astimezone(UTC)
    fields = {
        "noradID": str(satnogs_norad_candidates(conn, norad)[0]),
        "source": callsign.upper(),
        "locator": "longLat",
        "longitude": f"{abs(lon):.4f}{'E' if lon >= 0 else 'W'}",
        "latitude": f"{abs(lat):.4f}{'N' if lat >= 0 else 'S'}",
        "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z",
        "frame": raw_frame if isinstance(raw_frame, str) else raw_frame.hex(),
        "version": _client_version(),
    }
    return api_key, fields


# --------------------------------------------------------------------------- #
# Uploader
# --------------------------------------------------------------------------- #


def _http_post(api_key: str, fields: dict[str, str]) -> tuple[int, str]:
    resp = httpx.post(
        SATNOGS_TELEMETRY_URL,
        data=fields,
        headers={"Authorization": f"Token {api_key}"},
        timeout=_HTTP_TIMEOUT_S,
    )
    return resp.status_code, resp.text


def _http_satellite_exists(api_key: str, norad: int) -> bool | None:
    """Does the SatNOGS DB list a satellite with this norad_cat_id? (read only)"""
    try:
        resp = httpx.get(
            SATNOGS_SATELLITES_URL,
            params={"norad_cat_id": str(norad), "format": "json"},
            headers={"Authorization": f"Token {api_key}"},
            timeout=_HTTP_TIMEOUT_S,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
    except (httpx.HTTPError, ValueError):
        return None
    return isinstance(data, list) and len(data) > 0


class SatnogsUploader:
    """Background uploader of decoded telemetry frames to the SatNOGS DB.

    A single instance is shared process-wide via :func:`get_satnogs_uploader`.
    :meth:`submit` is called on the GUI thread from the frame-decode slot; it
    resolves every SiDS field there (cheap ``app_settings`` reads) and hands
    only the finished form plus the API key to the worker thread, which does
    nothing but the POST -- so no SQLite handle is ever touched off-thread.
    """

    def __init__(self, post_fn: PostFn | None = None, lookup_fn: LookupFn | None = None) -> None:
        self._post: PostFn = post_fn or _http_post
        # The satellite check needs the network; a uploader built with a fake
        # post_fn (tests) skips it unless a lookup_fn is given too.
        self._lookup: LookupFn | None = lookup_fn or (
            _http_satellite_exists if post_fn is None else None
        )
        self._known_ids: dict[tuple[int, ...], int] = {}
        self._queue: queue.Queue[tuple[str, dict[str, str], ResultFn | None, list[int]] | None] = (
            queue.Queue(maxsize=_QUEUE_MAXSIZE)
        )
        self._thread = threading.Thread(target=self._run, name="SatnogsUploader", daemon=True)
        self._thread.start()

    def submit(
        self,
        conn: sqlite3.Connection,
        raw_frame: bytes | str,
        norad: int | None,
        received_at: datetime,
        force: bool = False,
        on_result: ResultFn | None = None,
    ) -> bool:
        """Queue *raw_frame* for upload. Returns ``True`` if it was queued.

        No-op (returns ``False``) when *norad* is ``None`` or any upload
        prerequisite is missing. *force* sends even though the automatic
        upload switch is off (an explicit user request, see upload_blocker()).
        *on_result*, if given, is called on the worker thread with the outcome
        (see ResultFn) -- "queued" only means the POST has not been made yet.
        """
        if norad is None:
            return False
        built = build_submission(conn, raw_frame, norad, received_at, force)
        if built is None:
            return False
        try:
            self._queue.put_nowait((*built, on_result, satnogs_norad_candidates(conn, norad)))
            return True
        except queue.Full:
            logger.warning("SatNOGS upload queue full -- dropping frame for NORAD %s", norad)
            return False

    def shutdown(self, timeout: float = 2.0) -> None:
        """Stop the worker thread. Used by tests; the process-wide singleton
        relies on the thread being a daemon at interpreter exit.
        """
        with contextlib.suppress(queue.Full):
            self._queue.put_nowait(None)
        self._thread.join(timeout=timeout)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                break
            api_key, fields, on_result, candidates = item
            resolved = self._resolve_norad(api_key, candidates)
            if isinstance(resolved, tuple):  # not sent: (status, why)
                logger.warning("SatNOGS upload not sent: %s", resolved[1])
                self._report(on_result, False, resolved[0], resolved[1])
                continue
            fields["noradID"] = str(resolved)
            try:
                status, body = self._post(api_key, fields)
            except Exception as exc:  # noqa: BLE001
                logger.warning("SatNOGS upload failed: %s", exc)
                self._report(on_result, False, 0, str(exc))
                continue
            accepted = 200 <= status < 300
            if accepted:
                logger.info(
                    "SatNOGS frame uploaded (HTTP %d) for NORAD %s",
                    status,
                    fields.get("noradID", "?"),
                )
            else:
                logger.warning(
                    "SatNOGS upload rejected: HTTP %d %s",
                    status,
                    body.strip()[:300],
                )
            self._report(on_result, accepted, status, body)

    def _resolve_norad(self, api_key: str, candidates: list[int]) -> int | tuple[int, str]:
        """The NORAD id to submit under, or (status, text) saying why the frame is not sent.

        The SatNOGS DB looks a submission's noradID up by norad_cat_id and, if it
        finds no such satellite, *creates a new satellite entry* for it -- so a
        frame filed under an id the DB does not know would neither reach the real
        satellite nor leave the DB clean. Each candidate is therefore checked
        (read only, once per run) and the first one the DB lists is used.
        """
        if self._lookup is None:
            return candidates[0]
        key = tuple(candidates)
        if key in self._known_ids:
            return self._known_ids[key]
        unknown = False
        for norad in candidates:
            found = self._lookup(api_key, norad)
            if found:
                self._known_ids[key] = norad
                return norad
            if found is None:
                unknown = True
        ids = "/".join(str(n) for n in candidates)
        if unknown:
            return 0, f"could not check whether the SatNOGS DB lists NORAD {ids}; not sent"
        return 404, (
            f"the SatNOGS DB does not list NORAD {ids}; not sent "
            "(it would create a new satellite entry there)"
        )

    @staticmethod
    def _report(on_result: ResultFn | None, accepted: bool, status: int, body: str) -> None:
        if on_result is None:
            return
        try:
            on_result(accepted, status, body)
        except Exception:  # noqa: BLE001
            logger.exception("SatNOGS upload result callback failed")


_uploader: SatnogsUploader | None = None


def get_satnogs_uploader() -> SatnogsUploader:
    """Return the process-wide :class:`SatnogsUploader` singleton."""
    global _uploader
    if _uploader is None:
        _uploader = SatnogsUploader()
    return _uploader
