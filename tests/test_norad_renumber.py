"""A satellite SatNOGS renumbers in place keeps its data under the new number."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from comms.mode_detection import is_erminaz_digipeater_transmitter
from comms.telemetry.decoder import load_format
from comms.telemetry.satnogs_uploader import satnogs_norad_candidates
from data import norad_alias
from data.database import init_database
from data.tle_manager import TLEManager
from data.transmitter_manager import TransmitterManager

_OLD, _NEW = 98555, 101555


@pytest.fixture(autouse=True)
def _fresh_links() -> Iterator[None]:
    norad_alias.reset()
    yield
    norad_alias.reset()


def _database(tmp_path: Path) -> Any:
    conn = init_database(tmp_path / "t.db")
    for norad in (_OLD, _NEW):
        conn.execute(
            "INSERT INTO satellites (norad_cat_id, name, status) VALUES (?, 'TESTSAT', 'alive')",
            (norad,),
        )
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, source, rx_offset_hz)"
        " VALUES ('u1', ?, 'TLM', 'satnogs', 120)",
        (_OLD,),
    )
    conn.execute("INSERT INTO satellite_favorites (norad_cat_id, group_id) VALUES (?, 2)", (_OLD,))
    conn.execute("CREATE TABLE telemetry_log (id INTEGER PRIMARY KEY, norad_cat_id INTEGER)")
    conn.execute("INSERT INTO telemetry_log (norad_cat_id) VALUES (?)", (_OLD,))
    conn.commit()
    return conn


def _migrate(conn: Any, listed: dict[int, int | None], now_at: int) -> int:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["uuid"] == "u1"
        return httpx.Response(200, json=[{"uuid": "u1", "norad_cat_id": now_at}])

    async def run() -> int:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await TransmitterManager(conn)._migrate_renumbered_satellites(client, listed)

    return asyncio.run(run())


def test_renumbered_satellite_is_migrated(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    assert _migrate(conn, {_NEW: None}, _NEW) == 1

    tx = conn.execute("SELECT norad_cat_id, rx_offset_hz FROM transmitters").fetchone()
    assert tuple(tx) == (_NEW, 120)
    new = conn.execute(
        "SELECT former_norad_id, satnogs_source_id, is_hidden FROM satellites"
        " WHERE norad_cat_id = ?",
        (_NEW,),
    ).fetchone()
    assert tuple(new) == (_OLD, None, 0)
    old = conn.execute("SELECT is_hidden FROM satellites WHERE norad_cat_id = ?", (_OLD,))
    assert old.fetchone()[0] == 2
    assert conn.execute("SELECT norad_cat_id FROM satellite_favorites").fetchone()[0] == _NEW
    assert conn.execute("SELECT norad_cat_id FROM telemetry_log").fetchone()[0] == _NEW
    assert satnogs_norad_candidates(conn, _NEW) == [_NEW, _OLD]
    assert satnogs_norad_candidates(conn, _OLD) == [_OLD, _NEW]
    # the link survives a restart
    conn.close()
    norad_alias.reset()
    init_database(tmp_path / "t.db").close()
    assert norad_alias.original_norad(_NEW) == _OLD


@pytest.mark.parametrize(
    ("listed", "now_at"),
    [
        ({_OLD: None, _NEW: None}, _NEW),  # the old number still exists
        ({_NEW: None}, _OLD),  # SatNOGS still files the transmitter under the old number
        ({101999: None}, _NEW),  # the new number is not in the list
    ],
)
def test_no_migration_without_proof(
    tmp_path: Path, listed: dict[int, int | None], now_at: int
) -> None:
    conn = _database(tmp_path)
    assert _migrate(conn, listed, now_at) == 0
    assert conn.execute("SELECT norad_cat_id FROM transmitters").fetchone()[0] == _OLD
    conn.close()


def test_bundled_data_follows_the_known_erminaz_renumbering() -> None:
    assert norad_alias.original_norad(101098) == 98207
    assert load_format(101098) is not None
    assert is_erminaz_digipeater_transmitter(
        {"norad_cat_id": 101095, "description": "Mode U/V - FSK9k6 - Digipeater"}
    )


def test_tracked_number_depends_on_the_database(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    norad_alias.register(_NEW, _OLD)
    assert norad_alias.tracked_norad(conn, _OLD) == _OLD  # not synced yet
    conn.execute("UPDATE transmitters SET norad_cat_id = ?", (_NEW,))
    assert norad_alias.tracked_norad(conn, _OLD) == _NEW
    conn.close()


def test_six_digit_numbers_get_satnogs_tles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _database(tmp_path)
    record = {
        "tle1": "1 A1555U 26227CL  26338.45148974  .00010320  00000-0  51099-3 0  9995",
        "tle2": "2 A1555  97.4410  46.8628 0003411 248.3890 111.6981 15.17963840  9665",
    }

    async def bulk(_self: TLEManager, **_kwargs: object) -> dict[int, dict[str, str]]:
        return {_NEW: record}

    monkeypatch.setattr(TLEManager, "_fetch_satnogs_bulk_tles", bulk)
    asyncio.run(TLEManager(conn).fetch_active_tles(celestrak_reachable=False))
    row = conn.execute("SELECT source FROM tle_data WHERE norad_cat_id = ?", (_NEW,)).fetchone()
    assert row is not None and row[0] == "satnogs"
    conn.close()
