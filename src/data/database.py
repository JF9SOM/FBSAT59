"""
Database schema definition and initialization
Migration management with SQLite + alembic
"""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

from data import norad_alias

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- Satellite basic information
CREATE TABLE IF NOT EXISTS satellites (
    norad_cat_id    INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    alt_names       TEXT DEFAULT '[]',   -- JSON array
    status          TEXT DEFAULT 'unknown'
                    CHECK(status IN ('alive','dead','unknown')),
    is_favorite     INTEGER DEFAULT 0,
    is_hidden       INTEGER DEFAULT 0,
    satnogs_source_id INTEGER DEFAULT NULL,  -- provisional NORAD for SATNOGS transmitter query
    tle_no_result_since DATETIME DEFAULT NULL,  -- set when no TLE found; auto-hide after 30 days
    favorite_group  INTEGER DEFAULT 0,       -- 0=none, 1..N=custom_groups.id
    updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Transponder/transmitter information (SATNOGS + manual additions)
CREATE TABLE IF NOT EXISTS transmitters (
    uuid            TEXT PRIMARY KEY,
    norad_cat_id    INTEGER NOT NULL REFERENCES satellites(norad_cat_id)
                    ON DELETE CASCADE,
    description     TEXT NOT NULL,
    type            TEXT DEFAULT 'Transponder'
                    CHECK(type IN ('Transmitter','Transponder','Beacon','Transceiver')),
    uplink_low      INTEGER,            -- Hz (None means receive-only)
    uplink_high     INTEGER,            -- Hz (upper bound for band-type transponders)
    downlink_low    INTEGER,            -- Hz
    downlink_high   INTEGER,            -- Hz
    mode            TEXT,               -- 'FM','SSB','CW','DIGITALVOICE',...
    invert          INTEGER DEFAULT 0,  -- Inverting transponder (0/1)
    baud            INTEGER,            -- Baud rate for digital modes
    ctcss_tone      REAL,               -- CTCSS/DCS tone frequency (Hz)
    ctcss_tone_type TEXT DEFAULT NULL
                    CHECK(ctcss_tone_type IN ('CTCSS','DCS',NULL)),
    alive           INTEGER DEFAULT 1,
    source          TEXT DEFAULT 'satnogs'
                    CHECK(source IN ('satnogs','manual','community')),
    manual_override INTEGER DEFAULT 0,  -- If 1, will not be overwritten by SATNOGS sync
    notes           TEXT DEFAULT '',    -- User notes
    satnogs_status  TEXT DEFAULT NULL,  -- raw SATNOGS status: 'active'/'inactive'/'invalid'
                                         -- (NULL for manual/community entries)
    rx_offset_hz    REAL DEFAULT 0,     -- Persistent per-transponder downlink correction (Hz),
                                         -- added to downlink_low before Doppler correction
    ul_offset_hz    REAL DEFAULT 0,     -- Persistent per-transponder uplink correction (Hz),
                                         -- added to uplink_low before Doppler correction
    updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Latest TLE data
CREATE TABLE IF NOT EXISTS tle_data (
    norad_cat_id    INTEGER PRIMARY KEY REFERENCES satellites(norad_cat_id)
                    ON DELETE CASCADE,
    name            TEXT,
    line1           TEXT NOT NULL,
    line2           TEXT NOT NULL,
    epoch           DATETIME,
    source          TEXT DEFAULT 'celestrak'
                    CHECK(source IN ('celestrak','space-track','amsat','manual','satnogs')),
    tle_group       TEXT DEFAULT 'amateur',
    fetched_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
    quality_score   TEXT DEFAULT 'unknown'
                    CHECK(quality_score IN ('excellent','good','fair','poor','unknown'))
);

-- TLE history (retains past TLEs for quality trend analysis)
CREATE TABLE IF NOT EXISTS tle_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    norad_cat_id    INTEGER NOT NULL,
    name            TEXT,
    line1           TEXT NOT NULL,
    line2           TEXT NOT NULL,
    epoch           DATETIME,
    source          TEXT,
    fetched_at      DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Application settings and state
CREATE TABLE IF NOT EXISTS app_settings (
    key             TEXT PRIMARY KEY,
    value           TEXT,
    updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- User-defined favorite groups (Favorite 1, Favorite 2, Favorite 3, …)
-- id 1..N maps to satellites.favorite_group values.
CREATE TABLE IF NOT EXISTS custom_groups (
    id          INTEGER PRIMARY KEY,  -- group number (1-based)
    name        TEXT NOT NULL,        -- display name (e.g. "Favorite 1")
    sort_order  INTEGER NOT NULL DEFAULT 0
);

-- Many-to-many membership between satellites and custom groups: a satellite can
-- be in any number of favorite groups. Replaces the single-valued
-- satellites.favorite_group column (kept only for older builds; see data/favorites.py).
CREATE TABLE IF NOT EXISTS satellite_favorites (
    norad_cat_id INTEGER NOT NULL,
    group_id     INTEGER NOT NULL,
    PRIMARY KEY (norad_cat_id, group_id)
);

-- Autotrack lists — user-defined ordered lists of (satellite, transponder) pairs
-- for automatic sequential tracking via the Radio Control panel.
CREATE TABLE IF NOT EXISTS autotrack_lists (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    sort_order  INTEGER NOT NULL DEFAULT 0
);

-- Entries within an Autotrack list (ordered by sort_order).
-- Each entry links a satellite to a specific transponder UUID.
CREATE TABLE IF NOT EXISTS autotrack_entries (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    list_id       INTEGER NOT NULL REFERENCES autotrack_lists(id) ON DELETE CASCADE,
    norad_cat_id  INTEGER NOT NULL,
    xpdr_uuid     TEXT NOT NULL,   -- transmitters.uuid for the chosen transponder
    sort_order    INTEGER NOT NULL DEFAULT 0,
    notes         TEXT DEFAULT ''
);

-- Sync log
CREATE TABLE IF NOT EXISTS sync_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sync_type       TEXT NOT NULL,  -- 'satnogs','celestrak','space-track'
    started_at      DATETIME,
    finished_at     DATETIME,
    status          TEXT,           -- 'success','error','partial'
    records_updated INTEGER DEFAULT 0,
    error_message   TEXT
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_transmitters_norad
    ON transmitters(norad_cat_id);
CREATE INDEX IF NOT EXISTS idx_tle_history_norad
    ON tle_history(norad_cat_id);
CREATE INDEX IF NOT EXISTS idx_tle_history_epoch
    ON tle_history(epoch DESC);
"""


def get_db_path() -> Path:
    """Return the platform-specific database file path"""
    from platformdirs import user_data_dir

    data_dir = Path(user_data_dir("fbsat59", "fbsat59"))
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "fbsat59.db"


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """Apply migrations to add missing columns to an existing DB."""
    migrations = [
        "ALTER TABLE satellites ADD COLUMN is_favorite INTEGER DEFAULT 0",
        "ALTER TABLE satellites ADD COLUMN is_hidden INTEGER DEFAULT 0",
        "ALTER TABLE tle_data ADD COLUMN tle_group TEXT DEFAULT 'amateur'",
        "ALTER TABLE satellites ADD COLUMN satnogs_uuid TEXT DEFAULT NULL",
        "ALTER TABLE satellites ADD COLUMN satnogs_source_id INTEGER DEFAULT NULL",
        # the number SatNOGS used before renumbering the satellite in place
        "ALTER TABLE satellites ADD COLUMN former_norad_id INTEGER DEFAULT NULL",
        "ALTER TABLE satellites ADD COLUMN tle_no_result_since DATETIME DEFAULT NULL",
        # favorite_group: 0 = not in any favorite group, 1..N = group id
        "ALTER TABLE satellites ADD COLUMN favorite_group INTEGER DEFAULT 0",
        # raw SATNOGS status ('active'/'inactive'/'invalid'); NULL for manual/community
        "ALTER TABLE transmitters ADD COLUMN satnogs_status TEXT DEFAULT NULL",
        # Persistent per-transponder downlink correction (Hz); see GitHub Issue #18
        "ALTER TABLE transmitters ADD COLUMN rx_offset_hz REAL DEFAULT 0",
        # Persistent per-transponder uplink correction (Hz), the UL twin of rx_offset_hz
        "ALTER TABLE transmitters ADD COLUMN ul_offset_hz REAL DEFAULT 0",
    ]
    for stmt in migrations:
        with contextlib.suppress(Exception):
            conn.execute(stmt)
    conn.commit()

    # Seed default custom groups if the table is empty.
    # Existing is_favorite=1 satellites are migrated to favorite_group=1.
    if conn.execute("SELECT COUNT(*) FROM custom_groups").fetchone()[0] == 0:
        conn.executemany(
            "INSERT OR IGNORE INTO custom_groups (id, name, sort_order) VALUES (?, ?, ?)",
            [(1, "Favorite 1", 1), (2, "Favorite 2", 2), (3, "Favorite 3", 3)],
        )
        # Migrate legacy is_favorite=1 → favorite_group=1
        conn.execute(
            "UPDATE satellites SET favorite_group = 1 WHERE is_favorite = 1 AND favorite_group = 0"
        )
        conn.commit()

    # Add 'satnogs' to the tle_data.source CHECK constraint (requires table recreation).
    # Also handles recovery when a previous migration was interrupted mid-flight
    # (backup table still exists but the INSERT was not committed).
    _TLE_DATA_COLS = (
        "norad_cat_id, name, line1, line2, epoch, source, tle_group, fetched_at, quality_score"
    )
    tle_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='tle_data'"
    ).fetchone()
    backup_exists = (
        conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='_tle_data_backup'"
        ).fetchone()
        is not None
    )
    needs_migration = tle_row and "'satnogs'" not in tle_row[0]
    if needs_migration or backup_exists:
        if needs_migration:
            conn.execute("DROP TABLE IF EXISTS _tle_data_backup")
            conn.execute("ALTER TABLE tle_data RENAME TO _tle_data_backup")
            conn.execute("""
                CREATE TABLE tle_data (
                    norad_cat_id    INTEGER PRIMARY KEY REFERENCES satellites(norad_cat_id)
                                    ON DELETE CASCADE,
                    name            TEXT,
                    line1           TEXT NOT NULL,
                    line2           TEXT NOT NULL,
                    epoch           DATETIME,
                    source          TEXT DEFAULT 'celestrak'
                                    CHECK(source IN (
                                        'celestrak','space-track','amsat','manual','satnogs'
                                    )),
                    tle_group       TEXT DEFAULT 'amateur',
                    fetched_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
                    quality_score   TEXT DEFAULT 'unknown'
                                    CHECK(quality_score IN (
                                        'excellent','good','fair','poor','unknown'
                                    ))
                )
            """)
        # Use explicit column list to avoid column-order mismatch between the
        # old schema (tle_group appended last via ALTER TABLE) and the new schema
        # (tle_group in its canonical position).  INSERT OR IGNORE skips any row
        # that already exists in the target (safe for re-runs after a crash).
        conn.execute(
            f"INSERT OR IGNORE INTO tle_data ({_TLE_DATA_COLS})"
            f" SELECT {_TLE_DATA_COLS} FROM _tle_data_backup"
        )
        conn.execute("DROP TABLE _tle_data_backup")
        conn.commit()

    # Add 'Transceiver' and 'community' to the transmitters CHECK constraints
    # (requires table recreation when either value is missing).
    tx_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='transmitters'"
    ).fetchone()
    needs_tx_migration = tx_row and (
        "'Transceiver'" not in tx_row[0] or "'community'" not in tx_row[0]
    )
    if needs_tx_migration:
        _TX_COLS = (
            "uuid, norad_cat_id, description, type,"
            " uplink_low, uplink_high, downlink_low, downlink_high,"
            " mode, invert, baud, ctcss_tone, ctcss_tone_type,"
            " alive, source, manual_override, notes, satnogs_status,"
            " rx_offset_hz, ul_offset_hz, updated_at"
        )
        conn.execute("DROP TABLE IF EXISTS _transmitters_backup")
        conn.execute("ALTER TABLE transmitters RENAME TO _transmitters_backup")
        conn.execute("""
            CREATE TABLE transmitters (
                uuid            TEXT PRIMARY KEY,
                norad_cat_id    INTEGER NOT NULL REFERENCES satellites(norad_cat_id)
                                ON DELETE CASCADE,
                description     TEXT NOT NULL,
                type            TEXT DEFAULT 'Transponder'
                                CHECK(type IN ('Transmitter','Transponder','Beacon','Transceiver')),
                uplink_low      INTEGER,
                uplink_high     INTEGER,
                downlink_low    INTEGER,
                downlink_high   INTEGER,
                mode            TEXT,
                invert          INTEGER DEFAULT 0,
                baud            INTEGER,
                ctcss_tone      REAL,
                ctcss_tone_type TEXT DEFAULT NULL
                                CHECK(ctcss_tone_type IN ('CTCSS','DCS',NULL)),
                alive           INTEGER DEFAULT 1,
                source          TEXT DEFAULT 'satnogs'
                                CHECK(source IN ('satnogs','manual','community')),
                manual_override INTEGER DEFAULT 0,
                notes           TEXT DEFAULT '',
                satnogs_status  TEXT DEFAULT NULL,
                rx_offset_hz    REAL DEFAULT 0,
                ul_offset_hz    REAL DEFAULT 0,
                updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute(
            f"INSERT OR IGNORE INTO transmitters ({_TX_COLS})"
            f" SELECT {_TX_COLS} FROM _transmitters_backup"
        )
        conn.execute("DROP TABLE _transmitters_backup")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_transmitters_norad ON transmitters(norad_cat_id)"
        )
        conn.commit()

    # Data repair (2026-08-01): a race on first launch could let
    # TransmitterManager._run_migration_pipeline() link an official
    # satellite's satnogs_source_id to an unrelated provisional ID before the
    # official satellite's own transmitters had been synced yet — its guard
    # only refuses the link when the official satellite *already* has
    # transmitters in the DB, which is briefly untrue right after a fresh
    # install. Confirmed live: ISS (25544) ended up with
    # satnogs_source_id=98292 (Coconut, a CubeSat deployed from ISS whose
    # TLE briefly matches ISS's orbit right after deployment — the exact
    # scenario the guard exists for). A legitimate link always leaves the
    # fake_id side hidden (is_hidden=2, migration pipeline step 7); an
    # erroneous one leaves both sides visible and independent. Clear the
    # link in the latter case, before the name repair below can act on it.
    conn.execute(
        """
        UPDATE satellites
        SET satnogs_source_id = NULL, updated_at = CURRENT_TIMESTAMP
        WHERE satnogs_source_id IS NOT NULL
          AND NOT EXISTS (
                SELECT 1 FROM satellites p
                WHERE p.norad_cat_id = satellites.satnogs_source_id
                  AND p.is_hidden = 2
            )
        """
    )

    # Data repair: TransmitterManager.sync_from_satnogs() used to seed a new
    # satellite's placeholder name from the transmitter's own description
    # (e.g. "Mode U - CW") instead of a recognizable "#NNNNN" placeholder.
    # Since only names that look like a placeholder get corrected once the
    # real name is known, satellites created this way were stuck with a
    # garbage name forever even after the correct name became known on their
    # (now-hidden) provisional-NORAD counterpart. Repair by copying the name
    # from satnogs_source_id's satellite row when the current name is still
    # a placeholder.
    #
    # Only touch rows whose *own* name looks like a placeholder (checked in
    # Python via the same _is_placeholder_name() used by the migration
    # pipeline) — the previous plain-SQL-inequality version unconditionally
    # overwrote a satellite's real name whenever satnogs_source_id pointed at
    # a satellite with a different name. Combined with the stray link above
    # (before it was cleared), this clobbered ISS's name with "Coconut" on
    # every startup until the next SATNOGS sync happened to reach ISS's own
    # record and correct it back — the actual cause of ISS intermittently
    # vanishing from the satellite list/search on a fresh install.
    from data.transmitter_manager import _is_placeholder_name

    for row in conn.execute(
        """
        SELECT s.norad_cat_id, s.name, p.name AS source_name
        FROM satellites s
        JOIN satellites p ON p.norad_cat_id = s.satnogs_source_id
        WHERE s.satnogs_source_id IS NOT NULL
          AND s.name != p.name
        """
    ).fetchall():
        if _is_placeholder_name(str(row["name"])):
            conn.execute(
                "UPDATE satellites SET name = ?, updated_at = CURRENT_TIMESTAMP"
                " WHERE norad_cat_id = ?",
                (row["source_name"], row["norad_cat_id"]),
            )

    conn.commit()

    _repair_satnogs_in_orbit_status(conn)
    _migrate_favorites_to_multi_group(conn)
    _repair_autotrack_provisional_entries(conn)


def _migrate_favorites_to_multi_group(conn: sqlite3.Connection) -> None:
    """One-time move of single-valued favorite_group into satellite_favorites.

    Also repairs favorites lost by the provisional-ID -> official-ID migration:
    its old step 5 copied only the legacy is_favorite flag, never favorite_group,
    so an official satellite linked from a favorited provisional one ended up in
    no group at all, while the (hidden, is_hidden=2) provisional row kept the
    real membership. Those memberships are moved onto the official satellite.

    Guarded by a marker so a later, deliberate removal is never undone by a
    re-run (the legacy columns stay behind as stale data after this).
    """
    marker = "db_migrate_favorites_multi_v1"
    if conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (marker,)).fetchone():
        return

    from data.favorites import move_groups

    conn.execute(
        "INSERT OR IGNORE INTO satellite_favorites (norad_cat_id, group_id)"
        " SELECT norad_cat_id, favorite_group FROM satellites WHERE favorite_group > 0"
    )
    recovered = 0
    for row in conn.execute(
        """
        SELECT s.norad_cat_id AS real_id, s.satnogs_source_id AS fake_id
        FROM satellites s
        JOIN satellites p ON p.norad_cat_id = s.satnogs_source_id
        WHERE p.is_hidden = 2
          AND EXISTS (SELECT 1 FROM satellite_favorites f WHERE f.norad_cat_id = p.norad_cat_id)
        """
    ).fetchall():
        move_groups(conn, int(row["fake_id"]), int(row["real_id"]))
        recovered += 1

    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value, updated_at)"
        " VALUES (?, ?, CURRENT_TIMESTAMP)",
        (marker, str(recovered)),
    )
    conn.commit()


