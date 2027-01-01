"""Tests for the ACARS log, the aircraft data and the log window."""

from __future__ import annotations

from pathlib import Path

from pytestqt.qtbot import QtBot

from comms.acars_log.aircraft_data import AircraftData, country_of
from comms.acars_log.store import AcarsLog
from ui.aircraft_log_window import AircraftLogWindow, find_photo
from ui.aircraft_silhouette import classify, silhouette

ROW = "840001;JA123A;B788;00;BOEING 787-8;2015;Example Air"


def test_log_groups_by_aircraft_and_ignores_duplicates(tmp_path: Path) -> None:
    log = AcarsLog(tmp_path / "log.db")
    for _ in range(2):
        log.add("inmarsat", "2027-01-01T00:00:00+00:00", "downlink", "JA-123A", "", "H1", "A")
    log.add("iridium", "2027-01-01T00:01:00+00:00", "downlink", "JA123A", "", "_d", "", "840001")
    log.add("inmarsat", "2027-01-01T00:02:00+00:00", "downlink", "", "", "H1", "no aircraft")
    (aircraft,) = log.aircraft()
    assert aircraft.count == 2
    assert aircraft.icao == "840001"
    assert [m.label for m in log.messages(aircraft.reg_key)] == ["H1", "_d"]
    log.clear()
    assert log.aircraft() == []


def test_aircraft_data_lookup(tmp_path: Path) -> None:
    data = AircraftData(tmp_path / "aircraft.db")
    assert data.lookup("840001", "") is None  # not downloaded yet
    assert data.build([ROW, "", "bad line"]) == 1
    by_icao = data.lookup("840001", "")
    by_reg = data.lookup("", "JA-123A")
    assert by_icao is not None and by_icao == by_reg
    assert by_icao.operator == "Example Air"
    assert by_icao.type_code == "B788"


def test_country_and_class() -> None:
    assert country_of("840001") == "Japan"
    assert country_of("899045") == "Taiwan"
    assert country_of("zz") == ""
    assert [classify(c) for c in ("B788", "A388", "AT76", "EC35", "GLF6", "")] == [
        "twin",
        "quad",
        "turboprop",
        "helicopter",
        "business",
        "unknown",
    ]


def test_photo_names_cannot_leave_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "photos"
    folder.mkdir()
    (tmp_path / "secret.jpg").write_bytes(b"x")
    (folder / "JA123A.jpg").write_bytes(b"x")
    assert find_photo(folder, "../secret", "") is None
    assert find_photo(folder, "JA123A", "") == folder / "JA123A.jpg"


def test_window_shows_aircraft(qtbot: QtBot, tmp_path: Path) -> None:
    log = AcarsLog(tmp_path / "log.db")
    log.add("inmarsat", "2027-01-01T00:00:00+00:00", "downlink", "JA123A", "", "H1", "A", "840001")
    data = AircraftData(tmp_path / "aircraft.db")
    data.build([ROW])
    window = AircraftLogWindow(log=log, data=data)
    qtbot.addWidget(window)
    window._list.selectRow(0)
    assert window._fields["operator"].text() == "Example Air"
    assert window._fields["country"].text() == "Japan"
    assert window._messages.rowCount() == 1
    assert not silhouette("quad").isNull()
