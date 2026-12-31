"""Tests for the Iridium radar display (TLE cache, visibility, radar override)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from pytestqt.qtbot import QtBot

from core.iridium_sky import IridiumSky
from data import iridium_tle
from ui.radar_view import RadarView, SatTrackData

_L1 = "1 25544U 98067A   24001.50000000  .00016717  00000-0  10270-3 0  9005"
_L2 = "2 25544  51.6400 208.9163 0006317  69.9862  25.2906 15.49560000000005"
_TEXT = f"IRIDIUM TEST\n{_L1}\n{_L2}\n"


def test_parse_tle_text() -> None:
    assert iridium_tle.parse_tle_text(_TEXT) == [("IRIDIUM TEST", _L1, _L2)]
    assert iridium_tle.parse_tle_text("No GP data found") == []


def test_cache_is_reused_and_failures_are_not_retried_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fail(url: str, **_kwargs: Any) -> httpx.Response:
        calls.append(url)
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(iridium_tle.httpx, "get", fail)
    path = tmp_path / "iridium.tle"
    assert iridium_tle.load_iridium_tles(path) == []
    assert iridium_tle.load_iridium_tles(path) == []
    assert len(calls) == 1
    path.write_text(_TEXT, encoding="utf-8")
    assert len(iridium_tle.load_iridium_tles(path)) == 1
    assert len(calls) == 1


def test_visible_satellite_has_a_pass_track() -> None:
    sky = IridiumSky([("IRIDIUM TEST", _L1, _L2)], 35.7, 139.7)
    when = datetime(2024, 1, 1, 12, tzinfo=UTC)
    for _minute in range(24 * 60):
        found = sky.visible(when)
        if found:
            break
        when += timedelta(minutes=1)
    assert found[0].elevation_deg > 0
    assert len(found[0].track) > 3
    assert found[0].track[0][1] == 0.0 and found[0].track[-1][1] == 0.0


def test_override_hides_and_then_restores_the_normal_tracks(qtbot: QtBot) -> None:
    radar = RadarView()
    qtbot.addWidget(radar)
    radar.set_tracks([SatTrackData("ISS", 25544)])
    radar.set_override([SatTrackData("IR 1", 1)], "1 satellite")
    radar.set_tracks([SatTrackData("AO-91", 43017)])
    assert [t.name for t in radar._tracks] == ["IR 1"]
    radar.set_override(None)
    assert [t.name for t in radar._tracks] == ["AO-91"]
