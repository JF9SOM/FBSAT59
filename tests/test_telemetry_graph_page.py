"""The Graph page of the Telemetry tab: list, ticking, remembered choice, empty states."""

from __future__ import annotations

import json
import sqlite3

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from pytestqt.qtbot import QtBot

from ui.telemetry_graph_page import TelemetryGraphPage

NORAD = 68795


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.execute(
        "CREATE TABLE telemetry_log (id INTEGER PRIMARY KEY AUTOINCREMENT, received_at TEXT,"
        " norad_cat_id INTEGER, callsign TEXT, raw_hex TEXT, frame_hex TEXT, kind TEXT,"
        " parsed_json TEXT, signal_db REAL)"
    )
    c.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    for i in range(4):
        fields = {
            "battery_voltage": {"value": 7.5 + i * 0.1, "unit": "V"},
            "obc_temp": {"value": 20.0 + i, "unit": "°C"},
            "frame_cnt": {"value": float(i), "unit": ""},
            "constant": {"value": 5.0, "unit": ""},
        }
        c.execute(
            "INSERT INTO telemetry_log (received_at, norad_cat_id, callsign, raw_hex, parsed_json)"
            " VALUES (?, ?, 'X', '00', ?)",
            (f"2026-10-0{i + 1}T00:00:00+00:00", NORAD, json.dumps(fields)),
        )
    c.commit()
    return c


def _names(page: TelemetryGraphPage) -> dict[str, Qt.CheckState]:
    out: dict[str, Qt.CheckState] = {}
    for i in range(page._tree.topLevelItemCount()):
        parent = page._tree.topLevelItem(i)
        assert parent is not None
        for j in range(parent.childCount()):
            child = parent.child(j)
            assert child is not None
            out[str(child.data(0, Qt.ItemDataRole.UserRole))] = child.checkState(0)
    return out


def test_defaults_are_ticked_and_constants_are_not_listed(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    page = TelemetryGraphPage()
    qtbot.addWidget(page)
    assert page.set_satellite(conn, NORAD) is True
    names = _names(page)
    assert set(names) == {"battery_voltage", "obc_temp", "frame_cnt"}
    assert names["battery_voltage"] == Qt.CheckState.Checked
    assert names["obc_temp"] == Qt.CheckState.Checked
    assert names["frame_cnt"] == Qt.CheckState.Unchecked


def test_ticking_a_field_is_remembered(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    page = TelemetryGraphPage()
    qtbot.addWidget(page)
    page.set_satellite(conn, NORAD)
    counters = page._tree.topLevelItem(page._tree.topLevelItemCount() - 1)
    assert counters is not None
    counters.child(0).setCheckState(0, Qt.CheckState.Checked)  # type: ignore[union-attr]
    assert "frame_cnt" in page._checked

    again = TelemetryGraphPage()
    qtbot.addWidget(again)
    again.set_satellite(conn, NORAD)
    assert _names(again)["frame_cnt"] == Qt.CheckState.Checked


def test_satellite_without_numeric_fields(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    page = TelemetryGraphPage()
    qtbot.addWidget(page)
    assert page.set_satellite(conn, 99999) is False
    assert page._tree.topLevelItemCount() == 0
    assert page.set_satellite(None, None) is False


def test_placeholder_survives_repeated_satellite_changes(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    """The "nothing to graph" label is reused: deleting it broke every later satellite change."""
    page = TelemetryGraphPage()
    qtbot.addWidget(page)
    for norad in (1, 2, NORAD, 3, 4, NORAD):
        assert page.set_satellite(conn, norad) is (norad == NORAD)
        # Run the pending deleteLater() calls, as the event loop does between two clicks.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    page.set_satellite(conn, 5)
    assert page._column_layout.indexOf(page._empty) >= 0