def _repair_autotrack_provisional_entries(conn: sqlite3.Connection) -> None:
    """One-time repair: repoint Autotrack entries stranded on a provisional NORAD ID.

    The provisional->official migration used to leave autotrack_entries on the
    provisional (now hidden, is_hidden=2) satellite, whose TLE is no longer
    refreshed, so AOS/LOS were computed from a stale orbit. Same linkage test as
    _migrate_favorites_to_multi_group(): official row with satnogs_source_id set
    and a hidden provisional row.
    """
    marker = "db_repair_autotrack_provisional_v1"
    if conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (marker,)).fetchone():
        return

    repaired = 0
    for row in conn.execute(
        """
        SELECT s.norad_cat_id AS real_id, s.satnogs_source_id AS fake_id
        FROM satellites s
        JOIN satellites p ON p.norad_cat_id = s.satnogs_source_id
        WHERE p.is_hidden = 2
        """
    ).fetchall():
        cur = conn.execute(
            "UPDATE autotrack_entries SET norad_cat_id = ? WHERE norad_cat_id = ?",
            (row["real_id"], row["fake_id"]),
        )
        repaired += cur.rowcount

    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value, updated_at)"
        " VALUES (?, ?, CURRENT_TIMESTAMP)",
        (marker, str(repaired)),
    )
    conn.commit()


