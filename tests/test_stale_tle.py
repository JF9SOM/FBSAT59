"""The satellites with stale elements are hidden, and come back with fresh ones."""

from __future__ import annotations

import asyncio
import sqlite3
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from data.database import init_database
from data.tle_manager import TLEManager, _probe_reachable, apply_stale_tle_rule


def _add(conn: sqlite3.Connection, norad: int, epoch: str, source: str = "satnogs") -> None:
    conn.execute("INSERT INTO satellites (norad_cat_id, name) VALUES (?, ?)", (norad, str(norad)))
    conn.execute(
        "INSERT INTO tle_data (norad_cat_id, line1, line2, epoch, source, fetched_at)"
        " VALUES (?, '1', '2', ?, ?, '2026-12-10T00:00:00+00:00')",
        (norad, epoch, source),
    )


def _hidden(conn: sqlite3.Connection) -> dict[int, int]:
    rows = conn.execute("SELECT norad_cat_id, is_hidden FROM satellites").fetchall()
    return {int(r[0]): int(r[1] or 0) for r in rows}


def test_stale_elements_hide_the_satellite_until_fresh_ones_arrive(tmp_path) -> None:  # noqa: ANN001
    conn = init_database(tmp_path / "t.db")
    old, fresh = "2023-01-03T16:22:12.338409+00:00", "2026-12-01T00:00:00+00:00"
    _add(conn, 11111, old)
    _add(conn, 22222, fresh)
    _add(conn, 33333, old, source="manual")
    _add(conn, 44444, old)  # a favorite
    _add(conn, 55555, old)  # hidden by the user
    conn.execute("UPDATE satellites SET is_favorite = 1 WHERE norad_cat_id = 44444")
    conn.execute("UPDATE satellites SET is_hidden = 1 WHERE norad_cat_id = 55555")

    apply_stale_tle_rule(conn)
    assert _hidden(conn) == {11111: 3, 22222: 0, 33333: 0, 44444: 0, 55555: 1}

    conn.execute("UPDATE tle_data SET epoch = ? WHERE norad_cat_id = 11111", (fresh,))
    apply_stale_tle_rule(conn)
    assert _hidden(conn)[11111] == 0


def test_a_stale_satellite_is_left_out_of_autotrack(tmp_path) -> None:  # noqa: ANN001
    from core.autotrack import AutotrackManager

    conn = init_database(tmp_path / "a.db")
    _add(conn, 11111, "2023-01-03T00:00:00+00:00")
    _add(conn, 22222, "2026-12-01T00:00:00+00:00")
    list_id = AutotrackManager.create_list(conn, "x")
    for norad in (11111, 22222):
        conn.execute(
            "INSERT INTO autotrack_entries (list_id, norad_cat_id, xpdr_uuid, sort_order)"
            " VALUES (?, ?, 'u', 0)",
            (list_id, norad),
        )
    apply_stale_tle_rule(conn)
    assert [e["norad_cat_id"] for e in AutotrackManager.get_entries(conn, list_id)] == [22222]


@pytest.mark.parametrize(
    "error", [httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError]
)
def test_a_host_that_does_not_answer_is_unreachable(error: type[httpx.TransportError]) -> None:
    with patch("httpx.AsyncClient.get", AsyncMock(side_effect=error("x"))):
        assert not asyncio.run(_probe_reachable("https://example.invalid/", {}))


def test_a_recovered_host_can_be_queried_again_at_once(tmp_path) -> None:  # noqa: ANN001
    manager = TLEManager(init_database(tmp_path / "r.db"))
    manager._satnogs_breaker.record_error(blocked=True)  # what a skipped fetch records

    manager.host_recovered("SATNOGS")

    assert not manager._satnogs_breaker.tripped
    assert manager.is_active_tle_retry_due()
