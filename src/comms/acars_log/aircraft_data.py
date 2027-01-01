"""Aircraft reference data (tar1090-db) and country lookup.

The data is not bundled: the user downloads it from the aircraft log window.
It is the tar1090-db export of the Mictronics aircraft database.
"""

from __future__ import annotations

import contextlib
import gzip
import os
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import httpx

from comms.acars_log.store import data_dir, reg_key

DATA_URL = "https://github.com/wiedehopf/tar1090-db/raw/refs/heads/csv/aircraft.csv.gz"

# ICAO 24-bit address blocks (ICAO Annex 10) of the more common states.
_COUNTRY_BLOCKS: tuple[tuple[int, int, str], ...] = (
    (0x008000, 0x00FFFF, "South Africa"),
    (0x010000, 0x017FFF, "Egypt"),
    (0x06A000, 0x06A3FF, "Qatar"),
    (0x0D0000, 0x0D7FFF, "Mexico"),
    (0x100000, 0x1FFFFF, "Russia"),
    (0x300000, 0x33FFFF, "Italy"),
    (0x340000, 0x37FFFF, "Spain"),
    (0x380000, 0x3BFFFF, "France"),
    (0x3C0000, 0x3FFFFF, "Germany"),
    (0x400000, 0x43FFFF, "United Kingdom"),
    (0x440000, 0x447FFF, "Austria"),
    (0x448000, 0x44FFFF, "Belgium"),
    (0x450000, 0x457FFF, "Bulgaria"),
    (0x458000, 0x45FFFF, "Denmark"),
    (0x460000, 0x467FFF, "Finland"),
    (0x468000, 0x46FFFF, "Greece"),
    (0x470000, 0x477FFF, "Hungary"),
    (0x478000, 0x47FFFF, "Norway"),
    (0x480000, 0x487FFF, "Netherlands"),
    (0x488000, 0x48FFFF, "Poland"),
    (0x490000, 0x497FFF, "Portugal"),
    (0x498000, 0x49FFFF, "Czechia"),
    (0x4A0000, 0x4A7FFF, "Romania"),
    (0x4A8000, 0x4AFFFF, "Sweden"),
    (0x4B0000, 0x4B7FFF, "Switzerland"),
    (0x4B8000, 0x4BFFFF, "Turkey"),
    (0x4CA000, 0x4CAFFF, "Ireland"),
    (0x4D0000, 0x4D03FF, "Luxembourg"),
    (0x508000, 0x50FFFF, "Ukraine"),
    (0x710000, 0x717FFF, "Saudi Arabia"),
    (0x718000, 0x71FFFF, "South Korea"),
    (0x728000, 0x72FFFF, "Iraq"),
    (0x730000, 0x737FFF, "Iran"),
    (0x738000, 0x73FFFF, "Israel"),
    (0x740000, 0x747FFF, "Jordan"),
    (0x750000, 0x757FFF, "Malaysia"),
    (0x758000, 0x75FFFF, "Philippines"),
    (0x760000, 0x767FFF, "Pakistan"),
    (0x768000, 0x76FFFF, "Singapore"),
    (0x780000, 0x7BFFFF, "China"),
    (0x7C0000, 0x7FFFFF, "Australia"),
    (0x800000, 0x83FFFF, "India"),
    (0x840000, 0x87FFFF, "Japan"),
    (0x880000, 0x887FFF, "Thailand"),
    (0x888000, 0x88FFFF, "Viet Nam"),
    (0x896000, 0x896FFF, "United Arab Emirates"),
    (0x899000, 0x8993FF, "Taiwan"),
    (0x8A0000, 0x8A7FFF, "Indonesia"),
    (0xA00000, 0xAFFFFF, "United States"),
    (0xC00000, 0xC3FFFF, "Canada"),
    (0xC80000, 0xC87FFF, "New Zealand"),
    (0xE00000, 0xE3FFFF, "Argentina"),
    (0xE40000, 0xE7FFFF, "Brazil"),
)


def country_of(icao: str) -> str:
    """Country of registration from the ICAO address; "" when unknown."""
    try:
        value = int(icao, 16)
    except ValueError:
        return ""
    return next((name for lo, hi, name in _COUNTRY_BLOCKS if lo <= value <= hi), "")


@dataclass(frozen=True)
class AircraftInfo:
    """Reference data of one airframe."""

    icao: str
    reg: str
    type_code: str
    description: str
    year: str
    operator: str


class AircraftData:
    """Lookup in the downloaded aircraft database."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or data_dir() / "aircraft.db"

    @property
    def available(self) -> bool:
        """True once the data has been downloaded."""
        return self.path.is_file()

    def lookup(self, icao: str, registration: str) -> AircraftInfo | None:
        """Find an airframe by ICAO address, else by registration."""
        if not self.available:
            return None
        columns = "SELECT icao, reg, type_code, description, year, operator FROM aircraft"
        with contextlib.closing(sqlite3.connect(str(self.path))) as conn:
            row = None
            if icao:
                row = conn.execute(f"{columns} WHERE icao = ?", (icao.upper(),)).fetchone()
            if row is None and registration:
                row = conn.execute(
                    f"{columns} WHERE reg_key = ?", (reg_key(registration),)
                ).fetchone()
        return AircraftInfo(*row) if row else None

    def build(self, lines: Iterable[str]) -> int:
        """Replace the database with ``icao;reg;type;flags;description;year;owner`` lines."""
        tmp = self.path.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        count = 0

        def rows() -> Iterable[tuple[str, ...]]:
            nonlocal count
            for line in lines:
                f = line.rstrip("\r\n").split(";")
                if len(f) < 7 or not f[0]:
                    continue
                count += 1
                yield (f[0].upper(), f[1], reg_key(f[1]), f[2], f[4], f[5], f[6])

        with contextlib.closing(sqlite3.connect(str(tmp))) as conn, conn:
            conn.execute(
                "CREATE TABLE aircraft (icao TEXT PRIMARY KEY, reg TEXT, reg_key TEXT,"
                " type_code TEXT, description TEXT, year TEXT, operator TEXT)"
            )
            conn.executemany("INSERT OR REPLACE INTO aircraft VALUES (?,?,?,?,?,?,?)", rows())
            conn.execute("CREATE INDEX aircraft_reg ON aircraft (reg_key)")
        if count == 0:
            tmp.unlink()
            raise ValueError("no aircraft in the downloaded file")
        os.replace(tmp, self.path)
        return count

    def download(self, url: str = DATA_URL) -> int:
        """Download and install the data; returns the number of airframes."""
        response = httpx.get(url, follow_redirects=True, timeout=120.0)
        response.raise_for_status()
        text = gzip.decompress(response.content).decode("utf-8", errors="replace")
        return self.build(text.split("\n"))
