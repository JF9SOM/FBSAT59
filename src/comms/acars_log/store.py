"""SQLite log of the public ACARS messages received by the Iridium and Inmarsat tabs.

The log lives in its own file next to the main database, stays on this computer,
and can be deleted from the aircraft log window.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    source    TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    reg       TEXT NOT NULL,
    reg_key   TEXT NOT NULL,
    icao      TEXT NOT NULL,
    flight    TEXT NOT NULL,
    label     TEXT NOT NULL,
    direction TEXT NOT NULL,
    text      TEXT NOT NULL,
    UNIQUE (source, timestamp, reg_key, label, text)
);
CREATE INDEX IF NOT EXISTS messages_reg ON messages (reg_key);
"""


def reg_key(registration: str) -> str:
    """Comparison key for a registration: upper case without hyphens and spaces."""
    return registration.upper().replace("-", "").replace(" ", "")


def data_dir() -> Path:
    """Folder holding the log, the aircraft data and the user's photos."""
    override = os.environ.get("FBSAT59_ACARS_DIR")
    if override:
        path = Path(override)
    else:
        from data.database import get_db_path

        path = get_db_path().parent
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass(frozen=True)
class LoggedAircraft:
    """One aircraft with its reception totals."""

    reg: str
    reg_key: str
    icao: str
    count: int
    first: str
    last: str


@dataclass(frozen=True)
class LoggedMessage:
    """One stored message."""

    timestamp: str
    direction: str
    reg: str
    flight: str
    label: str
    text: str


class AcarsLog:
    """Access to the message log.  Opens a short-lived connection per call."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or data_dir() / "acars_log.db"

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=2.0)
        try:
            conn.executescript(_SCHEMA)
            with conn:
                yield conn
        finally:
            conn.close()

    def add(
        self,
        source: str,
        timestamp: str,
        direction: str,
        registration: str,
        flight: str,
        label: str,
        text: str,
        icao: str = "",
    ) -> None:
        """Store one message; duplicates are ignored, errors are only logged."""
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO messages (source, timestamp, reg, reg_key, icao,"
                    " flight, label, direction, text) VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        source,
                        timestamp,
                        registration,
                        reg_key(registration),
                        icao.upper(),
                        flight,
                        label,
                        direction,
                        text,
                    ),
                )
        except sqlite3.Error:
            logger.warning("Could not store an ACARS message", exc_info=True)

    def aircraft(self) -> list[LoggedAircraft]:
        """Aircraft heard so far, the most recently heard first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT MAX(reg), reg_key, MAX(icao), COUNT(*), MIN(timestamp), MAX(timestamp)"
                " FROM messages WHERE reg_key != '' GROUP BY reg_key ORDER BY MAX(timestamp) DESC"
            ).fetchall()
        return [LoggedAircraft(*r) for r in rows]

    def messages(self, key: str) -> list[LoggedMessage]:
        """Messages of one aircraft, oldest first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT timestamp, direction, reg, flight, label, text FROM messages"
                " WHERE reg_key = ? ORDER BY timestamp, id",
                (key,),
            ).fetchall()
        return [LoggedMessage(*r) for r in rows]

    def revision(self) -> tuple[int, int]:
        """Changes whenever messages are added or deleted."""
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*), IFNULL(MAX(id), 0) FROM messages").fetchone()
        return int(row[0]), int(row[1])

    def clear(self) -> None:
        """Delete every stored message."""
        with self._connect() as conn:
            conn.execute("DELETE FROM messages")
