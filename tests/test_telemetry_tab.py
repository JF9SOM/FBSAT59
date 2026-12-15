"""Unit tests for ui/telemetry_tab.py — satellite combo DB lookups.

Verifies both mode combos list exactly the satellites this app's own DB
has actual data for. The AFSK/Direwolf combo lists AX.25-capable
satellites (mode_detection.is_ax25_telemetry_transmitter(), joined against
satellites.is_hidden) — it no longer merges in the static
telemetry_formats/*.json catalog unconditionally (2026-09-05: that let
satellites with no satellites/transmitters DB row at all, e.g. GOLF-TEE
AO-109, appear as selectable-but-broken "ghost" entries). The
gr-satellites combo got the same DB-presence filter the same day (its
400+ satellite YAML bundle has the identical class of ghost entries — see
_norads_with_live_transmitter()). Runs without needing a real Qt display
(conftest.py forces QT_QPA_PLATFORM offscreen) or a direwolf/gr-satellites
installation.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
import types
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionViewItem, QWidget
from pytestqt.qtbot import QtBot

import ui.telemetry_tab as telemetry_tab_mod
from comms.telemetry.satnogs_uploader import (
    load_satnogs_upload_settings,
    save_satnogs_upload_settings,
)
from ui.telemetry_tab import TelemetryTab


class _FakeRadioControl(QWidget):
    """A QWidget (not just QObject) so it satisfies TelemetryTab's
    radio_control: QWidget parameter type."""

    rig_connected = Signal()
    rig_disconnected = Signal()
    rig2_connected = Signal()
    rig2_disconnected = Signal()
    transmitter_changed = Signal(object)

    def current_transmitter(self) -> None:
        return None


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    c.execute(
        "CREATE TABLE satellites (norad_cat_id INTEGER PRIMARY KEY, name TEXT, is_hidden INTEGER)"
    )
    c.execute(
        """CREATE TABLE transmitters (
            uuid TEXT PRIMARY KEY, norad_cat_id INTEGER, description TEXT,
            mode TEXT, baud INTEGER, alive INTEGER
        )"""
    )
    return c


@pytest.fixture
def app() -> QApplication:
    existing = QApplication.instance()
    return existing if isinstance(existing, QApplication) else QApplication([])


def _combo_items(tab: TelemetryTab) -> list[tuple[int, str]]:
    combo = tab._combo_afsk_sat
    return [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())]


def test_combo_empty_without_any_matching_transmitter(
    app: QApplication, conn: sqlite3.Connection
) -> None:
    """With no satellites/transmitters rows at all, the combo is empty.

    It now draws solely from this app's own DB, not the static
    telemetry_formats/*.json catalog — fail-closed, not fail-open, since a
    JSON-only "ghost" entry with nothing behind it (no satellite, no
    transmitter) was worse than an empty dropdown before any SATNOGS sync."""
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        assert _combo_items(tab) == []
    finally:
        tab.close()


def test_combo_excludes_hidden_satellite_with_matching_transmitter(
    app: QApplication, conn: sqlite3.Connection
) -> None:
    """A satellite carrying an AX.25-capable transmitter that has since
    decayed and been auto-hidden must drop out of the combo, even though
    its transmitter still matches is_ax25_telemetry_transmitter()."""
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (68796, 'ARICA-2', 2)"
    )
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES ('u1', 68796, 'Mode U - GMSK4k8 - AX.25', 'GMSK', 4800, 1)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        norads = {norad for norad, _name in _combo_items(tab)}
        assert 68796 not in norads
    finally:
        tab.close()


def test_combo_includes_ax25_satellite_from_db(app: QApplication, conn: sqlite3.Connection) -> None:
    """ARICA-2 (68796) has no telemetry_formats/*.json definition, but is a
    4800 baud GMSK satellite explicitly marked AX.25 in its SATNOGS
    description — surfaces in the combo from the DB alone."""
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (68796, 'ARICA-2', 0)"
    )
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES ('u1', 68796, 'Mode U - GMSK4k8 - AX.25', 'GMSK', 4800, 1)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        items = dict(_combo_items(tab))
        assert items.get(68796) == "ARICA-2  (68796)"
    finally:
        tab.close()


def test_combo_excludes_non_ax25_transmitter(app: QApplication, conn: sqlite3.Connection) -> None:
    """A satellite with a transmitter that doesn't match
    is_ax25_telemetry_transmitter() (e.g. a linear SSB transponder) must
    not be pulled into the combo just because it exists in the DB."""
    conn.execute("INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (99999, 'X', 0)")
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES ('u1', 99999, 'Linear transponder', 'USB', NULL, 1)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        norads = {norad for norad, _name in _combo_items(tab)}
        assert 99999 not in norads
    finally:
        tab.close()


def _gr_combo_items(tab: TelemetryTab) -> list[tuple[int, str]]:
    combo = tab._combo_gr_sat
    return [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())]


def test_gr_combo_excludes_hidden_satellite(app: QApplication, conn: sqlite3.Connection) -> None:
    """gr-satellites' own YAML catalog is independent of our satellites
    table, so a NORAD id it lists (e.g. a decayed CubeSat we've since
    auto-hidden) must still be dropped from the combo — the app's own
    tracking is the authority on whether a satellite is still up there,
    not gr-satellites' static list. Both satellites carry a live
    transmitter here so is_hidden is isolated as the only variable."""
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (47311, 'Maya-2', 2)"
    )
    conn.execute("INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (25544, 'ISS', 0)")
    for norad in (47311, 25544):
        conn.execute(
            "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
            f"VALUES ('u{norad}', {norad}, 'TLM', 'AFSK', 1200, 1)"
        )
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        tab._gr_sat_list = [(47311, "Maya-2"), (25544, "ISS")]
        tab._populate_gr_combo()
        norads = {norad for norad, _name in _gr_combo_items(tab)}
        assert 47311 not in norads
        assert 25544 in norads
    finally:
        tab.close()


def test_gr_combo_excludes_satellite_absent_from_db(
    app: QApplication, conn: sqlite3.Connection
) -> None:
    """A satellite gr-satellites knows about but our own DB has never
    seen (no satellites/transmitters row at all — never synced from
    SATNOGS) must be excluded: picking it would be a silent no-op, since
    _on_telemetry_satellite_requested()'s gr-mode branch finds no
    transmitters and returns before updating anything (2026-09-05 —
    previously this case was deliberately left in, "absence isn't
    evidence it decayed", but that reasoning missed that absence also
    means there's nothing to actually receive)."""
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        tab._gr_sat_list = [(99000, "Some Unsynced Sat")]
        tab._populate_gr_combo()
        norads = {norad for norad, _name in _gr_combo_items(tab)}
        assert 99000 not in norads
    finally:
        tab.close()


def test_gr_combo_excludes_satellite_with_no_alive_transmitter(
    app: QApplication, conn: sqlite3.Connection
) -> None:
    """A satellite with a satellites row but zero alive transmitters (all
    dead/decayed, or never actually registered on SATNOGS) must also be
    excluded — same silent no-op as the fully-absent case above, just
    with the satellite list highlight working while the transponder list
    stays empty."""
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (39090, 'STRAND-1', 0)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        tab._gr_sat_list = [(39090, "STRAND-1")]
        tab._populate_gr_combo()
        norads = {norad for norad, _name in _gr_combo_items(tab)}
        assert 39090 not in norads
    finally:
        tab.close()


def test_gr_combo_includes_satellite_with_live_transmitter(
    app: QApplication, conn: sqlite3.Connection
) -> None:
    """A satellite gr-satellites knows about that also has a live
    transmitter in our own DB must be offered — the normal case."""
    conn.execute("INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (25544, 'ISS', 0)")
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES ('u1', 25544, 'Mode V APRS', 'AFSK', 1200, 1)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        tab._gr_sat_list = [(25544, "ISS")]
        tab._populate_gr_combo()
        norads = {norad for norad, _name in _gr_combo_items(tab)}
        assert 25544 in norads
    finally:
        tab.close()


# ---------------------------------------------------------------------------
# SatNOGS DB upload footer controls
# ---------------------------------------------------------------------------


class _RecordingUploader:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def submit(self, conn, raw, norad, received_at, force=False, on_result=None) -> bool:  # noqa: ANN001
        self.calls.append((conn, raw, norad, received_at))
        return True


def test_satnogs_toggle_persists_to_app_settings(
    app: QApplication, conn: sqlite3.Connection
) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        assert tab._btn_satnogs_toggle.text() == "SatNOGS Upload: OFF"
        tab._btn_satnogs_toggle.setChecked(True)
        assert load_satnogs_upload_settings(conn)["enabled"] is True
        assert tab._btn_satnogs_toggle.text() == "SatNOGS Upload: ON"
        tab._btn_satnogs_toggle.setChecked(False)
        assert load_satnogs_upload_settings(conn)["enabled"] is False
    finally:
        tab.close()


def test_satnogs_toggle_reflects_saved_state_on_open(
    app: QApplication, conn: sqlite3.Connection
) -> None:
    save_satnogs_upload_settings(conn, {"enabled": True, "api_key": "k"})
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        assert tab._btn_satnogs_toggle.isChecked() is True
        assert tab._btn_satnogs_toggle.text() == "SatNOGS Upload: ON"
    finally:
        tab.close()


def test_satnogs_controls_stay_visible_in_gr_satellites_mode(
    app: QApplication, conn: sqlite3.Connection
) -> None:
    """Phase 2 added the gr-satellites --kiss_server raw-frame route (see
    _on_gr_raw_frame()), so the SatNOGS-upload cluster covers both paths now
    and must stay visible when Mode is switched to gr-satellites (Phase 1
    used to hide it here; that behaviour was reverted)."""
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        widgets = (
            tab._btn_satnogs_toggle,
            tab._btn_satnogs_api,
            tab._btn_satnogs_link,
        )
        assert all(not w.isHidden() for w in widgets)  # AFSK mode by default

        tab._combo_mode.setCurrentText("gr-satellites")
        assert all(not w.isHidden() for w in widgets)

        tab._combo_mode.setCurrentText("AX.25")
        assert all(not w.isHidden() for w in widgets)
    finally:
        tab.close()


def test_satnogs_link_disabled_without_any_target(
    app: QApplication, conn: sqlite3.Connection
) -> None:
    """With both mode combos empty and nothing selected in the main list,
    the link has nothing to point at and is disabled."""
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        tab._combo_afsk_sat.clear()
        tab._combo_gr_sat.clear()
        tab._selected_norad = None
        tab._update_satnogs_link_enabled()
        assert tab._btn_satnogs_link.isEnabled() is False
        tab.set_satellite(25544, "ISS")
        assert tab._btn_satnogs_link.isEnabled() is True
    finally:
        tab.close()


def test_satnogs_link_emits_open_request_for_active_satellite(
    app: QApplication, conn: sqlite3.Connection
) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        got: list[tuple[int, str]] = []
        tab.open_satnogs_requested.connect(lambda n, name: got.append((n, name)))
        tab.set_satellite(43803, "JO-97")  # any norad — link only needs a selected satellite
        assert tab._btn_satnogs_link.isEnabled() is True
        tab._btn_satnogs_link.click()
        assert got == [(43803, "JO-97")]
    finally:
        tab.close()


def test_ax25_frame_forwards_raw_to_satnogs_uploader(
    app: QApplication, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    monkeypatch.setattr(
        telemetry_tab_mod,
        "decode_ax25",
        lambda raw: types.SimpleNamespace(src="JY1SAT", payload=b"\x00\x11\x22"),
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        monkeypatch.setattr(tab, "_callsign_to_norad", lambda src: 43803)
        raw = bytes.fromhex("9c86aa8ea662e0a08a82a49886e103f000112233")
        tab._on_ax25_frame(raw)
        assert len(rec.calls) == 1
        c_conn, c_raw, c_norad, _c_ts = rec.calls[0]
        assert c_conn is conn
        assert c_raw == raw  # full AX.25 frame, not just the payload
        assert c_norad == 43803
    finally:
        tab.close()


def test_ax25_frame_with_unknown_callsign_uploads_under_selected_satellite(
    app: QApplication, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A callsign the app cannot map to a NORAD must not stop the upload."""
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    monkeypatch.setattr(
        telemetry_tab_mod,
        "decode_ax25",
        lambda raw: types.SimpleNamespace(src="ZZ9ZZZ", payload=b"\x00\x11\x22"),
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        monkeypatch.setattr(tab, "_callsign_to_norad", lambda src: None)
        monkeypatch.setattr(tab, "_active_norad", lambda: 99999)
        raw = bytes.fromhex("9c86aa8ea662e0a08a82a49886e103f000112233")
        tab._on_ax25_frame(raw)
        assert len(rec.calls) == 1
        assert rec.calls[0][1] == raw and rec.calls[0][2] == 99999
    finally:
        tab.close()


def _replay_ax25(
    tab: TelemetryTab, monkeypatch: pytest.MonkeyPatch, raw: bytes, when: object
) -> None:
    monkeypatch.setattr(tab, "_frame_time", lambda: (when, True))
    tab._on_ax25_frame(raw)


def _replaying(tab: TelemetryTab) -> None:
    """Make the tab look as if it were decoding a played-back IQ recording."""
    device = types.SimpleNamespace(
        start_time_utc=datetime.datetime(2026, 10, 14, tzinfo=datetime.UTC), position_s=0.0
    )
    tab._sdr_pipeline = types.SimpleNamespace(_device=device)


def test_live_ax25_frames_with_equal_content_are_not_merged(
    app: QApplication, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    monkeypatch.setattr(
        telemetry_tab_mod,
        "decode_ax25",
        lambda raw: types.SimpleNamespace(src="JY1SAT", payload=b"\x00"),
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        monkeypatch.setattr(tab, "_callsign_to_norad", lambda src: 43803)
        raw = bytes.fromhex("9c86aa8ea662e0a08a82a49886e103f000")
        tab._on_ax25_frame(raw)
        tab._on_ax25_frame(raw)  # live: a genuine second reception
        assert conn.execute("SELECT COUNT(*) FROM telemetry_log").fetchone()[0] == 2
    finally:
        tab.close()


def test_replayed_ax25_frame_is_logged_and_uploaded_once(
    app: QApplication, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decoding the same recording again must not add copies nor upload them again."""
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    monkeypatch.setattr(
        telemetry_tab_mod,
        "decode_ax25",
        lambda raw: types.SimpleNamespace(src="JY1SAT", payload=b"\x00\x11\x22"),
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        monkeypatch.setattr(tab, "_callsign_to_norad", lambda src: 43803)
        _replaying(tab)
        raw = bytes.fromhex("9c86aa8ea662e0a08a82a49886e103f000112233")
        t0 = datetime.datetime(2026, 10, 14, 12, 37, 38, tzinfo=datetime.UTC)
        _replay_ax25(tab, monkeypatch, raw, t0)
        # the first send is accepted
        conn.execute("UPDATE telemetry_log SET satnogs_uploaded_at = 'x'")
        # same recording decoded again: time differs by a fraction of a second
        _replay_ax25(tab, monkeypatch, raw, t0 + datetime.timedelta(seconds=0.6))
        assert conn.execute("SELECT COUNT(*) FROM telemetry_log").fetchone()[0] == 1
        assert len(rec.calls) == 1
        # the same bytes much later are a genuinely new reception
        _replay_ax25(tab, monkeypatch, raw, t0 + datetime.timedelta(seconds=60))
        assert conn.execute("SELECT COUNT(*) FROM telemetry_log").fetchone()[0] == 2
        assert len(rec.calls) == 2
    finally:
        tab.close()


def test_replayed_gr_row_is_logged_once(
    app: QApplication, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        _replaying(tab)
        t0 = datetime.datetime(2026, 10, 14, 12, 37, 38, tzinfo=datetime.UTC)
        first = telemetry_tab_mod._Ax25Row(raw=b"", when=t0, reliable=True, norad=25544)
        again = telemetry_tab_mod._Ax25Row(
            raw=b"", when=t0 + datetime.timedelta(seconds=1.2), reliable=True, norad=25544
        )
        a = tab._persist_gr_row("ISS", "ISS", "aa bb", first, "full text")
        b = tab._persist_gr_row("ISS", "ISS", "aa bb", again, "full text")
        assert a == b
        assert conn.execute("SELECT COUNT(*) FROM telemetry_log").fetchone()[0] == 1
    finally:
        tab.close()


def test_gr_raw_frame_forwards_to_satnogs_uploader_with_started_norad(
    app: QApplication, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_on_gr_raw_frame() (Phase 2, --kiss_server route) must attribute the
    frame to the subprocess's started_norad — gr_satellites targets exactly
    one satellite per run, so there is no per-frame NORAD to resolve."""
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        monkeypatch.setattr(type(tab._gr_backend), "started_norad", property(lambda self: 25544))
        raw = b"\x9c\x86\xaa\x8e\xa6\x62\xe0\xa0\x8a\x82\xa4\x98\x86\xe1\x03\xf0\x00\x11\x22\x33"
        tab._on_gr_raw_frame(raw)
        assert rec.calls == []  # held until its text shows it is not noise
        tab._gr_frames[0] = (0.0, tab._gr_frames[0][1])  # its wait is over
        tab._gr_prune()
        assert len(rec.calls) == 1
        c_conn, c_raw, c_norad, _c_ts = rec.calls[0]
        assert c_conn is conn
        assert c_raw == raw
        assert c_norad == 25544
    finally:
        tab.close()


def test_gr_raw_frame_noop_without_started_norad(
    app: QApplication, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before Start (or if the subprocess never actually launched),
    started_norad is None — must not call the uploader at all."""
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    tab = TelemetryTab(conn, _FakeRadioControl())
    try:
        assert tab._gr_backend.started_norad is None
        tab._on_gr_raw_frame(b"\x00\x11")
        assert rec.calls == []
    finally:
        tab.close()


def test_gr_combo_lists_provisional_catalog_entry_under_real_id(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    """gr-satellites still files Foresail-1p under provisional 98467 while
    the DB tracks it as 66778. It must be offered under 66778 (so the combo,
    satellite list and Radio Control agree) and remember 98467 as the id to
    launch gr_satellites with."""
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (66778, 'Foresail-1p', 0)"
    )
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES ('u1', 66778, 'MODE U - GMSK 9k6 TLM Skylink', 'GMSK', 9600, 1)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._gr_sat_list = [(98467, "FORESAIL-1P")]
    tab._populate_gr_combo()
    assert _gr_combo_items(tab) == [(66778, "FORESAIL-1P  (66778)")]
    assert tab._gr_catalog_ids == {66778: 98467}


def test_gr_combo_does_not_remap_real_id_entry_with_shared_name(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    """Only provisional catalog ids are matched by name: an unrelated
    spacecraft that merely shares a name must not be wired to this catalog
    entry."""
    conn.execute("INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (39197, 'IRIS', 0)")
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES ('u1', 39197, 'TLM', 'FM', 0, 1)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._gr_sat_list = [(57315, "IRIS")]
    tab._populate_gr_combo()
    assert _gr_combo_items(tab) == []
    assert tab._gr_catalog_ids == {}


def test_gr_combo_provisional_match_skips_hidden_satellite(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (66778, 'Foresail-1p', 2)"
    )
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES ('u1', 66778, 'TLM', 'GMSK', 9600, 1)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._gr_sat_list = [(98467, "FORESAIL-1P")]
    tab._populate_gr_combo()
    assert _gr_combo_items(tab) == []


def test_start_gr_satellites_launches_with_catalog_id(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    """Selecting the remapped entry must start gr_satellites with the catalog
    id (98467) while frames stay attributed to the real id (66778)."""
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (66778, 'Foresail-1p', 0)"
    )
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES ('u1', 66778, 'TLM', 'GMSK', 9600, 1)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._gr_sat_list = [(98467, "FORESAIL-1P")]
    tab._populate_gr_combo()
    tab._sdr_pipeline = types.SimpleNamespace(_device=types.SimpleNamespace(sample_rate=250000))
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def fake_start(*args: object, **kwargs: object) -> tuple[bool, str]:
        calls.append((args, kwargs))
        return True, ""

    tab._gr_backend.start = fake_start  # type: ignore[method-assign]
    tab._start_gr_satellites()
    assert len(calls) == 1
    assert calls[0][0][0] == 66778
    assert calls[0][1] == {"catalog_norad": 98467}


def test_gr_combo_provisional_match_survives_hidden_old_provisional_row(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    """After a provisional->real migration the DB keeps the old provisional
    row hidden (is_hidden=2) with no live transmitters. That must not hide the
    live row under the real id (HCT-SAT2: catalog 98470, DB 98470 hidden +
    66671 live)."""
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (98470, 'HCT-SAT2', 2)"
    )
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (66671, 'HCT-SAT2', 0)"
    )
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES ('u1', 66671, 'TLM', 'GMSK', 9600, 1)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._gr_sat_list = [(98470, "HCT-SAT2")]
    tab._populate_gr_combo()
    assert _gr_combo_items(tab) == [(66671, "HCT-SAT2  (66671)")]
    assert tab._gr_catalog_ids == {66671: 98470}


# ---------------------------------------------------------------------------
# Received Frames table: rejected (dim) rows must stay readable
# ---------------------------------------------------------------------------


def _luminance(c: QColor) -> float:
    def lin(v: int) -> float:
        x = v / 255
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(c.red()) + 0.7152 * lin(c.green()) + 0.0722 * lin(c.blue())


def _contrast(a: QColor, b: QColor) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _option(tab: TelemetryTab, row: int, *, selected: bool, text: str, base: str) -> Any:
    """The style option the table delegate paints *row* with, on a given theme."""
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Text, QColor(text))
    palette.setColor(QPalette.ColorRole.Base, QColor(base))
    option = QStyleOptionViewItem()
    option.palette = palette
    if selected:
        option.state |= QStyle.StateFlag.State_Selected
    tab._table.itemDelegate().initStyleOption(option, tab._table.model().index(row, 3))
    return option


def test_dim_row_uses_no_fixed_foreground_colour(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    """A hard-coded grey foreground is what made rejected rows unreadable."""
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._append_row(callsign="", sat_name="X", data="[?] ...", norad=None, dim=True)
    item = tab._table.item(0, 3)
    assert item.data(Qt.ItemDataRole.ForegroundRole) is None
    assert item.data(Qt.ItemDataRole.UserRole + 1) is True


@pytest.mark.parametrize(
    ("text", "base"),
    [
        ("#dddddd", "#1e1e1e"),
        ("#dddddd", "#2b2b2b"),
        ("#111111", "#ffffff"),
        ("#222222", "#ececec"),
    ],
)
def test_dim_row_stays_readable_on_dark_and_light_themes(
    qtbot: QtBot, conn: sqlite3.Connection, text: str, base: str
) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._append_row(callsign="", sat_name="X", data="[?] ...", norad=None, dim=True)
    opt = _option(tab, 0, selected=False, text=text, base=base)
    muted = opt.palette.color(QPalette.ColorRole.Text)
    assert muted != QColor(text)  # actually muted
    assert _contrast(muted, QColor(base)) >= 3.0
    assert opt.font.italic()


def test_dim_row_keeps_theme_selection_colours_when_selected(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    """Selected: the theme's own highlight text colour is used (grey on the grey
    selection highlight was the reported problem) -- only italics mark it muted."""
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._append_row(callsign="", sat_name="X", data="[?] ...", norad=None, dim=True)
    tab._append_row(callsign="J", sat_name="X", data="[TLM] ...", norad=1)
    dim_sel = _option(tab, 0, selected=True, text="#dddddd", base="#1e1e1e")
    normal_sel = _option(tab, 1, selected=True, text="#dddddd", base="#1e1e1e")
    assert dim_sel.palette.color(QPalette.ColorRole.Text) == normal_sel.palette.color(
        QPalette.ColorRole.Text
    )
    assert dim_sel.font.italic() and not normal_sel.font.italic()


def test_normal_row_is_not_restyled(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._append_row(callsign="J", sat_name="X", data="[TLM] ...", norad=1)
    opt = _option(tab, 0, selected=False, text="#dddddd", base="#1e1e1e")
    assert opt.palette.color(QPalette.ColorRole.Text) == QColor("#dddddd")
    assert not opt.font.italic()


# ---------------------------------------------------------------------------
# Received Frames "Data" column shows the frame as hex
# ---------------------------------------------------------------------------


def test_ax25_frame_data_column_is_the_full_frame_in_hex(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: _RecordingUploader())
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    # an OrigamiSat-2 frame as decoded from a real recording: JS1YRU>JS1YNU, UI, PID F0
    raw = bytes.fromhex("94a662b29caa6094a662b2a4aae103f022fe646a6a3a8fc6")
    tab._on_ax25_frame(raw)
    assert tab._table.rowCount() == 1
    item = tab._table.item(0, 3)
    assert item.text() == "94 A6 62 B2 9C AA 60 94 A6 62 B2 A4 AA E1 03 F0 22 FE 64 6A 6A 3A 8F C6"
    assert item.toolTip() == item.text()  # a long frame is elided in the cell


def test_format_frame_hex() -> None:
    assert telemetry_tab_mod.format_frame_hex(b"") == ""
    assert telemetry_tab_mod.format_frame_hex(bytes([0, 15, 255])) == "00 0F FF"


def test_non_ax25_frame_is_shown_as_hex_logged_and_uploaded(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ARICA-2 style: HDLC/CRC like AX.25, but no AX.25 address field."""
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (68796, 'ARICA-2', 0)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._selected_norad = 68796
    raw = bytes([0x76, 0x20, 0x00, 0xE4, 0xE6, 0x93]) + bytes(range(94))
    tab._on_ax25_frame(raw)
    assert tab._table.rowCount() == 1
    assert tab._table.item(0, 2).text() == "ARICA-2"
    assert tab._table.item(0, 3).text().startswith("76 20 00 E4 E6 93 00 01 02")
    assert tab._table.item(0, 0).data(Qt.ItemDataRole.UserRole) is not None  # logged
    logged = conn.execute("SELECT norad_cat_id, raw_hex FROM telemetry_log").fetchall()
    assert [(r["norad_cat_id"], r["raw_hex"]) for r in logged] == [(68796, raw.hex())]
    assert len(rec.calls) == 1  # uploaded like an AX.25 frame
    assert rec.calls[0][1] == raw and rec.calls[0][2] == 68796


def test_non_ax25_frame_uses_combo_satellite_not_main_list_selection(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recording decode must not file the frame under the main-list selection."""
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (68795, 'OrigamiSat-2', 0)"
    )
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (57172, 'UmKA-1', 0)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._combo_afsk_sat.addItem("OrigamiSat-2", 68795)
    tab._combo_afsk_sat.setCurrentIndex(tab._combo_afsk_sat.count() - 1)
    tab._selected_norad = 57172  # the main list shows another satellite
    raw = bytes([0x65, 0x96, 0xCD, 0x55]) + bytes(range(60))
    tab._on_ax25_frame(raw)
    assert tab._table.item(0, 2).text() == "OrigamiSat-2"
    logged = conn.execute("SELECT norad_cat_id FROM telemetry_log").fetchall()
    assert [r["norad_cat_id"] for r in logged] == [68795]
    assert rec.calls[0][2] == 68795


@pytest.mark.parametrize("mode", ["AX.25", "gr-satellites"])
def test_start_with_nothing_connected_says_so_and_stays_pressable(
    qtbot: QtBot, conn: sqlite3.Connection, mode: str
) -> None:
    """Start with no SDR/rig shows why it did not start and can be pressed again."""
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._combo_mode.setCurrentText(mode)
    tab._combo_gr_sat.addItem("Test sat", 66778)
    tab._combo_gr_sat.setCurrentIndex(tab._combo_gr_sat.count() - 1)
    tab._on_start()
    assert "No SDR or rig connected" in tab._lbl_status.text()
    assert tab._btn_start.isEnabled()
    assert not tab._btn_stop.isEnabled()


class _FakeSdrRig:
    is_sdr = True
    is_connected = False
    _pipeline: object | None = None


class _AutoConnectRadioControl(_FakeRadioControl):
    """Connects its SDR a moment after Start asks for it (as the real one does)."""

    def __init__(self) -> None:
        super().__init__()
        self._rig1 = _FakeSdrRig()
        self._rig2 = None
        self.connect_calls = 0

    def _on_connect_rig1(self) -> None:
        from PySide6.QtCore import QTimer

        self.connect_calls += 1

        def _done() -> None:
            self._rig1.is_connected = True
            self._rig1._pipeline = object()
            self.rig_connected.emit()

        QTimer.singleShot(0, _done)


def test_start_connects_the_sdr_and_then_starts_decoding_by_itself(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    """One press of Start is enough: it connects the SDR, then begins decoding."""
    rc = _AutoConnectRadioControl()
    tab = TelemetryTab(conn, rc)
    qtbot.addWidget(tab)
    started: list[object] = []

    def fake_start(owner: str, pipeline: object, **kwargs: object) -> tuple[bool, str]:
        started.append(pipeline)
        return True, ""

    tab._engine.start_sdr_direwolf = fake_start  # type: ignore[method-assign]
    tab._engine.stop = lambda *_a, **_k: None  # type: ignore[method-assign]
    tab._on_start()
    assert started == []  # still connecting
    assert tab._btn_start.isEnabled()
    qtbot.waitUntil(lambda: len(started) == 1, timeout=2000)
    assert rc.connect_calls == 1
    assert tab._afsk_source == "sdr_direwolf"
    assert not tab._btn_start.isEnabled()
    assert tab._btn_stop.isEnabled()


def test_stop_cancels_a_start_that_is_waiting_for_the_sdr(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    rc = _AutoConnectRadioControl()
    tab = TelemetryTab(conn, rc)
    qtbot.addWidget(tab)
    started: list[object] = []
    tab._engine.start_sdr_direwolf = lambda *a, **k: (started.append(1), (True, ""))[1]  # type: ignore[method-assign]
    tab._engine.stop = lambda *_a, **_k: None  # type: ignore[method-assign]
    tab._on_start()
    tab._on_stop()
    qtbot.wait(200)  # the SDR finishes connecting after the cancel
    assert started == []
    assert tab._afsk_source is None


def test_running_decoder_follows_the_sdr_to_a_new_pipeline(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    """Playing a recording replaces the SDR pipeline; decoding must move onto it."""
    rc = _AutoConnectRadioControl()
    tab = TelemetryTab(conn, rc)
    qtbot.addWidget(tab)
    started: list[object] = []

    def fake_start(owner: str, pipeline: object, **kwargs: object) -> tuple[bool, str]:
        started.append(pipeline)
        return True, ""

    tab._engine.start_sdr_direwolf = fake_start  # type: ignore[method-assign]
    tab._engine.stop = lambda *_a, **_k: None  # type: ignore[method-assign]
    tab._on_start()
    qtbot.waitUntil(lambda: len(started) == 1, timeout=2000)

    replay_pipeline = object()  # what playing a recording puts in the slot
    rc._rig1._pipeline = replay_pipeline
    rc.rig_connected.emit()
    assert started[-1] is replay_pipeline and len(started) == 2
    assert tab._afsk_source == "sdr_direwolf"
    assert tab._btn_stop.isEnabled()


# Manual "Send selected" of AX.25 frames to the SatNOGS DB
# ---------------------------------------------------------------------------


def _configure_upload(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES ('satnogs_upload_settings', ?)",
        ('{"enabled": false, "api_key": "k"}',),
    )
    conn.execute("INSERT INTO app_settings (key, value) VALUES ('callsign', 'JF9SOM')")
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES ('observer_location', ?)",
        ('{"latitude_deg": 35.0, "longitude_deg": 139.0}',),
    )
    conn.commit()


def test_callsign_maps_to_satellite_by_alt_names(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE satellites ADD COLUMN alt_names TEXT")
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden, alt_names)"
        " VALUES (77777, 'TESTSAT-1', 0, '[\"XY1ZZ\"]')"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    assert tab._callsign_to_norad("XY1ZZ") == 77777
    assert tab._callsign_to_norad("XY1ZZ-1") == 77777
    assert tab._callsign_to_norad("XY1ZY") is None
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden, alt_names)"
        " VALUES (99999, 'OTHER', 0, '[\"XY1ZZ\"]')"
    )
    assert tab._callsign_to_norad("XY1ZZ") is None  # ambiguous


def test_send_selected_sends_ax25_frame_under_selected_satellite(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_upload(conn)

    class _Uploader(_RecordingUploader):
        def submit(self, conn, raw, norad, received_at, force=False, on_result=None) -> bool:  # noqa: ANN001
            # like the real one: nothing is queued without a NORAD id or the switch
            if norad is None or not (force or load_satnogs_upload_settings(conn)["enabled"]):
                return False
            return super().submit(conn, raw, norad, received_at, force, on_result)

    rec = _Uploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    monkeypatch.setattr(
        telemetry_tab_mod.QMessageBox,
        "question",
        lambda *a, **k: telemetry_tab_mod.QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(
        telemetry_tab_mod,
        "decode_ax25",
        lambda raw: types.SimpleNamespace(src="HS0K", payload=b"\x00\x11"),
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._selected_norad = 67683
    raw = bytes.fromhex("9c86aa8ea662e0a08a82a49886e103f000112233")
    tab._on_ax25_frame(raw)  # callsign unknown, upload switch off: nothing sent
    assert rec.calls == []
    tab._table.selectRow(0)
    tab._on_send_selected()
    assert len(rec.calls) == 1
    _c, c_raw, c_norad, _ts = rec.calls[0]
    assert c_raw == raw
    assert c_norad == 67683


def test_send_selected_without_selection_asks_for_one(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._on_send_selected()
    assert rec.calls == []
    assert "Select received AX.25 frames" in tab._lbl_status.text()


def test_send_selected_button_is_visible_at_startup_in_ax25_mode(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab.show()
    assert tab._btn_satnogs_send.isVisible()


def test_knacksat2_beacon_fills_the_decoded_fields_tab(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_telemetry_knacksat2 import BEACON  # noqa: PLC0415

    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: _RecordingUploader())
    monkeypatch.setattr(
        telemetry_tab_mod,
        "decode_ax25",
        lambda raw: types.SimpleNamespace(src="HS0K", payload=BEACON),
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab.set_satellite(67683, "KNACKSAT-2")
    tab._on_ax25_frame(b"\x00" * 20)
    table = tab._decode_tables["beacon"]
    row = tab._decode_field_rows["beacon"]["batt_vout"]
    assert table.item(row, 1).text().startswith("8.23")


# Load saved frames
# ---------------------------------------------------------------------------


def _log(
    conn: sqlite3.Connection,
    when: str,
    norad: int | None,
    callsign: str,
    raw_hex: str,
    frame_hex: str | None = None,
    kind: str | None = None,
    uploaded: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO telemetry_log (received_at, norad_cat_id, callsign, raw_hex, frame_hex,"
        " kind, satnogs_uploaded_at, time_reliable) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
        (when, norad, callsign, raw_hex, frame_hex, kind, uploaded),
    )
    conn.commit()


def test_ax25_frame_is_logged_with_the_whole_frame(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: _RecordingUploader())
    monkeypatch.setattr(
        telemetry_tab_mod,
        "decode_ax25",
        lambda raw: types.SimpleNamespace(src="HS0K", payload=b"\x00\x11"),
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    raw = bytes.fromhex("9c86aa8ea662e0a08a82a49886e103f00011")
    tab._on_ax25_frame(raw)
    row = conn.execute("SELECT frame_hex, kind, raw_hex FROM telemetry_log").fetchone()
    assert (row[0], row[1], row[2]) == (raw.hex(), "ax25", "0011")
    # the shown row remembers its log row, so Load saved will not add it again
    assert tab._load_saved_frames(67683) == 0


def test_load_saved_shows_frames_again_without_duplicates(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_telemetry_knacksat2 import BEACON  # noqa: PLC0415

    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: _RecordingUploader())
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab.set_satellite(67683, "KNACKSAT-2")
    whole = bytes.fromhex("9c86aa8ea662e0") + BEACON
    # logged before the callsign was known (norad NULL), payload only
    _log(conn, "2026-10-01T07:22:28+00:00", None, "HS0K", BEACON.hex())
    # logged with the whole frame, already sent to SatNOGS
    _log(
        conn,
        "2026-10-01T07:24:00+00:00",
        67683,
        "HS0K",
        BEACON.hex(),
        whole.hex(),
        "ax25",
        "2026-10-01T09:00:00+00:00",
    )
    _log(conn, "2026-10-01T07:25:00+00:00", 68795, "JS1YRU", "0011")  # another satellite
    _log(conn, "2026-10-01T07:26:00+00:00", 67683, "HS0K", "AB CD EF", None, "cw")  # CW: skipped
    assert tab._load_saved_frames(67683) == 2
    assert tab._table.rowCount() == 2
    old = tab._table.item(0, 0).data(telemetry_tab_mod._AX25_ROLE)
    new = tab._table.item(1, 0).data(telemetry_tab_mod._AX25_ROLE)
    assert (old.raw, old.sent) == (b"", False)  # payload only: cannot be sent
    assert (new.raw, new.sent) == (whole, True)
    assert tab._table.item(1, 3).text().startswith("9C 86 AA")
    row = tab._decode_field_rows["beacon"]["batt_vout"]
    assert tab._decode_tables["beacon"].item(row, 1).text().startswith("8.23")
    assert tab._load_saved_frames(67683) == 0  # nothing twice


def test_accepted_manual_send_is_recorded_in_the_log(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    _log(conn, "2026-10-01T07:24:00+00:00", 67683, "HS0K", "0011", "aabb", "ax25")
    row = telemetry_tab_mod._Ax25Row(
        raw=b"\xaa\xbb", when=datetime.datetime.now(datetime.UTC), reliable=True,
        norad=67683, log_id=1,
    )  # fmt: skip
    tab._on_ax25_send_result(row, True, 201, "")
    assert row.sent
    assert conn.execute("SELECT satnogs_uploaded_at FROM telemetry_log").fetchone()[0]


def test_old_cw_rows_are_not_loaded_as_ax25_frames(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    # an OrigamiSat-2 CW frame logged before the `kind` column existed
    cw_hex = "817E7BA4811C0581817A0000000000808152006ABE06064B42483E00"
    conn.execute(
        "INSERT INTO telemetry_log (received_at, norad_cat_id, callsign, raw_hex, parsed_json)"
        " VALUES ('2026-09-25T10:00:00+00:00', 68795, 'JS1YRU', ?, ?)",
        (cw_hex, '{"uvc_enabled": {"value": 1.0, "unit": "Enabled"}}'),
    )
    conn.commit()
    assert tab._saved_kind(68795, None, "JS1YRU", '{"uvc_enabled": {}}') == "cw"
    assert tab._saved_kind(68795, None, "JS1YRU", '{"packet_length": {}}') == "ax25"
    assert tab._saved_kind(68795, None, "JS1YRU", None) == "ax25"
    assert tab._load_saved_frames(68795) == 0


def test_load_saved_scrolls_once_not_per_frame(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """scrollToBottom() per row made loading hundreds of saved frames freeze the window."""
    from tests.test_telemetry_knacksat2 import BEACON  # noqa: PLC0415

    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: _RecordingUploader())
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab.set_satellite(67683, "KNACKSAT-2")
    for second in range(5):
        _log(conn, f"2026-10-01T07:22:{second:02d}+00:00", 67683, "HS0K", BEACON.hex())
    scrolls: list[str] = []
    monkeypatch.setattr(tab._table, "scrollToBottom", lambda: scrolls.append("raw"))
    monkeypatch.setattr(tab._ascii_table, "scrollToBottom", lambda: scrolls.append("ascii"))

    tab._on_load_saved()

    assert tab._table.rowCount() == 5
    assert scrolls == ["raw", "ascii"]
    assert tab._autoscroll  # live frames scroll again


def test_load_saved_cw_frames_in_cw_mode(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    from comms.telemetry.cw_frames import fields_from_saved, load_cw_frames  # noqa: PLC0415

    frames = load_cw_frames(68796)
    assert frames is not None
    key, frame_def = next(iter(frames.items()))
    names = [str(f["name"]) for f in frame_def["fields"] if not f.get("hidden")]
    saved = {n: {"value": 1.0, "unit": ""} for n in names}
    rebuilt = fields_from_saved(68796, saved)
    assert rebuilt is not None and rebuilt[0] == key
    assert [f.name for f in rebuilt[2]] == names
    assert fields_from_saved(68796, {"nope": {"value": 1, "unit": ""}}) is None

    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab.set_satellite(68796, "ARICA-2")
    import json  # noqa: PLC0415

    conn.execute(
        "INSERT INTO telemetry_log (received_at, norad_cat_id, callsign, raw_hex, parsed_json,"
        " kind) VALUES ('2026-09-21T06:51:23+00:00', 68796, 'JS1YSD', 'AABBCC', ?, 'cw')",
        (json.dumps(saved),),
    )
    conn.commit()
    assert tab._load_saved_frames(68796) == 0  # AX.25 mode does not show CW rows
    assert tab._load_saved_frames(68796, cw=True) == 1
    assert tab._table.item(0, 3).text() == f"[{key}] AABBCC"
    assert tab._load_saved_frames(68796, cw=True) == 0  # not twice
    first = tab._decode_field_rows[key][names[0]]
    assert tab._decode_tables[key].item(first, 1).text() != "—"


def test_table_is_cleared_when_another_satellite_is_selected(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab.set_satellite(67683, "KNACKSAT-2")
    tab._append_row(callsign="HS0K", sat_name="KNACKSAT-2", data="00 01", norad=67683)
    tab._append_row(callsign="HS0K", sat_name="KNACKSAT-2", data="00 02", norad=67683)
    assert tab._table.rowCount() == 2

    tab.set_satellite(67683, "KNACKSAT-2")  # same satellite again: kept
    assert tab._table.rowCount() == 2
    tab.set_satellite(None, "")  # nothing selected: kept
    assert tab._table.rowCount() == 2

    tab.set_satellite(68795, "OrigamiSat-2")  # another satellite: starts afresh
    assert tab._table.rowCount() == 0
    assert "0" in tab._lbl_count.text()


def test_first_selection_keeps_frames_already_received(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._append_row(callsign="HS0K", sat_name="KNACKSAT-2", data="00 01", norad=67683)
    tab.set_satellite(67683, "KNACKSAT-2")  # nothing was chosen before: nothing to discard
    assert tab._table.rowCount() == 1


def test_table_is_cleared_when_the_mode_changes(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._append_row(callsign="JS1YSD", sat_name="ARICA-2", data="00 01", norad=68796)
    assert tab._table.rowCount() == 1
    cw = tab._combo_mode.findText(telemetry_tab_mod._MODE_CW)
    tab._combo_mode.setCurrentIndex(cw)  # AX.25 -> CW TLM
    assert tab._table.rowCount() == 0
    tab._append_row(callsign="JS1YSD", sat_name="ARICA-2", data="[HK1] AA", norad=68796)
    tab._combo_mode.setCurrentIndex(tab._combo_mode.findText(telemetry_tab_mod._MODE_AFSK))
    assert tab._table.rowCount() == 0


# gr-satellites: "Send selected" pairs a table row with its frame
# ---------------------------------------------------------------------------

_GR_TEXT = "-> Packet from JY1SAT\n  Container:\n    battery = 7.5"
_GR_FRAME_1 = bytes.fromhex("9c86aa8ea662e0a08a82a49886e103f00011")
_GR_FRAME_2 = bytes.fromhex("9c86aa8ea662e0a08a82a49886e103f00022")


class _SendableUploader(_RecordingUploader):
    def submit(self, conn, raw, norad, received_at, force=False, on_result=None) -> bool:  # noqa: ANN001
        if norad is None or not (force or load_satnogs_upload_settings(conn)["enabled"]):
            return False
        return super().submit(conn, raw, norad, received_at, force, on_result)


def _gr_tab(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> tuple[TelemetryTab, _SendableUploader]:
    _configure_upload(conn)
    rec = _SendableUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    monkeypatch.setattr(
        telemetry_tab_mod.QMessageBox,
        "question",
        lambda *a, **k: telemetry_tab_mod.QMessageBox.StandardButton.Yes,
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    monkeypatch.setattr(type(tab._gr_backend), "started_norad", property(lambda self: 25544))
    return tab, rec


def _row_data(tab: TelemetryTab, row: int) -> telemetry_tab_mod._Ax25Row:
    return tab._table.item(row, 0).data(telemetry_tab_mod._AX25_ROLE)


def test_gr_send_button_is_visible_in_gr_mode(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab.show()
    tab._combo_mode.setCurrentIndex(tab._combo_mode.findText(telemetry_tab_mod._MODE_GR))
    assert tab._btn_satnogs_send.isVisible()


def test_gr_row_follows_decoded_satellite_not_main_list(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row's NORAD is the decoded satellite's, whatever the main list shows."""
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)  # started_norad == 25544
    tab._selected_norad = 57172
    tab._on_gr_telemetry(_GR_TEXT)
    assert _row_data(tab, 0).norad == 25544
    seen: list[int | None] = []
    monkeypatch.setattr(tab, "_decode_gr_text", lambda text, norad=None: seen.append(norad) or None)
    tab._show_row_in_decode_tab(0)
    assert seen == [25544]


def test_gr_row_then_frame_are_paired_and_sendable(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry(_GR_TEXT)
    assert _row_data(tab, 0).raw == b""
    tab._on_gr_raw_frame(_GR_FRAME_1)  # the upload switch is off: only paired
    assert _row_data(tab, 0).raw == _GR_FRAME_1
    assert rec.calls == []
    tab._table.selectRow(0)
    tab._on_send_selected()
    assert [c[1] for c in rec.calls] == [_GR_FRAME_1]
    assert rec.calls[0][2] == 25544


def test_gr_frame_then_row_are_paired_in_order(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_raw_frame(_GR_FRAME_1)
    tab._on_gr_raw_frame(_GR_FRAME_2)
    tab._on_gr_telemetry(_GR_TEXT)
    tab._on_gr_telemetry(_GR_TEXT)
    assert [_row_data(tab, r).raw for r in range(2)] == [_GR_FRAME_1, _GR_FRAME_2]


def test_gr_row_without_a_frame_is_not_sent(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry(_GR_TEXT)
    tab._table.selectRow(0)
    tab._on_send_selected()
    assert rec.calls == []
    assert "without a SatNOGS format" in tab._lbl_status.text()


def test_gr_waiting_row_and_frame_expire(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry(_GR_TEXT)
    tab._gr_rows[0] = (tab._gr_rows[0][0] - 60.0, tab._gr_rows[0][1])  # waited a minute
    tab._on_gr_raw_frame(_GR_FRAME_1)
    assert _row_data(tab, 0).raw == b""  # too late: not this row's frame
    assert len(tab._gr_frames) == 1


def test_gr_clear_forgets_waiting_partners(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry(_GR_TEXT)
    tab._on_clear()
    tab._on_gr_raw_frame(_GR_FRAME_1)
    assert len(tab._gr_frames) == 1 and not tab._gr_rows


# gr-satellites: logged and reloaded by "Load saved"
# ---------------------------------------------------------------------------


def _log_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, kind, callsign, norad_cat_id, frame_hex, raw_hex, parsed_json,"
        " satnogs_uploaded_at FROM telemetry_log ORDER BY id"
    ).fetchall()


def test_gr_row_is_logged_and_gets_its_frame_when_paired(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry(_GR_TEXT)
    (row,) = _log_rows(conn)
    assert (row["kind"], row["callsign"], row["norad_cat_id"]) == ("gr", "JY1SAT", 25544)
    assert row["frame_hex"] is None  # no frame yet
    assert "battery = 7.5" in row["parsed_json"]
    tab._on_gr_raw_frame(_GR_FRAME_1)
    (row,) = _log_rows(conn)
    assert row["frame_hex"] == _GR_FRAME_1.hex()


def test_gr_frame_before_its_row_is_logged_with_the_row(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_raw_frame(_GR_FRAME_1)
    tab._on_gr_telemetry(_GR_TEXT)
    (row,) = _log_rows(conn)
    assert row["frame_hex"] == _GR_FRAME_1.hex()


def test_gr_load_saved_brings_back_rows_with_their_frames(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry(_GR_TEXT)
    tab._on_gr_raw_frame(_GR_FRAME_1)
    tab._on_gr_telemetry(_GR_TEXT)  # a row whose frame never came
    tab._on_clear()
    assert tab._load_saved_frames(25544, gr=True) == 2
    assert tab._load_saved_frames(25544, gr=True) == 0  # nothing twice
    assert tab._load_saved_frames(25544) == 0  # AX.25 mode does not show gr rows
    assert "battery = 7.5" in tab._table.item(0, 3).text()
    assert _row_data(tab, 0).raw == _GR_FRAME_1
    assert _row_data(tab, 1).raw == b""
    # a reloaded row can be sent
    tab._table.selectRow(0)
    tab._on_send_selected()
    assert [c[1] for c in rec.calls] == [_GR_FRAME_1]


def test_gr_sent_state_survives_a_reload(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry(_GR_TEXT)
    tab._on_gr_raw_frame(_GR_FRAME_1)
    row_data = _row_data(tab, 0)
    tab._on_ax25_send_result(row_data, True, 201, "")  # SatNOGS accepted it
    assert _log_rows(conn)[0]["satnogs_uploaded_at"]
    tab._on_clear()
    tab._load_saved_frames(25544, gr=True)
    assert _row_data(tab, 0).sent
    tab._table.selectRow(0)
    tab._on_send_selected()
    assert rec.calls == []  # already sent: not sent again


# ---------------------------------------------------------------------------
# Selecting a received row shows that frame in the "Decoded Fields" tab
# ---------------------------------------------------------------------------

_AX25_HEADER = "94a662b29caa6094a662b2a4aae103f0"  # JS1YRU>JS1YNU, UI, PID F0
_ID01_PAYLOAD_JULY = "72fe01236a68ea829000000104000001000120d0fe010c44"  # 2026-07-28 17:44:34
_ID01_PAYLOAD_TODAY = "72ff01046abf55999000000104000001000120d0fe010c44"  # 2026-10-02 06:56:25


def test_selecting_a_row_shows_its_decoded_fields(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: _RecordingUploader())
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    monkeypatch.setattr(tab, "_callsign_to_norad", lambda src: 68795)
    tab.set_satellite(68795, "OrigamiSat-2")
    tab._on_ax25_frame(bytes.fromhex(_AX25_HEADER + _ID01_PAYLOAD_TODAY))
    tab._on_ax25_frame(bytes.fromhex(_AX25_HEADER + _ID01_PAYLOAD_JULY))

    table = tab._decode_tables["1"]
    row = tab._decode_field_rows["1"]["onboard_unix_time"]
    assert table.item(row, 1).text() == "2026-07-28 17:44:34 UTC"  # the newest frame

    tab._table.selectRow(0)  # the first frame, received earlier
    assert table.item(row, 1).text() == "2026-10-02 06:56:25 UTC"
    tab._table.selectRow(1)
    assert table.item(row, 1).text() == "2026-07-28 17:44:34 UTC"


def test_selecting_a_gr_row_shows_its_full_decoded_text(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry(
        "-> Packet from FOO\nContainer:\n    a = 1\n    b = Container:\n        c = 2"
    )
    tab._on_gr_telemetry("-> Packet from FOO\nContainer:\n    a = 9")

    tab._table.selectRow(0)
    assert tab._gr_detail.toPlainText() == (
        "-> Packet from FOO\n    a = 1\n    b = Container:\n        c = 2"
    )
    tab._table.selectRow(1)
    assert tab._gr_detail.toPlainText() == "-> Packet from FOO\n    a = 9"


def test_a_saved_gr_row_shows_its_text_again_when_selected(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry("-> Packet from FOO\nContainer:\n    a = 1\n    b = 2")
    saved_text = tab._gr_detail
    tab._on_clear()
    assert tab._load_saved_frames(25544, gr=True) == 1
    tab._table.selectRow(0)
    assert saved_text.toPlainText() == "-> Packet from FOO\n    a = 1\n    b = 2"


_UMKA1_GR_TEXT = (
    "-> Packet from 9k6 FSK USP downlink\n"
    "Container:\n"
    "    header = Container:\n"
    "        addresses = ListContainer:\n"
    "            Container:\n"
    "                callsign = u'R3DDF' (total 5)\n"
    "                ssid = Container:\n"
    "                    ssid = 0\n"
    "            Container:\n"
    "                callsign = u'RS40S' (total 5)\n"
    "                ssid = Container:\n"
    "                    ssid = 1\n"
    "    info = b'FB\\x02\\x00\\x01\\x00\\x19\\x00\\x05\\x04\\xffm!\\x13%\\x0e\"\\xcc\\xccjz-"
    "\\x00\\x00\\x80%\\x00\\x00,\\x00,\\x1f\\x00' (total 33)"
)


def test_parse_gr_packet_reads_addresses_and_info() -> None:
    addresses, info = telemetry_tab_mod.parse_gr_packet(_UMKA1_GR_TEXT)
    assert addresses == ["R3DDF", "RS40S-1"]
    assert info is not None and info.startswith(b"FB\x02\x00") and len(info) == 33


def test_parse_gr_packet_without_ax25_parts() -> None:
    assert telemetry_tab_mod.parse_gr_packet("-> Packet from X\n  a = 1") == ([], None)


def test_gr_mode_has_both_sub_tabs_and_shows_the_source_callsign(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    tab.show()
    tab._combo_mode.setCurrentIndex(tab._combo_mode.findText(telemetry_tab_mod._MODE_GR))
    assert tab._log_tabs.tabBar().isVisible()
    assert tab._log_tabs.isTabEnabled(tab._log_tabs.indexOf(tab._decode_page))
    # a satellite without a format file: the gr-satellites text is the only sub-tab
    assert tab._decode_id_tabs.count() == 1
    assert tab._decode_id_tabs.widget(0) is tab._gr_detail

    tab._on_gr_telemetry(_UMKA1_GR_TEXT)
    assert tab._table.item(0, 1).text() == "RS40S-1"
    assert tab._table.item(0, 3).text().startswith("46 42 02 00 01 00 19 00")


def test_gr_row_with_a_format_file_fills_the_decoded_fields(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    # set_satellite() drops back to AFSK mode when gr-satellites is unavailable (as on CI)
    monkeypatch.setattr(telemetry_tab_mod, "detect_gr_satellites", lambda: True)
    tab._gr_sat_list = [(57172, "UmKA-1")]
    monkeypatch.setattr(type(tab._gr_backend), "started_norad", property(lambda self: 57172))
    tab._combo_mode.setCurrentIndex(tab._combo_mode.findText(telemetry_tab_mod._MODE_GR))
    tab.set_satellite(57172, "UmKA-1")
    labels = [tab._decode_id_tabs.tabText(i) for i in range(tab._decode_id_tabs.count())]
    assert len(labels) == 3 and labels[-1] == "gr-satellites output"

    tab._on_gr_telemetry(_UMKA1_GR_TEXT)
    table = tab._decode_tables["beacon_uhf"]
    row = tab._decode_field_rows["beacon_uhf"]["uhf_t_amp"]
    assert table.item(row, 1).text() == "5 ℃"
    # leaving gr mode takes the gr-satellites text tab away again
    tab._combo_mode.setCurrentIndex(0)
    assert tab._decode_id_tabs.count() == 2


def test_decode_iq_starts_only_after_overview_click(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    """The IQ button arms an auto-Start that fires on the spectrogram click, once."""
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    started: list[bool] = []
    tab._on_start = lambda: started.append(True)  # type: ignore[method-assign]
    tab._on_iq_seek_done(1.0)
    assert started == []  # not armed: a click on another tab's recording does nothing
    tab._start_on_iq_seek = True
    tab._on_iq_seek_done(1.0)
    tab._on_iq_seek_done(2.0)
    assert started == [True]


_GR_PDU_TEXT = (
    "***** VERBOSE PDU DEBUG PRINT ******\n"
    "((transmitter . 9k6 FSK downlink))\n"
    "pdu length =         4 bytes\n"
    "pdu vector contents = \n"
    "0000: 12 98 46 35 \n"
    "************************************"
)


def test_parse_gr_pdu_dump_reads_the_hex_lines() -> None:
    assert telemetry_tab_mod.parse_gr_pdu_dump(_GR_PDU_TEXT) == bytes.fromhex("12984635")
    assert telemetry_tab_mod.parse_gr_pdu_dump("-> Packet from A\n  x = 1") is None


def test_gr_pdu_dump_frame_is_a_row_with_its_bytes_in_hex(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry(_GR_PDU_TEXT)
    assert tab._table.rowCount() == 1
    assert "12 98 46 35" in tab._table.item(0, 3).text()


class _FakeJob:
    def cancel(self) -> None:
        pass

    def wait(self, _ms: int = 0) -> bool:
        return True


def test_gr_fast_decode_frames_carry_an_estimated_time_and_are_uploaded(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    import datetime

    tab, rec = _gr_tab(qtbot, conn, monkeypatch)
    conn.execute(
        "UPDATE app_settings SET value = ? WHERE key = 'satnogs_upload_settings'",
        ('{"enabled": true, "api_key": "k"}',),
    )
    monkeypatch.setattr(type(tab._gr_backend), "started_norad", property(lambda self: None))
    tab._fast_job = _FakeJob()  # type: ignore[assignment]
    tab._fast_start = datetime.datetime(2026, 10, 19, 1, 36, 23, tzinfo=datetime.UTC)
    tab._fast_time_known = True
    tab._selected_norad = 67284
    tab._on_gr_fast_frame(_GR_PDU_TEXT, 100.0, bytes.fromhex("12984635"))
    row = _row_data(tab, 0)
    assert row.when == tab._fast_start + datetime.timedelta(seconds=100)
    assert row.raw == bytes.fromhex("12984635")
    assert row.reliable is True
    assert tab._gr_fast_when is None
    # the upload switch is on: the frame goes to SatNOGS with its estimated time
    assert [(c[1], c[2]) for c in rec.calls] == [(bytes.fromhex("12984635"), 67284)]
    # the same recording decoded again, its estimated time a few seconds off: one log row
    tab._on_gr_fast_frame(_GR_PDU_TEXT, 104.0, bytes.fromhex("12984635"))
    count = conn.execute("SELECT COUNT(*) FROM telemetry_log WHERE kind = 'gr'").fetchone()[0]
    assert count == 1
    tab._fast_job = None


_GR_NOISE_TEXT = (
    "-> Packet from 9k6 FSK downlink\nContainer: \n    header = Container: \n"
    "        addresses = ListContainer: \n            Container: \n"
    "                callsign = u'|\\tF\\x1f^W' (total 6)\n"
    "                ssid = Container: \n                    ch = False\n"
    "                    ssid = 5\n                    extension = True\n"
    "        control = 0x01\n        pid = 0xFA\n    info = b'p]' (total 2)\n"
)
_GR_GOOD_AX25 = (
    "-> Packet from 9k6 FSK downlink\nContainer: \n    header = Container: \n"
    "        addresses = ListContainer: \n"
    "            Container: \n                callsign = u'CQ' (total 2)\n"
    "                ssid = Container: \n                    ssid = 0\n"
    "            Container: \n                callsign = u'9A0CC' (total 5)\n"
    "                ssid = Container: \n                    ssid = 1\n"
    "    info = b'OBC,1' (total 5)\n"
)


def test_gr_noise_packet_is_flagged_by_its_header() -> None:
    assert telemetry_tab_mod.gr_packet_is_bogus(_GR_NOISE_TEXT)
    assert not telemetry_tab_mod.gr_packet_is_bogus(_GR_GOOD_AX25)
    assert not telemetry_tab_mod.gr_packet_is_bogus(_GR_PDU_TEXT)  # not an AX.25 printout


def _enable_upload(conn: sqlite3.Connection) -> None:
    conn.execute(
        "UPDATE app_settings SET value = ? WHERE key = 'satnogs_upload_settings'",
        ('{"enabled": true, "api_key": "k"}',),
    )


def test_gr_noise_text_then_frame_is_not_logged_or_uploaded(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, rec = _gr_tab(qtbot, conn, monkeypatch)
    _enable_upload(conn)
    tab._on_gr_telemetry(_GR_NOISE_TEXT)
    tab._on_gr_raw_frame(bytes.fromhex("12984635"))
    tab._gr_prune()
    assert tab._table.rowCount() == 0
    assert conn.execute("SELECT COUNT(*) FROM telemetry_log").fetchone()[0] == 0
    assert rec.calls == []
    assert "Ignored 1" in tab._lbl_status.text()


def test_gr_fast_decode_summary_says_how_many_frames_were_noise(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    tab._on_gr_telemetry(_GR_NOISE_TEXT)
    tab._on_gr_fast_done(523.0, 26.2, 1)
    status = tab._lbl_status.text()
    assert "0 frame(s)" in status
    assert "1 more frame(s) ignored as noise" in status


def test_gr_noise_frame_then_text_is_not_logged_or_uploaded(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, rec = _gr_tab(qtbot, conn, monkeypatch)
    _enable_upload(conn)
    tab._on_gr_raw_frame(bytes.fromhex("12984635"))
    assert rec.calls == []
    tab._on_gr_telemetry(_GR_NOISE_TEXT)
    assert tab._table.rowCount() == 0 and tab._gr_frames == type(tab._gr_frames)()
    assert conn.execute("SELECT COUNT(*) FROM telemetry_log").fetchone()[0] == 0
    assert rec.calls == []


def test_gr_sound_frame_is_uploaded_once_its_text_arrives(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, rec = _gr_tab(qtbot, conn, monkeypatch)
    _enable_upload(conn)
    tab._on_gr_raw_frame(bytes.fromhex("12984635"))
    assert rec.calls == []
    tab._on_gr_telemetry(_GR_GOOD_AX25)
    assert [c[1] for c in rec.calls] == [bytes.fromhex("12984635")]
    assert tab._table.rowCount() == 1
    # and the other order: the text first, the frame is sent at once
    tab._on_gr_telemetry(_GR_GOOD_AX25.replace("9A0CC", "9A0CD"))
    tab._on_gr_raw_frame(bytes.fromhex("12984636"))
    assert [c[1] for c in rec.calls][-1] == bytes.fromhex("12984636")


def test_gr_fast_decode_row_is_named_after_the_decoded_satellite(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    import datetime

    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    conn.execute("INSERT OR REPLACE INTO satellites (norad_cat_id, name) VALUES (62394, 'CroCube')")
    monkeypatch.setattr(type(tab._gr_backend), "started_norad", property(lambda self: None))
    tab._fast_job = _FakeJob()  # type: ignore[assignment]
    tab._fast_start = datetime.datetime.now(datetime.UTC)
    tab._fast_time_known = False
    # the main list still has another satellite selected
    tab._selected_name = "PARUS-T2"
    tab._selected_norad = 62394
    tab._on_gr_fast_frame(_GR_PDU_TEXT, 10.0, bytes.fromhex("12984635"))
    sat = conn.execute("SELECT parsed_json FROM telemetry_log WHERE kind = 'gr'").fetchone()[0]
    assert json.loads(sat)["sat"] == "CroCube"
    tab._fast_job = None


def test_gr_fast_decode_without_a_start_time_is_not_uploaded(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    import datetime

    tab, rec = _gr_tab(qtbot, conn, monkeypatch)
    monkeypatch.setattr(type(tab._gr_backend), "started_norad", property(lambda self: None))
    tab._fast_job = _FakeJob()  # type: ignore[assignment]
    tab._fast_start = datetime.datetime.now(datetime.UTC)
    tab._fast_time_known = False
    tab._selected_norad = 67284
    tab._on_gr_fast_frame(_GR_PDU_TEXT, 10.0, bytes.fromhex("12984635"))
    assert _row_data(tab, 0).reliable is False
    assert rec.calls == []
    tab._fast_job = None


def test_the_time_satellite_and_callsign_columns_are_narrow(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab.resize(1200, 600)
    tab.show()
    widths = [tab._table.columnWidth(i) for i in range(4)]
    assert max(widths[:3]) < widths[3] / 2
    assert tab._table.horizontalHeader().sectionResizeMode(0).name == "Interactive"


def test_decode_speed_choice_is_offered_in_gr_mode(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab.show()
    tab._combo_mode.setCurrentIndex(tab._combo_mode.findText(telemetry_tab_mod._MODE_GR))
    assert tab._combo_decode_speed.isVisible()
    # AX.25 mode offers it at every baud now: the coherent MSK detector at 4800 / 9600 and
    # Direwolf fed with the satellite AFSK front end at 1200.
    tab._combo_mode.setCurrentIndex(0)
    for baud in ("1200", "4800", "9600"):
        tab._baud_combo.setCurrentIndex(tab._baud_combo.findData(baud))
        assert tab._combo_decode_speed.isVisible(), baud


def test_ax25_fast_decode_uses_direwolf_at_1200_and_the_coherent_detector_above(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started: list[tuple[str, object]] = []

    class _Job(QObject):
        frame_found = Signal(bytes, float)
        progress = Signal(float, int)
        decoded = Signal(float, float, int)
        failed = Signal(str)

        def __init__(self, name: str, *args: object, **kwargs: object) -> None:
            super().__init__(kwargs.get("parent"))  # type: ignore[arg-type]
            started.append((name, args))

        def start(self) -> None:
            pass

        def cancel(self) -> None:
            pass

        def wait(self, _ms: int) -> None:
            pass

    monkeypatch.setattr(
        "comms.aprs.afsk_file_decoder.Afsk1200FileDecoder",
        lambda path, parent=None: _Job("afsk1200", path, parent=parent),
    )
    monkeypatch.setattr(
        "comms.aprs.coherent_msk.CoherentMskFileDecoder",
        lambda path, baud, parent=None: _Job("coherent", path, baud, parent=parent),
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._combo_mode.setCurrentIndex(0)
    recording = tmp_path / "rec_20261021T052427Z.iq.wav"
    for baud, expected in (("1200", "afsk1200"), ("9600", "coherent")):
        tab._baud_combo.setCurrentIndex(tab._baud_combo.findData(baud))
        assert tab._start_ax25_fast_decode(recording)
        assert started[-1][0] == expected
        tab._stop_fast_decode()


_LOB_GNSS46 = (
    "12984635bd46870000004850d56a79d275ffaecd9b00f9f8fbfb4ee47200060df2ff3e6aeeff48"
    "50d56a79d275ffaecd9b00f9f8fbfb4ee47200060df2ff3e6aeeffc30024dcc900"
)


def _pdu_text(raw: bytes) -> str:
    lines = ["***** VERBOSE PDU DEBUG PRINT ******", f"pdu length = {len(raw)} bytes"]
    lines.append("pdu vector contents = ")
    for i in range(0, len(raw), 16):
        lines.append(f"{i:04x}: " + " ".join(f"{b:02x}" for b in raw[i : i + 16]) + " ")
    lines.append("************************************")
    return "\n".join(lines)


def test_gr_pdu_frame_fills_the_decoded_fields_tab(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _gr_tab(qtbot, conn, monkeypatch)
    monkeypatch.setattr(type(tab._gr_backend), "started_norad", property(lambda self: 67284))
    tab._combo_mode.setCurrentIndex(tab._combo_mode.findText(telemetry_tab_mod._MODE_GR))
    tab.set_satellite(67284, "Lobachevsky")
    assert {"BEACON", "EPS", "GNSS-42", "GNSS-43", "GNSS-46"} <= set(tab._decode_tables)
    tab._on_gr_telemetry(_pdu_text(bytes.fromhex(_LOB_GNSS46)))
    table = tab._decode_tables["GNSS-46"]
    row = tab._decode_field_rows["GNSS-46"]["num"]
    assert table.item(row, 1).text() == "135"
    time_row = tab._decode_field_rows["GNSS-46"]["a_time"]
    assert table.item(time_row, 1).text() == "2026-10-18 23:03:36 UTC"


def test_the_mode_is_remembered_across_restarts(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    first = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(first)
    assert first._current_mode() == telemetry_tab_mod._MODE_AFSK  # the default
    first._combo_mode.setCurrentIndex(first._combo_mode.findText(telemetry_tab_mod._MODE_HADES))
    second = TelemetryTab(conn, _FakeRadioControl())  # "a restart"
    qtbot.addWidget(second)
    assert second._current_mode() == telemetry_tab_mod._MODE_HADES
    assert second._combo_hades_sat.isVisibleTo(second)
    # going back to AX.25 is remembered too
    second._combo_mode.setCurrentIndex(0)
    third = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(third)
    assert third._current_mode() == telemetry_tab_mod._MODE_AFSK


def test_building_the_tab_does_not_overwrite_the_saved_mode(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
        "VALUES ('telemetry_mode', ?, CURRENT_TIMESTAMP)",
        (telemetry_tab_mod._MODE_CW,),
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    assert tab._current_mode() == telemetry_tab_mod._MODE_CW
    saved = conn.execute("SELECT value FROM app_settings WHERE key = 'telemetry_mode'").fetchone()
    assert saved["value"] == telemetry_tab_mod._MODE_CW


def test_lora_mode_shows_the_satnogs_buttons_and_uploads_a_frame(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab.show()
    tab._combo_mode.setCurrentText("LoRa")
    assert tab._btn_satnogs_toggle.isVisibleTo(tab)
    assert tab._btn_satnogs_send.isVisibleTo(tab)

    monkeypatch.setattr(tab, "_persist_lora_row", lambda *a: None)
    monkeypatch.setattr(tab, "_find_logged_duplicate", lambda *a, **k: None)
    tab._lora_norad = 46494
    tab._fast_job = object()
    tab._fast_start = datetime.datetime(2026, 12, 8, 23, 10, 47, tzinfo=datetime.UTC)
    tab._fast_time_known = True
    payload = bytes(range(20))
    tab._on_lora_frame(payload, 382.5)

    assert len(rec.calls) == 1
    _conn, raw, norad, when = rec.calls[0]
    assert (raw, norad) == (payload, 46494)
    assert when == tab._fast_start + datetime.timedelta(seconds=382.5)
    # the row can be sent by hand later
    assert len(tab._selected_ax25_rows()) == 0
    tab._table.selectRow(0)
    assert [r.raw for r in tab._selected_ax25_rows()] == [payload]
    tab._fast_job = None  # nothing to stop


def _add_afsk_satellite(conn: sqlite3.Connection, norad: int, name: str, baud: int) -> None:
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (?, ?, 0)", (norad, name)
    )
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES (?, ?, ?, 'AFSK', ?, 1)",
        (f"u{norad}", norad, f"Mode U - AFSK1k2 TLM {baud}", baud),
    )


def test_picking_a_satellite_sets_the_baud_to_its_own_rate(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    """A rate left by another satellite (9600) must not stay when OrigamiSat-2 (1200) is picked."""
    _add_afsk_satellite(conn, 68795, "OrigamiSat-2", 1200)
    conn.execute("INSERT INTO app_settings (key, value) VALUES ('telemetry_ax25_baud', '9600')")
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    assert tab._baud_combo.currentData() == "9600"
    tab._combo_afsk_sat.setCurrentIndex(tab._combo_afsk_sat.findData(68795))
    tab._on_afsk_sat_changed(0)
    assert tab._baud_combo.currentData() == "1200"


def test_coming_back_to_ax25_mode_follows_the_satellite_baud(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    _add_afsk_satellite(conn, 68795, "OrigamiSat-2", 1200)
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._combo_afsk_sat.setCurrentIndex(tab._combo_afsk_sat.findData(68795))
    tab._baud_combo.setCurrentIndex(tab._baud_combo.findData("9600"))  # as gr-satellites does
    tab._on_mode_changed(0)
    assert tab._baud_combo.currentData() == "1200"


def test_a_satellite_with_two_rates_keeps_the_users_baud(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    _add_afsk_satellite(conn, 57172, "UmKA-1", 4800)
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES ('u2', 57172, 'GMSK 9k6 TLM', 'GMSK', 9600, 1)"
    )
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._baud_combo.setCurrentIndex(tab._baud_combo.findData("9600"))
    tab._sync_baud_to_satellite(57172)
    assert tab._baud_combo.currentData() == "9600"


def _noise_frame_tab(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, baud: str
) -> tuple[TelemetryTab, _RecordingUploader]:
    rec = _RecordingUploader()
    monkeypatch.setattr(telemetry_tab_mod, "get_satnogs_uploader", lambda: rec)
    monkeypatch.setattr(telemetry_tab_mod, "decode_ax25", lambda raw: None)
    _add_afsk_satellite(conn, 68795, "OrigamiSat-2", 1200)
    tab = TelemetryTab(conn, _FakeRadioControl())
    qtbot.addWidget(tab)
    tab._combo_afsk_sat.setCurrentIndex(tab._combo_afsk_sat.findData(68795))
    tab._baud_combo.setCurrentIndex(tab._baud_combo.findData(baud))
    return tab, rec


def test_non_ax25_frame_at_a_baud_the_satellite_does_not_use_is_dropped(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 2026-12-15 OrigamiSat-2 case: two CRC-valid noise frames at 9600 were shown, logged
    and sent to SatNOGS under the satellite."""
    tab, rec = _noise_frame_tab(qtbot, conn, monkeypatch, "9600")
    tab._on_ax25_frame(bytes(range(31)))
    assert tab._table.rowCount() == 0
    assert rec.calls == []
    assert conn.execute("SELECT COUNT(*) FROM telemetry_log").fetchone()[0] == 0
    assert tab._baud_mismatch_count == 1


def test_non_ax25_frame_at_the_satellites_own_baud_is_still_logged(
    qtbot: QtBot, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab, _rec = _noise_frame_tab(qtbot, conn, monkeypatch, "1200")
    tab._on_ax25_frame(bytes(range(31)))
    assert tab._table.rowCount() == 1
    assert conn.execute("SELECT COUNT(*) FROM telemetry_log").fetchone()[0] == 1
    assert tab._baud_mismatch_count == 0
