"""Tests for the Inmarsat satellite choice and its radar / detail display."""

from __future__ import annotations

from pytestqt.qtbot import QtBot

from core.geostationary import INMARSAT_SATELLITES, best_satellite, look_angles
from ui.inmarsat_overlay import InmarsatRadarOverlay
from ui.inmarsat_tab import InmarsatTab
from ui.main_window import SatDetailPanel
from ui.radar_view import RadarView

TOKYO = (35.68, 139.69, 40.0)


def test_look_angles_from_the_sub_satellite_point_and_from_tokyo() -> None:
    overhead = look_angles(0.0, 83.5, 0.0, 83.5)
    assert overhead.elevation_deg > 89.9
    assert abs(overhead.range_km - 35786.0) < 1.0
    tokyo = look_angles(*TOKYO, 83.5)
    assert 240 < tokyo.azimuth_deg < 255
    assert 18 < tokyo.elevation_deg < 28


def test_best_satellite_by_region() -> None:
    assert best_satellite(TOKYO)[0].designator == "F1"
    assert best_satellite((51.5, 0.0, 0.0))[0].designator == "AF1"  # London
    assert best_satellite((-23.5, -46.6, 0.0))[0].designator == "3F5"  # Sao Paulo
    assert best_satellite((34.0, -118.2, 0.0))[0].designator == "4F3"  # Los Angeles
    assert best_satellite(None) == (INMARSAT_SATELLITES[0], None)
    assert INMARSAT_SATELLITES[2].label == "Inmarsat I-3 F5 (54°W)"


def test_overlay_draws_and_gives_back(qtbot: QtBot) -> None:
    radar = RadarView()
    qtbot.addWidget(radar)
    overlay = InmarsatRadarOverlay([radar], lambda: TOKYO)
    overlay.start()
    assert [t.name for t in radar._tracks] == ["Inmarsat I-6 F1"]
    assert overlay.detail is not None and overlay.detail[1] == 50319
    overlay.stop()
    assert radar._override_tracks is None and overlay.detail is None


def test_tab_uses_the_station(qtbot: QtBot) -> None:
    tab = InmarsatTab(station=lambda: (51.5, 0.0, 0.0))
    qtbot.addWidget(tab)
    assert tab._update_satellite_label() == "AF1"
    assert "Alphasat" in tab._lbl_satellite.text()


def test_detail_panel_restores_the_selected_satellite(qtbot: QtBot) -> None:
    panel = SatDetailPanel()
    qtbot.addWidget(panel)
    panel.set_satellite(25544, "ISS")
    panel.set_fixed_satellite(("Inmarsat I-6 F1", 50319, 246.0, 21.0, 35786.0, 39000.0))
    panel.set_satellite(43017, "AO-91")  # changing the selection keeps the fixed display
    panel.update_observation(None)
    assert panel._name_label.text() == "Inmarsat I-6 F1"
    assert panel._el_label.text() == "21.00°"
    panel.set_fixed_satellite(None)
    assert panel._name_label.text() == "AO-91"
    assert panel._norad_label.text() == "43017"
    assert panel._el_label.text() == "—"
