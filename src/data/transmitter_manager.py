"""
Transponder management module

Manages data retrieved from SATNOGS and manually added data in an integrated way.
Records with manual_override=True are not overwritten by SATNOGS sync.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import sqlite3
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from data import norad_alias
from data.favorites import get_groups, move_groups, set_groups
from data.http_client import DEFAULT_HEADERS
from data.omm import parse_tle_norad
from i18n import get_language

logger = logging.getLogger(__name__)

SATNOGS_API_BASE = "https://db.satnogs.org/api"
SATNOGS_TRANSMITTERS_URL = f"{SATNOGS_API_BASE}/transmitters/"
SATNOGS_SATELLITES_URL = f"{SATNOGS_API_BASE}/satellites/"

# Most renumbering checks (one request each) a single name sync makes.
_MAX_RENUMBER_LOOKUPS = 50

# Logs keyed by satellite number that follow a renumbered satellite.
_SATELLITE_LOG_COLUMNS = (
    ("telemetry_log", "norad_cat_id"),
    ("sstv_log", "norad_sat"),
    ("ssdv_groups", "norad"),
)

# Path to the bundled community transmitter frequency database.
# In a PyInstaller bundle the file is collected to data/ under _MEIPASS.
_COMMUNITY_JSON = (
    Path(sys._MEIPASS) / "data" / "community_transmitters.json"  # type: ignore[attr-defined]
    if getattr(sys, "frozen", False)
    else Path(__file__).parent / "community_transmitters.json"
)

# Path to the bundled EME frequency database (Moon-only, not stored in SQLite).
_EME_JSON = (
    Path(sys._MEIPASS) / "data" / "eme_frequencies.json"  # type: ignore[attr-defined]
    if getattr(sys, "frozen", False)
    else Path(__file__).parent / "eme_frequencies.json"
)

# Sentinel NORAD ID used for the Moon throughout the UI layer.
_MOON_ID: int = -1

# Matches "CTCSS 67.0 Hz" or "CTCSS 100 Hz" in transmitter description text
_CTCSS_RE = re.compile(r"CTCSS\s+([\d.]+)\s*Hz", re.IGNORECASE)

# Matches the numeric placeholder names this module falls back to when no real
# satellite name is known yet ("#12345", "Satellite #12345"). Space-Track's own
# "OBJECT X" placeholder is checked separately since it never carries a "#".
_PLACEHOLDER_NAME_RE = re.compile(r"^(Satellite\s+)?#\d+$", re.IGNORECASE)


def _is_placeholder_name(name: str) -> bool:
    """True when *name* is one of our own numeric placeholders or a
    Space-Track generic object name — i.e. safe to overwrite with a real
    name once one becomes known."""
    return name.upper().startswith("OBJECT ") or bool(_PLACEHOLDER_NAME_RE.match(name))


# SatNOGS status → DB status normalization map
# 'future'/'re-entered' are converted to match the CHECK constraint ('alive','dead','unknown')
#
# 2026-09-01: SatNOGS reworked the /api/satellites/ 'status' vocabulary. It no
# longer carries an operational judgement: 'alive'/'dead' were dropped and every
# orbiting object is now reported as 'in orbit' (a separate 'decayed' date field
# and 'reception_status' now carry the finer detail). 'in orbit' is mapped to
# 'alive' to preserve the previous colour-coding behaviour; the real operational
# signal in this app comes from amsat_status anyway. Without this entry an
# unrecognised value fell through to 'unknown', which silently flipped ~1700
# in-orbit satellites (METEOR/NOAA/Metop included) to grey "status unknown" on
# the first sync after the SatNOGS change (see database.py's one-time repair).
# Provisional number -> official number SatNOGS has not published yet. Used as if it
# were the record's norad_follow_id; a follow id SatNOGS does publish wins. Remove an
# entry once SatNOGS carries the number itself.
_KNOWN_FOLLOWS: dict[int, int] = {
    98290: 69795,  # PROVES - Electra (CelesTrak "PROVES-ELECTRA", 2026-12-11)
}
# OSCAR designators AMSAT already uses but SATNOGS has not yet listed among a
# satellite's alias names. Merged into alt_names on sync so the AMSAT Status
# matching (name / alt_names / designator) finds them. Remove an entry once
# SATNOGS carries the designator itself.
_EXTRA_ALT_NAMES: dict[int, list[str]] = {
    68446: ["SO-127"],  # HADES-SA
}

_SATNOGS_STATUS_MAP: dict[str, str] = {
    "alive": "alive",
    "in orbit": "alive",
    "dead": "dead",
    "re-entered": "dead",
    "future": "unknown",
}


class TransmitterManager:
    """
    Class managing transponder CRUD operations and SATNOGS synchronization.
    Called from both the UI thread and background threads;
    each method uses an independent DB connection (thread-safe).
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # ------------------------------------------------------------------ #
    # Read
    # ------------------------------------------------------------------ #

    def get_transmitters(
        self,
        norad_cat_id: int,
        include_dead: bool = False,
    ) -> list[dict[str, Any]]:
        """
        Return the transponder list for the specified satellite.
        Returns manually added data and SATNOGS data in an integrated way.
        For MOON_ID (-1) returns the static EME frequency list from eme_frequencies.json.
        """
        if norad_cat_id == _MOON_ID:
            return self._get_eme_transmitters()

        query = """
            SELECT * FROM transmitters
            WHERE norad_cat_id = ?
            {}
            ORDER BY alive DESC, source DESC, description
        """.format("" if include_dead else "AND alive = 1")

        rows = self._conn.execute(query, (norad_cat_id,)).fetchall()
        return [dict(r) for r in rows]

    def _get_eme_transmitters(self) -> list[dict[str, Any]]:
        """Load and return the static EME frequency table from eme_frequencies.json."""
        try:
            with _EME_JSON.open(encoding="utf-8") as fh:
                entries: list[dict[str, Any]] = json.load(fh)
            return [e for e in entries if "uuid" in e]
        except Exception:
            return []

    def get_all_satellites(self) -> list[dict[str, Any]]:
        """Return the list of trackable satellites (those with TLE data)"""
        rows = self._conn.execute("""
            SELECT s.*, t.quality_score, t.fetched_at as tle_fetched_at
            FROM satellites s
            LEFT JOIN tle_data t ON s.norad_cat_id = t.norad_cat_id
            ORDER BY s.name
        """).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ #
    # Community transmitter loader
    # ------------------------------------------------------------------ #

    def load_community_transmitters(self) -> dict[str, int]:
        """
        Load bundled community transmitters from community_transmitters.json
        into the DB (source='community').

        - Skips comment-only entries (no 'uuid' key).
        - Does NOT overwrite records where source='manual'.
        - On conflict (same uuid), updates all fields unless manual_override=1.
        - Returns: {"inserted": N, "updated": N, "skipped": N}
        """
        if not _COMMUNITY_JSON.exists():
            return {"inserted": 0, "updated": 0, "skipped": 0}

        with open(_COMMUNITY_JSON, encoding="utf-8") as fh:
            entries: list[dict[str, Any]] = json.load(fh)

        stats = {"inserted": 0, "updated": 0, "skipped": 0}
        now = datetime.now(UTC).isoformat()

        for entry in entries:
            if "uuid" not in entry:
                continue  # skip comment-only objects

            xpdr_uuid: str = entry["uuid"]
            norad_cat_id: int = entry["norad_cat_id"]
            # A satellite name may carry a Japanese twin (satellite_name_ja); the English UI
            # never shows it.
            sat_name: str | None = (
                entry.get("satellite_name_ja")
                if get_language() == "ja" and entry.get("satellite_name_ja")
                else entry.get("satellite_name")
            )

            # Ensure the satellite record exists (an entry may move to a new
            # NORAD ID between releases, so this is not only for new rows).
            self._conn.execute(
                "INSERT OR IGNORE INTO satellites (norad_cat_id, name, updated_at)"
                " VALUES (?, ?, ?)",
                (norad_cat_id, sat_name or f"#{norad_cat_id}", now),
            )

            if norad_cat_id < 0 and sat_name:
                # Pseudo-satellites are ours alone: keep their name current.
                self._conn.execute(
                    "UPDATE satellites SET name = ? WHERE norad_cat_id = ?",
                    (sat_name, norad_cat_id),
                )

            existing = self._conn.execute(
                "SELECT source, manual_override FROM transmitters WHERE uuid = ?",
                (xpdr_uuid,),
            ).fetchone()

            if existing:
                if existing["source"] == "manual" or existing["manual_override"]:
                    stats["skipped"] += 1
                    continue
                self._conn.execute(
                    """
                    UPDATE transmitters SET
                        norad_cat_id=?, description=?, type=?,
                        uplink_low=?, uplink_high=?, downlink_low=?, downlink_high=?,
                        mode=?, invert=?, baud=?,
                        ctcss_tone=?, ctcss_tone_type=?,
                        alive=1, source='community', updated_at=?
                    WHERE uuid=?
                    """,
                    (
                        norad_cat_id,
                        entry.get("description", ""),
                        entry.get("type", "Transponder"),
                        entry.get("uplink_low"),
                        entry.get("uplink_high"),
                        entry.get("downlink_low"),
                        entry.get("downlink_high"),
                        entry.get("mode"),
                        int(bool(entry.get("invert", False))),
                        entry.get("baud"),
                        entry.get("ctcss_tone"),
                        None,
                        now,
                        xpdr_uuid,
                    ),
                )
                stats["updated"] += 1
            else:
                self._conn.execute(
                    """
                    INSERT INTO transmitters (
                        uuid, norad_cat_id, description, type,
                        uplink_low, uplink_high, downlink_low, downlink_high,
                        mode, invert, baud,
                        ctcss_tone, ctcss_tone_type,
                        alive, source, manual_override, notes, updated_at
                    ) VALUES (
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?,
                        ?, ?,
                        1, 'community', 0, ?, ?
                    )
                    """,
                    (
                        xpdr_uuid,
                        norad_cat_id,
                        entry.get("description", ""),
                        entry.get("type", "Transponder"),
                        entry.get("uplink_low"),
                        entry.get("uplink_high"),
                        entry.get("downlink_low"),
                        entry.get("downlink_high"),
                        entry.get("mode"),
                        int(bool(entry.get("invert", False))),
                        entry.get("baud"),
                        entry.get("ctcss_tone"),
                        None,
                        entry.get("notes", ""),
                        now,
                    ),
                )
                stats["inserted"] += 1

            self._seed_community_offsets(xpdr_uuid, entry)

        self._conn.commit()
        return stats

    def _seed_community_offsets(self, xpdr_uuid: str, entry: dict[str, Any]) -> None:
        """Apply a community entry's default rx_offset_hz / ul_offset_hz once.

        Runs a single time per transmitter UUID (tracked by an app_settings
        marker) and only fills offsets that are still 0/NULL, so a value the
        operator later changes -- even back to 0 -- is never overwritten by a
        subsequent launch. Works for both freshly inserted rows and rows
        that already existed before the JSON gained an offset.
        """
        defaults = {
            col: float(entry[col]) for col in ("rx_offset_hz", "ul_offset_hz") if entry.get(col)
        }
        if not defaults:
            return
        marker = f"community_offset_seeded:{xpdr_uuid}"
        if self._conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (marker,)).fetchone():
            return
        for col, value in defaults.items():
            self._conn.execute(
                f"UPDATE transmitters SET {col} = ? WHERE uuid = ? AND COALESCE({col}, 0) = 0",
                (value, xpdr_uuid),
            )
        self._conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at)"
            " VALUES (?, '1', CURRENT_TIMESTAMP)",
            (marker,),
        )

    # ------------------------------------------------------------------ #
    # Manual add / edit / delete
    # ------------------------------------------------------------------ #

    def add_manual_transmitter(
        self,
        norad_cat_id: int,
        description: str,
        downlink_low: int,
        mode: str,
        *,
        uplink_low: int | None = None,
        uplink_high: int | None = None,
        downlink_high: int | None = None,
        invert: bool = False,
        ctcss_tone: float | None = None,
        ctcss_tone_type: str | None = None,
        baud: int | None = None,
        notes: str = "",
        xpdr_type: str = "Transponder",
        manual_override: bool = True,
        rx_offset_hz: float = 0.0,
        ul_offset_hz: float = 0.0,
    ) -> str:
        """
        Manually add a transponder.
        Returns: the generated UUID
        """
        new_uuid = f"manual-{uuid.uuid4()}"
        now = datetime.now(UTC).isoformat()

        # Register a placeholder satellite record if it does not exist
        self._conn.execute(
            """
            INSERT OR IGNORE INTO satellites (norad_cat_id, name, updated_at)
            VALUES (?, ?, ?)
        """,
            (norad_cat_id, f"Satellite #{norad_cat_id}", now),
        )

        self._conn.execute(
            """
            INSERT INTO transmitters (
                uuid, norad_cat_id, description, type,
                uplink_low, uplink_high, downlink_low, downlink_high,
                mode, invert, baud,
                ctcss_tone, ctcss_tone_type,
                alive, source, manual_override, notes, rx_offset_hz, ul_offset_hz,
                updated_at
            ) VALUES (
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?,
                1, 'manual', ?, ?, ?, ?, ?
            )
        """,
            (
                new_uuid,
                norad_cat_id,
                description,
                xpdr_type,
                uplink_low,
                uplink_high,
                downlink_low,
                downlink_high,
                mode,
                int(invert),
                baud,
                ctcss_tone,
                ctcss_tone_type,
                int(manual_override),
                notes,
                rx_offset_hz,
                ul_offset_hz,
                now,
            ),
        )
        self._conn.commit()
        return new_uuid

    def update_transmitter(
        self,
        xpdr_uuid: str,
        **fields: Any,
    ) -> None:
        """
        Update a transponder.
        If manual_override is explicitly passed, that value is used;
        otherwise the current value is preserved.
        """
        allowed = {
            "description",
            "type",
            "uplink_low",
            "uplink_high",
            "downlink_low",
            "downlink_high",
            "mode",
            "invert",
            "ctcss_tone",
            "ctcss_tone_type",
            "baud",
            "alive",
            "notes",
            "manual_override",
            "rx_offset_hz",
            "ul_offset_hz",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return

        updates["updated_at"] = datetime.now(UTC).isoformat()

        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [xpdr_uuid]
        self._conn.execute(
            f"UPDATE transmitters SET {set_clause} WHERE uuid = ?",
            values,
        )
        self._conn.commit()

    def delete_transmitter(self, xpdr_uuid: str) -> None:
        """Delete a transponder (recommended only for manually added ones)"""
        self._conn.execute("DELETE FROM transmitters WHERE uuid = ?", (xpdr_uuid,))
        self._conn.commit()

    # ------------------------------------------------------------------ #
    # Provisional-ID migration pipeline
    # ------------------------------------------------------------------ #

    def _run_migration_pipeline(
        self,
        fake_id: int,
        real_id: int,
        renumbered: bool = False,
        unlisted_target: bool = False,
    ) -> None:
        """Migrate a satellite from a provisional NORAD ID to the official NORAD ID.

        Called when the official NORAD ID is confirmed (either via norad_follow_id in
        the SATNOGS satellite API, or when the SATNOGS TLE API returns a TLE whose
        line1 encodes a different NORAD than the provisional ID).

        Idempotent: safe to call multiple times on the same satellite pair.

        Refuses to run entirely if the official satellite already has its own
        transmitters *and* an already-confirmed (non-placeholder) name (see
        guard below) — a well-established satellite must never be linked to
        an unrelated provisional ID.

        Steps executed in order:
          1. Ensure the official satellite record exists in the DB.
          2. Update the official satellite's name if it is a Space-Track placeholder.
          3. Migrate the TLE from provisional → official (skipped when a manual TLE
             already exists on the official side).
          4. Migrate transmitters from provisional → official (skipped when the
             official side already has transmitters).
          5. Move favorite group membership and Autotrack list entries from
             provisional → official.
          6. Record satnogs_source_id = fake_id on the official satellite so that
             future SATNOGS syncs query under the provisional ID.
          7. Hide the provisional satellite (is_hidden = 2).

        *renumbered* is for a satellite SatNOGS renumbered in place (see
        _migrate_renumbered_satellites()): the old number no longer exists there,
        so it is kept in former_norad_id rather than as the id to query, all its
        transmitters move, and its logs follow it.

        *unlisted_target* means SatNOGS has no record of its own under *real_id*,
        so whatever that row holds came from a provisional satellite and the guard
        does not apply.
        """
        now = datetime.now(UTC).isoformat()

        # --- Step 1: load provisional satellite info ---------------------------
        fake_row = self._conn.execute(
            "SELECT name, status, alt_names FROM satellites WHERE norad_cat_id = ?",
            (fake_id,),
        ).fetchone()
        if not fake_row:
            return  # Nothing to migrate

        # Guard: an official satellite that already has its own established
        # transmitters is not a placeholder waiting for an identity. Refuse to
        # link it to an unrelated provisional ID — this happens for real when a
        # freshly deployed CubeSat's TLE briefly matches its host satellite's
        # orbit right after deployment (e.g. Coconut/98292 vs. ISS/25544 on
        # 2026-07-02), which would otherwise hijack the host's satnogs_source_id.
        #
        # "Already has transmitters" alone is not enough, though: TransmitterManager.
        # sync_from_satnogs() itself can legitimately create the official row and
        # attach the real transmitters to it (routed via the transmitter payload's
        # own norad_follow_id) *before* sync_satellite_names() ever gets a chance
        # to run this pipeline for the same pair — sync_from_satnogs() runs first
        # in the normal startup sequence. When that happens, real_tx_count > 0 is
        # true for a satellite that is this exact remnant's own official ID, not
        # an unrelated one, and the row it created is still under its "#NNNNN"
        # placeholder name (INSERT OR IGNORE INTO satellites (norad_cat_id, name,
        # updated_at) VALUES (storage_id, f"#{storage_id}", now) in that method).
        # A satellite with an already-confirmed real name (e.g. "ISS", set long
        # before any unrelated remnant could collide with it) is what actually
        # distinguishes the Coconut/ISS hijack case from this one — so only skip
        # when the name is no longer a placeholder. Confirmed stuck this way for
        # ARICA-2 / NORAD 68796 <- 98329 on a fresh Windows install (2026-08-13):
        # 68796 sat visible under the name "#68796" with its 3 transmitters
        # correctly attached and even its own celestrak TLE, while 98329 (holding
        # the real name "ARICA-2") stayed is_hidden=2 forever because this guard
        # kept refusing to run steps 2/5/6/7 below.
        real_tx_count = self._conn.execute(
            "SELECT COUNT(*) FROM transmitters WHERE norad_cat_id = ?",
            (real_id,),
        ).fetchone()[0]
        if real_tx_count > 0 and not renumbered and not unlisted_target:
            real_name_row = self._conn.execute(
                "SELECT name FROM satellites WHERE norad_cat_id = ?",
                (real_id,),
            ).fetchone()
            real_name = str(real_name_row["name"]) if real_name_row else ""
            if not _is_placeholder_name(real_name):
                logger.warning(
                    "Skipping migration pipeline %d -> %d: official satellite "
                    "already has %d transmitter(s) of its own under a confirmed"
                    " name (%r)",
                    fake_id,
                    real_id,
                    real_tx_count,
                    real_name,
                )
                return
            logger.info(
                "Migration pipeline %d -> %d: official satellite has %d"
                " transmitter(s) but is still under its placeholder name (%r)"
                " -- proceeding, not treating this as an unrelated satellite",
                fake_id,
                real_id,
                real_tx_count,
                real_name,
            )

        # Ensure the official satellite record exists
        self._conn.execute(
            "INSERT OR IGNORE INTO satellites (norad_cat_id, name, status, updated_at)"
            " VALUES (?, ?, ?, ?)",
            (real_id, fake_row["name"], fake_row["status"] or "unknown", now),
        )

        # --- Step 2: update placeholder name on the official satellite ----------
        real_row = self._conn.execute(
            "SELECT name FROM satellites WHERE norad_cat_id = ?",
            (real_id,),
        ).fetchone()
        if real_row:
            real_name = str(real_row["name"])
            # Replace Space-Track generic object names or internal placeholder names
            if _is_placeholder_name(real_name):
                self._conn.execute(
                    "UPDATE satellites SET name = ?, updated_at = ? WHERE norad_cat_id = ?",
                    (fake_row["name"], now, real_id),
                )

        # --- Step 3: TLE migration ---------------------------------------------
        real_tle = self._conn.execute(
            "SELECT source FROM tle_data WHERE norad_cat_id = ?",
            (real_id,),
        ).fetchone()
        if real_tle is None:
            # No TLE on official side yet; try to copy from provisional side
            fake_tle = self._conn.execute(
                "SELECT * FROM tle_data WHERE norad_cat_id = ?",
                (fake_id,),
            ).fetchone()
            if fake_tle and fake_tle["source"] != "manual":
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO tle_data
                        (norad_cat_id, name, line1, line2, epoch,
                         source, tle_group, fetched_at, quality_score)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        real_id,
                        fake_tle["name"],
                        fake_tle["line1"],
                        fake_tle["line2"],
                        fake_tle["epoch"],
                        fake_tle["source"],
                        fake_tle["tle_group"],
                        fake_tle["fetched_at"],
                        fake_tle["quality_score"],
                    ),
                )
        # If real_tle already exists (especially manual) → leave it untouched.

        # --- Step 4: transmitter migration -------------------------------------
        real_tx_count = self._conn.execute(
            "SELECT COUNT(*) FROM transmitters WHERE norad_cat_id = ?",
            (real_id,),
        ).fetchone()[0]
        if real_tx_count == 0 or renumbered:
            # Migrate all provisional transmitters to the official ID
            self._conn.execute(
                "UPDATE transmitters SET norad_cat_id = ? WHERE norad_cat_id = ?",
                (real_id, fake_id),
            )
        # If transmitters are already on the official side → leave them alone.

        # --- Step 5: move favorite group membership ---------------------------
        # Moved (not copied) so re-running this pipeline never re-adds a group
        # the user has since removed from the official satellite.
        move_groups(self._conn, fake_id, real_id)

        # --- Step 5b: repoint Autotrack list entries ---------------------------
        # Entries store a satellite NORAD ID; left on the (now hidden) provisional
        # ID they would keep using a TLE that is no longer refreshed for AOS/LOS.
        # The transponder UUID is unaffected (transmitters keep their uuid).
        self._conn.execute(
            "UPDATE autotrack_entries SET norad_cat_id = ? WHERE norad_cat_id = ?",
            (real_id, fake_id),
        )

        # --- Step 6: record satnogs_source_id on the official satellite --------
        if renumbered:
            old = self._conn.execute(
                "SELECT is_hidden FROM satellites WHERE norad_cat_id = ?", (fake_id,)
            ).fetchone()
            # The new row takes over the old one's visibility (a user's hide included).
            self._conn.execute(
                "UPDATE satellites SET former_norad_id = ?, is_hidden = ?, updated_at = ?"
                " WHERE norad_cat_id = ?",
                (fake_id, 1 if old["is_hidden"] == 1 else 0, now, real_id),
            )
            for table, column in _SATELLITE_LOG_COLUMNS:
                # a log table only exists once its tab has been opened
                with contextlib.suppress(sqlite3.OperationalError):
                    self._conn.execute(
                        f"UPDATE {table} SET {column} = ? WHERE {column} = ?",
                        (real_id, fake_id),
                    )
            norad_alias.register(real_id, fake_id)
        else:
            self._conn.execute(
                "UPDATE satellites SET satnogs_source_id = ?, updated_at = ?"
                " WHERE norad_cat_id = ?",
                (fake_id, now, real_id),
            )

        # --- Step 7: hide the provisional satellite ----------------------------
        self._conn.execute(
            "UPDATE satellites SET is_hidden = 2, updated_at = ? WHERE norad_cat_id = ?",
            (now, fake_id),
        )

        self._conn.commit()

    async def _migrate_renumbered_satellites(
        self, client: httpx.AsyncClient, listed: dict[int, int | None]
    ) -> int:
        """Follow satellites SatNOGS renumbered in place.

        Such a satellite simply disappears from the satellite list under its old
        provisional number (no norad_follow_id to follow). Its transmitters keep
        their UUIDs, so asking where one of them lives now gives the new number.

        *listed* maps every number in a complete satellite list to its
        norad_follow_id. Returns the number of satellites migrated.
        """
        rows = self._conn.execute(
            "SELECT DISTINCT s.norad_cat_id FROM satellites s"
            " JOIN transmitters t ON t.norad_cat_id = s.norad_cat_id"
            " WHERE s.norad_cat_id BETWEEN 90000 AND 99999 AND t.source = 'satnogs'"
        ).fetchall()
        gone = [int(r[0]) for r in rows if int(r[0]) not in listed]
        migrated = 0
        for old_id in gone[:_MAX_RENUMBER_LOOKUPS]:
            uuid_row = self._conn.execute(
                "SELECT uuid FROM transmitters WHERE norad_cat_id = ? AND source = 'satnogs'"
                " ORDER BY updated_at DESC LIMIT 1",
                (old_id,),
            ).fetchone()
            try:
                r = await client.get(
                    SATNOGS_TRANSMITTERS_URL,
                    params={"uuid": str(uuid_row[0]), "format": "json"},
                )
                r.raise_for_status()
                found = [x for x in r.json() if x.get("uuid") == uuid_row[0]]
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Renumbering check stopped at NORAD %d: %s", old_id, exc)
                break
            if not found or not found[0].get("norad_cat_id"):
                continue
            new_id = int(found[0]["norad_cat_id"])
            new_id = listed.get(new_id) or new_id
            if new_id == old_id or new_id not in listed:
                continue
            logger.info("SatNOGS renumbered NORAD %d to %d", old_id, new_id)
            self._run_migration_pipeline(old_id, new_id, renumbered=True)
            migrated += 1
        return migrated

    # ------------------------------------------------------------------ #
    # Changes of a provisional satellite's official number
    # ------------------------------------------------------------------ #

    def _ensure_satellite(self, norad: int) -> None:
        """Create a placeholder satellite row for *norad* unless one exists."""
        self._conn.execute(
            "INSERT OR IGNORE INTO satellites (norad_cat_id, name, updated_at) VALUES (?, ?, ?)",
            (norad, f"#{norad}", datetime.now(UTC).isoformat()),
        )

    def _move_transmitter(self, xpdr_uuid: str, target: int) -> bool:
        """Move one SatNOGS transmitter, and the Autotrack entries using it, to *target*."""
        row = self._conn.execute(
            "SELECT norad_cat_id, source, manual_override FROM transmitters WHERE uuid = ?",
            (xpdr_uuid,),
        ).fetchone()
        if row is None or row["source"] != "satnogs" or row["manual_override"]:
            return False
        old = int(row["norad_cat_id"])
        if old == target:
            return False
        self._ensure_satellite(target)
        self._conn.execute(
            "UPDATE transmitters SET norad_cat_id = ? WHERE uuid = ?", (target, xpdr_uuid)
        )
        self._conn.execute(
            "UPDATE autotrack_entries SET norad_cat_id = ?"
            " WHERE xpdr_uuid = ? AND norad_cat_id = ?",
            (target, xpdr_uuid, old),
        )
        logger.info("SatNOGS moved transmitter %s from NORAD %d to %d", xpdr_uuid, old, target)
        return True

    async def _follow_changed_targets(
        self,
        client: httpx.AsyncClient,
        listed: dict[int, int | None],
        remnants: dict[int, tuple[str, str, str]],
    ) -> None:
        """Keep up when SatNOGS points a provisional satellite at another number.

        SatNOGS may change a provisional record's norad_follow_id after this app
        has already linked it. The earlier target would then keep the link, the
        transmitters and the name, and the new one would stay empty or wrongly
        named. Nothing is deleted: an emptied earlier target is only hidden.

        *listed* maps every number in a complete satellite list to its
        norad_follow_id; *remnants* maps each provisional number that has a
        follow target to its (name, alt_names JSON, status).
        """
        followers: dict[int, list[int]] = {}
        for provisional in remnants:
            followers.setdefault(int(listed[provisional] or 0), []).append(provisional)

        stale: list[tuple[int, int, int]] = []  # (earlier target, provisional, new target)
        derived: set[int] = set()  # numbers that took their identity from a provisional one
        for row in self._conn.execute(
            "SELECT norad_cat_id, satnogs_source_id FROM satellites"
            " WHERE satnogs_source_id IS NOT NULL"
        ).fetchall():
            norad, provisional = int(row[0]), int(row[1])
            derived.add(norad)
            target = listed.get(provisional)
            if provisional in remnants and target and target != norad:
                stale.append((norad, provisional, target))

        stuck = any(
            int(row[0]) in remnants
            for row in self._conn.execute(
                "SELECT DISTINCT norad_cat_id FROM transmitters"
                " WHERE source = 'satnogs' AND manual_override = 0"
            ).fetchall()
        )
        if stale or stuck:
            try:
                r = await client.get(SATNOGS_TRANSMITTERS_URL, params={"format": "json"})
                r.raise_for_status()
                payload: list[dict[str, Any]] = r.json()
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Following changed SatNOGS targets postponed: %s", exc)
                return
            for xpdr in payload:
                follow = xpdr.get("norad_follow_id")
                if follow and follow != xpdr.get("norad_cat_id") and xpdr.get("uuid"):
                    self._move_transmitter(str(xpdr["uuid"]), int(follow))

        if stale:
            self._retire_earlier_targets(stale, listed, followers, remnants)

        # A target without a SatNOGS record of its own takes its identity from the
        # provisional satellite that follows it, and its name with it.
        now = datetime.now(UTC).isoformat()
        for target, provisionals in followers.items():
            if target in listed:
                continue
            row = self._conn.execute(
                "SELECT name FROM satellites WHERE norad_cat_id = ?", (target,)
            ).fetchone()
            # An established name that never came from a provisional satellite is
            # left to the guard in _run_migration_pipeline().
            if row is None or not (target in derived or _is_placeholder_name(str(row[0]))):
                continue
            # Several may claim one number. A name that is one of theirs stays;
            # otherwise it is left over from an earlier link, and the newest wins.
            names = {remnants[p][0].casefold() for p in provisionals}
            if len(provisionals) > 1 and str(row[0]).casefold() in names:
                continue
            provisional = max(provisionals)
            self._run_migration_pipeline(provisional, target, unlisted_target=True)
            name, alt_names, _status = remnants[provisional]
            self._conn.execute(
                "UPDATE satellites SET name = ?, alt_names = ?, updated_at = ?"
                " WHERE norad_cat_id = ? AND (name != ? OR alt_names IS NOT ?)",
                (name, alt_names, now, target, name, alt_names),
            )
        self._conn.commit()

    def _retire_earlier_targets(
        self,
        stale: list[tuple[int, int, int]],
        listed: dict[int, int | None],
        followers: dict[int, list[int]],
        remnants: dict[int, tuple[str, str, str]],
    ) -> None:
        """Unlink the numbers SatNOGS no longer points a provisional satellite at."""
        now = datetime.now(UTC).isoformat()
        # Read every membership before moving any, so that a number which is both
        # an earlier and a new target does not hand a favorite on twice.
        moving = [
            (earlier, target, get_groups(self._conn, earlier))
            for earlier, _provisional, target in stale
            if earlier not in listed
        ]
        for earlier, _target, _groups in moving:
            set_groups(self._conn, earlier, [])
        for _earlier, target, groups in moving:
            if groups:
                self._ensure_satellite(target)
                set_groups(self._conn, target, [*get_groups(self._conn, target), *groups])

        for earlier, provisional, target in stale:
            logger.info(
                "SatNOGS now points %d at NORAD %d, no longer at %d", provisional, target, earlier
            )
            self._ensure_satellite(target)
            self._conn.execute(
                "UPDATE satellites SET satnogs_source_id = NULL, updated_at = ?"
                " WHERE norad_cat_id = ?",
                (now, earlier),
            )
            # Elements fetched through the provisional number describe the new target.
            tle = self._conn.execute(
                "SELECT line1, source FROM tle_data WHERE norad_cat_id = ?", (earlier,)
            ).fetchone()
            if tle and tle["source"] != "manual":
                with contextlib.suppress(ValueError):
                    if parse_tle_norad(str(tle["line1"])) != earlier:
                        self._conn.execute(
                            "DELETE FROM tle_data WHERE norad_cat_id = ?", (earlier,)
                        )
            if remnants[provisional][2] != "dead":
                self._conn.execute(
                    "UPDATE satellites SET is_hidden = 0, updated_at = ?"
                    " WHERE norad_cat_id = ? AND is_hidden = 2",
                    (now, target),
                )
            if earlier in listed:
                continue  # a satellite in its own right, wrongly linked
            self._conn.execute(
                "UPDATE transmitters SET norad_cat_id = ?"
                " WHERE norad_cat_id = ? AND source = 'manual'",
                (target, earlier),
            )
            if earlier in followers:
                continue  # another provisional satellite lives under this number now
            if self._conn.execute(
                "SELECT 1 FROM transmitters WHERE norad_cat_id = ?", (earlier,)
            ).fetchone():
                continue
            self._conn.execute(
                "UPDATE autotrack_entries SET norad_cat_id = ? WHERE norad_cat_id = ?",
                (target, earlier),
            )
            self._conn.execute(
                "UPDATE satellites SET is_hidden = 2, updated_at = ?"
                " WHERE norad_cat_id = ? AND is_hidden = 0",
                (now, earlier),
            )

    # ------------------------------------------------------------------ #
    # SATNOGS sync
    # ------------------------------------------------------------------ #

    async def sync_from_satnogs(
        self,
        norad_cat_id: int | None = None,
        progress_callback: Any = None,
        target_norad_cat_id: int | None = None,
    ) -> dict[str, int]:
        """
        Fetch transponder information from SATNOGS and update the DB.
        Records with manual_override=True are not overwritten.

        Args:
            norad_cat_id:        If specified, syncs only that satellite. None syncs all.
            progress_callback:   Callback receiving (current, total)
            target_norad_cat_id: Override for the storage NORAD ID.
                                 Used when CelesTrak and SatNOGS have different NORADs.
                                 When specified, all fetched records are saved under this NORAD.

        Returns:
            {"inserted": N, "updated": N, "skipped": N}
        """
        # No 'status' filter: fetch active/inactive/invalid alike. Per-transmitter
        # status is not a safe basis for hiding data (see satnogs_status handling
        # below and the desktop combo box coloring in radio_control_widget.py) —
        # unlike satellite-level dead/unknown status, which does drive is_hidden.
        params: dict[str, Any] = {"format": "json"}
        if norad_cat_id:
            params["satellite__norad_cat_id"] = norad_cat_id

        async with httpx.AsyncClient(timeout=30.0, headers=DEFAULT_HEADERS) as client:
            r = await client.get(SATNOGS_TRANSMITTERS_URL, params=params)
            r.raise_for_status()
            transmitters: list[dict[str, Any]] = r.json()

        stats = {"inserted": 0, "updated": 0, "skipped": 0}
        now = datetime.now(UTC).isoformat()

        for i, xpdr in enumerate(transmitters):
            if progress_callback:
                progress_callback(i + 1, len(transmitters))

            xpdr_uuid = xpdr.get("uuid", "")
            if not xpdr_uuid:
                continue

            # Skip records with manual_override=1
            existing = self._conn.execute(
                "SELECT manual_override, source FROM transmitters WHERE uuid = ?",
                (xpdr_uuid,),
            ).fetchone()

            if existing and (
                existing["manual_override"] or existing["source"] in ("manual", "community")
            ):
                stats["skipped"] += 1
                continue

            sat_id = xpdr.get("norad_cat_id") or xpdr.get("satellite__norad_cat_id")
            if not sat_id:
                continue

            # If norad_follow_id (official NORAD) exists, use it as the storage destination.
            # This automatically links provisional NORAD (e.g. 98325) data
            # to the official NORAD (e.g. 68795).
            auto_storage = (
                xpdr.get("norad_follow_id") or xpdr.get("satellite__norad_cat_id") or sat_id
            )

            # satnogs_source_id routing: if any satellite in our DB has registered this
            # SATNOGS provisional ID as its transmitter query key, route to that satellite.
            # This handles post-migration satellites where SATNOGS still stores transmitters
            # under the provisional ID even after norad_follow_id was not set in the API.
            # A norad_follow_id, when given, is current and wins over such a link.
            follow = xpdr.get("norad_follow_id")
            followed = target_norad_cat_id is None and bool(follow) and follow != sat_id
            if target_norad_cat_id is None and not followed:
                source_sat = self._conn.execute(
                    "SELECT norad_cat_id FROM satellites WHERE satnogs_source_id = ?",
                    (int(sat_id),),
                ).fetchone()
                if source_sat:
                    auto_storage = source_sat["norad_cat_id"]
                    # Ensure the provisional satellite stays hidden
                    self._conn.execute(
                        "UPDATE satellites SET is_hidden = 2"
                        " WHERE norad_cat_id = ? AND is_hidden = 0",
                        (int(sat_id),),
                    )

            # Prefer target_norad_cat_id when explicitly specified (backward compatibility)
            storage_id = target_norad_cat_id if target_norad_cat_id is not None else auto_storage

            # Ensure the satellite record exists. Use a numeric placeholder, never
            # the transmitter's own description — sync_satellite_names() only
            # recognizes "#NNNNN"/"OBJECT ..." as placeholders worth overwriting
            # once the real name is known, so a description here would stick
            # forever (e.g. "Mode U - CW" as a permanent "satellite name").
            self._conn.execute(
                """
                INSERT OR IGNORE INTO satellites (norad_cat_id, name, updated_at)
                VALUES (?, ?, ?)
            """,
                (storage_id, f"#{storage_id}", now),
            )

            # Provisional NORAD differs from official NORAD → auto-hide the
            # provisional-NORAD satellite (is_hidden=2).
            # Not applicable when target_norad_cat_id is externally specified
            # (backward compatibility).
            if target_norad_cat_id is None and int(auto_storage) != int(sat_id):
                self._conn.execute(
                    "UPDATE satellites SET is_hidden = 2 WHERE norad_cat_id = ? AND is_hidden = 0",
                    (int(sat_id),),
                )

            # Use CTCSS from API when available; otherwise extract from description text.
            api_ctcss = xpdr.get("ctcss_tone")
            if api_ctcss is None:
                m = _CTCSS_RE.search(xpdr.get("description", ""))
                api_ctcss = float(m.group(1)) if m else None

            row = (
                xpdr_uuid,
                storage_id,
                xpdr.get("description", ""),
                xpdr.get("type") or "Transponder",
                xpdr.get("uplink_low"),
                xpdr.get("uplink_high"),
                xpdr.get("downlink_low"),
                xpdr.get("downlink_high"),
                xpdr.get("mode"),
                int(bool(xpdr.get("invert", False))),
                xpdr.get("baud"),
                api_ctcss,
                None,  # tone_type: not available in SATNOGS
                int(bool(xpdr.get("alive", True))),
                xpdr.get("status"),  # raw SATNOGS status: active/inactive/invalid
                now,
            )

            if existing:
                self._conn.execute(
                    """
                    UPDATE transmitters SET
                        description=?, type=?,
                        uplink_low=?, uplink_high=?,
                        downlink_low=?, downlink_high=?,
                        mode=?, invert=?, baud=?,
                        ctcss_tone=?, ctcss_tone_type=?, alive=?, satnogs_status=?, updated_at=?
                    WHERE uuid=?
                """,
                    row[2:] + (xpdr_uuid,),
                )
                if followed:
                    self._move_transmitter(xpdr_uuid, int(storage_id))
                stats["updated"] += 1
            else:
                self._conn.execute(
                    """
                    INSERT INTO transmitters (
                        uuid, norad_cat_id, description, type,
                        uplink_low, uplink_high, downlink_low, downlink_high,
                        mode, invert, baud,
                        ctcss_tone, ctcss_tone_type,
                        alive, satnogs_status, source, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'satnogs', ?)
                """,
                    row,
                )
                stats["inserted"] += 1

        # Backfill ctcss_tone for any transmitter whose description contains CTCSS data
        # but whose ctcss_tone column is still NULL (covers pre-existing records).
        for brow in self._conn.execute(
            "SELECT uuid, description FROM transmitters"
            " WHERE ctcss_tone IS NULL AND description LIKE '%CTCSS%'"
        ).fetchall():
            m = _CTCSS_RE.search(str(brow["description"]))
            if m:
                self._conn.execute(
                    "UPDATE transmitters SET ctcss_tone = ? WHERE uuid = ?",
                    (float(m.group(1)), brow["uuid"]),
                )

        # Auto-hide orphan satellites with 0 transmitters and not registered
        # in SatNOGS (status='unknown').
        # This is determined from the final state after sync_from_satnogs() completes,
        # so it runs only once after all transmitters have been processed.
        self._conn.execute(
            """
            UPDATE satellites SET is_hidden = 2
            WHERE norad_cat_id NOT IN (SELECT DISTINCT norad_cat_id FROM transmitters)
            AND status = 'unknown'
            AND is_hidden = 0
            """
        )

        self._conn.commit()
        self._log_sync("satnogs", stats)
        return stats

    async def fetch_satnogs_transmitter(self, xpdr_uuid: str) -> dict[str, Any] | None:
        """Fetch one transmitter's current data directly from SatNOGS by UUID.

        Used by TransmitterDialog's "Reset to SatNOGS Official Value" button
        (GitHub Issue #20 follow-up): a single-row counterpart to the bulk
        sync_from_satnogs(), for undoing a manual edit that turned out to be
        wrong (e.g. picking an incompatible Mode) without waiting for/being
        blocked by manual_override protection. Field mapping mirrors
        sync_from_satnogs() exactly, minus the DB-only bits (norad routing,
        satellite row creation, alive/satnogs_status) that a form-population
        helper has no use for.

        Returns None if SatNOGS no longer has this UUID (deleted/merged
        upstream) rather than raising, so the caller can show a clear
        "not found" message distinct from a connectivity failure. Network/
        HTTP errors are allowed to propagate — the caller shows the same
        "cannot connect to SatNOGS" messaging used elsewhere in the app.
        """
        async with httpx.AsyncClient(timeout=30.0, headers=DEFAULT_HEADERS) as client:
            r = await client.get(
                SATNOGS_TRANSMITTERS_URL, params={"uuid": xpdr_uuid, "format": "json"}
            )
            r.raise_for_status()
            results: list[dict[str, Any]] = r.json()

        if not results:
            return None
        xpdr = results[0]

        api_ctcss = xpdr.get("ctcss_tone")
        if api_ctcss is None:
            m = _CTCSS_RE.search(xpdr.get("description", ""))
            api_ctcss = float(m.group(1)) if m else None

        return {
            "description": xpdr.get("description", ""),
            "type": xpdr.get("type") or "Transponder",
            "uplink_low": xpdr.get("uplink_low"),
            "uplink_high": xpdr.get("uplink_high"),
            "downlink_low": xpdr.get("downlink_low"),
            "downlink_high": xpdr.get("downlink_high"),
            "mode": xpdr.get("mode"),
            "invert": int(bool(xpdr.get("invert", False))),
            "ctcss_tone": api_ctcss,
            "ctcss_tone_type": None,  # not available from SATNOGS
        }

    async def sync_satellite_names(
        self,
        progress_callback: Any = None,
    ) -> dict[str, int]:
        """Fetch all satellite names from SATNOGS and update the satellites table.

        CelesTrak sometimes uses provisional names (e.g. OBJECT C), so the official name
        is fetched from SATNOGS and used to overwrite it.
        Satellites not in the DB (TLE not yet fetched) are skipped.

        The satellite list is paginated (thousands of entries across many requests).
        If a page request fails partway through (e.g. the SATNOGS host becomes
        unreachable), earlier pages that were already processed are still committed
        and returned instead of the whole sync silently discarding all progress and
        raising all the way up to the caller.

        Returns:
            {"updated": N, "skipped": N}
        """
        stats = {"updated": 0, "skipped": 0}
        now = datetime.now(UTC).isoformat()
        params: dict[str, Any] = {"format": "json"}
        next_url: str | None = SATNOGS_SATELLITES_URL
        total_processed = 0
        completed_fully = True
        listed: dict[int, int | None] = {}
        remnants: dict[int, tuple[str, str, str]] = {}

        async with httpx.AsyncClient(timeout=60.0, headers=DEFAULT_HEADERS) as client:
            while next_url:
                try:
                    r = await client.get(next_url, params=params)
                    r.raise_for_status()
                    data = r.json()
                except httpx.HTTPError as exc:
                    logger.warning(
                        "sync_satellite_names: page fetch failed after %d satellite(s)"
                        " processed (%s: %s) — keeping progress made so far",
                        total_processed,
                        type(exc).__name__,
                        exc,
                    )
                    completed_fully = False
                    break
                params = {}

                if isinstance(data, dict):
                    satellites: list[Any] = list(data.get("results", []))
                    next_raw = data.get("next")
                    next_url = str(next_raw) if next_raw else None
                else:
                    satellites = list(data)
                    next_url = None

                for sat in satellites:
                    norad_raw = sat.get("norad_cat_id")
                    name = str(sat.get("name", "")).strip()
                    if not norad_raw or not name:
                        stats["skipped"] += 1
                        continue

                    norad = int(norad_raw)
                    raw_status = str(sat.get("status", "unknown")).lower()
                    mapped_status = _SATNOGS_STATUS_MAP.get(raw_status)

                    # Parse alias names (e.g. "ORARI, IO-86, YB0X") into a JSON list
                    names_raw = str(sat.get("names", "") or "").strip()
                    alt_names_list = [n.strip() for n in names_raw.split(",") if n.strip()]
                    for extra in _EXTRA_ALT_NAMES.get(norad, []):
                        if extra.lower() not in {n.lower() for n in alt_names_list}:
                            alt_names_list.append(extra)
                    alt_names_json = json.dumps(alt_names_list, ensure_ascii=False)

                    # norad_follow_id differs from its own NORAD →
                    # this is a provisional-NORAD remnant satellite.
                    follow_raw = sat.get("norad_follow_id") or _KNOWN_FOLLOWS.get(norad)
                    norad_follow = int(follow_raw) if follow_raw else None
                    is_remnant = bool(norad_follow and norad_follow != norad)
                    listed[norad] = norad_follow
                    if is_remnant:
                        remnants[norad] = (name, alt_names_json, mapped_status or "unknown")

                    existing = self._conn.execute(
                        "SELECT status FROM satellites WHERE norad_cat_id = ?",
                        (norad,),
                    ).fetchone()

                    if mapped_status is not None:
                        status = mapped_status
                    elif existing is not None and str(existing["status"]) in (
                        "alive",
                        "dead",
                    ):
                        # Unrecognized SatNOGS status vocabulary (e.g. a future
                        # rename like the 2026-09 'alive' -> 'in orbit' change).
                        # Keep the known-good status rather than clobbering a
                        # whole catalogue to 'unknown'.
                        status = str(existing["status"])
                        logger.warning(
                            "Unrecognized SatNOGS status %r for %d; keeping existing %r",
                            raw_status,
                            norad,
                            status,
                        )
                    else:
                        status = "unknown"

                    if existing:
                        if is_remnant:
                            self._conn.execute(
                                "UPDATE satellites SET name = ?, status = ?,"
                                " alt_names = ?, is_hidden = 2, updated_at = ?"
                                " WHERE norad_cat_id = ?",
                                (name, status, alt_names_json, now, norad),
                            )
                            # Propagate status to the official NORAD if it is still 'unknown'
                            if norad_follow is not None and status in ("alive", "dead"):
                                self._conn.execute(
                                    "UPDATE satellites SET status = ?, updated_at = ?"
                                    " WHERE norad_cat_id = ? AND status = 'unknown'",
                                    (status, now, norad_follow),
                                )
                            # Merge remnant's names into the official NORAD's alt_names.
                            # SatNOGS stores aliases (e.g. "FO-126") only on the remnant
                            # record, so the official NORAD would otherwise never get them.
                            if norad_follow is not None and names_raw:
                                official_row = self._conn.execute(
                                    "SELECT alt_names FROM satellites WHERE norad_cat_id = ?",
                                    (norad_follow,),
                                ).fetchone()
                                if official_row is not None:
                                    existing_alt: list[str] = json.loads(
                                        official_row["alt_names"] or "[]"
                                    )
                                    new_names = [
                                        n.strip() for n in names_raw.split(",") if n.strip()
                                    ]
                                    merged = list(dict.fromkeys(existing_alt + new_names))
                                    self._conn.execute(
                                        "UPDATE satellites SET alt_names = ?, updated_at = ?"
                                        " WHERE norad_cat_id = ?",
                                        (json.dumps(merged, ensure_ascii=False), now, norad_follow),
                                    )
                            # Run full migration pipeline: migrate TLE, transmitters,
                            # favorite groups, and set satnogs_source_id on the official satellite.
                            if norad_follow is not None:
                                self._run_migration_pipeline(norad, norad_follow)
                        else:
                            self._conn.execute(
                                "UPDATE satellites SET name = ?, status = ?,"
                                " alt_names = ?, updated_at = ? WHERE norad_cat_id = ?",
                                (name, status, alt_names_json, now, norad),
                            )
                            # A satellite can be auto-hidden (is_hidden=2) if an
                            # earlier fetch_provisional_tles() run saw it as
                            # status='unknown'/'dead' with no TLE yet — a common
                            # transient state right around launch. Once SATNOGS
                            # reports it alive again, un-hide it so it isn't stuck
                            # invisible forever. is_hidden=1 (user-hidden) is left
                            # untouched — that's a deliberate user choice.
                            if status == "alive":
                                self._conn.execute(
                                    "UPDATE satellites SET is_hidden = 0"
                                    " WHERE norad_cat_id = ? AND is_hidden = 2",
                                    (norad,),
                                )
                            elif status == "dead":
                                # SATNOGS reports the satellite has re-entered.
                                # The existing "TLE なし衛星の自動非表示ルール"
                                # (docs/tle.md) only hides a satellite when a TLE
                                # fetch attempt comes back empty, so a satellite
                                # that still has an old cached TLE row (nothing
                                # re-fetches it once it drops out of every
                                # CelesTrak/SATNOGS group) never reaches that
                                # branch and stays visible forever, cluttering
                                # pass-prediction lists with a re-entered object
                                # (e.g. NAPA-2, NORAD 48963 — seen 2026-09-29).
                                # Hide it directly here as soon as SATNOGS
                                # confirms it, independent of TLE state.
                                # is_hidden=1 (user-hidden) is left untouched,
                                # same as the alive branch above.
                                self._conn.execute(
                                    "UPDATE satellites SET is_hidden = 2"
                                    " WHERE norad_cat_id = ? AND is_hidden = 0",
                                    (norad,),
                                )
                        stats["updated"] += 1
                    else:
                        # Satellite not yet in DB (fresh install or new launch).
                        # Insert it so TLE fetch and transmitter sync can reference it.
                        # Provisional-NORAD remnants (is_remnant=True) are hidden immediately;
                        # regular satellites start visible (is_hidden=0).
                        hidden = 2 if is_remnant else 0
                        self._conn.execute(
                            "INSERT OR IGNORE INTO satellites"
                            " (norad_cat_id, name, alt_names, status, is_hidden, updated_at)"
                            " VALUES (?, ?, ?, ?, ?, ?)",
                            (norad, name, alt_names_json, status, hidden, now),
                        )
                        stats["updated"] += 1

                    total_processed += 1
                    if progress_callback:
                        progress_callback(total_processed)

            # Only a complete list can show that a number is gone.
            if completed_fully and listed:
                await self._migrate_renumbered_satellites(client, listed)
                await self._follow_changed_targets(client, listed, remnants)

        # Auto-hide orphan satellites with 0 transmitters and status='unknown'.
        # Only when this run actually walked every page: a partial run (see
        # completed_fully above) has necessarily not reached every satellite
        # yet, so a satellite still sitting at status='unknown' here may just
        # be one this run hasn't processed rather than a genuine orphan —
        # running this cleanup against that incomplete state could hide a
        # perfectly good satellite (e.g. one whose row was freshly created by
        # a concurrent TLE fetch and hasn't had its real status set yet).
        if completed_fully:
            self._conn.execute(
                """
                UPDATE satellites SET is_hidden = 2
                WHERE norad_cat_id NOT IN (SELECT DISTINCT norad_cat_id FROM transmitters)
                AND status = 'unknown'
                AND is_hidden = 0
                """
            )

        self._conn.commit()
        if completed_fully:
            self._log_sync("satnogs_names", stats)
        else:
            # not logged as a success, so the next start tries again
            stats["failed"] = 1
        return stats

    def is_satnogs_transmitters_stale(self, max_age_hours: float = 168.0) -> bool:
        """Return True if the last full sync_from_satnogs() run is older than
        max_age_hours (default 168h = 7 days, matching CLAUDE.md's documented
        satnogs_transmitter_refresh cadence).

        Mirrors TLEManager.is_active_tle_stale() exactly, for the same
        reason: the startup path only auto-syncs SATNOGS transmitters when
        the DB has zero source='satnogs' rows (i.e. a genuine first launch;
        see MainWindow.__init__()'s `satnogs_count == 0` check) and
        otherwise relies entirely on the 168h APScheduler interval job to
        keep the DB fresh. APScheduler interval jobs don't fire immediately
        on creation -- the first run only happens after a full interval has
        elapsed from when the job was *added* (i.e. from that session's
        startup, not from whenever the data last actually refreshed) -- so
        a user who never keeps the app open for 7 continuous days would
        never see this job fire even once after the initial sync, leaving
        the transmitter DB stuck at whatever it looked like on first launch
        indefinitely (reported 2026-08-11, by analogy with the identical
        gap already found and fixed for fetch_provisional_tles()). This
        lets the startup path independently catch that case too.
        """
        row = self._conn.execute(
            "SELECT finished_at FROM sync_log WHERE sync_type = 'satnogs' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return True
        last = datetime.fromisoformat(str(row["finished_at"]))
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        return datetime.now(UTC) - last > timedelta(hours=max_age_hours)

    def _has_unapplied_known_follow(self) -> bool:
        """True while a satellite is still listed under a number _KNOWN_FOLLOWS replaces."""
        return any(
            self._conn.execute(
                "SELECT 1 FROM satellites s WHERE s.norad_cat_id = ? AND NOT EXISTS ("
                " SELECT 1 FROM satellites o WHERE o.satnogs_source_id = s.norad_cat_id)",
                (provisional,),
            ).fetchone()
            is not None
            for provisional in _KNOWN_FOLLOWS
        )

    def is_satellite_names_stale(self, max_age_hours: float = 24.0) -> bool:
        """Return True if the last full sync_satellite_names() run is older
        than max_age_hours (default 24h, matching
        TLEManager.is_active_tle_stale()'s cadence).

        Mirrors is_satnogs_transmitters_stale() exactly, keyed on the
        'satnogs_names' sync_log entries sync_satellite_names() already
        writes via _log_sync(). Without this, the startup path
        (_refresh_satellite_names_sync()) re-ran the full ~2700-satellite
        paginated /api/satellites/ sync on every single restart regardless
        of how recently it last succeeded -- unlike every other step in
        that same startup chain, which already had its own staleness gate
        (reported 2026-08-13: a user restarting the app repeatedly while
        testing saw this run again and again, each taking anywhere from
        ~10s to ~45s depending on network conditions). The periodic
        6-hourly APScheduler job (_refresh_satellite_names_periodic()) is
        deliberately left ungated -- its own fixed interval already serves
        that purpose, and re-checking staleness inside a fixed-interval job
        would be redundant.
        """
        if self._has_unapplied_known_follow():
            return True
        row = self._conn.execute(
            "SELECT finished_at FROM sync_log"
            " WHERE sync_type = 'satnogs_names' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return True
        last = datetime.fromisoformat(str(row["finished_at"]))
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        return datetime.now(UTC) - last > timedelta(hours=max_age_hours)

    def _log_sync(self, sync_type: str, stats: dict[str, int]) -> None:
        self._conn.execute(
            """
            INSERT INTO sync_log (sync_type, started_at, finished_at, status, records_updated)
            VALUES (?, ?, ?, 'success', ?)
        """,
            (
                sync_type,
                datetime.now(UTC).isoformat(),
                datetime.now(UTC).isoformat(),
                stats.get("inserted", 0) + stats.get("updated", 0),
            ),
        )
        self._conn.commit()

    # ------------------------------------------------------------------ #
    # Export / Import
    # ------------------------------------------------------------------ #

    def export_manual_transmitters(self) -> list[dict[str, Any]]:
        """Return manually added transponders in a JSON-serializable format"""
        rows = self._conn.execute("""
            SELECT * FROM transmitters WHERE source = 'manual'
        """).fetchall()
        return [dict(r) for r in rows]

    def import_transmitters(self, data: list[dict[str, Any]]) -> int:
        """
        Import transponders from JSON.
        Existing UUIDs are overwritten (upsert).
        """
        now = datetime.now(UTC).isoformat()
        count = 0
        for item in data:
            item.setdefault("source", "manual")
            item.setdefault("manual_override", 1)
            item["updated_at"] = now
            cols = ", ".join(item.keys())
            placeholders = ", ".join("?" * len(item))
            self._conn.execute(
                f"INSERT OR REPLACE INTO transmitters ({cols}) VALUES ({placeholders})",
                list(item.values()),
            )
            count += 1
        self._conn.commit()
        return count
