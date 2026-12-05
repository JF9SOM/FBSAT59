"""SatNOGS changing a provisional satellite's norad_follow_id is followed."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from data import norad_alias
from data.database import init_database
from data.favorites import get_groups
from data.transmitter_manager import TransmitterManager

_PROVISIONAL, _EARLIER, _TARGET = 98269, 69917, 69936


@pytest.fixture(autouse=True)
def _fresh_links() -> Iterator[None]:
    norad_alias.reset()
    yield
    norad_alias.reset()


def _line1(norad: int) -> str:
    return f"1 {norad}U 26156BV  26338.43768468  .00001325  00000-0  13328-3 0  9992"


def _database(tmp_path: Path) -> Any:
    """The state found on 2026-12-05: both numbers linked, the new one misnamed."""
    conn = init_database(tmp_path / "t.db")
    for norad, name, source_id, hidden in (
        (_PROVISIONAL, "Oasis Alpha", None, 2),
        (_EARLIER, "Oasis Alpha", _PROVISIONAL, 0),
        (_TARGET, "IPoS-TDsM", _PROVISIONAL, 0),
    ):
        conn.execute(
            "INSERT INTO satellites (norad_cat_id, name, status, satnogs_source_id, is_hidden)"
            " VALUES (?, ?, 'alive', ?, ?)",
            (norad, name, source_id, hidden),
        )
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, source)"
        " VALUES ('u1', ?, 'GFSK4k8', 'satnogs')",
        (_EARLIER,),
    )
    conn.execute(
        "INSERT INTO tle_data (norad_cat_id, line1, line2, source) VALUES (?, ?, 'x', 'satnogs')",
        (_EARLIER, _line1(_TARGET)),
    )
    conn.execute(
        "INSERT INTO satellite_favorites (norad_cat_id, group_id) VALUES (?, 2)", (_EARLIER,)
    )
    conn.execute("INSERT INTO autotrack_lists (id, name) VALUES (1, 'L')")
    conn.execute(
        "INSERT INTO autotrack_entries (list_id, norad_cat_id, xpdr_uuid) VALUES (1, ?, 'u1')",
        (_EARLIER,),
    )
    conn.commit()
    return conn


_SATELLITES = [
    {
        "norad_cat_id": _PROVISIONAL,
        "name": "Oasis Alpha",
        "status": "in orbit",
        "norad_follow_id": _TARGET,
    }
]
_TRANSMITTERS = [
    {
        "uuid": "u1",
        "norad_cat_id": _PROVISIONAL,
        "norad_follow_id": _TARGET,
        "description": "GFSK4k8",
    }
]


def _run(conn: Any, method: str, transmitters_fail: bool = False) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "/satellites/" in request.url.path:
            return httpx.Response(200, json=_SATELLITES)
        if transmitters_fail:
            return httpx.Response(503)
        return httpx.Response(200, json=_TRANSMITTERS)

    client_class = httpx.AsyncClient

    def client(**_kwargs: Any) -> httpx.AsyncClient:
        return client_class(transport=httpx.MockTransport(handler))

    with patch("data.transmitter_manager.httpx.AsyncClient", client):
        asyncio.run(getattr(TransmitterManager(conn), method)())


def _satellite(conn: Any, norad: int) -> Any:
    return conn.execute("SELECT * FROM satellites WHERE norad_cat_id = ?", (norad,)).fetchone()


def _assert_followed(conn: Any) -> None:
    target, earlier = _satellite(conn, _TARGET), _satellite(conn, _EARLIER)
    assert (target["name"], target["satnogs_source_id"], target["is_hidden"]) == (
        "Oasis Alpha",
        _PROVISIONAL,
        0,
    )
    assert (earlier["satnogs_source_id"], earlier["is_hidden"]) == (None, 2)
    assert conn.execute("SELECT norad_cat_id FROM transmitters").fetchone()[0] == _TARGET
    assert conn.execute("SELECT norad_cat_id FROM autotrack_entries").fetchone()[0] == _TARGET
    assert get_groups(conn, _TARGET) == [2]
    assert get_groups(conn, _EARLIER) == []
    assert not conn.execute("SELECT 1 FROM tle_data WHERE norad_cat_id = ?", (_EARLIER,)).fetchone()


def test_name_sync_follows_a_changed_target(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _run(conn, "sync_satellite_names")
    _assert_followed(conn)
    _run(conn, "sync_satellite_names")  # repeating changes nothing
    _assert_followed(conn)


def test_transmitter_sync_first_then_name_sync(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _run(conn, "sync_from_satnogs")
    assert conn.execute("SELECT norad_cat_id FROM transmitters").fetchone()[0] == _TARGET
    _run(conn, "sync_satellite_names")
    _assert_followed(conn)


def test_nothing_is_retired_when_transmitters_cannot_be_read(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _run(conn, "sync_satellite_names", transmitters_fail=True)
    assert _satellite(conn, _EARLIER)["satnogs_source_id"] == _PROVISIONAL
    assert _satellite(conn, _EARLIER)["is_hidden"] == 0
    assert get_groups(conn, _EARLIER) == [2]


def test_manually_overridden_transmitter_is_not_moved_by_the_transmitter_sync(
    tmp_path: Path,
) -> None:
    conn = _database(tmp_path)
    conn.execute(
        "UPDATE transmitters SET manual_override = 1, updated_at = ?",
        (datetime.now(UTC).isoformat(),),
    )
    conn.commit()
    _run(conn, "sync_from_satnogs")
    assert conn.execute("SELECT norad_cat_id FROM transmitters").fetchone()[0] == _EARLIER


def test_a_shared_target_does_not_keep_a_name_from_an_earlier_link(tmp_path: Path) -> None:
    """Two provisional records claim one number that carries a third name."""
    conn = _database(tmp_path)
    other = {**_SATELLITES[0], "norad_cat_id": 98200, "name": "Another"}
    with patch(f"{__name__}._SATELLITES", [other, *_SATELLITES]):
        _run(conn, "sync_satellite_names")
        assert _satellite(conn, _TARGET)["name"] == "Oasis Alpha"
        conn.execute("UPDATE satellites SET name = 'Another' WHERE norad_cat_id = ?", (_TARGET,))
        _run(conn, "sync_satellite_names")
        assert _satellite(conn, _TARGET)["name"] == "Another"