def _repair_satnogs_in_orbit_status(conn: sqlite3.Connection) -> None:
    """One-time repair for the 2026-09 SatNOGS 'status' vocabulary change.

    SatNOGS renamed the /api/satellites/ 'status' value 'alive' to 'in orbit'
    (and dropped 'dead'). The old _SATNOGS_STATUS_MAP had no entry for 'in
    orbit', so the first sync_satellite_names() run after the change mapped
    every orbiting object to 'unknown' via the ``.get(raw, "unknown")``
    fallback -- flipping ~1700 satellites (METEOR / NOAA / Metop included) to a
    grey "status unknown" in the list, and making them eligible for the
    immediate-hide path in TLEManager on any transient TLE miss.

    transmitter_manager._SATNOGS_STATUS_MAP now maps 'in orbit' -> 'alive', so
    a future online sync would eventually heal this on its own. This repair
    restores the state immediately and offline, then forces one authoritative
    re-sync so SatNOGS gets the final say (it also corrects anything this
    heuristic over-reached on).

    Heuristic for "wrongly flipped": status='unknown', a real catalogue NORAD
    (< 90000, so provisional placeholders are excluded), a TLE on file (a
    genuine 'future'/unlaunched object has none), and a non-placeholder name.
    Rows it repairs to 'alive' also get un-hidden if they were auto-hidden
    (is_hidden=2); user-hidden rows (is_hidden=1) are left untouched, matching
    sync_satellite_names()'s own un-hide-on-alive logic.
    """
    _MARKER = "db_repair_satnogs_in_orbit_v1"
    done = conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (_MARKER,)).fetchone()
    if done is not None:
        return

    from data.transmitter_manager import _is_placeholder_name

    candidates = conn.execute(
        """
        SELECT s.norad_cat_id, s.name
        FROM satellites s
        WHERE s.status = 'unknown'
          AND s.norad_cat_id < 90000
          AND EXISTS (SELECT 1 FROM tle_data t WHERE t.norad_cat_id = s.norad_cat_id)
        """
    ).fetchall()

    repaired = 0
    for row in candidates:
        if _is_placeholder_name(str(row["name"])):
            continue
        conn.execute(
            "UPDATE satellites SET status = 'alive',"
            " is_hidden = CASE WHEN is_hidden = 2 THEN 0 ELSE is_hidden END,"
            " updated_at = CURRENT_TIMESTAMP"
            " WHERE norad_cat_id = ?",
            (row["norad_cat_id"],),
        )
        repaired += 1

    # Force one authoritative re-run of sync_satellite_names() on next launch:
    # is_satellite_names_stale() keys off the newest 'satnogs_names' sync_log
    # row, so dropping them makes it return True regardless of recency.
    conn.execute("DELETE FROM sync_log WHERE sync_type = 'satnogs_names'")

    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value, updated_at)"
        " VALUES (?, ?, CURRENT_TIMESTAMP)",
        (_MARKER, str(repaired)),
    )
    conn.commit()


def init_database(db_path: Path | None = None) -> sqlite3.Connection:
    """
    Initialize the database and return the connection.
    For an existing DB, validates the schema and creates only missing tables.
    """
    path = db_path or get_db_path()
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    _apply_migrations(conn)
    conn.commit()
    norad_alias.load(conn)
    return conn
