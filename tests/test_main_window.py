"""
メインウィンドウ関連コンポーネントのテスト

WorldMapView   — 世界地図ウィジェット
SatDetailPanel — 衛星詳細パネル
PassPanel      — パス予測パネル（タブ構成）
MainWindow     — メインウィンドウ
"""

from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest

from core.engine import Observation, PassInfo
from data.database import SCHEMA_SQL
from data.tle_manager import TLEManager
from ui.main_window import _MODE_INVERT, MainWindow, SatDetailPanel
from ui.pass_panel import PassPanel  # noqa: F401  (used in isinstance checks)
from ui.radio_control_widget import RadioControlWidget
from ui.world_map import WorldMapView

# ---------------------------------------------------------------------------
# フィクスチャ
# ---------------------------------------------------------------------------


@pytest.fixture()
def db() -> sqlite3.Connection:
    """テスト用インメモリ SQLite DB（スキーマ初期化済み）。"""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


@pytest.fixture()
def tle_manager(db: sqlite3.Connection) -> TLEManager:
    return TLEManager(db)


@pytest.fixture(autouse=True)
def _no_background_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    """MainWindow._start_scheduler() spawns 4 daemon threads on every
    construction (AMSAT / a combined SATNOGS-transmitter+satellite-name+TLE
    sync / celestial-ephemeris / NTP) that attempt real network I/O and have
    no join/stop mechanism
    beyond a periodically-polled shutdown flag. With ~90 MainWindow()
    constructions in this file, leaving them enabled piles up hundreds of
    concurrent network-bound daemon threads that never fully die within
    the test process -- the likely cause of this file (and the full
    suite) freezing the system when run locally. None of the tests here
    depend on these threads actually running, so they're disabled here.
    """
    monkeypatch.setattr(MainWindow, "_start_scheduler", lambda self: None)


@pytest.fixture()
def populated_db(db: sqlite3.Connection) -> sqlite3.Connection:
    """衛星レコードを 2 件持つ DB。"""
    db.execute(
        "INSERT INTO satellites (norad_cat_id, name) VALUES (?, ?)",
        (25544, "ISS (ZARYA)"),
    )
    db.execute(
        "INSERT INTO satellites (norad_cat_id, name) VALUES (?, ?)",
        (43017, "AO-91"),
    )
    db.commit()
    return db


def _make_observation(
    norad: int = 25544,
    el: float = 45.0,
    az: float = 180.0,
    visible: bool = True,
) -> Observation:
    return Observation(
        norad_cat_id=norad,
        timestamp=datetime.now(UTC),
        elevation_deg=el,
        azimuth_deg=az,
        range_km=412.5,
        range_rate_km_s=-2.134,
        is_above_horizon=visible,
    )


def _make_pass_info(
    norad: int = 25544,
    max_el: float = 45.0,
    duration: float = 600.0,
) -> PassInfo:
    now = datetime.now(UTC)
    return PassInfo(
        norad_cat_id=norad,
        aos=now,
        tca=now + timedelta(minutes=5),
        los=now + timedelta(seconds=duration),
        max_elevation_deg=max_el,
        aos_azimuth_deg=90.0,
        los_azimuth_deg=270.0,
        duration_s=duration,
    )


# ---------------------------------------------------------------------------
# SatDetailPanel
# ---------------------------------------------------------------------------


class TestSatDetailPanel:
    def test_create(self, qtbot) -> None:
        w = SatDetailPanel()
        qtbot.addWidget(w)
        assert w is not None

    def test_initial_state_is_dashes(self, qtbot) -> None:
        w = SatDetailPanel()
        qtbot.addWidget(w)
        assert w._name_label.text() == "—"
        assert w._el_label.text() == "—"

    def test_set_satellite(self, qtbot) -> None:
        w = SatDetailPanel()
        qtbot.addWidget(w)
        w.set_satellite(25544, "ISS (ZARYA)")
        assert w._name_label.text() == "ISS (ZARYA)"
        assert w._norad_label.text() == "25544"

    def test_update_observation_visible(self, qtbot) -> None:
        w = SatDetailPanel()
        qtbot.addWidget(w)
        obs = _make_observation(el=45.12, az=180.34, visible=True)
        w.update_observation(obs)
        assert "45.12" in w._el_label.text()
        assert "180.34" in w._az_label.text()
        assert "412.5" in w._range_label.text()
        assert "-2.134" in w._rate_label.text()

    def test_update_altitude(self, qtbot) -> None:
        w = SatDetailPanel()
        qtbot.addWidget(w)
        w.update_altitude(412.46)
        assert w._alt_label.text() == "412.5 km"
        w.update_altitude(None)
        assert w._alt_label.text() == "—"

    def test_update_observation_below_horizon(self, qtbot) -> None:
        w = SatDetailPanel()
        qtbot.addWidget(w)
        obs = _make_observation(el=-5.0, visible=False)
        w.update_observation(obs)
        assert "horizon" in w._vis_label.text().lower() or "below" in w._vis_label.text().lower()

    def test_update_observation_none_resets_fields(self, qtbot) -> None:
        w = SatDetailPanel()
        qtbot.addWidget(w)
        obs = _make_observation()
        w.update_observation(obs)
        w.update_observation(None)
        assert w._el_label.text() == "—"
        assert w._az_label.text() == "—"

    def test_clear_resets_all(self, qtbot) -> None:
        w = SatDetailPanel()
        qtbot.addWidget(w)
        w.set_satellite(25544, "ISS")
        w.update_observation(_make_observation())
        w.clear()
        assert w._name_label.text() == "—"
        assert w._norad_label.text() == "—"
        assert w._el_label.text() == "—"


# ---------------------------------------------------------------------------
# PassPanel
# ---------------------------------------------------------------------------


class TestPassListPanel:
    def test_create(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        assert w is not None

    def test_initial_state_empty(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        assert w._target_table.rowCount() == 0
        assert w._passes == []

    def test_set_passes_empty(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        w.set_passes([])
        assert w._target_table.rowCount() == 0

    def test_set_passes_single(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        w.set_passes([_make_pass_info()])
        assert w._target_table.rowCount() == 1

    def test_set_passes_multiple(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        passes = [_make_pass_info(max_el=float(e)) for e in [15, 35, 65]]
        w.set_passes(passes)
        assert w._target_table.rowCount() == 3
        assert len(w._passes) == 3

    def test_set_passes_columns_populated(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        w.set_passes([_make_pass_info(max_el=60.0, duration=600.0)])
        assert w._target_table.item(0, 1) is not None  # Max El
        assert "60.0" in w._target_table.item(0, 1).text()

    def test_clear(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        w.set_passes([_make_pass_info()])
        w.clear()
        assert w._target_table.rowCount() == 0
        assert w._passes == []

    def test_pass_selected_signal_exists(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        assert hasattr(w, "pass_selected")

    def test_column_count(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        assert w._target_table.columnCount() == len(PassPanel._TARGET_COLS)

    def test_has_two_tabs(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        assert w._tabs.count() == 2

    def test_group_tab_has_search_button(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        assert w._group_search_btn is not None

    def test_group_tab_has_cancel_button(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        assert not w._group_cancel_btn.isEnabled()

    def test_set_satellites_updates_list(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        w.set_satellites([(25544, "ISS"), (43017, "AO-91")])
        assert w._sat_list == [(25544, "ISS"), (43017, "AO-91")]

    def test_set_satellites_invalidates_cache(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        w._cache_key = ("dummy",)  # type: ignore[assignment]
        w.set_satellites([(25544, "ISS")])
        assert w._cache_key is None

    def test_highlight_satellite_signal_exists(self, qtbot) -> None:
        w = PassPanel()
        qtbot.addWidget(w)
        assert hasattr(w, "highlight_satellite")


# ---------------------------------------------------------------------------
# RadioControlWidget
# ---------------------------------------------------------------------------


class TestRadioControlWidget:
    def test_create(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert w is not None

    def test_initial_satellite_is_dash(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert w._sat_name_label.text() == "—"
        assert w._norad_label.text() == "—"

    def test_set_satellite(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_satellite(25544, "ISS (ZARYA)")
        assert w._sat_name_label.text() == "ISS (ZARYA)"
        assert w._norad_label.text() == "25544"

    def test_clear_satellite(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_satellite(25544, "ISS")
        w.clear_satellite()
        assert w._sat_name_label.text() == "—"
        assert w._norad_label.text() == "—"

    @staticmethod
    def _rotator_in_state(state):
        from rig.controller import HamlibRotatorController

        rot = HamlibRotatorController(net_mode=True)
        with rot._lock:
            rot._state = state
        return rot

    def test_rotator_unreachable_shows_red_not_connected(self, qtbot) -> None:
        from rig.controller import RigState

        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_rotator(self._rotator_in_state(RigState.UNREACHABLE))

        assert w._rot_status_label.text() == "Not connected"
        assert "red" in w._rot_status_label.styleSheet()
        assert w._connect_rot_btn.text() == "Connect Rotator"

    @pytest.mark.parametrize("is_sdr", [False, True])
    @pytest.mark.parametrize("slot", ["1", "2"])
    def test_failed_rig_connect_shows_red_not_connected(self, qtbot, slot, is_sdr) -> None:
        """A rig/SDR whose connect failed (RigState.ERROR) reads the same red
        "Not connected" as the rotator, with a plain Connect button."""
        from rig.controller import RigState

        rig = MagicMock()
        rig.state = RigState.ERROR
        rig.is_connected = False
        rig.is_sdr = is_sdr
        w = RadioControlWidget()
        qtbot.addWidget(w)
        getattr(w, f"set_rig{slot}")(rig)

        label = getattr(w, f"_rig{slot}_status_label")
        button = getattr(w, f"_connect_rig{slot}_btn")
        assert label.text() == "Not connected"
        assert "red" in label.styleSheet()
        assert button.text() == f"Connect Rig {slot}"

    @pytest.mark.parametrize("slot", ["1", "2"])
    def test_disconnected_rig_still_reads_disconnected(self, qtbot, slot) -> None:
        from rig.controller import RigState

        rig = MagicMock()
        rig.state = RigState.DISCONNECTED
        rig.is_connected = False
        w = RadioControlWidget()
        qtbot.addWidget(w)
        getattr(w, f"set_rig{slot}")(rig)

        assert getattr(w, f"_rig{slot}_status_label").text() == "Disconnected"

    def test_rotator_error_still_shows_error(self, qtbot) -> None:
        from rig.controller import RigState

        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_rotator(self._rotator_in_state(RigState.ERROR))

        assert w._rot_status_label.text() == "Error"

    def test_rotator_not_used_shows_gray_when_disconnected(self, qtbot) -> None:
        from rig.controller import RigState

        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_rotator(self._rotator_in_state(RigState.DISCONNECTED))
        assert w._rot_status_label.text() == "Disconnected"

        w.set_rotator_unused(True)

        assert w._rot_status_label.text() == "Not used"
        assert "gray" in w._rot_status_label.styleSheet()

    def test_rotator_not_used_does_not_hide_a_live_connection(self, qtbot) -> None:
        from rig.controller import RigState

        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_rotator_unused(True)
        w.set_rotator(self._rotator_in_state(RigState.CONNECTED))

        assert w._rot_status_label.text() == "Connected"

    def test_update_doppler_downlink(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.update_doppler(
            downlink_nominal_hz=437_550_000.0,
            downlink_corrected_hz=437_548_000.0,
            downlink_shift_hz=-2000.0,
            uplink_nominal_hz=None,
            uplink_corrected_hz=None,
            uplink_shift_hz=None,
            mode="FM",
            ctcss_hz=67.0,
        )
        assert "437" in w._downlink_label.text()
        assert "-2000" in w._downlink_doppler_label.text()
        assert w._mode_label.text() == "FM"
        assert "67.0" in w._ctcss_label.text()

    def test_update_doppler_none_clears(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.update_doppler(None, None, None, None, None, None)
        assert w._downlink_label.text() == "—"
        assert w._uplink_label.text() == "—"

    def test_update_rotator(self, qtbot) -> None:
        from rig.controller import RotatorState

        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.update_rotator(RotatorState(azimuth_deg=180.5, elevation_deg=45.0))
        assert "180.5" in w._rot_az_label.text()
        assert "45.0" in w._rot_el_label.text()

    def test_update_rotator_none(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.update_rotator(None)
        assert w._rot_az_label.text() == "—"
        assert w._rot_el_label.text() == "—"

    def test_no_rig_buttons_disabled(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert not w._connect_rig1_btn.isEnabled()
        assert not w._connect_rig2_btn.isEnabled()
        assert not w._connect_rot_btn.isEnabled()

    def test_rig_status_not_configured(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert "configured" in w._rig1_status_label.text().lower()
        assert "configured" in w._rig2_status_label.text().lower()

    # -- Transponder combo --

    def test_initial_combo_empty_and_disabled(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert w._xpdr_combo.count() == 0
        assert not w._xpdr_combo.isEnabled()

    def test_set_transmitters_populates_combo(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        xpdrs = [
            {
                "description": "FM Voice",
                "type": "Transponder",
                "downlink_low": 145_800_000,
                "uplink_low": 145_200_000,
                "mode": "FM",
                "ctcss_tone": None,
                "invert": 0,
            },
            {
                "description": "APRS",
                "type": "Transceiver",
                "downlink_low": 437_825_000,
                "uplink_low": 437_825_000,
                "mode": "AFSK",
                "ctcss_tone": None,
                "invert": 0,
            },
        ]
        w.set_transmitters(xpdrs)
        assert w._xpdr_combo.count() == 2
        assert w._xpdr_combo.isEnabled()
        assert "FM Voice" in w._xpdr_combo.itemText(0)
        assert "145.800" in w._xpdr_combo.itemText(0)

    def test_set_transmitters_emits_signal(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        xpdr = {
            "description": "FM",
            "type": "Transponder",
            "downlink_low": 145_800_000,
            "uplink_low": None,
            "mode": "FM",
            "ctcss_tone": 67.0,
            "invert": 0,
        }
        received: list[object] = []
        w.transmitter_changed.connect(lambda x: received.append(x))
        w.set_transmitters([xpdr])
        assert len(received) == 1
        assert received[0] == xpdr

    def test_set_transmitters_empty_disables_combo(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_transmitters([])
        assert w._xpdr_combo.count() == 0
        assert not w._xpdr_combo.isEnabled()

    def test_set_transmitters_empty_emits_none(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        received: list[object] = []
        w.transmitter_changed.connect(lambda x: received.append(x))
        w.set_transmitters([])
        assert received == [None]

    def test_clear_satellite_clears_combo(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        xpdr = {
            "description": "FM",
            "type": "Transponder",
            "downlink_low": 145_800_000,
            "uplink_low": None,
            "mode": "FM",
            "ctcss_tone": None,
            "invert": 0,
        }
        w.set_transmitters([xpdr])
        w.clear_satellite()
        assert w._xpdr_combo.count() == 0
        assert not w._xpdr_combo.isEnabled()

    def test_combo_change_emits_correct_xpdr(self, qtbot) -> None:
        w = RadioControlWidget()
        qtbot.addWidget(w)
        xpdrs = [
            {
                "description": "FM",
                "type": "Transponder",
                "downlink_low": 145_800_000,
                "uplink_low": None,
                "mode": "FM",
                "ctcss_tone": None,
                "invert": 0,
            },
            {
                "description": "APRS",
                "type": "Transceiver",
                "downlink_low": 437_825_000,
                "uplink_low": 437_825_000,
                "mode": "AFSK",
                "ctcss_tone": None,
                "invert": 0,
            },
        ]
        w.set_transmitters(xpdrs)
        received: list[object] = []
        w.transmitter_changed.connect(lambda x: received.append(x))
        w._xpdr_combo.setCurrentIndex(1)
        assert len(received) == 1
        assert received[0] == xpdrs[1]

    def test_xpdr_label_format(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        xpdr = {"description": "ISS Voice", "type": "Transponder", "downlink_low": 145_800_000}
        label = RadioControlWidget._xpdr_label(xpdr)
        assert "ISS Voice" in label
        assert "145.800" in label
        assert "Transponder" in label


# ---------------------------------------------------------------------------
# TransmitterDialog
# ---------------------------------------------------------------------------


class TestTransmitterDialog:
    def _mgr(self, db: sqlite3.Connection) -> object:
        from data.transmitter_manager import TransmitterManager

        return TransmitterManager(db)

    def test_type_list_includes_transceiver(self) -> None:
        from ui.transmitter_dialog import _TYPES

        assert "Transceiver" in _TYPES

    def test_type_list_order(self) -> None:
        from ui.transmitter_dialog import _TYPES

        assert _TYPES == ["Transmitter", "Transponder", "Transceiver", "Beacon"]

    def test_satnogs_norad_spin_exists_and_default_zero(self, qtbot, db) -> None:
        from ui.transmitter_dialog import TransmitterDialog

        w = TransmitterDialog(self._mgr(db), norad_cat_id=25544)
        qtbot.addWidget(w)
        assert hasattr(w, "_satnogs_norad_spin")
        assert w._satnogs_norad_spin.value() == 0

    def test_satnogs_norad_spin_range(self, qtbot, db) -> None:
        from ui.transmitter_dialog import TransmitterDialog

        w = TransmitterDialog(self._mgr(db))
        qtbot.addWidget(w)
        assert w._satnogs_norad_spin.minimum() == 0
        assert w._satnogs_norad_spin.maximum() == 999999

    def test_edit_mode_prefills_fields(self, qtbot, db) -> None:
        from ui.transmitter_dialog import TransmitterDialog

        existing = {
            "uuid": "manual-test",
            "norad_cat_id": 25544,
            "description": "ISS FM",
            "type": "Transceiver",
            "downlink_low": 145_800_000,
            "downlink_high": None,
            "uplink_low": 144_490_000,
            "uplink_high": None,
            "mode": "FM",
            "invert": False,
            "ctcss_tone": 67.0,
            "ctcss_tone_type": "CTCSS",
            "notes": "test note",
        }
        w = TransmitterDialog(self._mgr(db), existing=existing)
        qtbot.addWidget(w)
        assert w._desc_edit.text() == "ISS FM"
        assert abs(w._dl_spin.value() - 145.800) < 0.001
        assert abs(w._ul_spin.value() - 144.490) < 0.001
        assert w._type_combo.currentText() == "Transceiver"
        assert w._mode_combo.currentText() == "FM"
        assert abs(w._ctcss_spin.value() - 67.0) < 0.1
        assert w._notes_edit.text() == "test note"

    # -- "Reset to SatNOGS Official Value" button (GitHub Issue #20 follow-up) --

    _SATNOGS_EXISTING = {
        "uuid": "kjb3TFADq77qj2AFSzxHCV",
        "norad_cat_id": 39444,
        "description": "Mode U/V Linear (broken)",
        "type": "Transponder",
        "downlink_low": 145_965_000,
        "downlink_high": None,
        "uplink_low": 435_150_000,
        "uplink_high": None,
        "mode": "SSB",
        "invert": False,
        "ctcss_tone": None,
        "ctcss_tone_type": None,
        "notes": "my note",
        "source": "satnogs",
        "manual_override": 1,
    }

    def test_reset_button_shown_for_satnogs_source(self, qtbot, db) -> None:
        from ui.transmitter_dialog import TransmitterDialog

        w = TransmitterDialog(self._mgr(db), existing=dict(self._SATNOGS_EXISTING))
        qtbot.addWidget(w)
        assert hasattr(w, "_reset_satnogs_btn")

    def test_reset_button_hidden_for_manual_source(self, qtbot, db) -> None:
        """Editing never changes `source` (see update_transmitter()'s allowed
        columns), but a from-scratch manual/community row genuinely has
        nothing on SatNOGS to reset to."""
        from ui.transmitter_dialog import TransmitterDialog

        existing = {**self._SATNOGS_EXISTING, "source": "manual"}
        w = TransmitterDialog(self._mgr(db), existing=existing)
        qtbot.addWidget(w)
        assert not hasattr(w, "_reset_satnogs_btn")

    def test_reset_button_hidden_when_source_missing(self, qtbot, db) -> None:
        """Records fetched with an explicit column list that predates/omits
        `source` must not crash and must not show the button (fail closed)."""
        from ui.transmitter_dialog import TransmitterDialog

        existing = {k: v for k, v in self._SATNOGS_EXISTING.items() if k != "source"}
        w = TransmitterDialog(self._mgr(db), existing=existing)
        qtbot.addWidget(w)
        assert not hasattr(w, "_reset_satnogs_btn")

    def test_reset_button_hidden_in_add_mode(self, qtbot, db) -> None:
        from ui.transmitter_dialog import TransmitterDialog

        w = TransmitterDialog(self._mgr(db), norad_cat_id=25544)
        qtbot.addWidget(w)
        assert not hasattr(w, "_reset_satnogs_btn")

    def test_reset_populates_fields_without_writing_db(self, qtbot, db) -> None:
        """Reset repopulates the form from a fresh SatNOGS fetch -- including
        unchecking Overwrite protection -- but must NOT touch the DB until
        OK/Save is pressed, and must leave NORAD ID / Notes (not SatNOGS
        data) untouched."""
        from unittest.mock import AsyncMock, patch

        from ui.transmitter_dialog import TransmitterDialog

        w = TransmitterDialog(self._mgr(db), existing=dict(self._SATNOGS_EXISTING))
        qtbot.addWidget(w)

        fresh = {
            "description": "Mode U/V Linear",
            "type": "Transponder",
            "downlink_low": 145_950_000,
            "downlink_high": 145_970_000,
            "uplink_low": 435_130_000,
            "uplink_high": 435_150_000,
            "mode": "USB",
            "invert": 1,
            "ctcss_tone": None,
            "ctcss_tone_type": None,
        }
        w._tm.fetch_satnogs_transmitter = AsyncMock(return_value=fresh)
        with patch.object(w._tm, "update_transmitter") as mock_update:
            w._on_reset_to_satnogs()
            mock_update.assert_not_called()

        assert w._desc_edit.text() == "Mode U/V Linear"
        assert abs(w._dl_spin.value() - 145.950) < 0.001
        assert abs(w._dl_high_spin.value() - 145.970) < 0.001
        assert abs(w._ul_spin.value() - 435.130) < 0.001
        assert abs(w._ul_high_spin.value() - 435.150) < 0.001
        assert w._mode_combo.currentText() == "USB"
        assert w._invert_check.isChecked() is True
        assert w._overwrite_check.isChecked() is False
        assert w._notes_edit.text() == "my note"
        assert w._norad_spin.value() == 39444

    def test_reset_not_found_shows_warning_and_leaves_form_unchanged(self, qtbot, db) -> None:
        from unittest.mock import AsyncMock, patch

        from ui.transmitter_dialog import TransmitterDialog

        w = TransmitterDialog(self._mgr(db), existing=dict(self._SATNOGS_EXISTING))
        qtbot.addWidget(w)
        w._tm.fetch_satnogs_transmitter = AsyncMock(return_value=None)

        with patch("ui.transmitter_dialog.QMessageBox.warning") as mock_warn:
            w._on_reset_to_satnogs()
            mock_warn.assert_called_once()

        assert w._desc_edit.text() == "Mode U/V Linear (broken)"  # unchanged
        assert w._overwrite_check.isChecked() is True  # unchanged

    def test_reset_connection_failure_shows_error(self, qtbot, db) -> None:
        from unittest.mock import AsyncMock, patch

        from ui.transmitter_dialog import TransmitterDialog

        w = TransmitterDialog(self._mgr(db), existing=dict(self._SATNOGS_EXISTING))
        qtbot.addWidget(w)
        w._tm.fetch_satnogs_transmitter = AsyncMock(
            side_effect=RuntimeError("all connection attempts failed")
        )

        with patch("ui.transmitter_dialog.QMessageBox.critical") as mock_crit:
            w._on_reset_to_satnogs()
            mock_crit.assert_called_once()

        assert w._desc_edit.text() == "Mode U/V Linear (broken)"  # unchanged

    def test_edit_mode_title(self, qtbot, db) -> None:
        from ui.transmitter_dialog import TransmitterDialog

        existing = {
            "uuid": "manual-test",
            "norad_cat_id": 25544,
            "description": "ISS FM",
            "type": "Transceiver",
            "downlink_low": 145_800_000,
            "downlink_high": None,
            "uplink_low": None,
            "uplink_high": None,
            "mode": "FM",
            "invert": False,
            "ctcss_tone": None,
            "ctcss_tone_type": None,
            "notes": "",
        }
        w = TransmitterDialog(self._mgr(db), existing=existing)
        qtbot.addWidget(w)
        assert "Edit" in w.windowTitle()

    def test_edit_mode_norad_spin_disabled(self, qtbot, db) -> None:
        from ui.transmitter_dialog import TransmitterDialog

        existing = {
            "uuid": "manual-test",
            "norad_cat_id": 25544,
            "description": "ISS FM",
            "type": "Transponder",
            "downlink_low": 145_800_000,
            "downlink_high": None,
            "uplink_low": None,
            "uplink_high": None,
            "mode": "FM",
            "invert": False,
            "ctcss_tone": None,
            "ctcss_tone_type": None,
            "notes": "",
        }
        w = TransmitterDialog(self._mgr(db), existing=existing)
        qtbot.addWidget(w)
        assert not w._norad_spin.isEnabled()


class TestUpdateTransmitterTypeField:
    """update_transmitter が type フィールドを更新できることを確認する。"""

    def test_update_type_allowed(self, db: sqlite3.Connection) -> None:
        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT OR IGNORE INTO satellites (norad_cat_id, name) VALUES (25544, 'ISS')")
        db.commit()
        mgr = TransmitterManager(db)
        uid = mgr.add_manual_transmitter(
            norad_cat_id=25544,
            description="Test FM",
            downlink_low=145_800_000,
            mode="FM",
            xpdr_type="Transponder",
        )
        mgr.update_transmitter(uid, type="Transceiver")
        row = db.execute("SELECT type FROM transmitters WHERE uuid = ?", (uid,)).fetchone()
        assert row["type"] == "Transceiver"


class TestSyncFromSatnogsTargetNorad:
    """sync_from_satnogs の target_norad_cat_id オーバーライドテスト。"""

    def test_target_norad_remaps_storage(self, db: sqlite3.Connection) -> None:
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch

        from data.transmitter_manager import TransmitterManager

        db.execute(
            "INSERT OR IGNORE INTO satellites (norad_cat_id, name) VALUES (68795, 'ORIGAMISAT-2')"
        )
        db.commit()
        mgr = TransmitterManager(db)

        mock_data = [
            {
                "uuid": "test-uuid-remap",
                "norad_cat_id": 98325,
                "description": "Mode U CW",
                "type": "Transmitter",
                "uplink_low": None,
                "uplink_high": None,
                "downlink_low": 437_505_000,
                "downlink_high": None,
                "mode": "CW",
                "invert": False,
                "baud": 24,
                "ctcss_tone": None,
                "alive": True,
            }
        ]

        mock_resp = MagicMock()
        mock_resp.json.return_value = mock_data
        mock_resp.raise_for_status.return_value = None

        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_resp)

        with patch("data.transmitter_manager.httpx.AsyncClient") as mock_cls:
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=None)
            result = asyncio.run(
                mgr.sync_from_satnogs(norad_cat_id=98325, target_norad_cat_id=68795)
            )

        assert result["inserted"] == 1
        row = db.execute(
            "SELECT norad_cat_id FROM transmitters WHERE uuid='test-uuid-remap'"
        ).fetchone()
        assert row["norad_cat_id"] == 68795

    def test_no_target_uses_api_norad(self, db: sqlite3.Connection) -> None:
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch

        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT OR IGNORE INTO satellites (norad_cat_id, name) VALUES (98325, 'Test')")
        db.commit()
        mgr = TransmitterManager(db)

        mock_data = [
            {
                "uuid": "test-uuid-noop",
                "norad_cat_id": 98325,
                "description": "Test",
                "type": "Transmitter",
                "uplink_low": None,
                "uplink_high": None,
                "downlink_low": 437_000_000,
                "downlink_high": None,
                "mode": "FM",
                "invert": False,
                "baud": None,
                "ctcss_tone": None,
                "alive": True,
            }
        ]

        mock_resp = MagicMock()
        mock_resp.json.return_value = mock_data
        mock_resp.raise_for_status.return_value = None
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_resp)

        with patch("data.transmitter_manager.httpx.AsyncClient") as mock_cls:
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=None)
            asyncio.run(mgr.sync_from_satnogs(norad_cat_id=98325))

        row = db.execute(
            "SELECT norad_cat_id FROM transmitters WHERE uuid='test-uuid-noop'"
        ).fetchone()
        assert row["norad_cat_id"] == 98325

    def test_update_path_no_binding_error(self, db: sqlite3.Connection) -> None:
        """sync_from_satnogs UPDATE ブランチで SQL バインドエラーが発生しないことを確認する。"""
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch

        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT OR IGNORE INTO satellites (norad_cat_id, name) VALUES (25544, 'ISS')")
        db.execute(
            """
            INSERT INTO transmitters
            (uuid, norad_cat_id, description, type,
             downlink_low, mode, alive, source, manual_override, updated_at)
            VALUES ('existing-uuid', 25544, 'ISS FM', 'Transponder',
                    145800000, 'FM', 1, 'satnogs', 0, '2024-01-01')
            """
        )
        db.commit()
        mgr = TransmitterManager(db)

        mock_data = [
            {
                "uuid": "existing-uuid",
                "norad_cat_id": 25544,
                "description": "ISS FM updated",
                "type": "Transceiver",
                "uplink_low": 144_490_000,
                "uplink_high": None,
                "downlink_low": 145_800_000,
                "downlink_high": None,
                "mode": "FM",
                "invert": False,
                "baud": None,
                "ctcss_tone": 67.0,
                "alive": True,
            }
        ]

        mock_resp = MagicMock()
        mock_resp.json.return_value = mock_data
        mock_resp.raise_for_status.return_value = None
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_resp)

        with patch("data.transmitter_manager.httpx.AsyncClient") as mock_cls:
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=None)
            result = asyncio.run(mgr.sync_from_satnogs(norad_cat_id=25544))

        assert result["updated"] == 1
        row = db.execute(
            "SELECT description FROM transmitters WHERE uuid='existing-uuid'"
        ).fetchone()
        assert row["description"] == "ISS FM updated"


# ---------------------------------------------------------------------------
# TestSyncSatelliteNamesStatus
# ---------------------------------------------------------------------------


class TestSyncSatelliteNamesStatus:
    """sync_satellite_names が status フィールドを正しく同期するテスト。"""

    def _run(self, coro):  # type: ignore[no-untyped-def]
        import asyncio

        return asyncio.run(coro)

    def test_alive_status_saved(self, db: sqlite3.Connection) -> None:
        """SatNOGS status='alive' は DB に 'alive' として保存される。"""
        from unittest.mock import AsyncMock, MagicMock, patch

        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT INTO satellites (norad_cat_id, name) VALUES (25544, 'ISS')")
        db.commit()
        mgr = TransmitterManager(db)

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = [
            {"norad_cat_id": 25544, "name": "ISS (ZARYA)", "status": "alive"}
        ]

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)

        with patch("data.transmitter_manager.httpx.AsyncClient", return_value=mock_client):
            self._run(mgr.sync_satellite_names())

        row = db.execute("SELECT status FROM satellites WHERE norad_cat_id = 25544").fetchone()
        assert row["status"] == "alive"

    def test_reentred_maps_to_dead(self, db: sqlite3.Connection) -> None:
        """SatNOGS status='re-entered' は DB に 'dead' として保存される。"""
        from unittest.mock import AsyncMock, MagicMock, patch

        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT INTO satellites (norad_cat_id, name) VALUES (99001, 'SAT-RE')")
        db.commit()
        mgr = TransmitterManager(db)

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = [
            {"norad_cat_id": 99001, "name": "SAT-RE", "status": "re-entered"}
        ]

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)

        with patch("data.transmitter_manager.httpx.AsyncClient", return_value=mock_client):
            self._run(mgr.sync_satellite_names())

        row = db.execute("SELECT status FROM satellites WHERE norad_cat_id = 99001").fetchone()
        assert row["status"] == "dead"

    def test_future_maps_to_unknown(self, db: sqlite3.Connection) -> None:
        """SatNOGS status='future' は DB に 'unknown' として保存される。"""
        from unittest.mock import AsyncMock, MagicMock, patch

        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT INTO satellites (norad_cat_id, name) VALUES (99002, 'SAT-FUTURE')")
        db.commit()
        mgr = TransmitterManager(db)

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = [
            {"norad_cat_id": 99002, "name": "SAT-FUTURE", "status": "future"}
        ]

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)

        with patch("data.transmitter_manager.httpx.AsyncClient", return_value=mock_client):
            self._run(mgr.sync_satellite_names())

        row = db.execute("SELECT status FROM satellites WHERE norad_cat_id = 99002").fetchone()
        assert row["status"] == "unknown"


class TestManualSyncSatelliteNames:
    """Satellite > Sync Satellite Names (2026-08-13, added alongside
    TransmitterManager.is_satellite_names_stale()) is a separate menu
    action from Fetch Transmitter Database (formerly "Sync SATNOGS", renamed
    2026-08-13 for the same reason -- the two do different SATNOGS syncs)
    -- different SATNOGS endpoint, different DB table, and normally much
    slower. Its handler,
    _refresh_satellite_names_manual_sync(), must bypass
    is_satellite_names_stale() entirely: an explicit button press means
    "do it now", not "only if the 24h cache says it's due" -- the same
    rationale Satellite > Update TLE uses for its own staleness gates.
    """

    def _make_window(self, qtbot, db: sqlite3.Connection, tle_manager: TLEManager) -> MainWindow:
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def test_shows_error_when_satnogs_unreachable(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=False)  # type: ignore[method-assign]
        sync_names_mock = AsyncMock(return_value={"updated": 0, "skipped": 0})
        w._transmitter_manager.sync_satellite_names = sync_names_mock  # type: ignore[method-assign]
        received: list[str] = []
        w._satnogs_status.connect(received.append)

        w._refresh_satellite_names_manual_sync()

        sync_names_mock.assert_not_awaited()
        assert "Cannot connect to SATNOGS" in received[-1]

    def test_bypasses_the_staleness_gate_and_syncs(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=True)  # type: ignore[method-assign]
        # A fresh cache would normally make the startup path skip its own
        # sync -- the manual handler must not even consult this.
        is_stale_mock = MagicMock(return_value=False)
        w._transmitter_manager.is_satellite_names_stale = is_stale_mock  # type: ignore[method-assign]
        sync_names_mock = AsyncMock(return_value={"updated": 5, "skipped": 1})
        w._transmitter_manager.sync_satellite_names = sync_names_mock  # type: ignore[method-assign]
        list_refresh_count = 0

        def _on_list_refresh() -> None:
            nonlocal list_refresh_count
            list_refresh_count += 1

        w._satellite_list_refresh.connect(_on_list_refresh)
        received: list[str] = []
        w._satnogs_status.connect(received.append)

        w._refresh_satellite_names_manual_sync()

        is_stale_mock.assert_not_called()
        sync_names_mock.assert_awaited_once()
        assert list_refresh_count == 1
        assert "5" in received[-1] and "1" in received[-1]

    def test_shows_failure_message_on_exception(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=True)  # type: ignore[method-assign]
        sync_names_mock = AsyncMock(side_effect=RuntimeError("boom"))
        w._transmitter_manager.sync_satellite_names = sync_names_mock  # type: ignore[method-assign]
        received: list[str] = []
        w._satnogs_status.connect(received.append)

        w._refresh_satellite_names_manual_sync()

        assert "RuntimeError" in received[-1]

    def test_menu_action_starts_the_background_sync(self, qtbot, db, tle_manager) -> None:
        """_on_sync_satellite_names() (the menu click handler) must kick off
        _refresh_satellite_names_manual_sync() in a background thread, not
        run it (and its network calls) directly on the UI thread."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db, tle_manager)

        with (
            patch.object(w, "_refresh_satellite_names_manual_sync") as target_mock,
            patch("ui.main_window.threading.Thread") as mock_thread_cls,
        ):
            mock_thread = mock_thread_cls.return_value
            w._on_sync_satellite_names()

        mock_thread_cls.assert_called_once()
        _, kwargs = mock_thread_cls.call_args
        assert kwargs["target"] == target_mock
        assert kwargs["daemon"] is True
        mock_thread.start.assert_called_once()


# ---------------------------------------------------------------------------
# MainWindow
# ---------------------------------------------------------------------------


class TestMainWindow:
    """MainWindow の UI 構造・動作テスト。"""

    def _make_window(self, qtbot, db: sqlite3.Connection, tle_manager: TLEManager) -> MainWindow:
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def test_create(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w is not None

    def test_window_title_contains_app_name(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert "FBSAT59" in w.windowTitle()

    def test_has_tab_widget_with_four_tabs(self, qtbot, db, tle_manager) -> None:
        # Tab count is 7: Dashboard, World Map, Radar, Pass Chart, Group Pass Chart,
        # Radio Control, SDR Control (hidden by default but still counted)
        w = self._make_window(qtbot, db, tle_manager)
        assert w._tab_widget is not None
        assert w._tab_widget.count() == 7

    def test_tab_has_world_map(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert isinstance(w._world_map, WorldMapView)

    def test_tab_has_radar_view(self, qtbot, db, tle_manager) -> None:
        from ui.radar_view import RadarView

        w = self._make_window(qtbot, db, tle_manager)
        assert isinstance(w._radar_view, RadarView)

    def test_tab_has_pass_chart(self, qtbot, db, tle_manager) -> None:
        from ui.pass_chart import PassChartView

        w = self._make_window(qtbot, db, tle_manager)
        assert isinstance(w._pass_chart, PassChartView)

    def test_tab_has_radio_control(self, qtbot, db, tle_manager) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = self._make_window(qtbot, db, tle_manager)
        assert isinstance(w._radio_control, RadioControlWidget)

    def test_has_satellite_list(self, qtbot, db, tle_manager) -> None:
        from PySide6.QtWidgets import QListWidget

        w = self._make_window(qtbot, db, tle_manager)
        assert isinstance(w._sat_list, QListWidget)

    def test_has_detail_panel(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert isinstance(w._detail_panel, SatDetailPanel)

    def test_has_pass_list(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert isinstance(w._pass_list, PassPanel)

    def test_timer_is_active(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._timer.isActive()

    def test_timer_interval_is_1000ms(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._timer.interval() == 1000

    def test_statusbar_qth_label_exists(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._qth_label is not None

    def test_statusbar_tle_label_exists(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._tle_label is not None

    def test_statusbar_url_label_exists(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._url_label is not None

    def test_statusbar_qr_button_exists(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._qr_button is not None

    def test_statusbar_rig_label_exists(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._rig_label is not None

    def test_menubar_has_file_menu(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        mb = w.menuBar()
        assert mb is not None
        titles = [mb.actions()[i].text() for i in range(len(mb.actions()))]
        assert any("File" in t for t in titles)

    def test_menubar_has_satellite_menu(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        mb = w.menuBar()
        assert mb is not None
        titles = [mb.actions()[i].text() for i in range(len(mb.actions()))]
        assert any("Satellite" in t for t in titles)

    def test_menubar_has_radio_menu(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        mb = w.menuBar()
        assert mb is not None
        titles = [mb.actions()[i].text() for i in range(len(mb.actions()))]
        assert any("Radio" in t for t in titles)

    def test_menubar_has_view_menu(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        mb = w.menuBar()
        assert mb is not None
        titles = [mb.actions()[i].text() for i in range(len(mb.actions()))]
        assert any("View" in t for t in titles)

    def test_menubar_has_help_menu(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        mb = w.menuBar()
        assert mb is not None
        titles = [mb.actions()[i].text() for i in range(len(mb.actions()))]
        assert any("Help" in t for t in titles)

    def test_satellite_list_populates_from_db(self, qtbot, populated_db) -> None:
        tm = TLEManager(populated_db)
        w = MainWindow(conn=populated_db, tle_manager=tm)
        qtbot.addWidget(w)
        idx = w._filter_combo.findText("All Satellites")
        w._filter_combo.setCurrentIndex(idx)
        assert w._sat_list.count() == 17  # 2 from populated_db + 14 community satellites + Moon

    def test_empty_db_gives_empty_satellite_list(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        idx = w._filter_combo.findText("All Satellites")
        w._filter_combo.setCurrentIndex(idx)
        assert w._sat_list.count() == 15  # 14 community satellites + Moon always loaded at startup

    def test_no_crash_with_none_engine(self, qtbot, db, tle_manager) -> None:
        w = MainWindow(conn=db, tle_manager=tle_manager, engine=None)
        qtbot.addWidget(w)
        w._on_tick()  # should not raise

    def test_no_crash_with_none_pass_predictor(self, qtbot, db, tle_manager) -> None:
        w = MainWindow(conn=db, tle_manager=tle_manager, pass_predictor=None)
        qtbot.addWidget(w)
        w._selected_norad = 25544
        w._refresh_passes()  # should not raise

    def test_web_url_empty_without_fastapi_app(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._web_server_url == ""
        assert w._url_label.text() == ""

    def test_web_server_is_none_without_fastapi_app(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._web_server is None

    def test_close_stops_timer(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._timer.isActive()
        w.close()
        assert not w._timer.isActive()

    def test_on_sat_selected_negative_row_clears(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        w._selected_norad = 25544
        w._on_sat_selected(-1)
        assert w._selected_norad is None

    def test_all_norads_populated(self, qtbot, populated_db) -> None:
        tm = TLEManager(populated_db)
        w = MainWindow(conn=populated_db, tle_manager=tm)
        qtbot.addWidget(w)
        assert len(w._all_norads) == 16  # 2 from populated_db + 14 community satellites

    def test_on_tick_no_crash_empty_db(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        w._on_tick()  # should not raise with empty DB

    def test_edit_transmitter_warns_when_no_list_selection(self, qtbot, db, tle_manager) -> None:
        """Edit Transmitter: sat_list に選択がなければ警告を表示する。"""
        from unittest.mock import patch

        w = self._make_window(qtbot, db, tle_manager)
        w._selected_norad = 25544  # stale value — should be ignored
        w._sat_list.clearSelection()
        with patch("ui.main_window.QMessageBox.warning") as mock_warn:
            w._on_edit_transmitter()
        mock_warn.assert_called_once()

    def test_delete_transmitter_warns_when_no_list_selection(self, qtbot, db, tle_manager) -> None:
        """Delete Transmitter: sat_list に選択がなければ警告を表示する。"""
        from unittest.mock import patch

        w = self._make_window(qtbot, db, tle_manager)
        w._selected_norad = 25544  # stale value — should be ignored
        w._sat_list.clearSelection()
        with patch("ui.main_window.QMessageBox.warning") as mock_warn:
            w._on_delete_transmitter()
        mock_warn.assert_called_once()


class TestHideSatellite:
    """Hide Satellite 機能のテスト。"""

    def _make_window(self, qtbot, db: sqlite3.Connection, tle_manager: TLEManager) -> MainWindow:
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def test_set_hidden_updates_db(self, qtbot, populated_db) -> None:
        """_set_hidden(True) で is_hidden=1 がDBに保存される。"""
        tle_manager = TLEManager(populated_db)
        w = self._make_window(qtbot, populated_db, tle_manager)
        w._set_hidden(25544, True)
        row = populated_db.execute(
            "SELECT is_hidden FROM satellites WHERE norad_cat_id = ?", (25544,)
        ).fetchone()
        assert row["is_hidden"] == 1

    def test_set_hidden_false_unhides(self, qtbot, populated_db) -> None:
        """_set_hidden(False) で is_hidden=0 に戻る。"""
        tle_manager = TLEManager(populated_db)
        populated_db.execute("UPDATE satellites SET is_hidden = 1 WHERE norad_cat_id = ?", (25544,))
        populated_db.commit()
        w = self._make_window(qtbot, populated_db, tle_manager)
        w._set_hidden(25544, False)
        row = populated_db.execute(
            "SELECT is_hidden FROM satellites WHERE norad_cat_id = ?", (25544,)
        ).fetchone()
        assert row["is_hidden"] == 0

    def test_hidden_satellite_not_in_all_filter(self, qtbot, populated_db) -> None:
        """is_hidden=1 の衛星は 'All Satellites' フィルターに表示されない。"""
        tle_manager = TLEManager(populated_db)
        populated_db.execute("UPDATE satellites SET is_hidden = 1 WHERE norad_cat_id = ?", (25544,))
        populated_db.commit()
        w = self._make_window(qtbot, populated_db, tle_manager)
        from PySide6.QtCore import Qt

        w._filter_combo.setCurrentText("All Satellites")
        role = Qt.ItemDataRole.UserRole
        norads = [w._sat_list.item(i).data(role) for i in range(w._sat_list.count())]
        assert 25544 not in norads

    def test_hidden_filter_shows_only_hidden(self, qtbot, populated_db) -> None:
        """'Hidden' フィルターでは is_hidden=1 の衛星だけが表示される。"""
        from PySide6.QtCore import Qt

        tle_manager = TLEManager(populated_db)
        populated_db.execute("UPDATE satellites SET is_hidden = 1 WHERE norad_cat_id = ?", (25544,))
        populated_db.commit()
        w = self._make_window(qtbot, populated_db, tle_manager)
        w._filter_combo.setCurrentText("Hidden")
        assert w._sat_list.count() == 1
        assert w._sat_list.item(0).data(Qt.ItemDataRole.UserRole) == 25544

    def test_search_surfaces_system_hidden_satellite(self, qtbot, populated_db) -> None:
        """is_hidden=2 の衛星も、検索クエリがあれば "(Hidden)" 付きで見つかる。"""
        from PySide6.QtCore import Qt

        tle_manager = TLEManager(populated_db)
        populated_db.execute("UPDATE satellites SET is_hidden = 2 WHERE norad_cat_id = ?", (25544,))
        populated_db.commit()
        w = self._make_window(qtbot, populated_db, tle_manager)
        w._filter_combo.setCurrentText("All Satellites")
        w._search_box.setText("zarya")
        w._apply_filter()
        role = Qt.ItemDataRole.UserRole
        norads = [w._sat_list.item(i).data(role) for i in range(w._sat_list.count())]
        assert 25544 in norads
        idx = norads.index(25544)
        assert "(Hidden)" in w._sat_list.item(idx).text()

    def test_search_surfaces_user_hidden_satellite(self, qtbot, populated_db) -> None:
        """is_hidden=1 の衛星も、検索クエリがあれば見つかる。"""
        from PySide6.QtCore import Qt

        tle_manager = TLEManager(populated_db)
        populated_db.execute("UPDATE satellites SET is_hidden = 1 WHERE norad_cat_id = ?", (25544,))
        populated_db.commit()
        w = self._make_window(qtbot, populated_db, tle_manager)
        w._filter_combo.setCurrentText("All Satellites")
        w._search_box.setText("zarya")
        w._apply_filter()
        role = Qt.ItemDataRole.UserRole
        norads = [w._sat_list.item(i).data(role) for i in range(w._sat_list.count())]
        assert 25544 in norads

    def test_no_search_query_still_hides_system_hidden(self, qtbot, populated_db) -> None:
        """検索クエリが空なら is_hidden=2 の衛星は従来通り表示されない。"""
        from PySide6.QtCore import Qt

        tle_manager = TLEManager(populated_db)
        populated_db.execute("UPDATE satellites SET is_hidden = 2 WHERE norad_cat_id = ?", (25544,))
        populated_db.commit()
        w = self._make_window(qtbot, populated_db, tle_manager)
        w._filter_combo.setCurrentText("All Satellites")
        w._search_box.setText("")
        w._apply_filter()
        role = Qt.ItemDataRole.UserRole
        norads = [w._sat_list.item(i).data(role) for i in range(w._sat_list.count())]
        assert 25544 not in norads

    def test_hide_satellite_warns_when_no_selection(self, qtbot, db, tle_manager) -> None:
        """Hide Satellite: sat_list に選択がなければ警告を表示する。"""
        from unittest.mock import patch

        w = self._make_window(qtbot, db, tle_manager)
        w._sat_list.clearSelection()
        with patch("ui.main_window.QMessageBox.warning") as mock_warn:
            w._on_hide_satellite()
        mock_warn.assert_called_once()

    def test_system_hidden_not_in_all_filter(self, qtbot, populated_db) -> None:
        """is_hidden=2 の衛星は 'All Satellites' フィルターに表示されない。"""
        from PySide6.QtCore import Qt

        tle_manager = TLEManager(populated_db)
        populated_db.execute("UPDATE satellites SET is_hidden = 2 WHERE norad_cat_id = ?", (25544,))
        populated_db.commit()
        w = self._make_window(qtbot, populated_db, tle_manager)
        w._filter_combo.setCurrentText("All Satellites")
        role = Qt.ItemDataRole.UserRole
        norads = [w._sat_list.item(i).data(role) for i in range(w._sat_list.count())]
        assert 25544 not in norads

    def test_system_hidden_not_in_hidden_filter(self, qtbot, populated_db) -> None:
        """is_hidden=2 の衛星は 'Hidden' フィルターにも表示されない。"""
        from PySide6.QtCore import Qt

        tle_manager = TLEManager(populated_db)
        populated_db.execute("UPDATE satellites SET is_hidden = 2 WHERE norad_cat_id = ?", (25544,))
        populated_db.commit()
        w = self._make_window(qtbot, populated_db, tle_manager)
        w._filter_combo.setCurrentText("Hidden")
        role = Qt.ItemDataRole.UserRole
        norads = [w._sat_list.item(i).data(role) for i in range(w._sat_list.count())]
        assert 25544 not in norads


class TestAutoHideFollowedSatellites:
    """norad_follow_id による衛星自動非表示のテスト。"""

    def _run(self, coro):  # type: ignore[no-untyped-def]
        import asyncio

        return asyncio.run(coro)

    def _make_mock_client(self, payload):  # type: ignore[no-untyped-def]
        from unittest.mock import AsyncMock, MagicMock

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = payload
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)
        return mock_client

    def test_norad_follow_id_sets_is_hidden_2(self, db: sqlite3.Connection) -> None:
        """norad_follow_id が異なる衛星は is_hidden=2 に自動設定される。"""
        from unittest.mock import patch

        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT INTO satellites (norad_cat_id, name) VALUES (98325, 'TMP-SAT')")
        db.commit()
        mgr = TransmitterManager(db)
        payload = [
            {
                "norad_cat_id": 98325,
                "name": "TMP-SAT",
                "status": "alive",
                "norad_follow_id": 68795,
            }
        ]
        with patch(
            "data.transmitter_manager.httpx.AsyncClient",
            return_value=self._make_mock_client(payload),
        ):
            self._run(mgr.sync_satellite_names())

        row = db.execute("SELECT is_hidden FROM satellites WHERE norad_cat_id = 98325").fetchone()
        assert row["is_hidden"] == 2

    def test_no_norad_follow_id_stays_visible(self, db: sqlite3.Connection) -> None:
        """norad_follow_id が無い衛星は is_hidden が変わらない。"""
        from unittest.mock import patch

        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT INTO satellites (norad_cat_id, name) VALUES (25544, 'ISS')")
        db.commit()
        mgr = TransmitterManager(db)
        payload = [{"norad_cat_id": 25544, "name": "ISS (ZARYA)", "status": "alive"}]
        with patch(
            "data.transmitter_manager.httpx.AsyncClient",
            return_value=self._make_mock_client(payload),
        ):
            self._run(mgr.sync_satellite_names())

        row = db.execute("SELECT is_hidden FROM satellites WHERE norad_cat_id = 25544").fetchone()
        assert row["is_hidden"] == 0

    def test_norad_follow_id_same_as_norad_not_hidden(self, db: sqlite3.Connection) -> None:
        """norad_follow_id が norad_cat_id と同じ場合は自動非表示にならない。"""
        from unittest.mock import patch

        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT INTO satellites (norad_cat_id, name) VALUES (25544, 'ISS')")
        db.commit()
        mgr = TransmitterManager(db)
        payload = [
            {
                "norad_cat_id": 25544,
                "name": "ISS (ZARYA)",
                "status": "alive",
                "norad_follow_id": 25544,
            }
        ]
        with patch(
            "data.transmitter_manager.httpx.AsyncClient",
            return_value=self._make_mock_client(payload),
        ):
            self._run(mgr.sync_satellite_names())

        row = db.execute("SELECT is_hidden FROM satellites WHERE norad_cat_id = 25544").fetchone()
        assert row["is_hidden"] == 0


class TestOrphanSatelliteAutoHide:
    """孤立衛星（transmitter=0件・status=unknown）の自動非表示テスト。"""

    def _run(self, coro):  # type: ignore[no-untyped-def]
        import asyncio

        return asyncio.run(coro)

    def _make_mock_client(self, payload):  # type: ignore[no-untyped-def]
        from unittest.mock import AsyncMock, MagicMock

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = payload
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)
        return mock_client

    def test_orphan_unknown_gets_hidden(self, db: sqlite3.Connection) -> None:
        """transmitter=0件・status=unknownの孤立衛星は is_hidden=2 になる。"""
        from unittest.mock import patch

        from data.transmitter_manager import TransmitterManager

        # 孤立衛星: transmitter なし・status='unknown'（デフォルト）
        db.execute("INSERT INTO satellites (norad_cat_id, name) VALUES (99999, 'Mode U - Orphan')")
        db.commit()
        mgr = TransmitterManager(db)

        with patch(
            "data.transmitter_manager.httpx.AsyncClient",
            return_value=self._make_mock_client([]),
        ):
            self._run(mgr.sync_from_satnogs())

        row = db.execute("SELECT is_hidden FROM satellites WHERE norad_cat_id = 99999").fetchone()
        assert row["is_hidden"] == 2

    def test_satellite_with_transmitter_not_hidden(self, db: sqlite3.Connection) -> None:
        """transmitter が存在する衛星は孤立判定されない。"""
        from unittest.mock import patch

        from data.transmitter_manager import TransmitterManager

        db.execute(
            "INSERT INTO satellites (norad_cat_id, name, status) VALUES (25544, 'ISS', 'alive')"
        )
        db.commit()
        mgr = TransmitterManager(db)

        # transmitter を1件追加
        payload = [
            {
                "uuid": "uuid-iss-fm",
                "norad_cat_id": 25544,
                "description": "ISS FM",
                "downlink_low": 145800000,
                "mode": "FM",
                "alive": True,
            }
        ]
        with patch(
            "data.transmitter_manager.httpx.AsyncClient",
            return_value=self._make_mock_client(payload),
        ):
            self._run(mgr.sync_from_satnogs())

        row = db.execute("SELECT is_hidden FROM satellites WHERE norad_cat_id = 25544").fetchone()
        assert row["is_hidden"] == 0

    def test_alive_satellite_without_transmitter_not_hidden(self, db: sqlite3.Connection) -> None:
        """status='alive' の衛星は transmitter がなくても自動非表示にならない。"""
        from unittest.mock import patch

        from data.transmitter_manager import TransmitterManager

        db.execute(
            "INSERT INTO satellites (norad_cat_id, name, status)"
            " VALUES (55555, 'ALIVE-SAT', 'alive')"
        )
        db.commit()
        mgr = TransmitterManager(db)

        with patch(
            "data.transmitter_manager.httpx.AsyncClient",
            return_value=self._make_mock_client([]),
        ):
            self._run(mgr.sync_from_satnogs())

        row = db.execute("SELECT is_hidden FROM satellites WHERE norad_cat_id = 55555").fetchone()
        assert row["is_hidden"] == 0


class TestStatusInheritanceFromNoradFollowId:
    """norad_follow_id による status 引き継ぎテスト。"""

    def _run(self, coro):  # type: ignore[no-untyped-def]
        import asyncio

        return asyncio.run(coro)

    def _make_mock_client(self, payload):  # type: ignore[no-untyped-def]
        from unittest.mock import AsyncMock, MagicMock

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = payload
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)
        return mock_client

    def test_alive_status_propagated_to_follow_target(self, db: sqlite3.Connection) -> None:
        """remnant(alive) の status が follow 先(unknown) に伝播する。"""
        from unittest.mock import patch

        from data.transmitter_manager import TransmitterManager

        # 仮NORAD(98325)とfollow先の正式NORAD(68795)を登録
        db.execute(
            "INSERT INTO satellites (norad_cat_id, name, status)"
            " VALUES (98325, 'OrigamiSat-2-temp', 'unknown')"
        )
        db.execute(
            "INSERT INTO satellites (norad_cat_id, name, status)"
            " VALUES (68795, 'ORIGAMISAT-2', 'unknown')"
        )
        db.commit()
        mgr = TransmitterManager(db)

        payload = [
            {
                "norad_cat_id": 98325,
                "name": "OrigamiSat-2",
                "status": "alive",
                "norad_follow_id": 68795,
            }
        ]
        with patch(
            "data.transmitter_manager.httpx.AsyncClient",
            return_value=self._make_mock_client(payload),
        ):
            self._run(mgr.sync_satellite_names())

        row = db.execute("SELECT status FROM satellites WHERE norad_cat_id = 68795").fetchone()
        assert row["status"] == "alive"

    def test_dead_status_propagated_to_follow_target(self, db: sqlite3.Connection) -> None:
        """remnant(dead) の status が follow 先(unknown) に伝播する。"""
        from unittest.mock import patch

        from data.transmitter_manager import TransmitterManager

        db.execute(
            "INSERT INTO satellites (norad_cat_id, name, status)"
            " VALUES (11111, 'OLD-SAT-temp', 'unknown')"
        )
        db.execute(
            "INSERT INTO satellites (norad_cat_id, name, status)"
            " VALUES (22222, 'OLD-SAT', 'unknown')"
        )
        db.commit()
        mgr = TransmitterManager(db)

        payload = [
            {
                "norad_cat_id": 11111,
                "name": "Old Sat",
                "status": "re-entered",
                "norad_follow_id": 22222,
            }
        ]
        with patch(
            "data.transmitter_manager.httpx.AsyncClient",
            return_value=self._make_mock_client(payload),
        ):
            self._run(mgr.sync_satellite_names())

        row = db.execute("SELECT status FROM satellites WHERE norad_cat_id = 22222").fetchone()
        assert row["status"] == "dead"

    def test_follow_target_alive_not_overwritten_by_unknown(self, db: sqlite3.Connection) -> None:
        """follow 先がすでに alive なら unknown の remnant で上書きされない。"""
        from unittest.mock import patch

        from data.transmitter_manager import TransmitterManager

        db.execute(
            "INSERT INTO satellites (norad_cat_id, name, status)"
            " VALUES (33333, 'SAT-temp', 'unknown')"
        )
        db.execute(
            "INSERT INTO satellites (norad_cat_id, name, status)"
            " VALUES (44444, 'SAT-official', 'alive')"
        )
        db.commit()
        mgr = TransmitterManager(db)

        payload = [
            {
                "norad_cat_id": 33333,
                "name": "SAT future",
                "status": "future",  # → 'unknown'
                "norad_follow_id": 44444,
            }
        ]
        with patch(
            "data.transmitter_manager.httpx.AsyncClient",
            return_value=self._make_mock_client(payload),
        ):
            self._run(mgr.sync_satellite_names())

        row = db.execute("SELECT status FROM satellites WHERE norad_cat_id = 44444").fetchone()
        assert row["status"] == "alive"


class TestOverwriteProtection:
    """manual_override / Overwrite Protection の動作テスト。"""

    def test_add_manual_transmitter_default_override_true(self, db: sqlite3.Connection) -> None:
        """add_manual_transmitter はデフォルトで manual_override=1 を保存する。"""
        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT OR IGNORE INTO satellites (norad_cat_id, name) VALUES (25544, 'ISS')")
        db.commit()
        mgr = TransmitterManager(db)
        uid = mgr.add_manual_transmitter(25544, "ISS FM", 145_800_000, "FM")
        row = db.execute(
            "SELECT manual_override FROM transmitters WHERE uuid = ?", (uid,)
        ).fetchone()
        assert row["manual_override"] == 1

    def test_add_manual_transmitter_override_false(self, db: sqlite3.Connection) -> None:
        """manual_override=False を指定すると 0 で保存される。"""
        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT OR IGNORE INTO satellites (norad_cat_id, name) VALUES (25544, 'ISS')")
        db.commit()
        mgr = TransmitterManager(db)
        uid = mgr.add_manual_transmitter(25544, "ISS FM", 145_800_000, "FM", manual_override=False)
        row = db.execute(
            "SELECT manual_override FROM transmitters WHERE uuid = ?", (uid,)
        ).fetchone()
        assert row["manual_override"] == 0

    def test_update_transmitter_can_set_override_false(self, db: sqlite3.Connection) -> None:
        """update_transmitter で manual_override=0 に変更できる。"""
        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT OR IGNORE INTO satellites (norad_cat_id, name) VALUES (25544, 'ISS')")
        db.commit()
        mgr = TransmitterManager(db)
        uid = mgr.add_manual_transmitter(25544, "ISS FM", 145_800_000, "FM")
        mgr.update_transmitter(uid, notes="updated", manual_override=0)
        row = db.execute(
            "SELECT manual_override FROM transmitters WHERE uuid = ?", (uid,)
        ).fetchone()
        assert row["manual_override"] == 0

    def test_update_transmitter_without_override_keeps_existing(
        self, db: sqlite3.Connection
    ) -> None:
        """update_transmitter に manual_override を渡さない場合、既存値が維持される。"""
        from data.transmitter_manager import TransmitterManager

        db.execute("INSERT OR IGNORE INTO satellites (norad_cat_id, name) VALUES (25544, 'ISS')")
        db.commit()
        mgr = TransmitterManager(db)
        uid = mgr.add_manual_transmitter(25544, "ISS FM", 145_800_000, "FM")
        mgr.update_transmitter(uid, notes="changed")
        row = db.execute(
            "SELECT manual_override FROM transmitters WHERE uuid = ?", (uid,)
        ).fetchone()
        assert row["manual_override"] == 1

    def test_transmitter_dialog_overwrite_check_default_true(self, qtbot, db) -> None:
        """TransmitterDialog の Overwrite protection チェックボックスはデフォルト ON。"""
        from data.transmitter_manager import TransmitterManager
        from ui.transmitter_dialog import TransmitterDialog

        mgr = TransmitterManager(db)
        w = TransmitterDialog(mgr, norad_cat_id=25544)
        qtbot.addWidget(w)
        assert hasattr(w, "_overwrite_check")
        assert w._overwrite_check.isChecked()

    def test_transmitter_dialog_prefills_override_false(self, qtbot, db) -> None:
        """manual_override=0 のレコードを編集するとチェックボックスが OFF になる。"""
        from data.transmitter_manager import TransmitterManager
        from ui.transmitter_dialog import TransmitterDialog

        mgr = TransmitterManager(db)
        existing = {
            "uuid": "manual-test",
            "norad_cat_id": 25544,
            "description": "ISS FM",
            "type": "Transponder",
            "downlink_low": 145_800_000,
            "downlink_high": None,
            "uplink_low": None,
            "uplink_high": None,
            "mode": "FM",
            "invert": False,
            "ctcss_tone": None,
            "ctcss_tone_type": None,
            "notes": "",
            "manual_override": 0,
        }
        w = TransmitterDialog(mgr, existing=existing)
        qtbot.addWidget(w)
        assert not w._overwrite_check.isChecked()


class TestCycleSetting:
    """Cycle プルダウンと QTimer 連携テスト。"""

    def test_cycle_combo_exists_and_default(self, qtbot, db) -> None:
        """RadioControlWidget に _cycle_combo が存在しデフォルト 1000ms。"""
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert hasattr(w, "_cycle_combo")
        assert w._cycle_combo.currentData() == 1000

    def test_cycle_combo_choices(self, qtbot, db) -> None:
        """Cycle プルダウンの選択肢が 3000/2000/1000/500ms の4つ。"""
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        choices = {w._cycle_combo.itemData(i) for i in range(w._cycle_combo.count())}
        assert choices == {3000, 2000, 1000, 500}

    def test_rotator_cycle_combo_choices(self, qtbot, db) -> None:
        """Rotator Cycle プルダウンの選択肢が 5000/4000/3000/2000/1000ms の5つ（既定 1000ms）。"""
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        combo = w._rotator_cycle_combo
        assert [combo.itemData(i) for i in range(combo.count())] == [5000, 4000, 3000, 2000, 1000]
        assert combo.currentData() == 1000

    def test_set_cycle_updates_combo(self, qtbot, db) -> None:
        """set_cycle() がプルダウンを更新する（シグナル発火なし）。"""
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        received = []
        w.cycle_changed.connect(received.append)
        w.set_cycle(500)
        assert w._cycle_combo.currentData() == 500
        assert received == []  # blockSignals により発火しない

    def test_cycle_changed_signal_emitted(self, qtbot, db) -> None:
        """プルダウン変更時に cycle_changed シグナルが emit される。"""
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        received = []
        w.cycle_changed.connect(received.append)
        w._cycle_combo.setCurrentIndex(w._cycle_combo.findData(2000))
        assert 2000 in received

    def test_cycle_saved_to_db(self, qtbot, db) -> None:
        """cycle 変更が DB に rig_cycle_ms キーで保存される。"""
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        w._on_cycle_changed(2000)
        row = db.execute("SELECT value FROM app_settings WHERE key = 'rig_cycle_ms'").fetchone()
        assert row is not None
        assert int(row["value"]) == 2000

    def test_cycle_loaded_from_db(self, qtbot, db) -> None:
        """DB に rig_cycle_ms がある場合、起動時に DopplerWorker と UI に反映される。

        rig_cycle_ms は self._timer（表示更新用、常に1秒固定 — see
        test_timer_interval_is_1000ms）ではなく self._doppler_worker の
        間隔を制御する（2026-07-10、Doppler独立スレッド化）。
        """
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        db.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('rig_cycle_ms', '500')"
        )
        db.commit()
        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        assert w._doppler_worker._interval_s == 0.5
        assert w._timer.interval() == 1000
        assert w._radio_control._cycle_combo.currentData() == 500


class TestTuneLockButtons:
    """T（Tune）/ L（Lock）ボタンテスト。"""

    def test_tune_btn_exists(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert hasattr(w, "_tune_btn")

    def test_lock_btn_exists_and_checkable(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert hasattr(w, "_lock_btn")
        assert w._lock_btn.isCheckable()

    def test_tune_btn_emits_signal(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        received = []
        w.tune_requested.connect(lambda: received.append(True))
        w._tune_btn.click()
        assert received == [True]

    def test_lock_btn_emits_signal(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        received = []
        w.lock_changed.connect(received.append)
        w._lock_btn.setChecked(True)
        assert True in received

    def test_tune_resets_override(self, qtbot, db) -> None:
        """Tune 押下で _tune_dl_override / _tune_ul_override がセットされる。"""
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        w._current_transmitter = {
            "downlink_low": 145_800_000,
            "downlink_high": 145_950_000,
            "uplink_low": 435_000_000,
            "uplink_high": 435_150_000,
            "invert": False,
        }
        w._on_tune_requested()
        assert w._tune_dl_override == (145_800_000 + 145_950_000) / 2
        assert w._tune_ul_override == (435_000_000 + 435_150_000) / 2

    def test_tune_preserves_rx_offset_but_resets_dial_feedback(self, qtbot, db) -> None:
        """GitHub Issue #18: T discards Lock's in-session dial-feedback
        offset but keeps the saved per-transponder rx_offset_hz -- pressing
        T is meant to land on the *corrected* band centre (this is what
        lets T replace re-finding the frequency by ear/RIT at AOS), not the
        raw catalog centre. UL is untouched (rx_offset_hz is DL-only, v1)."""
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        w._dial_feedback_offset_hz = 999.0
        w._current_transmitter = {
            "downlink_low": 145_800_000,
            "downlink_high": 145_950_000,
            "uplink_low": 435_000_000,
            "uplink_high": 435_150_000,
            "invert": False,
            "rx_offset_hz": 500.0,
        }
        w._on_tune_requested()
        assert w._dial_feedback_offset_hz == 0.0
        assert w._tune_dl_override == (145_800_000 + 145_950_000) / 2 + 500.0
        assert w._tune_ul_override == (435_000_000 + 435_150_000) / 2

    def test_tune_applies_ul_offset(self, qtbot, db) -> None:
        """T lands UL on the offset-corrected centre, like DL."""
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        w = MainWindow(conn=db, tle_manager=TLEManager(db))
        qtbot.addWidget(w)
        w._current_transmitter = {
            "downlink_low": 435_612_000,
            "downlink_high": None,
            "uplink_low": 145_993_000,
            "uplink_high": None,
            "invert": True,
            "ul_offset_hz": -2400.0,
        }
        w._on_tune_requested()
        assert w._tune_ul_override == 145_993_000 - 2400.0
        assert w._tune_dl_override == 435_612_000

    def test_on_ul_offset_changed_updates_dict_and_db(self, qtbot, db) -> None:
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        db.execute("INSERT INTO satellites (norad_cat_id, name) VALUES (44909, 'RS-44')")
        db.execute(
            "INSERT INTO transmitters (uuid, norad_cat_id, description, uplink_low, source) "
            "VALUES ('ul-x', 44909, 'FT4', 145993000, 'manual')"
        )
        db.commit()
        w = MainWindow(conn=db, tle_manager=TLEManager(db))
        qtbot.addWidget(w)
        w._current_transmitter = {"uuid": "ul-x", "uplink_low": 145_993_000}
        w._on_ul_offset_changed(-2400.0)
        assert w._current_transmitter["ul_offset_hz"] == -2400.0
        row = db.execute("SELECT ul_offset_hz FROM transmitters WHERE uuid='ul-x'").fetchone()
        assert row[0] == -2400.0

    def test_ul_offset_spin_syncs_and_emits(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert w._ul_offset_spin.isEnabled() is False
        received: list[float] = []
        w.ul_offset_changed.connect(received.append)
        w.set_transmitters([{"description": "FT4", "rx_offset_hz": 0.0, "ul_offset_hz": -2400.0}])
        assert w._ul_offset_spin.isEnabled() is True
        assert w._ul_offset_spin.value() == -2400
        assert received == []  # programmatic sync does not emit
        w._ul_offset_spin.setValue(-2300)
        assert received == [-2300.0]

    def test_lock_flag_updated(self, qtbot, db) -> None:
        """Lock ボタントグルで _trsp_lock フラグが更新される。"""
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        assert w._trsp_lock is False
        w._on_lock_changed(True)
        assert w._trsp_lock is True
        w._on_lock_changed(False)
        assert w._trsp_lock is False

    def test_toggle_lock_flips_checked_state_and_emits(self, qtbot) -> None:
        """RadioControlWidget.toggle_lock() (used by MainWindow's Ctrl+L
        hotkey, GitHub Issue #14) flips _lock_btn the same way a real click
        would, including emitting lock_changed."""
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        received = []
        w.lock_changed.connect(received.append)

        assert w._lock_btn.isChecked() is False
        w.toggle_lock()
        assert w._lock_btn.isChecked() is True
        w.toggle_lock()
        assert w._lock_btn.isChecked() is False
        assert received == [True, False]

    def test_ctrl_l_shortcut_toggles_lock(self, qtbot, db) -> None:
        """MainWindow wires Ctrl+L to RadioControlWidget.toggle_lock()
        (GitHub Issue #14: operator's hands are on the rig's VFO knob, not
        the mouse, while manually retuning)."""
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)

        assert w._trsp_lock is False
        w._lock_shortcut.activated.emit()
        assert w._trsp_lock is True
        w._lock_shortcut.activated.emit()
        assert w._trsp_lock is False

    # -- Offset spinbox (GitHub Issue #18): RadioControlWidget-level behavior --

    def test_offset_spin_exists_and_disabled_without_transponder(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert hasattr(w, "_offset_spin")
        assert w._offset_spin.isEnabled() is False
        assert w._offset_spin.value() == 0

    def test_offset_spin_range_is_10000hz(self, qtbot) -> None:
        """GitHub Issue #20 follow-up: raised from the original 5000Hz --
        AO-73's real-world TCXO drift alone was reported at ~9500Hz, leaving
        no headroom under the old limit."""
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        assert w._offset_spin.minimum() == -10000
        assert w._offset_spin.maximum() == 10000

    def test_offset_spin_syncs_from_set_transmitters(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_transmitters([{"description": "Beacon", "rx_offset_hz": 250.0}])
        assert w._offset_spin.isEnabled() is True
        assert w._offset_spin.value() == 250

    def test_offset_spin_syncs_on_xpdr_combo_change(self, qtbot) -> None:
        """Switching transponders on the same satellite must show that
        transponder's own saved offset, not the previous selection's."""
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_transmitters(
            [
                {"description": "Beacon", "rx_offset_hz": 250.0},
                {"description": "Repeater", "rx_offset_hz": -75.0},
            ]
        )
        assert w._offset_spin.value() == 250
        w._xpdr_combo.setCurrentIndex(1)
        assert w._offset_spin.value() == -75

    def test_offset_spin_missing_key_defaults_to_zero(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_transmitters([{"description": "No offset column yet"}])
        assert w._offset_spin.value() == 0

    def test_offset_spin_programmatic_sync_does_not_emit(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        received: list[float] = []
        w.rx_offset_changed.connect(received.append)
        w.set_transmitters([{"description": "Beacon", "rx_offset_hz": 250.0}])
        assert received == []

    def test_offset_spin_user_edit_emits_signal(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_transmitters([{"description": "Beacon", "rx_offset_hz": 0.0}])
        received: list[float] = []
        w.rx_offset_changed.connect(received.append)
        w._offset_spin.setValue(-1240)
        assert received == [-1240.0]

    def test_clear_satellite_resets_offset_spin(self, qtbot) -> None:
        from ui.radio_control_widget import RadioControlWidget

        w = RadioControlWidget()
        qtbot.addWidget(w)
        w.set_transmitters([{"description": "Beacon", "rx_offset_hz": 250.0}])
        w.clear_satellite()
        assert w._offset_spin.isEnabled() is False
        assert w._offset_spin.value() == 0


class TestLockDialFeedback:
    """Lock (L button) dial feedback: _lock_watch_cycle() (pre-Connect) and
    the _rig_send()/_doppler_cycle() integration for the connected case.

    Design (2026-07-16, confirmed live against an FTX-1F, RS-44 and JO-97
    passes): while Lock is on, DL is under the operator's SOLE manual
    control -- the software only reads it (never writes it) each cycle,
    and derives UL directly from that reading. An earlier design kept
    actively writing DL (with a detected delta folded in) even while Lock
    was on; that periodically reasserted an absolute DL frequency computed
    from a read taken one CAT round trip (~150-300ms) earlier, which
    visibly fought the operator's real-time VFO motion -- any further
    turning between that read and the following write got overwritten
    mid-gesture, reported live as "the frequency reverts even while I'm
    still turning the dial, I can't even tell how far I turned it". The
    only way to stop competing with the operator for control of DL is to
    stop writing it at all while Lock is on.

    The manual-retune offset is recomputed directly from each fresh
    reading (offset = live_dl - dl_baseline) rather than accumulated
    incrementally against a "last written" tracker -- simpler and safer
    now that DL is never written, since there is no "did our own write
    actually land" ambiguity to get out of sync over (that ambiguity was
    the root cause of an earlier bug where ordinary sub-1Hz-per-cycle
    Doppler drift got misdetected as manual retuning, because
    set_vfo_frequencies()'s own write throttle and MainWindow's separate
    tracker of "what we last wrote" could silently diverge).

    The offset persists across Lock ON/OFF toggles (confirmed explicitly
    with the user): turning Lock off must resume Doppler correction from
    wherever the operator left DL, not snap back to the pure nominal-based
    trajectory. It resets only on selecting a different transponder or
    pressing the T (Tune) button.

    Read mechanism and safety findings (V command corrupts the rig's
    actual Main/Sub role assignment; bare "f"/"i" is the only verified-safe
    read path; scoped to Yaesu-CAT NET-mode rigs only) were established via
    live hardware testing against an FTX-1F on 2026-07-15 and remain
    unchanged by this redesign.
    """

    def _make_window(self, qtbot, db):
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def _make_yaesu_rig(self, connected: bool):
        from rig.controller import HamlibNetController, RigState

        ctrl = HamlibNetController(host="localhost", port=4532, ctcss_method="ftx1")
        if connected:
            ctrl._sock = MagicMock()
            with ctrl._lock:
                ctrl._state = RigState.CONNECTED
        return ctrl

    def _make_ftx1_direct_rig(self, connected: bool):
        from rig.controller import HamlibDirectController, RigState

        ctrl = HamlibDirectController(model_id=1051, port="/dev/null")
        if connected:
            ctrl._rig = MagicMock()
            with ctrl._lock:
                ctrl._state = RigState.CONNECTED
        return ctrl

    def _make_ft991_direct_rig(self, connected: bool):
        from rig.controller import HamlibDirectController, RigState

        ctrl = HamlibDirectController(model_id=1035, port="/dev/null")  # FT-991
        if connected:
            ctrl._rig = MagicMock()
            with ctrl._lock:
                ctrl._state = RigState.CONNECTED
        return ctrl

    def _make_ic705_direct_rig(self, connected: bool):
        from rig.controller import HamlibDirectController, RigState

        ctrl = HamlibDirectController(model_id=3085, port="/dev/null")  # IC-705
        if connected:
            ctrl._rig = MagicMock()
            with ctrl._lock:
                ctrl._state = RigState.CONNECTED
        return ctrl

    def _make_satmode_direct_rig(self, connected: bool):
        from rig.controller import HamlibDirectController, RigState

        ctrl = HamlibDirectController(model_id=3081, port="/dev/null")  # IC-9700
        if connected:
            ctrl._rig = MagicMock()
            with ctrl._lock:
                ctrl._state = RigState.CONNECTED
        # Simulate the common steady state (last write was DL/Main) so these
        # tests exercise the normal read path -- see
        # test_rig_send_direct_satmode_skips_read_when_last_write_was_ul for
        # the other side (last write was UL/Sub).
        ctrl._last_written_vfo = "Main"
        return ctrl

    def _fake_engine(self, rr: float):
        class _FakeEngine:
            def observe(self, norad: int) -> Observation:
                return Observation(
                    norad_cat_id=norad,
                    timestamp=datetime.now(UTC),
                    elevation_deg=45.0,
                    azimuth_deg=180.0,
                    range_km=1000.0,
                    range_rate_km_s=rr,
                    is_above_horizon=True,
                )

        return _FakeEngine()

    _TRANSMITTER = {
        "downlink_low": 145_800_000,
        "downlink_high": 145_950_000,
        "uplink_low": 435_000_000,
        "uplink_high": 435_150_000,
        "invert": False,
        "mode": "USB",
    }
    _TRANSMITTER_INVERTED = {**_TRANSMITTER, "invert": True}

    # -- _lock_watch_cycle(): pre-Connect, direct-computation polling --

    def test_lock_watch_noop_when_not_locked(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=False)
        rig.read_dl_ul_independent = MagicMock(return_value=(145_800_080.0, 435_000_000.0))
        w._rig_controller = rig
        w._trsp_lock = False
        w._lock_watch_cycle()
        rig.read_dl_ul_independent.assert_not_called()

    def test_lock_watch_noop_for_non_net_controller(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._rig_controller = MagicMock()  # not a HamlibNetController instance
        w._trsp_lock = True
        w._lock_watch_cycle()  # must not raise

    def test_lock_watch_noop_when_no_rig(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._rig_controller = None
        w._trsp_lock = True
        w._lock_watch_cycle()  # must not raise

    def test_lock_watch_noop_for_non_yaesu_cat(self, qtbot, db) -> None:
        """Scoped to ctcss_method 'ftx1'/'ft991' -- the only configuration
        verified live to support V-free frequency readback. Other NET rigs
        (satmode Icom, generic/IC-705) keep the existing Doppler-driven-
        only Lock behaviour and must not be touched by this poller."""
        from rig.controller import HamlibNetController

        w = self._make_window(qtbot, db)
        rig = HamlibNetController(host="localhost", port=4532, ctcss_method="icom_civ")
        rig.read_dl_ul_independent = MagicMock(return_value=(145_800_080.0, 435_000_000.0))
        w._rig_controller = rig
        w._trsp_lock = True
        w._lock_watch_cycle()
        rig.read_dl_ul_independent.assert_not_called()

    def test_lock_watch_noop_for_generic_net_hamlib(self, qtbot, db) -> None:
        """The generic NET "hamlib" bucket (2026-07-20) is connected-case
        only -- read_dl_ul_independent() itself still only supports
        "ftx1"/"ft991", so this pre-Connect poller must not even attempt
        it for a generic NET rig (avoids a misleading "read failed" log
        every cycle for a rig that was never eligible for this path)."""
        from rig.controller import HamlibNetController

        w = self._make_window(qtbot, db)
        rig = HamlibNetController(host="localhost", port=4532, ctcss_method="hamlib")
        rig.read_dl_ul_independent = MagicMock(return_value=(145_800_080.0, 435_000_000.0))
        w._rig_controller = rig
        w._trsp_lock = True
        w._lock_watch_cycle()
        rig.read_dl_ul_independent.assert_not_called()

    def test_lock_watch_noop_for_satmode_net(self, qtbot, db) -> None:
        """Satmode NET (2026-07-20) is connected-case only too, for the
        same reason as the generic "hamlib" bucket above."""
        from rig.controller import HamlibNetController

        w = self._make_window(qtbot, db)
        rig = HamlibNetController(
            host="localhost", port=4532, ctcss_method="hamlib", is_satmode_rig=True
        )
        rig.read_dl_ul_independent = MagicMock(return_value=(145_800_080.0, 435_000_000.0))
        w._rig_controller = rig
        w._trsp_lock = True
        w._lock_watch_cycle()
        rig.read_dl_ul_independent.assert_not_called()

    def test_lock_watch_noop_once_connected(self, qtbot, db) -> None:
        """The connected case is handled by _rig_send() on the Doppler
        cycle's own cadence -- this method must do nothing once connected,
        not even a read."""
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=True)
        rig.read_dl_ul_independent = MagicMock(return_value=(145_800_080.0, 435_000_000.0))
        w._rig_controller = rig
        w._trsp_lock = True
        w._lock_watch_cycle()
        rig.read_dl_ul_independent.assert_not_called()

    def test_lock_watch_noop_without_selected_satellite(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=False)
        rig.read_dl_ul_independent = MagicMock(return_value=(145_800_080.0, 435_000_000.0))
        w._rig_controller = rig
        w._trsp_lock = True
        w._selected_norad = None
        w._lock_watch_cycle()
        rig.read_dl_ul_independent.assert_not_called()

    def test_lock_watch_computes_offset_directly_no_write(self, qtbot, db) -> None:
        """Confirmed explicitly with the user (2026-07-16): Lock ON stops
        ALL writes to the rig, not just DL -- this method only ever reads
        and updates self._dial_feedback_offset_hz for later use once Lock
        is released."""
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=False)
        # rr=0.0 -> dl_baseline == band centre (145_875_000, GitHub Issue #20:
        # the nominal is now (downlink_low + downlink_high) / 2 for band-having
        # transponders, not the low edge).
        rig.read_dl_ul_independent = MagicMock(return_value=(145_875_080.0, 435_000_000.0))
        w._rig_controller = rig
        w._trsp_lock = True
        w._engine = self._fake_engine(rr=0.0)
        w._selected_norad = 99999
        w._current_transmitter = dict(self._TRANSMITTER)
        w._dial_feedback_offset_hz = 0.0

        w._lock_watch_cycle()

        assert w._dial_feedback_offset_hz == 80.0

    def test_lock_watch_discards_reading_close_to_ul_crosscheck(self, qtbot, db) -> None:
        """Confirmed live (2026-07-15, FTX-1F): a stale/broken DL reading
        can return the UL value instead -- this must be discarded, not
        misread as a huge manual retune."""
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=False)
        rig.read_dl_ul_independent = MagicMock(return_value=(435_000_000.0, 435_000_000.0))
        w._rig_controller = rig
        w._trsp_lock = True
        w._engine = self._fake_engine(rr=0.0)
        w._selected_norad = 99999
        w._current_transmitter = dict(self._TRANSMITTER)
        w._dial_feedback_offset_hz = 12.3

        w._lock_watch_cycle()

        assert w._dial_feedback_offset_hz == 12.3  # unchanged

    def test_lock_watch_ignores_implausible_jump(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=False)
        # Band centre (145_875_000) + 300kHz -- comfortably past
        # _DIAL_FEEDBACK_SANITY_HZ (200kHz, raised 2026-07-22 to cover a
        # full-passband sweep on wide transponders).
        rig.read_dl_ul_independent = MagicMock(return_value=(146_175_000.0, 435_000_000.0))
        w._rig_controller = rig
        w._trsp_lock = True
        w._engine = self._fake_engine(rr=0.0)
        w._selected_norad = 99999
        w._current_transmitter = dict(self._TRANSMITTER)
        w._dial_feedback_offset_hz = 0.0

        w._lock_watch_cycle()

        assert w._dial_feedback_offset_hz == 0.0

    def test_lock_watch_none_reading_is_noop(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=False)
        rig.read_dl_ul_independent = MagicMock(return_value=None)
        w._rig_controller = rig
        w._trsp_lock = True
        w._engine = self._fake_engine(rr=0.0)
        w._selected_norad = 99999
        w._current_transmitter = dict(self._TRANSMITTER)
        w._dial_feedback_offset_hz = 0.0

        w._lock_watch_cycle()

        assert w._dial_feedback_offset_hz == 0.0

    # -- _rig_send() (inside _doppler_cycle()): connected-case integration --

    class _SyncThread:
        """Runs the target synchronously instead of spawning a real
        thread, so _rig_send()'s side effects can be asserted on
        deterministically without waiting on a background thread."""

        def __init__(self, target=None, daemon=None, **kwargs) -> None:
            self._target = target

        def start(self) -> None:
            if self._target is not None:
                self._target()

    def _run_doppler_cycle(self, w, rig, rr: float, transmitter: dict, trsp_lock: bool) -> list:
        from unittest.mock import patch

        w._rig_controller = rig
        w._rig2_controller = None
        w._trsp_lock = trsp_lock
        w._engine = self._fake_engine(rr)
        w._selected_norad = 99999
        w._current_transmitter = transmitter

        received: list = []
        w._doppler_computed.connect(received.append)
        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._doppler_cycle()
        return received

    def test_rig_send_never_writes_dl_but_keeps_writing_ul_while_locked(self, qtbot, db) -> None:
        """Confirmed explicitly with the user (2026-07-16): Lock ON stops
        DL writes only. UL has no competing physical control (the
        operator only touches the DL VFO), so it keeps being written
        every cycle -- using the same value already computed for the
        display, one cycle behind this read (see _rig_send()'s comment)."""
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=True)
        # Band centre (145_875_000, GitHub Issue #20) + 80Hz manual retune.
        rig.get_frequency = MagicMock(return_value=145_875_080.0)
        rig.get_split_frequency = MagicMock(return_value=435_000_000.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        # offset was still 0.0 when _doppler_cycle() computed this cycle's
        # ul -- the +80Hz detected by this same cycle's read is not folded
        # in until the *next* cycle (matches what the display shows). UL
        # itself is now the band centre (435_075_000) too.
        rig.set_vfo_frequencies.assert_called_once_with(None, 435_075_000.0)
        assert w._dial_feedback_offset_hz == 80.0

    def test_rig_send_no_retune_keeps_offset_unchanged(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=True)
        rig.get_frequency = MagicMock(
            return_value=145_875_000.0
        )  # matches band-centre baseline exactly
        rig.get_split_frequency = MagicMock(return_value=435_000_000.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.set_vfo_frequencies.assert_called_once_with(None, 435_075_000.0)
        assert w._dial_feedback_offset_hz == 0.0

    def test_rig_send_discards_reading_close_to_ul_crosscheck(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=True)
        rig.get_frequency = MagicMock(return_value=435_000_000.0)  # == UL, broken read
        rig.get_split_frequency = MagicMock(return_value=435_000_000.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 5.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        assert w._dial_feedback_offset_hz == 5.0  # unchanged
        # UL write still happens (using the pre-existing offset), just the
        # offset itself isn't updated from this discarded reading. UL
        # baseline is now the band centre (435_075_000).
        rig.set_vfo_frequencies.assert_called_once_with(None, 435_075_005.0)

    def test_rig_send_ignores_implausible_jump(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=True)
        # Band centre (145_875_000) + 300kHz -- comfortably past
        # _DIAL_FEEDBACK_SANITY_HZ (200kHz, raised 2026-07-22 to cover a
        # full-passband sweep on wide transponders).
        rig.get_frequency = MagicMock(return_value=146_175_000.0)
        rig.get_split_frequency = MagicMock(return_value=435_000_000.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        assert w._dial_feedback_offset_hz == 0.0
        rig.set_vfo_frequencies.assert_called_once_with(None, 435_075_000.0)

    def test_rig_send_writes_dl_normally_when_lock_off(self, qtbot, db) -> None:
        """With Lock off, do_dial_feedback is False -- no read happens, and
        DL is written exactly as it always was (including any persisted
        offset via _doppler_cycle()'s unconditional fold, tested
        separately below)."""
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=True)
        rig.get_frequency = MagicMock(return_value=145_875_080.0)
        rig.get_split_frequency = MagicMock(return_value=435_000_000.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(
            w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=False
        )

        rig.get_frequency.assert_not_called()
        rig.get_split_frequency.assert_not_called()
        called_dl, called_ul = rig.set_vfo_frequencies.call_args[0]
        # Band centres (GitHub Issue #20): DL 145_875_000, UL 435_075_000.
        assert called_dl == 145_875_000.0
        assert called_ul == 435_075_000.0

    # -- NET mode generic "hamlib" bucket (2026-07-20) --

    def test_is_dial_feedback_rig_true_for_generic_net_hamlib(self, qtbot, db) -> None:
        """ctcss_method "hamlib" (the default) covers IC-705 NET mode and
        any other generic NET rig indistinguishably -- Rig Settings has no
        per-model ctcss_method value, unlike Direct mode's model_id."""
        from rig.controller import HamlibNetController

        w = self._make_window(qtbot, db)
        rig = HamlibNetController(host="localhost", port=4532, ctcss_method="hamlib")
        assert w._is_dial_feedback_rig(rig) is True

    def test_is_dial_feedback_rig_true_for_satmode_net(self, qtbot, db) -> None:
        """Satmode Icom NET rigs ("Icom SAT mode rig" checkbox checked) get
        their own explicit branch, independent of ctcss_method. Reads DL
        only -- never reads or writes UL at all while Lock is on (2026-07-22,
        confirmed live on IC-9100 NET mode: rigctld's "i" (get_split_freq)
        command internally hits Hamlib's rig_get_split_freq() "Assisted
        mode" VFO-swap-and-restore path for this rig, and the restore step
        can silently fail, leaving rigctld's own current-VFO stuck on Sub --
        observed live as "works on first Connect, unstable after
        reconnecting"). See _is_dial_feedback_rig()'s docstring."""
        from rig.controller import HamlibNetController

        w = self._make_window(qtbot, db)
        rig = HamlibNetController(
            host="localhost", port=4532, ctcss_method="hamlib", is_satmode_rig=True
        )
        assert w._is_dial_feedback_rig(rig) is True

    def test_rig_send_satmode_net_reads_dl_only_writes_nothing(self, qtbot, db) -> None:
        """Satmode NET mode reads DL only, via the same bare get_frequency()
        used by non-satmode NET rigs -- never calls get_split_frequency()
        ("i") or writes UL at all while Lock is on (2026-07-22, confirmed
        live on IC-9100 NET mode: the "i" command's Hamlib
        rig_get_split_freq() Assisted-mode VFO-swap-and-restore silently
        failed to restore Main on repeated calls, corrupting rigctld's own
        current-VFO tracking -- exactly the "implausible DL reading
        145840000.0 Hz" (a UL-band value) symptom seen live). Same fix and
        same rationale as the Direct-mode satmode branch: rely on the rig's
        own confirmed hardware Main->Sub auto-tracking instead."""
        from rig.controller import HamlibNetController, RigState

        w = self._make_window(qtbot, db)
        rig = HamlibNetController(
            host="localhost", port=4532, ctcss_method="hamlib", is_satmode_rig=True
        )
        rig._sock = MagicMock()
        with rig._lock:
            rig._state = RigState.CONNECTED
        rig.get_frequency = MagicMock(
            return_value=145_875_080.0
        )  # band centre + 80Hz manual retune
        rig.get_split_frequency = MagicMock(return_value=435_000_000.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.get_frequency.assert_called_once_with()
        rig.get_split_frequency.assert_not_called()
        rig.set_vfo_frequencies.assert_not_called()
        assert w._dial_feedback_offset_hz == 80.0

    def test_rig_send_satmode_net_read_failure_leaves_offset_unchanged(self, qtbot, db) -> None:
        from rig.controller import HamlibNetController, RigState

        w = self._make_window(qtbot, db)
        rig = HamlibNetController(
            host="localhost", port=4532, ctcss_method="hamlib", is_satmode_rig=True
        )
        rig._sock = MagicMock()
        with rig._lock:
            rig._state = RigState.CONNECTED
        rig.get_frequency = MagicMock(return_value=-1.0)
        rig.get_split_frequency = MagicMock(return_value=435_000_000.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 12.3

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.get_split_frequency.assert_not_called()
        rig.set_vfo_frequencies.assert_not_called()
        assert w._dial_feedback_offset_hz == 12.3

    def test_rig_send_satmode_net_ignores_implausible_jump(self, qtbot, db) -> None:
        from rig.controller import HamlibNetController, RigState

        w = self._make_window(qtbot, db)
        rig = HamlibNetController(
            host="localhost", port=4532, ctcss_method="hamlib", is_satmode_rig=True
        )
        rig._sock = MagicMock()
        with rig._lock:
            rig._state = RigState.CONNECTED
        # Band centre (145_875_000) + 300kHz -- comfortably past
        # _DIAL_FEEDBACK_SANITY_HZ (200kHz).
        rig.get_frequency = MagicMock(return_value=146_175_000.0)
        rig.get_split_frequency = MagicMock(return_value=435_000_000.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.get_split_frequency.assert_not_called()
        rig.set_vfo_frequencies.assert_not_called()
        assert w._dial_feedback_offset_hz == 0.0

    def test_is_dial_feedback_rig_false_for_custom_cat_net(self, qtbot, db) -> None:
        """ctcss_method "custom_cat" is a distinct, unanalysed scheme --
        not folded into the generic "hamlib" bucket."""
        from rig.controller import HamlibNetController

        w = self._make_window(qtbot, db)
        rig = HamlibNetController(host="localhost", port=4532, ctcss_method="custom_cat")
        assert w._is_dial_feedback_rig(rig) is False

    def test_rig_send_generic_net_hamlib_never_writes_dl_but_keeps_writing_ul(
        self, qtbot, db
    ) -> None:
        """Connected-case integration for the generic NET "hamlib" bucket
        -- get_frequency()/get_split_frequency()/set_vfo_frequencies() are
        all already ctcss_method-agnostic, so this works the same as the
        "ftx1" NET-mode test above with no additional code path."""
        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=True)
        rig._ctcss_method = "hamlib"
        rig.get_frequency = MagicMock(
            return_value=145_875_080.0
        )  # band centre + 80Hz manual retune
        rig.get_split_frequency = MagicMock(return_value=435_000_000.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.set_vfo_frequencies.assert_called_once_with(None, 435_075_000.0)
        assert w._dial_feedback_offset_hz == 80.0

    # -- Direct mode (FTX-1F): same connected-case integration (2026-07-20) --

    def test_is_dial_feedback_rig_true_for_ftx1_direct(self, qtbot, db) -> None:
        """Confirmed via Hamlib source (rigs/yaesu/ftx1/ftx1.c:
        .targetable_vfo = RIG_TARGETABLE_ALL) that get_freq(VFOA)/
        get_freq(VFOB) carry none of NET mode's "V" corruption risk for
        this specific model."""
        w = self._make_window(qtbot, db)
        rig = self._make_ftx1_direct_rig(connected=True)
        assert w._is_dial_feedback_rig(rig) is True

    def test_is_dial_feedback_rig_true_for_satmode_direct(self, qtbot, db) -> None:
        """Satmode Direct-mode rigs (IC-9100/9700/etc., 2026-07-20) get
        Lock too, for cross-band/linear-transponder use only -- same-band
        FM/repeater use is out of scope by explicit user decision, so its
        correctness there is untested and not a concern. See
        _is_dial_feedback_rig()'s docstring for why RIG_VFO_MAIN/
        RIG_VFO_TX reads (used by _rig_send() for this branch) are safe."""
        from rig.controller import HamlibDirectController

        w = self._make_window(qtbot, db)
        rig = HamlibDirectController(model_id=3081, port="/dev/null")  # IC-9700 satmode
        assert w._is_dial_feedback_rig(rig) is True

    def test_is_dial_feedback_rig_true_for_ic705_direct(self, qtbot, db) -> None:
        """Confirmed via Hamlib source (rigs/icom/ic7300.c: .targetable_vfo
        includes RIG_TARGETABLE_FREQ; rigs/icom/icom.c: icom_get_freq()
        uses CI-V command 0x25 to read the requested VFO directly, no VFO
        swap, since IC-705 has no Main/Sub+A/B combination that would force
        one) -- same safety property as FTX-1F/FT-991, confirmed
        2026-07-20. Deliberately its own explicit branch in
        _is_dial_feedback_rig(), not merged into the generic fallback."""
        from rig.controller import HamlibDirectController

        w = self._make_window(qtbot, db)
        rig = HamlibDirectController(model_id=3085, port="/dev/null")  # IC-705
        assert w._is_dial_feedback_rig(rig) is True

    def test_is_dial_feedback_rig_true_for_generic_non_satmode_direct(self, qtbot, db) -> None:
        """Any other non-satmode Direct-mode rig also gets dial feedback
        as a best-effort generic fallback (per explicit user decision
        2026-07-20), even though get_freq(VFOA)/get_freq(VFOB) safety for
        an arbitrary unverified rig's Hamlib backend has not been checked
        the way FTX-1F/FT-991/IC-705 were -- see _is_dial_feedback_rig()'s
        docstring."""
        from rig.controller import HamlibDirectController

        w = self._make_window(qtbot, db)
        rig = HamlibDirectController(model_id=9999, port="/dev/null")  # arbitrary, unlisted
        assert w._is_dial_feedback_rig(rig) is True

    def test_rig_send_direct_ftx1_never_writes_dl_but_keeps_writing_ul_while_locked(
        self, qtbot, db
    ) -> None:
        """Same behaviour as the NET-mode FTX-1F test above, but for
        HamlibDirectController. Reads use get_frequency("VFOA")/
        get_frequency("VFOB") instead of NET mode's get_frequency()/
        get_split_frequency() -- this path never calls set_split_freq/
        get_split_freq at all, so the Hamlib cache-slot-sharing quirk
        documented in ftx1_vfo.c (which only affects the split_freq
        calls) does not apply and read order does not matter."""
        w = self._make_window(qtbot, db)
        rig = self._make_ftx1_direct_rig(connected=True)

        def _fake_get_frequency(vfo: str = "VFOA") -> float:
            return 145_875_080.0 if vfo == "VFOA" else 435_000_000.0

        rig.get_frequency = MagicMock(side_effect=_fake_get_frequency)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.get_frequency.assert_any_call("VFOA")
        rig.get_frequency.assert_any_call("VFOB")
        # offset was still 0.0 when _doppler_cycle() computed this cycle's
        # ul -- same one-cycle-behind timing as the NET-mode case. UL
        # itself is now the band centre (435_075_000, GitHub Issue #20).
        rig.set_vfo_frequencies.assert_called_once_with(None, 435_075_000.0)
        assert w._dial_feedback_offset_hz == 80.0

    # -- Direct mode (FT-991/FT-991A): same integration (2026-07-20) --

    def test_is_dial_feedback_rig_true_for_ft991_direct(self, qtbot, db) -> None:
        """Confirmed via Hamlib source (rigs/yaesu/ft991.c: .targetable_vfo
        = RIG_TARGETABLE_FREQ; rigs/yaesu/newcat.c: newcat_get_freq() sends
        FA;/FB; for the requested VFO with no VFO switch) -- same safety
        property as FTX-1F, confirmed 2026-07-20."""
        w = self._make_window(qtbot, db)
        rig = self._make_ft991_direct_rig(connected=True)
        assert w._is_dial_feedback_rig(rig) is True

    def test_rig_send_direct_ft991_never_writes_dl_but_keeps_writing_ul_while_locked(
        self, qtbot, db
    ) -> None:
        """Same behaviour as the FTX-1F Direct-mode test above. FT-991's
        Direct-mode UL write never calls set_split_freq()/get_split_freq()
        either (raw CAT "FB;" bypassing Hamlib entirely), so read order
        does not matter here either."""
        w = self._make_window(qtbot, db)
        rig = self._make_ft991_direct_rig(connected=True)

        def _fake_get_frequency(vfo: str = "VFOA") -> float:
            return 145_875_080.0 if vfo == "VFOA" else 435_000_000.0

        rig.get_frequency = MagicMock(side_effect=_fake_get_frequency)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.get_frequency.assert_any_call("VFOA")
        rig.get_frequency.assert_any_call("VFOB")
        rig.set_vfo_frequencies.assert_called_once_with(None, 435_075_000.0)
        assert w._dial_feedback_offset_hz == 80.0

    # -- Direct mode (IC-705): same integration (2026-07-20) --

    def test_rig_send_direct_ic705_never_writes_dl_but_keeps_writing_ul_while_locked(
        self, qtbot, db
    ) -> None:
        """Same behaviour as the FTX-1F/FT-991 Direct-mode tests above.
        IC-705's Direct-mode UL write also never calls set_split_freq()/
        get_split_freq() (plain set_freq(VFOB), same as FTX-1F), so read
        order does not matter here either."""
        w = self._make_window(qtbot, db)
        rig = self._make_ic705_direct_rig(connected=True)

        def _fake_get_frequency(vfo: str = "VFOA") -> float:
            return 145_875_080.0 if vfo == "VFOA" else 435_000_000.0

        rig.get_frequency = MagicMock(side_effect=_fake_get_frequency)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.get_frequency.assert_any_call("VFOA")
        rig.get_frequency.assert_any_call("VFOB")
        rig.set_vfo_frequencies.assert_called_once_with(None, 435_075_000.0)
        assert w._dial_feedback_offset_hz == 80.0

    # -- Direct mode (satmode, cross-band): same integration (2026-07-20) --

    def test_rig_send_direct_satmode_reads_main_only_writes_nothing(self, qtbot, db) -> None:
        """Satmode Direct mode reads DL only, via "Main" -- never reads or
        writes UL/"TX" at all while Lock is on (2026-07-22, confirmed live
        on IC-9100: reading "TX" gets silently remapped to RIG_VFO_SUB by
        Hamlib's vfo_fixup() before icom_get_freq() ever runs, forcing a
        real VFO switch every cycle that corrupted Hamlib's internal VFO
        tracking badly enough to freeze DL reads and hang the serial link
        when a write resumed after Lock was turned back off. Separately,
        satmode rigs already move Sub/TX automatically in hardware
        whenever Main/RX is retuned, confirmed live by the user, so there
        is nothing useful for software to add by writing UL anyway)."""
        w = self._make_window(qtbot, db)
        rig = self._make_satmode_direct_rig(connected=True)
        rig.get_frequency = MagicMock(
            return_value=145_875_080.0
        )  # band centre + 80Hz manual retune
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.get_frequency.assert_called_once_with("Main")
        rig.set_vfo_frequencies.assert_not_called()
        assert w._dial_feedback_offset_hz == 80.0

    def test_rig_send_direct_satmode_skips_read_when_last_write_was_ul(self, qtbot, db) -> None:
        """When our own last cross-band write left the rig on Sub (i.e. a UL
        write just happened), the Lock read is skipped entirely -- no
        get_frequency() call at all -- rather than risk the internal Hamlib
        VFO switch that reproduced a hang live (2026-07-22). DL gets
        rewritten almost every cycle, so this self-heals in ~1 cycle."""
        w = self._make_window(qtbot, db)
        rig = self._make_satmode_direct_rig(connected=True)
        rig._last_written_vfo = "Sub"
        rig.get_frequency = MagicMock(return_value=145_800_080.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 12.3

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.get_frequency.assert_not_called()
        rig.set_vfo_frequencies.assert_not_called()
        assert w._dial_feedback_offset_hz == 12.3

    def test_rig_send_direct_satmode_read_failure_leaves_offset_unchanged(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_satmode_direct_rig(connected=True)
        rig.get_frequency = MagicMock(return_value=-1.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 12.3

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.set_vfo_frequencies.assert_not_called()
        assert w._dial_feedback_offset_hz == 12.3

    def test_rig_send_direct_satmode_ignores_implausible_jump(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_satmode_direct_rig(connected=True)
        # Band centre (145_875_000) + 300kHz -- comfortably past
        # _DIAL_FEEDBACK_SANITY_HZ (200kHz, raised 2026-07-22 to cover a
        # full-passband sweep on wide transponders).
        rig.get_frequency = MagicMock(return_value=146_175_000.0)
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        w._dial_feedback_offset_hz = 0.0

        self._run_doppler_cycle(w, rig, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=True)

        rig.set_vfo_frequencies.assert_not_called()
        assert w._dial_feedback_offset_hz == 0.0

    # -- reset points --

    def test_lock_toggle_does_not_reset_offset(self, qtbot, db) -> None:
        """Confirmed explicitly with the user (2026-07-16): turning Lock
        off must resume Doppler correction from wherever DL was left, not
        reset to 0 and snap back to the pure nominal-based trajectory."""
        w = self._make_window(qtbot, db)
        w._dial_feedback_offset_hz = 42.0
        w._on_lock_changed(False)
        assert w._dial_feedback_offset_hz == 42.0
        w._on_lock_changed(True)
        assert w._dial_feedback_offset_hz == 42.0

    def test_tune_button_resets_offset(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._current_transmitter = dict(self._TRANSMITTER)
        w._dial_feedback_offset_hz = 123.0
        w._on_tune_requested()
        assert w._dial_feedback_offset_hz == 0.0

    # -- _doppler_cycle(): offset folding (unconditional, Lock on or off) --

    def test_doppler_cycle_folds_offset_when_locked(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._rig_controller = None
        w._rig2_controller = None
        w._dial_feedback_offset_hz = 500.0
        received = self._run_doppler_cycle(
            w,
            rig=None,
            rr=0.0,
            transmitter=dict(self._TRANSMITTER),
            trsp_lock=True,
        )
        assert len(received) == 1
        result = received[0]
        # Band centres (GitHub Issue #20): DL 145_875_000, UL 435_075_000.
        assert result.dl_corr == 145_875_500.0
        assert result.ul_corr == 435_075_500.0
        assert result.dl_shift is None

    def test_doppler_cycle_folds_offset_when_unlocked(self, qtbot, db) -> None:
        """The offset applies even with Lock off -- see class docstring:
        this is what makes "resume Doppler correction from that frequency"
        work after Lock is turned off."""
        w = self._make_window(qtbot, db)
        w._rig_controller = None
        w._rig2_controller = None
        w._dial_feedback_offset_hz = 500.0
        received = self._run_doppler_cycle(
            w,
            rig=None,
            rr=0.0,
            transmitter=dict(self._TRANSMITTER),
            trsp_lock=False,
        )
        assert len(received) == 1
        result = received[0]
        assert result.dl_corr == 145_875_500.0
        assert result.ul_corr == 435_075_500.0

    def test_doppler_cycle_folds_offset_inverted(self, qtbot, db) -> None:
        """Inverted transponder: DL +500Hz manual offset -> UL -500Hz
        relative to its own baseline (uplink_low, matching
        DopplerCalculator.correct_uplink()'s own convention)."""
        w = self._make_window(qtbot, db)
        w._rig_controller = None
        w._rig2_controller = None
        w._dial_feedback_offset_hz = 500.0
        received = self._run_doppler_cycle(
            w,
            rig=None,
            rr=0.0,
            transmitter=dict(self._TRANSMITTER_INVERTED),
            trsp_lock=True,
        )
        assert len(received) == 1
        result = received[0]
        # DL band centre is unaffected by invert (145_875_000); UL band
        # centre (435_075_000) - 500Hz since invert flips the offset sign.
        assert result.dl_corr == 145_875_500.0
        assert result.ul_corr == 435_074_500.0

    def test_doppler_cycle_ul_uses_own_scaled_doppler_not_dl_mirror(self, qtbot, db) -> None:
        """Regression test for a pre-existing Lock-branch flaw (found
        live, 2026-07-15, RS-44): UL must use its own carrier-frequency-
        scaled Doppler correction (DopplerCalculator.correct_uplink()),
        never a raw 1:1 mirror of DL's absolute shift-from-nominal. A V/U
        transponder like RS-44 (435MHz DL / 145MHz UL) needs roughly a 3:1
        DL:UL Doppler-shift ratio; the old Lock-branch formula collapsed
        this to 1:1 and also permanently blanked the UL Doppler-shift
        display (ul_shift was unconditionally None whenever Lock was on)."""
        from core.engine import DopplerCalculator

        w = self._make_window(qtbot, db)
        w._rig_controller = None
        w._rig2_controller = None
        dl_low = 435_612_000.0
        dl_high = dl_low + 30_000
        ul_low = 145_993_000.0
        ul_high = ul_low + 10_000
        # Band centres (GitHub Issue #20): _doppler_cycle() now Doppler-
        # corrects around (low + high) / 2, not the low edge.
        dl_center = (dl_low + dl_high) / 2
        ul_center = (ul_low + ul_high) / 2
        transmitter = {
            "downlink_low": dl_low,
            "downlink_high": dl_high,
            "uplink_low": ul_low,
            "uplink_high": ul_high,
            "invert": False,
            "mode": "USB",
        }
        w._dial_feedback_offset_hz = 0.0

        expected_dl_corr, expected_dl_shift = DopplerCalculator.correct_downlink(dl_center, 2.5)
        expected_ul_corr, expected_ul_shift = DopplerCalculator.correct_uplink(ul_center, 2.5)
        assert abs(expected_dl_shift) != abs(expected_ul_shift)

        received = self._run_doppler_cycle(
            w, rig=None, rr=2.5, transmitter=transmitter, trsp_lock=True
        )

        assert len(received) == 1
        result = received[0]
        assert result.dl_corr == expected_dl_corr
        assert result.ul_corr == expected_ul_corr
        assert result.ul_shift == expected_ul_shift

    # -- _doppler_cycle(): persistent per-transponder rx_offset_hz (Issue #18) --

    def test_doppler_cycle_folds_rx_offset_into_dl_only(self, qtbot, db) -> None:
        """rx_offset_hz is folded into the nominal DL *before* Doppler
        correction (unlike Lock's dial-feedback offset, which is added
        after) -- so dl_shift stays a legitimate Doppler-only figure
        relative to the offset-corrected baseline instead of being nulled.
        DL-only scope (v1): UL is untouched."""
        w = self._make_window(qtbot, db)
        w._rig_controller = None
        w._rig2_controller = None
        w._dial_feedback_offset_hz = 0.0
        transmitter = {**self._TRANSMITTER, "rx_offset_hz": 500.0}
        received = self._run_doppler_cycle(
            w, rig=None, rr=0.0, transmitter=transmitter, trsp_lock=False
        )
        assert len(received) == 1
        result = received[0]
        # DL band centre (145_875_000, GitHub Issue #20) + rx_offset_hz
        # (500) folded in before Doppler correction; UL is untouched (its
        # own band centre, 435_075_000).
        assert result.dl_corr == 145_875_500.0
        assert result.dl_shift == 0.0
        assert result.ul_corr == 435_075_000.0

    def test_doppler_cycle_composes_with_lock_dial_feedback(self, qtbot, db) -> None:
        """The persistent rx_offset_hz (folded pre-Doppler) and Lock's live
        dial-feedback offset (added post-Doppler) are independent additive
        layers and must both apply at once."""
        w = self._make_window(qtbot, db)
        w._rig_controller = None
        w._rig2_controller = None
        w._dial_feedback_offset_hz = 80.0
        transmitter = {**self._TRANSMITTER, "rx_offset_hz": 500.0}
        received = self._run_doppler_cycle(
            w, rig=None, rr=0.0, transmitter=transmitter, trsp_lock=True
        )
        assert len(received) == 1
        # DL band centre (145_875_000) + rx_offset_hz (500, pre-Doppler)
        # + Lock's dial-feedback offset (80, post-Doppler) = 145_875_580.
        assert received[0].dl_corr == 145_875_580.0

    def test_doppler_cycle_missing_rx_offset_key_defaults_to_zero(self, qtbot, db) -> None:
        """Transponder dicts predating this feature (or EME entries loaded
        from eme_frequencies.json, which never gained this key) simply lack
        rx_offset_hz -- must not raise and must behave as if it were 0."""
        w = self._make_window(qtbot, db)
        w._rig_controller = None
        w._rig2_controller = None
        w._dial_feedback_offset_hz = 0.0
        received = self._run_doppler_cycle(
            w, rig=None, rr=0.0, transmitter=dict(self._TRANSMITTER), trsp_lock=False
        )
        assert len(received) == 1
        assert received[0].dl_corr == 145_875_000.0  # band centre, GitHub Issue #20

    # -- _on_rx_offset_changed(): Offset spinbox edit -> DB + in-memory --

    def test_on_rx_offset_changed_persists_and_updates_in_memory(self, qtbot, db) -> None:
        """Must both write to the DB (so it survives a restart/reselect)
        and update the in-memory transponder dict immediately (so the very
        next DopplerWorker cycle picks it up without a DB re-read)."""
        from data.transmitter_manager import TransmitterManager

        w = self._make_window(qtbot, db)
        mgr = TransmitterManager(db)
        xpdr_uuid = mgr.add_manual_transmitter(
            norad_cat_id=44909,
            description="RS-44 FT4",
            downlink_low=435_612_000,
            mode="USB-D",
        )
        w._current_transmitter = mgr.get_transmitters(44909)[0]

        w._on_rx_offset_changed(-1240.0)

        assert w._current_transmitter["rx_offset_hz"] == -1240.0
        row = db.execute(
            "SELECT rx_offset_hz FROM transmitters WHERE uuid = ?", (xpdr_uuid,)
        ).fetchone()
        assert row["rx_offset_hz"] == -1240.0

    def test_on_rx_offset_changed_noop_without_current_transmitter(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._current_transmitter = None
        w._on_rx_offset_changed(100.0)  # must not raise

    def test_refresh_radio_control_surfaces_saved_rx_offset(self, qtbot, db) -> None:
        """Regression test (GitHub Issue #18 follow-up): _refresh_radio_control()
        -- the code path that actually runs when reselecting a satellite from the
        main list, as opposed to get_transmitters() -- used an explicit SQL
        column list that predated rx_offset_hz and never included it. Editing
        the Offset spinbox persisted correctly to the DB and to the in-memory
        dict for the *current* selection, but switching to another satellite and
        back rebuilt _current_transmitter from this SELECT, silently dropping
        back to 0 despite the DB still holding the saved value -- exactly the
        "where did my RS-44 offset go" behavior reported live after v0.3.7.

        Uses a fictitious NORAD ID (not e.g. RS-44/44909) for two reasons found
        the hard way (this test broke CI twice before landing):
        1. MainWindow.__init__() unconditionally, synchronously calls
           load_community_transmitters() (main_window.py line ~707, deliberately
           not gated by the _no_background_sync fixture -- bundled satellites
           must be visible before any network sync completes). A plain
           "INSERT INTO satellites" for a real bundled NORAD ID collides with
           that (IntegrityError); add_manual_transmitter() below already does
           its own INSERT OR IGNORE, so no manual insert is needed at all.
        2. A real bundled NORAD ID (e.g. RS-44) already has its own community
           transponder row from that same load. Adding a second, manually-added
           transponder for the same NORAD ID makes which one becomes the
           default (index 0) selection ambiguous/order-dependent, so the
           assertions below would flakily read the *other* transponder's
           (zero) offset instead of the one this test actually set.
        """
        from data.transmitter_manager import TransmitterManager

        mgr = TransmitterManager(db)
        w = self._make_window(qtbot, db)
        xpdr_uuid = mgr.add_manual_transmitter(
            norad_cat_id=900001,
            description="Test-Sat FT4",
            downlink_low=435_612_000,
            mode="USB-D",
        )
        mgr.update_transmitter(xpdr_uuid, rx_offset_hz=-1240.0)

        w._refresh_radio_control(900001)

        assert w._current_transmitter is not None
        assert w._current_transmitter["rx_offset_hz"] == -1240.0
        assert w._radio_control._offset_spin.value() == -1240

    def test_refresh_radio_control_surfaces_the_transmitter_baud(self, qtbot, db) -> None:
        """The Telemetry tab picks its AX.25 baud from the selected transponder; a description
        without a rate ("AstroDev Li-2", CANVAS) only works if ``baud`` reaches the dict, which
        the explicit SELECT column list in _refresh_radio_control() once left out."""
        from data.transmitter_manager import TransmitterManager

        mgr = TransmitterManager(db)
        w = self._make_window(qtbot, db)
        mgr.add_manual_transmitter(
            norad_cat_id=900002,
            description="Test-Sat Li-2",
            downlink_low=437_250_000,
            mode="GMSK",
            baud=9600,
        )
        w._refresh_radio_control(900002)
        assert w._current_transmitter is not None
        assert w._current_transmitter["baud"] == 9600

    # -- _apply_transponder_state_to_rig(): pre-Connect frequency preset
    # (GitHub Issue #20 follow-up) --

    def test_apply_transponder_state_net_preset_uses_band_centre(self, qtbot, db) -> None:
        """The pre-Connect frequency preset (set_transponder_freqs(), later
        consumed by _send_freq_preset_independent()) must match
        _doppler_cycle()'s own band-centre nominal -- otherwise the rig
        would show the band's low edge until Connect/the first live
        Doppler cycle corrected it to centre."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=False)
        rig.set_transponder_freqs = MagicMock()
        rig.set_current_modes = MagicMock()
        # _do_nonsatmode() (spawned via threading.Thread, run synchronously
        # here by _SyncThread) has no try/except of its own -- mock every
        # method it touches so the run completes cleanly and doesn't matter
        # for this assertion, which only concerns the synchronous call above.
        rig._send_split_init_independent = MagicMock()
        rig._send_freq_preset_independent = MagicMock()
        rig.send_mode_only = MagicMock()
        rig.send_ctcss_cat = MagicMock()
        rig.set_ctcss_tone = MagicMock()
        w._rig_controller = rig
        w._current_transmitter = dict(self._TRANSMITTER)
        w._ctcss_tone_hz = None

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig()

        rig.set_transponder_freqs.assert_called_once_with(145_875_000.0, 435_075_000.0)

    def test_apply_transponder_state_direct_ftx1_preset_uses_band_centre(self, qtbot, db) -> None:
        """Same fix, Direct-mode raw-CAT path (_send_freq_preset_direct())."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._make_ftx1_direct_rig(connected=False)
        rig._send_freq_preset_direct = MagicMock()
        rig.apply_transponder_state = MagicMock()
        w._rig_controller = rig
        w._current_transmitter = dict(self._TRANSMITTER)
        w._ctcss_tone_hz = None

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig()

        rig._send_freq_preset_direct.assert_called_once_with(145_875_000.0, 435_075_000.0)

    def test_apply_transponder_state_missing_downlink_high_uses_low(self, qtbot, db) -> None:
        """Single-frequency transmitters (FM/FT4, downlink_high left None)
        must be unaffected -- the preset still uses the low value as-is."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._make_yaesu_rig(connected=False)
        rig.set_transponder_freqs = MagicMock()
        rig.set_current_modes = MagicMock()
        rig._send_split_init_independent = MagicMock()
        rig._send_freq_preset_independent = MagicMock()
        rig.send_mode_only = MagicMock()
        rig.send_ctcss_cat = MagicMock()
        rig.set_ctcss_tone = MagicMock()
        w._rig_controller = rig
        w._current_transmitter = {
            "downlink_low": 435_612_000,
            "downlink_high": None,
            "uplink_low": 145_993_000,
            "uplink_high": None,
            "invert": False,
            "mode": "USB-D",
        }
        w._ctcss_tone_hz = None

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig()

        rig.set_transponder_freqs.assert_called_once_with(435_612_000.0, 145_993_000.0)

    # -- Rig 1 / Rig 2 split (RX only / TX only): mode goes per side, CTCSS to TX --

    def _make_split_net_rig(self, radio_type: str):
        from rig.controller import HamlibNetController

        rig = HamlibNetController(
            host="localhost", port=4532, radio_type=radio_type, ctcss_method="hamlib"
        )
        rig.set_transponder_freqs = MagicMock()
        rig.set_current_modes = MagicMock()
        rig.send_mode_only = MagicMock()
        rig.set_ctcss_tone = MagicMock()
        return rig

    def test_split_apply_sends_each_side_its_own_mode_and_ctcss_to_tx(self, qtbot, db) -> None:
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rx = self._make_split_net_rig("rx_only")
        tx = self._make_split_net_rig("tx_only")
        w._rig_controller = rx
        w._rig2_controller = tx
        w._current_transmitter = dict(self._TRANSMITTER_INVERTED)  # DL USB / UL LSB
        w._ctcss_tone_hz = 74.4

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig()

        rx.send_mode_only.assert_called_once_with("USB", "USB")
        tx.send_mode_only.assert_called_once_with("LSB", "LSB")
        tx.set_ctcss_tone.assert_called_once_with(74.4)
        rx.set_ctcss_tone.assert_not_called()

    def test_split_apply_skips_sdr_rx_rig_and_configures_tx_rig(self, qtbot, db) -> None:
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        sdr = MagicMock()
        sdr.is_sdr = True
        tx = self._make_split_net_rig("tx_only")
        w._rig_controller = sdr
        w._rig2_controller = tx
        w._current_transmitter = dict(self._TRANSMITTER_INVERTED)
        w._ctcss_tone_hz = None

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig()

        sdr.send_mode_only.assert_not_called()
        tx.send_mode_only.assert_called_once_with("LSB", "LSB")

    def test_split_sdr_rig1_net_ft991_rig2_uses_rig2_ctcss_template(self, qtbot, db) -> None:
        """Rig 1 = SDR, Rig 2 = NET FT-991 (TX): CTCSS goes to Rig 2 with Rig 2's own
        method and templates, not Rig 1's."""
        from unittest.mock import patch

        from rig.controller import CTCSS_PRESET_TEMPLATES

        w = self._make_window(qtbot, db)
        sdr = MagicMock()
        sdr.is_sdr = True
        w._ctcss_method = "hamlib"  # Rig 1 / SDR side: empty templates
        w._ctcss_cat_on = ""
        w._ctcss_cat_off = ""
        on, off = CTCSS_PRESET_TEMPLATES["ft991"]
        tx = w._build_rig_controller(
            {"mode": "net", "radio_type": "tx_only", "ctcss_method": "ft991"}
        )
        tx.send_mode_only = MagicMock()
        tx.send_ctcss_cat = MagicMock()
        tx.set_ctcss_tone = MagicMock()
        w._rig_controller = sdr
        w._rig2_controller = tx
        w._current_transmitter = dict(self._TRANSMITTER)
        w._ctcss_tone_hz = 74.4

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig()

        tx.send_ctcss_cat.assert_called_once_with(74.4, on, off)
        tx.set_ctcss_tone.assert_not_called()

    def test_ctcss_button_uses_tx_rigs_own_cat_method(self, qtbot, db) -> None:
        from unittest.mock import patch

        from rig.controller import CTCSS_PRESET_TEMPLATES

        w = self._make_window(qtbot, db)
        sdr = MagicMock()
        sdr.is_sdr = True
        w._ctcss_method = "hamlib"
        tx = w._build_rig_controller(
            {"mode": "net", "radio_type": "tx_only", "ctcss_method": "ft991"}
        )
        tx.send_ctcss_cat = MagicMock()
        tx.set_ctcss_tone = MagicMock()
        w._rig_controller = sdr
        w._rig2_controller = tx

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._on_ctcss_send(74.4)

        on, off = CTCSS_PRESET_TEMPLATES["ft991"]
        tx.send_ctcss_cat.assert_called_once_with(74.4, on, off)
        tx.set_ctcss_tone.assert_not_called()

    def _satmode_direct_rig(self, *, connected: bool, cross_band: bool):
        from rig.controller import HamlibDirectController

        rig = MagicMock(spec=HamlibDirectController)
        rig._model_id = 3081  # IC-9700
        rig._satmode = True
        rig._satmode_active = cross_band
        rig._current_dl_mode = "FM"
        rig._current_ul_mode = "FM"
        type(rig).is_connected = connected  # type: ignore[assignment]
        rig.set_ctcss_tone.return_value = True
        return rig

    def test_ctcss_button_on_a_connected_cross_band_satmode_rig_does_not_disconnect(
        self, qtbot, db
    ) -> None:
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._satmode_direct_rig(connected=True, cross_band=True)
        w._rig_controller = rig
        w._disconnect_rig = MagicMock()  # type: ignore[method-assign]
        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._on_ctcss_send(74.4)
        w._disconnect_rig.assert_not_called()
        rig.apply_mode_ctcss_live.assert_called_once_with("FM", "FM", 74.4)
        rig.set_ctcss_tone.assert_not_called()

    def test_ctcss_button_on_a_same_band_satmode_rig_keeps_the_disconnect_path(
        self, qtbot, db
    ) -> None:
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._satmode_direct_rig(connected=True, cross_band=False)
        w._rig_controller = rig
        w._disconnect_rig = MagicMock()  # type: ignore[method-assign]
        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._on_ctcss_send(74.4)
        w._disconnect_rig.assert_called_once()
        rig.apply_mode_ctcss_live.assert_not_called()
        rig.set_ctcss_tone.assert_called_once_with(74.4)

    def test_split_mode_toggle_routes_modes_by_side(self, qtbot, db) -> None:
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rx = self._make_split_net_rig("rx_only")
        tx = self._make_split_net_rig("tx_only")
        w._rig_controller = rx
        w._rig2_controller = tx

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_mode_toggle_to_rig("CW", "CW-R")

        rx.send_mode_only.assert_called_once_with("CW", "CW")
        tx.send_mode_only.assert_called_once_with("CW-R", "CW-R")

    # -- _apply_transponder_state_to_rig(): live mode-only update when the
    # newly selected transmitter shares the same DL/UL band pairing as the
    # previous one (GitHub Issues #21/#22) --

    # Same band pairing as _TRANSMITTER (DL band VHF, UL band UHF) but a
    # different exact frequency, mirroring a real community FT4 calling
    # entry selected after a satellite's general transponder (e.g. JO-97).
    _TRANSMITTER_FT4_SAME_BAND = {
        "downlink_low": 145_857_000,
        "downlink_high": None,
        "uplink_low": 435_118_000,
        "uplink_high": None,
        "invert": True,
        "mode": "USB-D",
    }
    # DL/UL bands swapped relative to _TRANSMITTER (DL band UHF, UL band VHF)
    # -- a genuine band reassignment, like AO-7's Mode A vs Mode B.
    _TRANSMITTER_BAND_SWAPPED = {
        "downlink_low": 435_000_000,
        "downlink_high": 435_150_000,
        "uplink_low": 145_800_000,
        "uplink_high": 145_950_000,
        "invert": False,
        "mode": "USB",
    }

    def test_apply_transponder_state_satmode_direct_stays_connected_same_band_pairing(
        self, qtbot, db
    ) -> None:
        """Switching from a general transponder to a same-passband FT4 entry
        must update mode/CTCSS live via apply_mode_ctcss_live() -- no
        disconnect, no cold-start apply_transponder_state()."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._make_satmode_direct_rig(connected=True)
        rig._satmode_active = True
        rig.apply_mode_ctcss_live = MagicMock()
        rig.apply_transponder_state = MagicMock()
        w._rig_controller = rig
        w._current_transmitter = dict(self._TRANSMITTER_FT4_SAME_BAND)
        w._ctcss_tone_hz = None

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig(dict(self._TRANSMITTER))

        rig.apply_mode_ctcss_live.assert_called_once_with("USB-D", "LSB-D", 0.0)
        rig.apply_transponder_state.assert_not_called()
        assert rig.is_connected  # never disconnected

    def test_apply_transponder_state_satmode_direct_band_change_still_disconnects(
        self, qtbot, db
    ) -> None:
        """A genuine band reassignment (DL/UL bands swapped, like AO-7's
        Mode A vs Mode B) must fall back to the existing disconnect +
        re-anchor path, not the live update."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._make_satmode_direct_rig(connected=True)
        rig._satmode_active = True
        rig.apply_mode_ctcss_live = MagicMock()
        rig.apply_transponder_state = MagicMock()
        w._rig_controller = rig
        w._current_transmitter = dict(self._TRANSMITTER_BAND_SWAPPED)
        w._ctcss_tone_hz = None

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig(dict(self._TRANSMITTER))

        rig.apply_mode_ctcss_live.assert_not_called()
        rig.apply_transponder_state.assert_called_once()
        assert not rig.is_connected  # disconnected on the UI thread first

    def test_apply_transponder_state_satmode_direct_no_previous_disconnects(
        self, qtbot, db
    ) -> None:
        """First-ever transponder selection (no previous_transmitter) must
        keep the existing disconnect + reconnect-required behaviour."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._make_satmode_direct_rig(connected=True)
        rig._satmode_active = True
        rig.apply_mode_ctcss_live = MagicMock()
        rig.apply_transponder_state = MagicMock()
        w._rig_controller = rig
        w._current_transmitter = dict(self._TRANSMITTER)
        w._ctcss_tone_hz = None

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig(None)

        rig.apply_mode_ctcss_live.assert_not_called()
        rig.apply_transponder_state.assert_called_once()
        assert not rig.is_connected

    def test_apply_transponder_state_satmode_direct_not_satmode_active_disconnects(
        self, qtbot, db
    ) -> None:
        """Same band pairing, but the rig is not currently in cross-band SAT
        mode (e.g. it's mid-transition, or same-band duplex) -- must not
        take the live path even though the band comparison alone would
        allow it."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._make_satmode_direct_rig(connected=True)
        rig._satmode_active = False
        rig.apply_mode_ctcss_live = MagicMock()
        rig.apply_transponder_state = MagicMock()
        w._rig_controller = rig
        w._current_transmitter = dict(self._TRANSMITTER_FT4_SAME_BAND)
        w._ctcss_tone_hz = None

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig(dict(self._TRANSMITTER))

        rig.apply_mode_ctcss_live.assert_not_called()
        rig.apply_transponder_state.assert_called_once()
        assert not rig.is_connected

    def _make_satmode_net_rig(self, connected: bool):
        from rig.controller import HamlibNetController, RigState

        ctrl = HamlibNetController(host="localhost", port=4532, is_satmode_rig=True)
        if connected:
            ctrl._sock = MagicMock()
            with ctrl._lock:
                ctrl._state = RigState.CONNECTED
        return ctrl

    def test_apply_transponder_state_satmode_net_stays_connected_same_band_pairing(
        self, qtbot, db
    ) -> None:
        """NET-mode satmode: same live path, calling apply_transponder_state()
        directly on the still-open connection (it was already safe to call
        while connected -- see the docstring)."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._make_satmode_net_rig(connected=True)
        rig.apply_transponder_state = MagicMock()
        w._rig_controller = rig
        w._current_transmitter = dict(self._TRANSMITTER_FT4_SAME_BAND)
        w._ctcss_tone_hz = None

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig(dict(self._TRANSMITTER))

        rig.apply_transponder_state.assert_called_once_with("USB-D", "LSB-D", 0.0)
        assert rig.is_connected  # never disconnected

    def test_apply_transponder_state_satmode_net_band_change_still_disconnects(
        self, qtbot, db
    ) -> None:
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        rig = self._make_satmode_net_rig(connected=True)
        rig.apply_transponder_state = MagicMock()
        w._rig_controller = rig
        w._current_transmitter = dict(self._TRANSMITTER_BAND_SWAPPED)
        w._ctcss_tone_hz = None

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._apply_transponder_state_to_rig(dict(self._TRANSMITTER))

        assert not rig.is_connected  # disconnected on the UI thread first
        rig.apply_transponder_state.assert_called_once()


class TestFt4TxDopplerOffsets:
    """get_ft4_tx_doppler_offsets_hz() / _ul_corr_at() -- the UL Doppler
    trajectory FT4's TX-time residual correction samples across an upcoming
    burst (see Ft4Tab._build_tx_doppler_offset_fn() and docs/hamlib.md
    "FT4 送信中ドップラー残差補正"). Mirrors _doppler_cycle()'s own UL
    computation but evaluated at several future timestamps via
    SatelliteEngine.observe(at=...) instead of "now"."""

    def _make_window(self, qtbot, db):
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def _fake_engine_at(self, rr_by_second: float = 0.0):
        """A fake SatelliteEngine.observe(at=...) whose range-rate is
        constant across the requested times (rr_by_second=0.0 -> constant
        nominal UL, no drift) -- callers needing a drifting trajectory pass
        a nonzero rr, which DopplerCalculator turns into a fixed UL shift
        (constant rr -> constant, nonzero UL correction each sample)."""
        from datetime import UTC as _UTC
        from datetime import datetime as _datetime

        class _FakeEngine:
            def observe(self, norad: int, at=None) -> Observation:
                return Observation(
                    norad_cat_id=norad,
                    timestamp=at or _datetime.now(_UTC),
                    elevation_deg=45.0,
                    azimuth_deg=180.0,
                    range_km=1000.0,
                    range_rate_km_s=rr_by_second,
                    is_above_horizon=True,
                )

        return _FakeEngine()

    _TRANSMITTER = {
        "downlink_low": 145_800_000,
        "downlink_high": 145_950_000,
        "uplink_low": 435_000_000,
        "uplink_high": 435_150_000,
        "invert": False,
        "mode": "USB",
    }

    def test_none_when_no_satellite_selected(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._engine = self._fake_engine_at()
        w._selected_norad = None
        w._current_transmitter = dict(self._TRANSMITTER)
        assert w.get_ft4_tx_doppler_offsets_hz(5.0) is None

    def test_none_when_no_transmitter(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._engine = self._fake_engine_at()
        w._selected_norad = 99999
        w._current_transmitter = None
        assert w.get_ft4_tx_doppler_offsets_hz(5.0) is None

    def test_returns_n_samples_covering_the_duration(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._engine = self._fake_engine_at(rr_by_second=0.0)
        w._selected_norad = 99999
        w._current_transmitter = dict(self._TRANSMITTER)
        w._dial_feedback_offset_hz = 0.0

        result = w.get_ft4_tx_doppler_offsets_hz(5.04, n_samples=6)

        assert result is not None
        assert len(result) == 6
        # rr=0 -> UL sits exactly at the band-centre nominal every sample.
        assert all(v == pytest.approx(435_075_000.0) for v in result)

    def test_folds_dial_feedback_offset(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._engine = self._fake_engine_at(rr_by_second=0.0)
        w._selected_norad = 99999
        w._current_transmitter = dict(self._TRANSMITTER)
        w._dial_feedback_offset_hz = 50.0

        result = w.get_ft4_tx_doppler_offsets_hz(5.04, n_samples=3)

        assert result is not None
        assert all(v == pytest.approx(435_075_050.0) for v in result)

    def test_folds_dial_feedback_offset_inverted(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._engine = self._fake_engine_at(rr_by_second=0.0)
        w._selected_norad = 99999
        w._current_transmitter = {**self._TRANSMITTER, "invert": True}
        w._dial_feedback_offset_hz = 50.0

        result = w.get_ft4_tx_doppler_offsets_hz(5.04, n_samples=3)

        assert result is not None
        assert all(v == pytest.approx(435_075_000.0 - 50.0) for v in result)


class TestSdrDopplerCycle:
    """_sdr_doppler_cycle() -- the fixed-50ms digital Doppler tracker for
    SDR-assigned Rig slots, independent of the Radio Control "Cycle"
    setting that drives _doppler_cycle() for physical rigs (see
    _sdr_doppler_cycle()'s own docstring for why they're split)."""

    def _make_window(self, qtbot, db):
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        # MainWindow always runs a 50 ms background worker that calls
        # _sdr_doppler_cycle() itself. These tests call it synchronously and
        # count calls on the mock rig, so a worker tick landing between _prep()
        # and the assertions (easy on a loaded CI runner) adds extra calls.
        # stop() does not join, so wait out one interval for the thread to exit.
        w._sdr_doppler_worker.stop()
        time.sleep(0.1)
        return w

    def _make_sdr_rig(self, connected: bool = True):
        rig = MagicMock()
        rig.is_sdr = True
        rig.is_connected = connected
        rig.is_replay = False
        rig.set_vfo_frequencies = MagicMock(return_value=True)
        return rig

    def _fake_engine(self, rr: float):
        class _FakeEngine:
            def observe(self, norad: int) -> Observation:
                return Observation(
                    norad_cat_id=norad,
                    timestamp=datetime.now(UTC),
                    elevation_deg=45.0,
                    azimuth_deg=180.0,
                    range_km=1000.0,
                    range_rate_km_s=rr,
                    is_above_horizon=True,
                )

        return _FakeEngine()

    _TRANSMITTER = {
        "downlink_low": 145_800_000,
        "downlink_high": 145_950_000,  # band centre 145_875_000
        "uplink_low": 435_000_000,
        "uplink_high": 435_150_000,
        "invert": False,
        "mode": "FM",
        "rx_offset_hz": 0.0,
    }

    def _prep(self, w, rig, rr: float = 0.0) -> None:
        w._rig_controller = rig
        w._rig2_controller = None
        w._engine = self._fake_engine(rr)
        w._selected_norad = 99999
        w._current_transmitter = dict(self._TRANSMITTER)

    def test_writes_doppler_corrected_frequency_plus_tune_offset(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_sdr_rig()
        self._prep(w, rig, rr=0.0)
        w._sdr_tune_offset = 500.0
        w._sdr_lock = False

        w._sdr_doppler_cycle()

        rig.set_vfo_frequencies.assert_called_once_with(145_875_500.0, None)

    def test_no_norad_selected_is_noop(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_sdr_rig()
        self._prep(w, rig)
        w._selected_norad = None

        w._sdr_doppler_cycle()

        rig.set_vfo_frequencies.assert_not_called()

    def test_neither_rig_slot_is_sdr_is_noop(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_sdr_rig()
        rig.is_sdr = False
        self._prep(w, rig)

        w._sdr_doppler_cycle()

        rig.set_vfo_frequencies.assert_not_called()

    def test_dial_feedback_offset_is_folded_in_unconditionally(self, qtbot, db) -> None:
        """Matches _doppler_cycle()'s own unconditional fold -- a manual
        dial-feedback offset accumulated via a *different* (physical) rig's
        Lock feature still shifts an SDR slot's tracking the same way."""
        w = self._make_window(qtbot, db)
        rig = self._make_sdr_rig()
        self._prep(w, rig, rr=0.0)
        w._sdr_tune_offset = 0.0
        w._sdr_lock = False
        w._dial_feedback_offset_hz = 120.0

        w._sdr_doppler_cycle()

        rig.set_vfo_frequencies.assert_called_once_with(145_875_120.0, None)

    def test_sdr_lock_reads_back_instead_of_writing(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig = self._make_sdr_rig()
        rig.get_frequency = MagicMock(return_value=145_876_000.0)
        self._prep(w, rig, rr=0.0)
        w._sdr_tune_offset = 0.0
        w._sdr_lock = True

        received: list = []
        w._sdr_lock_offset_computed.connect(received.append)
        w._sdr_doppler_cycle()

        rig.set_vfo_frequencies.assert_not_called()
        rig.get_frequency.assert_called_once()
        # live (145_876_000) - dl_corr (band centre, 145_875_000) = 1000.
        assert w._sdr_tune_offset == 1000.0
        assert received == [1000.0]

    def test_sdr_lock_off_resumes_from_last_computed_offset(self, qtbot, db) -> None:
        """Turning Lock off must resume tracking from wherever it was left,
        not snap back to the pure nominal trajectory -- same contract as
        the physical-rig dial-feedback Lock."""
        w = self._make_window(qtbot, db)
        rig = self._make_sdr_rig()
        self._prep(w, rig, rr=0.0)
        w._sdr_tune_offset = 1000.0  # as left by a prior Lock-on cycle
        w._sdr_lock = False

        w._sdr_doppler_cycle()

        rig.set_vfo_frequencies.assert_called_once_with(145_876_000.0, None)

    def test_rig2_sdr_slot_is_tracked_independently(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        rig1 = self._make_sdr_rig()
        rig1.is_sdr = False  # Rig 1 is a physical rig, not tracked here
        rig2 = self._make_sdr_rig()
        w._rig_controller = rig1
        w._rig2_controller = rig2
        w._engine = self._fake_engine(rr=0.0)
        w._selected_norad = 99999
        w._current_transmitter = dict(self._TRANSMITTER)
        w._sdr_tune_offset = 0.0
        w._sdr_lock = False

        w._sdr_doppler_cycle()

        rig1.set_vfo_frequencies.assert_not_called()
        rig2.set_vfo_frequencies.assert_called_once_with(145_875_000.0, None)


class TestRadioType:
    """Radio Type 設定テスト。"""

    def test_radio_type_combo_exists(self, qtbot, db) -> None:
        """RigSettingsDialog の Rig 1 パネルに _radio_type_combo が存在する。"""
        from ui.rig_dialog import RigSettingsDialog

        w = RigSettingsDialog(db)
        qtbot.addWidget(w)
        assert hasattr(w._panel1, "_radio_type_combo")

    def test_radio_type_default_full_duplex(self, qtbot, db) -> None:
        """デフォルトで full_duplex が選択されている。"""
        from ui.rig_dialog import RigSettingsDialog

        w = RigSettingsDialog(db)
        qtbot.addWidget(w)
        assert w._panel1._radio_type_combo.currentData() == "full_duplex"

    def test_radio_type_items(self, qtbot, db) -> None:
        """full_duplex / rx_only / tx_only の3選択肢がある。"""
        from ui.rig_dialog import RigSettingsDialog

        w = RigSettingsDialog(db)
        qtbot.addWidget(w)
        combo = w._panel1._radio_type_combo
        data_values = [combo.itemData(i) for i in range(combo.count())]
        assert "full_duplex" in data_values
        assert "rx_only" in data_values
        assert "tx_only" in data_values

    def test_net_controller_rx_only_skips_tx(self) -> None:
        """rx_only mode must not send the I command."""
        from unittest.mock import MagicMock

        from rig.controller import HamlibNetController

        ctrl = HamlibNetController(radio_type="rx_only")
        ctrl._sock = MagicMock()
        ctrl._state = __import__("rig.controller", fromlist=["RigState"]).RigState.CONNECTED

        sent = []

        def fake_cmd(c: str) -> str:
            sent.append(c)
            return "RPRT 0"

        ctrl._cmd_raw = fake_cmd  # type: ignore[method-assign]
        ctrl._last_dl_hz = None
        ctrl._last_ul_hz = None
        ctrl.set_vfo_frequencies(145_800_000, 435_000_000)
        assert any(c.startswith("F ") for c in sent)
        assert not any(c.startswith("I ") for c in sent)

    def test_net_controller_tx_only_is_simplex_on_uplink(self) -> None:
        """tx_only は単純なシンプレックス: UL を F（VFOA）で送り、I は送らない。"""
        from unittest.mock import MagicMock

        from rig.controller import HamlibNetController, RigState

        ctrl = HamlibNetController(radio_type="tx_only")
        ctrl._sock = MagicMock()
        ctrl._state = RigState.CONNECTED

        sent = []

        def fake_cmd(c: str) -> str:
            sent.append(c)
            return "RPRT 0"

        ctrl._cmd_raw = fake_cmd  # type: ignore[method-assign]
        ctrl._last_dl_hz = None
        ctrl._last_ul_hz = None
        ctrl.set_vfo_frequencies(145_800_000, 435_000_000)
        assert sent == ["F 435000000"]

    def test_net_controller_full_duplex_sends_both(self) -> None:
        """full_duplex モードでは F と I 両方を送信する。"""
        from unittest.mock import MagicMock

        from rig.controller import HamlibNetController, RigState

        ctrl = HamlibNetController(radio_type="full_duplex")
        ctrl._sock = MagicMock()
        ctrl._state = RigState.CONNECTED

        sent = []

        def fake_cmd(c: str) -> str:
            sent.append(c)
            return "RPRT 0"

        ctrl._cmd_raw = fake_cmd  # type: ignore[method-assign]
        ctrl._last_dl_hz = None
        ctrl._last_ul_hz = None
        ctrl.set_vfo_frequencies(145_800_000, 435_000_000)
        assert any(c.startswith("F ") for c in sent)
        assert any(c.startswith("I ") for c in sent)


class TestModeInvertDataModes:
    """FT4 calling-frequency transponders (RS-44) use mode="USB-D" with
    invert=True; the uplink must flip to the DATA-LSB equivalent just like
    a plain USB/LSB inverting transponder."""

    def test_usb_d_inverts_to_lsb_d(self) -> None:
        assert _MODE_INVERT["USB-D"] == "LSB-D"

    def test_lsb_d_inverts_to_usb_d(self) -> None:
        assert _MODE_INVERT["LSB-D"] == "USB-D"

    def test_ssb_inverts_to_lsb(self) -> None:
        """GitHub Issue #20 follow-up (AO-73, real-world report): the Add/Edit
        Transmitter dialog's Mode combo offers the generic "SSB" option
        (transmitter_dialog._MODES), which _build_live_hamlib_mode_map()
        already treats as equivalent to "USB" for the downlink -- but "SSB"
        was missing from this table entirely, so invert=True never flipped
        the uplink, and both sides silently ended up on USB."""
        assert _MODE_INVERT["SSB"] == "LSB"


class TestFetchAllTleSourcesGuardAndFeedback:
    """_fetch_all_tle_sources() (shared by Satellite > Update TLE and
    Settings > OK) used to have no concurrency guard and no status feedback
    until well after the initial 6-group bulk loop -- a real log
    (2026-08-10) showed a user pressing Update TLE, seeing nothing happen
    for the ~20s+ each group can take to time out on a bad connection, and
    pressing it again, which started a second _fetch_all() thread racing
    the first one over the same 6 sources.
    """

    class _SyncThread:
        """Runs the target synchronously instead of spawning a real thread,
        so the guard/message assertions below don't need to wait on one."""

        def __init__(self, target=None, daemon=None, **kwargs) -> None:
            self._target = target

        def start(self) -> None:
            if self._target is not None:
                self._target()

    def _make_window(self, qtbot, db: sqlite3.Connection, tle_manager: TLEManager) -> MainWindow:
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def _stub_reachable(self, w: MainWindow) -> None:
        """Mocks the upfront combined connectivity check (2026-08-11 redesign)
        as reachable, so tests that aren't specifically about the
        unreachable path exercise the normal fetch flow instead of
        returning early."""
        from unittest.mock import AsyncMock

        w._tle_manager.is_celestrak_bulk_group_reachable = AsyncMock(  # type: ignore[method-assign]
            return_value=True
        )
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=True)  # type: ignore[method-assign]

    def test_defaults_to_not_in_progress(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        assert w._tle_fetch_in_progress is False

    def test_second_call_is_ignored_while_a_fetch_is_already_running(
        self, qtbot, db, tle_manager
    ) -> None:
        from unittest.mock import patch

        w = self._make_window(qtbot, db, tle_manager)
        w._tle_fetch_in_progress = True

        with patch("ui.main_window.threading.Thread") as mock_thread_cls:
            w._fetch_all_tle_sources()

        mock_thread_cls.assert_not_called()

    def test_shows_immediate_status_message_before_the_bulk_loop(
        self, qtbot, db, tle_manager
    ) -> None:
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_reachable(w)
        received: list[str] = []
        w._sync_progress.connect(received.append)

        w._tle_manager.fetch_and_update = AsyncMock(  # type: ignore[method-assign]
            return_value={"inserted": 0, "updated": 0, "errors": 0}
        )
        w._tle_manager.fetch_active_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "inserted": 0,
                "updated": 0,
                "no_tle": 0,
                "hidden_unknown": 0,
                "hidden_expired": 0,
                "errors": 0,
                "celestrak_blocked": 0,
                "satnogs_blocked": 0,
                "phase2_total": 0,
                "phase2_unresolved": 0,
            }
        )

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._fetch_all_tle_sources()

        assert any("Updating TLEs" in m for m in received)

    def test_in_progress_flag_is_reset_after_completion(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_reachable(w)
        w._tle_manager.fetch_and_update = AsyncMock(  # type: ignore[method-assign]
            return_value={"inserted": 0, "updated": 0, "errors": 0}
        )
        w._tle_manager.fetch_active_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "inserted": 0,
                "updated": 0,
                "no_tle": 0,
                "hidden_unknown": 0,
                "hidden_expired": 0,
                "errors": 0,
                "celestrak_blocked": 0,
                "satnogs_blocked": 0,
                "phase2_total": 0,
                "phase2_unresolved": 0,
            }
        )

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._fetch_all_tle_sources()

        assert w._tle_fetch_in_progress is False

    def test_in_progress_flag_is_reset_even_if_the_bulk_loop_raises(
        self, qtbot, db, tle_manager
    ) -> None:
        """The finally: block must still clear the flag on an unexpected
        exception, or one bad run would permanently lock out all further
        Update TLE presses until the app is restarted."""
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_reachable(w)
        w._tle_manager.fetch_and_update = AsyncMock(  # type: ignore[method-assign]
            side_effect=RuntimeError("boom")
        )
        w._tle_manager.fetch_active_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "inserted": 0,
                "updated": 0,
                "no_tle": 0,
                "hidden_unknown": 0,
                "hidden_expired": 0,
                "errors": 0,
                "celestrak_blocked": 0,
                "satnogs_blocked": 0,
                "phase2_total": 0,
                "phase2_unresolved": 0,
            }
        )

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._fetch_all_tle_sources()

        assert w._tle_fetch_in_progress is False

    def test_calls_fetch_provisional_tles(self, qtbot, db, tle_manager) -> None:
        """fetch_provisional_tles() (NORAD >= 90000) used to never be called
        from here at all -- the exact same class of bug fetch_active_tles()
        had before it was added above, just never fixed for provisional
        satellites (2026-08-11 audit). Pressing Update TLE must now also
        attempt to refresh them, unconditionally (bypassing its own
        staleness gate, same rationale as fetch_active_tles() above)."""
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_reachable(w)
        w._tle_manager.fetch_and_update = AsyncMock(  # type: ignore[method-assign]
            return_value={"inserted": 0, "updated": 0, "errors": 0}
        )
        w._tle_manager.fetch_active_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "inserted": 0,
                "updated": 0,
                "no_tle": 0,
                "hidden_unknown": 0,
                "hidden_expired": 0,
                "errors": 0,
                "celestrak_blocked": 0,
                "satnogs_blocked": 0,
                "phase2_total": 0,
                "phase2_unresolved": 0,
            }
        )
        prov_mock = AsyncMock(
            return_value={
                "inserted": 1,
                "updated": 0,
                "no_tle": 0,
                "hidden_unknown": 0,
                "hidden_expired": 0,
                "errors": 0,
            }
        )
        w._tle_manager.fetch_provisional_tles = prov_mock  # type: ignore[method-assign]
        # is_provisional_tle_stale() itself must NOT gate this call -- pressing
        # Update TLE is an explicit "now" request, so make the cache look
        # freshly-fetched and confirm the call still happens anyway.
        w._tle_manager.is_provisional_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._fetch_all_tle_sources()

        prov_mock.assert_awaited_once()

    def test_blocked_status_message_survives_the_provisional_fetch_afterward(
        self, qtbot, db, tle_manager
    ) -> None:
        """2026-08-11 regression: fetch_provisional_tles() runs *after*
        fetch_active_tles() and reports its own progress through the same
        status-bar signal. When fetch_active_tles() came back blocked, the
        "blocked, retry in Nh" message must be shown *after*
        fetch_provisional_tles() finishes, not right after
        fetch_active_tles() -- otherwise provisional's own "Fetching
        provisional TLEs... (N/N)" progress message clobbers it, and the
        final blank-out is deliberately skipped while blocked (so the user
        can read the message), leaving that stale progress line stuck on
        screen forever. Reported live: the status bar stayed on "Fetching
        provisional TLEs..." even though every fetch had already finished
        successfully, so the user force-closed the app thinking it hung."""
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_reachable(w)
        w._tle_manager.fetch_and_update = AsyncMock(  # type: ignore[method-assign]
            return_value={"inserted": 0, "updated": 0, "errors": 0}
        )
        w._tle_manager.fetch_active_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "inserted": 0,
                "updated": 125,
                "no_tle": 1,
                "hidden_unknown": 0,
                "hidden_expired": 0,
                "errors": 1,
                "celestrak_blocked": 1,
                "satnogs_blocked": 0,
                "phase2_total": 126,
                "phase2_unresolved": 1,
            }
        )

        async def _prov_side_effect(progress_callback=None, **kwargs):
            if progress_callback is not None:
                progress_callback(175, 175)
            return {
                "inserted": 3,
                "updated": 138,
                "no_tle": 34,
                "hidden_unknown": 0,
                "hidden_expired": 33,
                "errors": 0,
            }

        w._tle_manager.fetch_provisional_tles = AsyncMock(  # type: ignore[method-assign]
            side_effect=_prov_side_effect
        )
        received: list[str] = []
        w._sync_progress.connect(received.append)

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._fetch_all_tle_sources()

        assert "Fetching provisional TLEs" not in received[-1]
        assert received[-1] == "⚠ CelesTrak blocked — retry in 3h (1 satellite(s) still unresolved)"

    def test_celestrak_unreachable_skips_group_fetch_but_satnogs_steps_still_run(
        self, qtbot, db, tle_manager
    ) -> None:
        """2026-08-13 redesign (user report: after the 2026-08-11 all-or-
        nothing abort, a CelesTrak-only outage was blocking SATNOGS-only
        steps too, even though they don't need CelesTrak at all -- and
        fetch_active_tles()'s own Phase 1 was still making its own doomed
        connection attempt to a host already confirmed unreachable,
        surfacing confusing "CelesTrak active..." progress right after the
        "Cannot connect to CelesTrak" message). Pressing Update TLE against
        an unreachable CelesTrak (with SATNOGS still reachable) must skip
        only the CelesTrak-only 6-group bulk loop; fetch_active_tles() (told
        celestrak_reachable=False so its Phase 1 doesn't retry) and
        fetch_provisional_tles() (SATNOGS-only) must still run."""
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        w._tle_manager.is_celestrak_bulk_group_reachable = AsyncMock(  # type: ignore[method-assign]
            return_value=False
        )
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=True)  # type: ignore[method-assign]
        fetch_and_update_mock = AsyncMock(return_value={"inserted": 0, "updated": 0, "errors": 0})
        w._tle_manager.fetch_and_update = fetch_and_update_mock  # type: ignore[method-assign]
        active_mock = AsyncMock(
            return_value={
                "inserted": 0,
                "updated": 0,
                "no_tle": 0,
                "hidden_unknown": 0,
                "hidden_expired": 0,
                "errors": 0,
                "celestrak_blocked": 0,
                "satnogs_blocked": 0,
                "phase2_total": 0,
                "phase2_unresolved": 0,
            }
        )
        w._tle_manager.fetch_active_tles = active_mock  # type: ignore[method-assign]
        prov_mock = AsyncMock(return_value={"inserted": 0, "updated": 0, "errors": 0})
        w._tle_manager.fetch_provisional_tles = prov_mock  # type: ignore[method-assign]
        received: list[str] = []
        w._sync_progress.connect(received.append)

        with (
            patch("ui.main_window.threading.Thread", self._SyncThread),
            patch("time.sleep") as sleep_mock,
        ):
            w._fetch_all_tle_sources()

        # The "one host down" message is shown for ~3s before falling
        # through to the reachable host's own steps, not the "both down"
        # 10s case.
        # patch("time.sleep") is process-wide, so MainWindow's own background
        # threads (now non-blocking) can log extra sleeps and race a strict
        # assert_called_once. Only assert the connectivity branch took the 3s
        # "one host down" pause and not the 10s "both down" one.
        _sleeps = [c.args[0] for c in sleep_mock.call_args_list if c.args]
        assert 3.0 in _sleeps and 10.0 not in _sleeps
        fetch_and_update_mock.assert_not_awaited()
        active_mock.assert_awaited_once()
        assert active_mock.await_args.kwargs["celestrak_reachable"] is False
        assert active_mock.await_args.kwargs["satnogs_reachable"] is True
        prov_mock.assert_awaited_once()
        assert any("Cannot connect to CelesTrak" in m for m in received)

    @pytest.mark.parametrize(("unresolved", "remembered"), [(1, True), (5, False)])
    def test_first_start_of_a_new_version_fetches_fresh_tles(
        self, qtbot, db, tle_manager, monkeypatch, unresolved: int, remembered: bool
    ) -> None:
        """Both TLE fetches run despite fresh caches; the version is remembered
        only if SATNOGS answered, so a failed run is repeated next start."""
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        # Only this window: changing QApplication's version would also reach the
        # start-up update check still pending in earlier windows.
        monkeypatch.setattr(w, "_app_version", lambda: "9.9.9")
        mgr = w._tle_manager
        mgr.is_celestrak_bulk_group_reachable = AsyncMock(return_value=False)  # type: ignore[method-assign]
        mgr.is_satnogs_reachable = AsyncMock(return_value=True)  # type: ignore[method-assign]
        w._transmitter_manager.sync_satellite_names = AsyncMock(  # type: ignore[method-assign]
            return_value={"updated": 0, "skipped": 0}
        )
        active_mock = AsyncMock(return_value={"phase2_total": 5, "phase2_unresolved": unresolved})
        mgr.fetch_active_tles = active_mock  # type: ignore[method-assign]
        prov_mock = AsyncMock(return_value={})
        mgr.fetch_provisional_tles = prov_mock  # type: ignore[method-assign]
        mgr.fetch_meteor_tles = AsyncMock(return_value={"found": 0})  # type: ignore[method-assign]
        mgr.is_active_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        mgr.is_active_tle_retry_due = MagicMock(return_value=False)  # type: ignore[method-assign]
        mgr.is_provisional_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]

        with patch("time.sleep"):
            w._refresh_satellite_names_sync()

        active_mock.assert_awaited_once()
        prov_mock.assert_awaited_once()
        assert mgr.is_new_version_for_tle_fetch("9.9.9") is not remembered

    def test_shows_error_naming_both_hosts_when_both_unreachable(
        self, qtbot, db, tle_manager
    ) -> None:
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        w._tle_manager.is_celestrak_bulk_group_reachable = AsyncMock(  # type: ignore[method-assign]
            return_value=False
        )
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=False)  # type: ignore[method-assign]
        received: list[str] = []
        w._sync_progress.connect(received.append)

        with (
            patch("ui.main_window.threading.Thread", self._SyncThread),
            patch("time.sleep") as sleep_mock,
        ):
            w._fetch_all_tle_sources()

        # Both hosts down shows the combined message for ~10s and leaves it
        # in the status bar.
        # patch("time.sleep") is process-wide, so MainWindow's own background
        # threads (now non-blocking) can log extra sleeps and race a strict
        # assert_called_once. Only assert the connectivity branch took the 10s
        # "both hosts down" pause and not the 3s "one host down" one.
        _sleeps = [c.args[0] for c in sleep_mock.call_args_list if c.args]
        assert 10.0 in _sleeps and 3.0 not in _sleeps
        assert "CelesTrak" in received[-2] and "SATNOGS" in received[-2]
        assert received[-1] == received[-2]  # stays until a recheck finds a host again


class TestActiveTleRetryScheduling:
    """_schedule_active_tle_retry_if_blocked() queues a one-shot retry when
    TLEManager.fetch_active_tles() reports it had to cut a Phase 2 provider
    fallback short (TLEManager._ErrorCountBreaker) -- see that class's
    docstring for the incident (Update TLE could otherwise leave a
    satellite unresolved indefinitely once a run tripped a provider's own
    abuse protection) this closes the loop on.
    """

    def _make_window(self, qtbot, db: sqlite3.Connection, tle_manager: TLEManager) -> MainWindow:
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def test_no_op_when_scheduler_is_none(self, qtbot, db, tle_manager) -> None:
        """_start_scheduler() is disabled for every test in this file (see
        _no_background_sync), so self._scheduler is always None here --
        this must not raise even when the result reports a block, and the
        persisted marker (which doesn't depend on the scheduler at all)
        must still be set."""
        w = self._make_window(qtbot, db, tle_manager)
        assert w._scheduler is None
        w._schedule_active_tle_retry_if_blocked({"celestrak_blocked": 1, "satnogs_blocked": 0})
        assert w._tle_manager.is_active_tle_retry_due() is False  # ~3h out, not due yet
        assert w._tle_manager.get_active_tle_retry_after() is not None

    def test_schedules_retry_when_celestrak_blocked(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        w._scheduler = MagicMock()

        w._schedule_active_tle_retry_if_blocked({"celestrak_blocked": 1, "satnogs_blocked": 0})

        w._scheduler.add_job.assert_called_once()
        args, kwargs = w._scheduler.add_job.call_args
        assert args[0] == w._refresh_active_tle_sync
        assert args[1] == "date"
        assert kwargs["id"] == "active_tle_retry"
        assert kwargs["replace_existing"] is True
        # ~3 hours out, comfortably past CelesTrak's documented 2h window.
        delay = kwargs["run_date"] - datetime.now(UTC)
        assert timedelta(hours=2, minutes=55) < delay < timedelta(hours=3, minutes=5)
        # The persisted marker must agree with the in-memory job's run_date.
        persisted = w._tle_manager.get_active_tle_retry_after()
        assert persisted is not None
        assert abs((persisted - kwargs["run_date"]).total_seconds()) < 1

    def test_schedules_retry_when_satnogs_blocked(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        w._scheduler = MagicMock()

        w._schedule_active_tle_retry_if_blocked({"celestrak_blocked": 0, "satnogs_blocked": 1})

        w._scheduler.add_job.assert_called_once()

    def test_no_retry_scheduled_on_a_clean_result(self, qtbot, db, tle_manager) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        w._scheduler = MagicMock()

        w._schedule_active_tle_retry_if_blocked({"celestrak_blocked": 0, "satnogs_blocked": 0})

        w._scheduler.add_job.assert_not_called()
        assert w._tle_manager.get_active_tle_retry_after() is None

    def test_status_bar_shows_blocked_provider_and_resume_time(
        self, qtbot, db, tle_manager
    ) -> None:
        """A blocked run must leave a clear, human-readable status message
        behind -- not just go quiet or get stuck on a mid-fetch progress
        line with no indication of what's happening or when it'll resume
        (the exact "is this just taking time?" confusion reported
        2026-08-10). 2026-08-11: no longer framed as "Fetched X/Y" using
        phase2_total/phase2_unresolved -- those numbers describe Phase 2's
        SATNOGS bulk dump, unrelated to *why* the run is pausing (Phase 1's
        GROUP=active getting blocked), so the message now names the actual
        blocked provider and only mentions the unresolved count separately.
        """
        w = self._make_window(qtbot, db, tle_manager)
        received: list[str] = []
        w._sync_progress.connect(received.append)

        w._schedule_active_tle_retry_if_blocked(
            {
                "celestrak_blocked": 1,
                "satnogs_blocked": 0,
                "phase2_total": 846,
                "phase2_unresolved": 446,
            }
        )

        assert (
            received[-1] == "⚠ CelesTrak blocked — retry in 3h (446 satellite(s) still unresolved)"
        )

    def test_clean_result_clears_a_previously_persisted_marker(
        self, qtbot, db, tle_manager
    ) -> None:
        """A later, successful run must clear a marker left behind by an
        earlier blocked run -- otherwise a stale retry-due time could keep
        forcing fetches long after everything was actually resolved."""
        w = self._make_window(qtbot, db, tle_manager)
        w._scheduler = MagicMock()
        w._schedule_active_tle_retry_if_blocked({"celestrak_blocked": 1, "satnogs_blocked": 0})
        assert w._tle_manager.get_active_tle_retry_after() is not None

        w._schedule_active_tle_retry_if_blocked({"celestrak_blocked": 0, "satnogs_blocked": 0})

        assert w._tle_manager.get_active_tle_retry_after() is None

    def test_survives_reconstructing_main_window_on_the_same_db(
        self, qtbot, db, tle_manager
    ) -> None:
        """Simulates the app being closed and reopened: a blocked run's
        marker, persisted by one MainWindow instance, must still be visible
        (and due) to a brand-new MainWindow built on the same DB -- this is
        what lets the *next* launch's startup path pick up where a blocked
        run left off, even though the in-memory APScheduler job from the
        first instance is long gone (2026-08-11 fix)."""
        w1 = self._make_window(qtbot, db, tle_manager)
        w1._scheduler = None
        w1._schedule_active_tle_retry_if_blocked({"celestrak_blocked": 1, "satnogs_blocked": 0})
        # Back-date the marker so the "new launch" sees it as already due,
        # without needing the test to actually wait 3 hours.
        db.execute(
            "UPDATE app_settings SET value = ? WHERE key = 'active_tle_retry_after'",
            ((datetime.now(UTC) - timedelta(minutes=1)).isoformat(),),
        )
        db.commit()

        w2 = self._make_window(qtbot, db, tle_manager)
        assert w2._tle_manager.is_active_tle_retry_due() is True

    def test_already_reported_provider_suppresses_the_message_but_still_schedules(
        self, qtbot, db, tle_manager
    ) -> None:
        """2026-08-13 report: fetch_active_tles(celestrak_reachable=False)
        (called when the caller's own upfront probe already found CelesTrak
        unreachable and already showed "Cannot connect to CelesTrak")
        records a breaker block exactly as if a fresh attempt had failed,
        so celestrak_blocked=1 comes back even though no second connection
        attempt was made. Passing that provider in already_reported must
        suppress the "blocked, retry in Nh" message (it would misleadingly
        imply a new attempt just failed) while still scheduling the retry
        (that part is genuinely useful regardless of how the block was
        determined)."""
        w = self._make_window(qtbot, db, tle_manager)
        w._scheduler = MagicMock()
        received: list[str] = []
        w._sync_progress.connect(received.append)

        result = w._schedule_active_tle_retry_if_blocked(
            {"celestrak_blocked": 1, "satnogs_blocked": 0},
            already_reported={"CelesTrak"},
        )

        assert result is False
        assert received == []
        w._scheduler.add_job.assert_called_once()
        assert w._tle_manager.get_active_tle_retry_after() is not None

    def test_returns_true_and_shows_message_for_a_genuinely_new_block(
        self, qtbot, db, tle_manager
    ) -> None:
        w = self._make_window(qtbot, db, tle_manager)
        received: list[str] = []
        w._sync_progress.connect(received.append)

        result = w._schedule_active_tle_retry_if_blocked(
            {"celestrak_blocked": 1, "satnogs_blocked": 0}
        )

        assert result is True
        assert received[-1] == "⚠ CelesTrak blocked — retry in 3h"

    def test_mixed_only_the_newly_blocked_provider_is_named(self, qtbot, db, tle_manager) -> None:
        """CelesTrak was already reported earlier this run; SATNOGS getting
        blocked here is new information the user hasn't seen yet, so it
        alone should appear in the message."""
        w = self._make_window(qtbot, db, tle_manager)
        received: list[str] = []
        w._sync_progress.connect(received.append)

        result = w._schedule_active_tle_retry_if_blocked(
            {"celestrak_blocked": 1, "satnogs_blocked": 1},
            already_reported={"CelesTrak"},
        )

        assert result is True
        assert received[-1] == "⚠ SATNOGS blocked — retry in 3h"


class TestRefreshSatelliteNamesSyncGatesProvisionalFetch:
    """_refresh_satellite_names_sync() (the startup TLE-sync chain) used to
    call fetch_provisional_tles() unconditionally on every launch, with no
    staleness check at all -- unlike fetch_active_tles() a few lines above
    it, which already checks is_active_tle_stale(). Closing and reopening
    the app in quick succession re-ran the provisional fetch every single
    time regardless of CLAUDE.md's documented 12h cadence (reported
    2026-08-11). is_provisional_tle_stale() now gates this the same way.
    """

    def _make_window(self, qtbot, db: sqlite3.Connection, tle_manager: TLEManager) -> MainWindow:
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def _stub_everything_else(self, w: MainWindow) -> None:
        """Mocks every other step of the chain so a test can isolate just
        the provisional-fetch gating, without making real network calls or
        depending on what SettingsDialog.get_enabled_sources() happens to
        default to against a fresh empty DB."""
        from unittest.mock import AsyncMock

        w._tle_manager.is_celestrak_bulk_group_reachable = AsyncMock(  # type: ignore[method-assign]
            return_value=True
        )
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=True)  # type: ignore[method-assign]
        w._transmitter_manager.sync_satellite_names = AsyncMock(  # type: ignore[method-assign]
            return_value={"updated": 0, "skipped": 0}
        )
        w._tle_manager.is_active_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.is_active_tle_retry_due = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.fetch_legacy_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={"found": 0, "hidden": 0, "errors": 0}
        )
        w._tle_manager.fetch_meteor_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={"found": 0, "skipped": 0, "errors": 0}
        )
        w._tle_manager.fetch_and_update = AsyncMock(  # type: ignore[method-assign]
            return_value={"inserted": 0, "updated": 0, "errors": 0}
        )

    def test_skips_fetch_when_cache_is_fresh(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_everything_else(w)
        w._tle_manager.is_provisional_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        prov_mock = AsyncMock(return_value={"inserted": 0, "updated": 0, "errors": 0})
        w._tle_manager.fetch_provisional_tles = prov_mock  # type: ignore[method-assign]

        w._refresh_satellite_names_sync()

        prov_mock.assert_not_awaited()

    def test_fetches_when_cache_is_stale(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_everything_else(w)
        w._tle_manager.is_provisional_tle_stale = MagicMock(return_value=True)  # type: ignore[method-assign]
        prov_mock = AsyncMock(return_value={"inserted": 0, "updated": 0, "errors": 0})
        w._tle_manager.fetch_provisional_tles = prov_mock  # type: ignore[method-assign]

        w._refresh_satellite_names_sync()

        prov_mock.assert_awaited_once()


class TestRefreshSatelliteNamesSyncGatesSatelliteNamesSync:
    """_refresh_satellite_names_sync() (the startup TLE-sync chain) used to
    call sync_satellite_names() unconditionally on every launch, with no
    staleness check at all -- unlike every other step in the same chain.
    Closing and reopening the app in quick succession re-ran the full
    ~2700-satellite paginated /api/satellites/ sync every single time,
    taking anywhere from ~10s to ~45s depending on network conditions
    (reported 2026-08-13). TransmitterManager.is_satellite_names_stale()
    (default 24h) now gates this the same way the other steps are gated.
    """

    def _make_window(self, qtbot, db: sqlite3.Connection, tle_manager: TLEManager) -> MainWindow:
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def _stub_everything_else(self, w: MainWindow) -> None:
        """Mocks every other step of the chain so a test can isolate just
        the satellite-names-sync gating, without making real network calls
        or depending on what SettingsDialog.get_enabled_sources() happens
        to default to against a fresh empty DB."""
        from unittest.mock import AsyncMock

        w._tle_manager.is_celestrak_bulk_group_reachable = AsyncMock(  # type: ignore[method-assign]
            return_value=True
        )
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=True)  # type: ignore[method-assign]
        w._tle_manager.is_active_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.is_active_tle_retry_due = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.is_provisional_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.fetch_active_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "inserted": 0,
                "updated": 0,
                "no_tle": 0,
                "hidden_unknown": 0,
                "hidden_expired": 0,
                "errors": 0,
                "celestrak_blocked": 0,
                "satnogs_blocked": 0,
                "phase2_total": 0,
                "phase2_unresolved": 0,
            }
        )
        w._tle_manager.fetch_legacy_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={"found": 0, "hidden": 0, "errors": 0}
        )
        w._tle_manager.fetch_meteor_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={"found": 0, "skipped": 0, "errors": 0}
        )
        w._tle_manager.fetch_and_update = AsyncMock(  # type: ignore[method-assign]
            return_value={"inserted": 0, "updated": 0, "errors": 0}
        )

    def test_skips_sync_when_cache_is_fresh(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_everything_else(w)
        w._transmitter_manager.is_satellite_names_stale = MagicMock(  # type: ignore[method-assign]
            return_value=False
        )
        sync_names_mock = AsyncMock(return_value={"updated": 0, "skipped": 0})
        w._transmitter_manager.sync_satellite_names = sync_names_mock  # type: ignore[method-assign]

        w._refresh_satellite_names_sync()

        sync_names_mock.assert_not_awaited()

    def test_syncs_when_cache_is_stale(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_everything_else(w)
        w._transmitter_manager.is_satellite_names_stale = MagicMock(  # type: ignore[method-assign]
            return_value=True
        )
        sync_names_mock = AsyncMock(return_value={"updated": 0, "skipped": 0})
        w._transmitter_manager.sync_satellite_names = sync_names_mock  # type: ignore[method-assign]

        w._refresh_satellite_names_sync()

        sync_names_mock.assert_awaited_once()


class TestRefreshSatelliteNamesSyncGroupTleMessages:
    """The bulk CelesTrak group-fetch loop (stations/amateur/cubesat/weather/
    earth-obs/science) used to show one static "Fetching group TLEs (first
    run)..." message for the whole loop, with no indication of which group
    was actually being fetched -- indistinguishable from a hang for a batch
    of several groups (reported 2026-08-11, by analogy with the identical
    complaint already addressed for fetch_active_tles()/fetch_provisional_tles()
    Phase 2 progress). Now emits one message per group with its position
    in the batch, and logs is_source_stale()/is_group_empty() separately
    per source so a report of "this group keeps refetching right after a
    full sync" can be diagnosed from the log (is_group_empty()'s fixed
    minimum-count threshold vs is_source_stale()'s elapsed-time check).
    """

    def _make_window(self, qtbot, db: sqlite3.Connection, tle_manager: TLEManager) -> MainWindow:
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def _stub_everything_except_the_group_loop(self, w: MainWindow) -> None:
        from unittest.mock import AsyncMock

        w._transmitter_manager.sync_satellite_names = AsyncMock(  # type: ignore[method-assign]
            return_value={"updated": 0, "skipped": 0}
        )
        w._tle_manager.is_active_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.is_active_tle_retry_due = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.is_provisional_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.fetch_legacy_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={"found": 0, "hidden": 0, "errors": 0}
        )
        w._tle_manager.fetch_meteor_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={"found": 0, "skipped": 0, "errors": 0}
        )
        # Default to reachable (checked once, up front -- 2026-08-11 redesign)
        # so existing tests exercise the actual fetch loop; tests for the
        # unreachable path override these to False.
        w._tle_manager.is_celestrak_bulk_group_reachable = AsyncMock(  # type: ignore[method-assign]
            return_value=True
        )
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=True)  # type: ignore[method-assign]

    def _set_enabled_sources(self, db: sqlite3.Connection, sources: list[str]) -> None:
        import json

        db.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('tle_enabled_sources', ?)",
            (json.dumps(sources),),
        )
        db.commit()

    def test_emits_one_message_per_group_with_position_in_batch(
        self, qtbot, db, tle_manager
    ) -> None:
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_everything_except_the_group_loop(w)
        self._set_enabled_sources(db, ["celestrak-amateur", "celestrak-cubesat"])
        w._tle_manager.is_source_stale = MagicMock(return_value=True)  # type: ignore[method-assign]
        w._tle_manager.is_group_empty = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.fetch_and_update = AsyncMock(  # type: ignore[method-assign]
            return_value={"inserted": 0, "updated": 0, "errors": 0}
        )
        received: list[str] = []
        w._sync_progress.connect(received.append)

        w._refresh_satellite_names_sync()

        # Human-readable display names (2026-08-13), not the raw internal
        # source names -- "celestrak-amateur" was confusing about what was
        # actually being fetched.
        group_messages = [m for m in received if "Fetching group TLEs" in m]
        assert any("Amateur Satellites (CelesTrak)" in m and "(1/2)" in m for m in group_messages)
        assert any("CubeSat (CelesTrak)" in m and "(2/2)" in m for m in group_messages)

    def test_no_message_when_nothing_is_stale_or_empty(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_everything_except_the_group_loop(w)
        self._set_enabled_sources(db, ["celestrak-amateur"])
        w._tle_manager.is_source_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.is_group_empty = MagicMock(return_value=False)  # type: ignore[method-assign]
        fetch_mock = AsyncMock(return_value={"inserted": 0, "updated": 0, "errors": 0})
        w._tle_manager.fetch_and_update = fetch_mock  # type: ignore[method-assign]
        received: list[str] = []
        w._sync_progress.connect(received.append)

        w._refresh_satellite_names_sync()

        assert not any("Fetching group TLEs" in m for m in received)
        fetch_mock.assert_not_awaited()

    def test_group_empty_alone_still_triggers_a_fetch(self, qtbot, db, tle_manager) -> None:
        """A source that is_source_stale() considers fresh must still be
        refetched if is_group_empty() flags it (the upgrade-case /
        sparse-population detector) -- confirms the OR condition still
        works after the loop was rewritten to track each reason."""
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_everything_except_the_group_loop(w)
        self._set_enabled_sources(db, ["celestrak-science"])
        w._tle_manager.is_source_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.is_group_empty = MagicMock(return_value=True)  # type: ignore[method-assign]
        fetch_mock = AsyncMock(return_value={"inserted": 0, "updated": 0, "errors": 0})
        w._tle_manager.fetch_and_update = fetch_mock  # type: ignore[method-assign]

        w._refresh_satellite_names_sync()

        fetch_mock.assert_awaited_once_with("celestrak-science")

    def test_group_loop_no_longer_probes_for_itself(self, qtbot, db, tle_manager) -> None:
        """2026-08-11 redesign: the per-loop reachability probe that used to
        live inside the group-fetch block was removed -- reachability is
        now checked exactly once, up front, before this method does
        anything at all (see TestRefreshSatelliteNamesSyncConnectivityCheck).
        This just confirms the group loop itself runs unconditionally
        once execution reaches it (is_celestrak_bulk_group_reachable() is
        stubbed True here purely to satisfy the upfront check, not queried
        again for the loop itself)."""
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        self._stub_everything_except_the_group_loop(w)
        self._set_enabled_sources(db, ["celestrak-amateur"])
        w._tle_manager.is_source_stale = MagicMock(return_value=True)  # type: ignore[method-assign]
        w._tle_manager.is_group_empty = MagicMock(return_value=False)  # type: ignore[method-assign]
        fetch_mock = AsyncMock(return_value={"inserted": 0, "updated": 0, "errors": 0})
        w._tle_manager.fetch_and_update = fetch_mock  # type: ignore[method-assign]

        w._refresh_satellite_names_sync()

        fetch_mock.assert_awaited_once_with("celestrak-amateur")


class TestRefreshSatelliteNamesSyncConnectivityCheck:
    """2026-08-11 redesign, prompted by a user report: each step used to
    discover an unreachable host on its own, one 10-30s timeout at a time,
    so a clear error didn't appear until several minutes and multiple
    silently-failed steps in -- and by then an unrelated step's normal
    status message (e.g. "CelesTrak blocked — retry in 3h" from
    fetch_active_tles()) had already overwritten it, making the error look
    like it arrived too late or never at all. Both hosts (CelesTrak and
    SATNOGS) are checked exactly once, up front, before anything else in
    the chain runs.

    2026-08-13 redesign: the original version of this stopped the entire
    chain on ANY single host being unreachable, even though most steps
    only depend on one of the two hosts -- a CelesTrak-only outage was
    blocking SATNOGS-only steps (satellite name sync, fetch_active_tles()'s
    Phase 2, provisional TLEs) that had nothing to do with CelesTrak. Each
    step is now individually gated on the host(s) it actually needs; only
    when BOTH hosts are unreachable does the chain stop after the local,
    no-network community-transmitter load.
    """

    def _make_window(self, qtbot, db: sqlite3.Connection, tle_manager: TLEManager) -> MainWindow:
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def test_celestrak_unreachable_skips_celestrak_only_steps_but_satnogs_continues(
        self, qtbot, db, tle_manager
    ) -> None:
        """2026-08-13 redesign: a CelesTrak-only outage must no longer abort
        the whole startup sync -- steps that only need SATNOGS (satellite
        name sync, fetch_active_tles()'s Phase 2, provisional TLEs) still
        run; fetch_active_tles() is told celestrak_reachable=False so its
        own Phase 1 doesn't retry a connection already confirmed down. Only
        the CelesTrak-only steps (legacy TLE cleanup, the 6-group bulk
        fetch) are skipped; the METEOR check runs and falls back to SATNOGS."""
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        w._tle_manager.is_celestrak_bulk_group_reachable = AsyncMock(  # type: ignore[method-assign]
            return_value=False
        )
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=True)  # type: ignore[method-assign]
        sync_names_mock = AsyncMock(return_value={"updated": 0, "skipped": 0})
        w._transmitter_manager.sync_satellite_names = sync_names_mock  # type: ignore[method-assign]
        active_mock = AsyncMock(
            return_value={
                "inserted": 0,
                "updated": 0,
                "no_tle": 0,
                "hidden_unknown": 0,
                "hidden_expired": 0,
                "errors": 0,
                "celestrak_blocked": 0,
                "satnogs_blocked": 0,
                "phase2_total": 0,
                "phase2_unresolved": 0,
            }
        )
        w._tle_manager.fetch_active_tles = active_mock  # type: ignore[method-assign]
        w._tle_manager.is_active_tle_stale = MagicMock(return_value=True)  # type: ignore[method-assign]
        w._tle_manager.is_active_tle_retry_due = MagicMock(return_value=False)  # type: ignore[method-assign]
        prov_mock = AsyncMock(return_value={"inserted": 0, "updated": 0, "errors": 0})
        w._tle_manager.fetch_provisional_tles = prov_mock  # type: ignore[method-assign]
        w._tle_manager.is_provisional_tle_stale = MagicMock(return_value=True)  # type: ignore[method-assign]
        legacy_mock = AsyncMock()
        w._tle_manager.fetch_legacy_tles = legacy_mock  # type: ignore[method-assign]
        meteor_mock = AsyncMock(return_value={"found": 0})
        w._tle_manager.fetch_meteor_tles = meteor_mock  # type: ignore[method-assign]
        fetch_and_update_mock = AsyncMock()
        w._tle_manager.fetch_and_update = fetch_and_update_mock  # type: ignore[method-assign]
        received: list[str] = []
        w._sync_progress.connect(received.append)

        with patch("time.sleep") as sleep_mock:
            w._refresh_satellite_names_sync()

        # The "one host down" message is shown for ~3s before falling
        # through to SATNOGS's own steps, not the "both down" 10s case.
        # patch("time.sleep") is process-wide, so MainWindow's own background
        # threads (now non-blocking) can log extra sleeps and race a strict
        # assert_called_once. Only assert the connectivity branch took the 3s
        # "one host down" pause and not the 10s "both down" one.
        _sleeps = [c.args[0] for c in sleep_mock.call_args_list if c.args]
        assert 3.0 in _sleeps and 10.0 not in _sleeps
        sync_names_mock.assert_awaited_once()
        active_mock.assert_awaited_once()
        assert active_mock.await_args.kwargs["celestrak_reachable"] is False
        assert active_mock.await_args.kwargs["satnogs_reachable"] is True
        prov_mock.assert_awaited_once()
        legacy_mock.assert_not_awaited()
        meteor_mock.assert_awaited_once_with(celestrak_reachable=False, satnogs_reachable=True)
        fetch_and_update_mock.assert_not_awaited()
        assert any("Cannot connect to CelesTrak" in m for m in received)

    def test_shows_error_naming_both_hosts_when_both_unreachable(
        self, qtbot, db, tle_manager
    ) -> None:
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        w._tle_manager.is_celestrak_bulk_group_reachable = AsyncMock(  # type: ignore[method-assign]
            return_value=False
        )
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=False)  # type: ignore[method-assign]
        received: list[str] = []
        w._sync_progress.connect(received.append)

        with patch("time.sleep") as sleep_mock:
            w._refresh_satellite_names_sync()

        # Both hosts down shows the combined message for ~10s and leaves it
        # in the status bar.
        # patch("time.sleep") is process-wide, so MainWindow's own background
        # threads (now non-blocking) can log extra sleeps and race a strict
        # assert_called_once. Only assert the connectivity branch took the 10s
        # "both hosts down" pause and not the 3s "one host down" one.
        _sleeps = [c.args[0] for c in sleep_mock.call_args_list if c.args]
        assert 10.0 in _sleeps and 3.0 not in _sleeps
        assert "CelesTrak" in received[-2] and "SATNOGS" in received[-2]
        assert received[-1] == received[-2]  # stays until a recheck finds a host again

    def test_local_community_transmitter_load_still_runs_when_unreachable(
        self, qtbot, db, tle_manager
    ) -> None:
        """The one step with no network dependency must still run even when
        both remote hosts are down -- there's no reason to skip it."""
        from unittest.mock import AsyncMock, patch

        w = self._make_window(qtbot, db, tle_manager)
        w._tle_manager.is_celestrak_bulk_group_reachable = AsyncMock(  # type: ignore[method-assign]
            return_value=False
        )
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=False)  # type: ignore[method-assign]
        load_mock = MagicMock(return_value={"inserted": 1, "updated": 0, "skipped": 0})
        w._transmitter_manager.load_community_transmitters = load_mock  # type: ignore[method-assign]

        with patch("time.sleep"):
            w._refresh_satellite_names_sync()

        load_mock.assert_called_once()

    def test_proceeds_normally_when_both_hosts_reachable(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import AsyncMock

        w = self._make_window(qtbot, db, tle_manager)
        w._tle_manager.is_celestrak_bulk_group_reachable = AsyncMock(  # type: ignore[method-assign]
            return_value=True
        )
        w._tle_manager.is_satnogs_reachable = AsyncMock(return_value=True)  # type: ignore[method-assign]
        sync_names_mock = AsyncMock(return_value={"updated": 0, "skipped": 0})
        w._transmitter_manager.sync_satellite_names = sync_names_mock  # type: ignore[method-assign]
        w._tle_manager.is_active_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.is_active_tle_retry_due = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.is_provisional_tle_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.fetch_legacy_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={"found": 0, "hidden": 0, "errors": 0}
        )
        w._tle_manager.fetch_meteor_tles = AsyncMock(  # type: ignore[method-assign]
            return_value={"found": 0, "skipped": 0, "errors": 0}
        )
        # Group-fetch loop: pretend everything is already fresh so it stays
        # a no-op (fetch_and_update() itself is intentionally left unmocked
        # here -- if is_source_stale()/is_group_empty() regress and start
        # queuing sources again, a real network call should surface loudly
        # as a test failure/hang rather than being silently absorbed).
        w._tle_manager.is_source_stale = MagicMock(return_value=False)  # type: ignore[method-assign]
        w._tle_manager.is_group_empty = MagicMock(return_value=False)  # type: ignore[method-assign]
        received: list[str] = []
        w._sync_progress.connect(received.append)

        w._refresh_satellite_names_sync()

        sync_names_mock.assert_awaited_once()
        assert not any("Cannot connect to" in m for m in received)


# ---------------------------------------------------------------------------
# Autotrack pass-prediction warm-up (GitHub Issue #27)
# ---------------------------------------------------------------------------


class TestAutotrackWarmup:
    """_start_autotrack_warmup() / _on_autotrack_warmup_done().

    Before this, enabling Autotrack did nothing at all -- silently -- unless
    the user had separately run a manual Group-tab pass search first, because
    AutotrackManager.is_ready requires mark_searches_ready() to have been
    called and nothing but that manual search ever called it. This warm-up
    calls PassPredictor.get_passes() for the selected list's satellites on a
    background thread and calls mark_searches_ready() automatically once
    that's confirmed to work.
    """

    class _SyncThread:
        """Runs the target synchronously instead of spawning a real thread,
        matching the pattern in TestLockDialFeedback._SyncThread."""

        def __init__(self, target=None, daemon=None, **kwargs) -> None:
            self._target = target

        def start(self) -> None:
            if self._target is not None:
                self._target()

    def _make_window(self, qtbot, db):
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def _add_list_with_entry(self, db, norad: int = 57166) -> int:
        from core.autotrack import AutotrackManager

        list_id = AutotrackManager.create_list(db, "Test List")
        AutotrackManager.add_entry(db, list_id, norad, "test-xpdr-uuid")
        return list_id

    def _status_text(self, w) -> str:
        return str(w._at_dialog._at_status_label.text())

    def test_warmup_marks_ready_on_success(self, qtbot, db) -> None:
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        list_id = self._add_list_with_entry(db)
        w._autotrack.set_list(list_id)
        w._pass_predictor = MagicMock()
        w._pass_predictor.get_passes.return_value = []

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._start_autotrack_warmup(silent_if_empty=False)

        assert w._autotrack.is_ready
        w._pass_predictor.get_passes.assert_called_once()
        assert w._pass_predictor.get_passes.call_args.args[0] == 57166
        assert w._autotrack_warmup_worker is None

    def test_warmup_shows_ready_status_only_if_still_enabled(self, qtbot, db) -> None:
        """_on_autotrack_warmup_done() only announces "Autotrack ready" if
        the checkbox is still on when the background call returns -- the
        user may have already unchecked it while the warm-up was in flight."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        list_id = self._add_list_with_entry(db)
        w._autotrack.set_list(list_id)
        w._pass_predictor = MagicMock()
        w._pass_predictor.get_passes.return_value = []
        w._autotrack_enabled = True

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._start_autotrack_warmup(silent_if_empty=False)

        assert "ready" in self._status_text(w).lower()

    def test_warmup_failure_reports_error_and_does_not_mark_ready(self, qtbot, db) -> None:
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        list_id = self._add_list_with_entry(db)
        w._autotrack.set_list(list_id)
        w._pass_predictor = MagicMock()
        w._pass_predictor.get_passes.side_effect = RuntimeError("TLE engine not loaded")

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._start_autotrack_warmup(silent_if_empty=False)

        assert not w._autotrack.is_ready
        assert "TLE" in self._status_text(w)
        assert w._autotrack_warmup_worker is None

    def test_warmup_empty_list_shows_status_unless_silent(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._autotrack.set_list(None)  # no list selected -> empty entries
        w._pass_predictor = MagicMock()

        w._start_autotrack_warmup(silent_if_empty=False)
        assert "search" in self._status_text(w).lower()

    def test_warmup_empty_list_silent_when_requested(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._autotrack.set_list(None)
        w._pass_predictor = MagicMock()

        before = self._status_text(w)
        w._start_autotrack_warmup(silent_if_empty=True)
        assert self._status_text(w) == before  # unchanged -- no warning shown
        w._pass_predictor.get_passes.assert_not_called()

    def test_warmup_noop_if_already_ready(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        list_id = self._add_list_with_entry(db)
        w._autotrack.set_list(list_id)
        w._autotrack.mark_searches_ready()
        w._pass_predictor = MagicMock()

        w._start_autotrack_warmup(silent_if_empty=False)

        w._pass_predictor.get_passes.assert_not_called()

    def test_warmup_noop_if_already_in_flight(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        list_id = self._add_list_with_entry(db)
        w._autotrack.set_list(list_id)
        w._pass_predictor = MagicMock()
        w._autotrack_warmup_worker = object()  # sentinel: "already running"

        w._start_autotrack_warmup(silent_if_empty=False)

        w._pass_predictor.get_passes.assert_not_called()

    def test_stale_result_after_invalidate_is_ignored(self, qtbot, db) -> None:
        """A _AutotrackWarmupWorker.done arriving for a generation that was
        since invalidated (list changed / Autotrack toggled off) must not
        call mark_searches_ready() for whatever list is now selected."""
        w = self._make_window(qtbot, db)
        list_id = self._add_list_with_entry(db)
        w._autotrack.set_list(list_id)

        stale_gen = w._autotrack_warmup_gen
        w._invalidate_autotrack_warmup()  # simulate a list change / toggle-off

        w._on_autotrack_warmup_done(stale_gen, True, "")

        assert not w._autotrack.is_ready

    def test_invalidate_clears_in_flight_marker(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._autotrack_warmup_worker = object()
        gen_before = w._autotrack_warmup_gen

        w._invalidate_autotrack_warmup()

        assert w._autotrack_warmup_worker is None
        assert w._autotrack_warmup_gen == gen_before + 1

    def test_toggle_on_starts_warmup_when_not_ready(self, qtbot, db) -> None:
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        list_id = self._add_list_with_entry(db)
        w._autotrack.set_list(list_id)
        w._pass_predictor = MagicMock()
        w._pass_predictor.get_passes.return_value = []

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._on_autotrack_toggled(True)

        assert w._autotrack.is_ready

    def test_toggle_off_invalidates_in_flight_warmup(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        list_id = self._add_list_with_entry(db)
        w._autotrack.set_list(list_id)
        gen_before = w._autotrack_warmup_gen
        w._autotrack_warmup_worker = object()  # pretend one is in flight

        w._on_autotrack_toggled(False)

        assert w._autotrack_warmup_worker is None
        assert w._autotrack_warmup_gen == gen_before + 1

    def test_list_changed_starts_warmup_silently(self, qtbot, db) -> None:
        """Selecting a list warms it up in the background without the user
        needing to check Enable Autotrack first (so the Autotrack Timer's
        own auto-enable path also finds is_ready True once its start time
        arrives)."""
        from unittest.mock import patch

        w = self._make_window(qtbot, db)
        list_id = self._add_list_with_entry(db)
        w._pass_predictor = MagicMock()
        w._pass_predictor.get_passes.return_value = []

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._on_autotrack_list_changed(list_id)

        assert w._autotrack.is_ready

    def test_list_changed_to_none_shows_no_warning(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        list_id = self._add_list_with_entry(db)
        w._autotrack.set_list(list_id)
        w._pass_predictor = MagicMock()

        w._on_autotrack_list_changed(None)

        assert self._status_text(w) == "—"

    def test_adding_entry_to_previously_empty_list_retries_warmup(self, qtbot, db) -> None:
        """A list created empty makes the initial warm-up a silent no-op
        (nothing to warm up yet, is_ready stays False). Adding a satellite
        entry afterward must re-trigger the warm-up via the dialog's
        lists_modified signal -- otherwise is_ready stays permanently False
        and the Autotrack Timer's auto-start path can never fire (GitHub
        Issue #27 follow-up, 2026-08-23)."""
        from unittest.mock import patch

        from core.autotrack import AutotrackManager

        list_id = AutotrackManager.create_list(db, "Test List")
        w = self._make_window(qtbot, db)
        # MainWindow.__init__() already synced the dialog's sole (empty) list
        # selection to AutotrackManager and attempted the warm-up silently.
        assert not w._autotrack.is_ready
        # _reload_at_entries() only acts on the *list widget's* selection
        # (_at_selected_list_id), which is separate from the combo used by
        # current_list_id()/MainWindow and isn't auto-selected on construction.
        w._at_dialog._at_list_widget.setCurrentRow(0)

        AutotrackManager.add_entry(db, list_id, 57166, "test-xpdr-uuid")
        w._pass_predictor = MagicMock()
        w._pass_predictor.get_passes.return_value = []

        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._at_dialog._reload_at_entries()

        assert w._autotrack.is_ready
        w._pass_predictor.get_passes.assert_called_once()
        assert w._pass_predictor.get_passes.call_args.args[0] == 57166

    def test_entry_changes_after_ready_do_not_repeat_warmup(self, qtbot, db) -> None:
        """Once is_ready is True, _start_autotrack_warmup() being re-invoked
        by lists_modified on every subsequent entry add/remove must stay a
        no-op (it already is, by design) rather than re-running get_passes()
        needlessly on every edit."""
        from unittest.mock import patch

        from core.autotrack import AutotrackManager

        list_id = self._add_list_with_entry(db)
        w = self._make_window(qtbot, db)
        w._at_dialog._at_list_widget.setCurrentRow(0)
        w._pass_predictor = MagicMock()
        w._pass_predictor.get_passes.return_value = []
        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._at_dialog._reload_at_entries()
        assert w._autotrack.is_ready
        w._pass_predictor.get_passes.reset_mock()

        # Remove the only entry, then add a different satellite back.
        entries = AutotrackManager.get_entries(db, list_id)
        AutotrackManager.remove_entry(db, entries[0]["id"])
        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._at_dialog._reload_at_entries()
        # is_ready was already True from the first successful warm-up and
        # _start_autotrack_warmup() is a no-op once ready, so this call
        # should not have re-run get_passes().
        w._pass_predictor.get_passes.assert_not_called()

        AutotrackManager.add_entry(db, list_id, 40069, "test-xpdr-uuid-2")
        with patch("ui.main_window.threading.Thread", self._SyncThread):
            w._at_dialog._reload_at_entries()

        # Still a no-op: is_ready was never reset to False by any of this.
        w._pass_predictor.get_passes.assert_not_called()
        assert w._autotrack.is_ready


class TestAutotrackAosTiming:
    """_check_autotrack() must not fire AOS actions until a satellite it's
    tracking has *actually* cleared the horizon.

    AutotrackManager.check()'s Rule 2b reserves the earliest-AOS satellite
    as `current` the instant no satellite is visible -- including right
    when Autotrack is first enabled, often tens of minutes before the real
    AOS. Before this fix, _check_autotrack() treated that reservation as a
    literal AOS and fired _autotrack_on_aos() (rig connect, recording,
    opening METEOR/HRPT) immediately, then never again once the satellite
    genuinely rose, because `_autotrack_tracking_norad` had already
    settled on it (GitHub Issue #27 follow-up, 2026-08-23).
    """

    def _make_window(self, qtbot, db):
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def _prepare(self, qtbot, db, norad: int = 57166, aos_minutes: float = 90.0):
        from core.autotrack import AutotrackManager

        list_id = AutotrackManager.create_list(db, "Test List")
        AutotrackManager.add_entry(db, list_id, norad, "test-xpdr-uuid")

        w = self._make_window(qtbot, db)
        w._autotrack.set_list(list_id)
        w._autotrack.mark_searches_ready()
        w._autotrack_enabled = True

        now = datetime.now(UTC)
        pass_info = PassInfo(
            norad_cat_id=norad,
            aos=now + timedelta(minutes=aos_minutes),
            tca=now + timedelta(minutes=aos_minutes + 5),
            los=now + timedelta(minutes=aos_minutes + 10),
            max_elevation_deg=45.0,
            aos_azimuth_deg=90.0,
            los_azimuth_deg=270.0,
            duration_s=600.0,
        )
        w._pass_predictor = MagicMock()
        w._pass_predictor.get_passes.return_value = [pass_info]

        w._autotrack_on_aos = MagicMock()
        w._autotrack_on_los = MagicMock()
        return w, norad

    def _set_elevation(self, w, norad: int, el: float) -> None:
        w._engine = MagicMock()
        w._engine.observe.return_value = _make_observation(norad=norad, el=el, visible=el >= 0)

    def _status_text(self, w) -> str:
        return str(w._at_dialog._at_status_label.text())

    def test_aos_action_deferred_while_below_horizon(self, qtbot, db) -> None:
        w, norad = self._prepare(qtbot, db)
        self._set_elevation(w, norad, -30.0)

        w._check_autotrack()

        w._autotrack_on_aos.assert_not_called()
        # Rule 2b has already reserved it as `current` internally, but the
        # UI must not claim it's being tracked yet.
        assert w._autotrack.current_norad == norad
        assert not w._autotrack_aos_fired
        assert "Next" in self._status_text(w)
        assert "Tracking" not in self._status_text(w)

    def test_aos_action_fires_once_satellite_rises(self, qtbot, db) -> None:
        w, norad = self._prepare(qtbot, db)
        self._set_elevation(w, norad, -30.0)
        w._check_autotrack()
        w._autotrack_on_aos.assert_not_called()

        self._set_elevation(w, norad, 10.0)
        w._check_autotrack()

        w._autotrack_on_aos.assert_called_once_with(w._sat_name_cache.get(norad, str(norad)))
        assert w._autotrack_aos_fired
        assert "Tracking" in self._status_text(w)

    def test_aos_action_not_repeated_while_still_visible(self, qtbot, db) -> None:
        w, norad = self._prepare(qtbot, db)
        self._set_elevation(w, norad, 10.0)
        w._check_autotrack()
        w._autotrack_on_aos.assert_called_once()

        self._set_elevation(w, norad, 15.0)
        w._check_autotrack()

        w._autotrack_on_aos.assert_called_once()  # still just once

    def test_aos_action_fires_immediately_when_already_visible(self, qtbot, db) -> None:
        """Rule 2a (already-visible satellite) should still fire AOS on the
        very first tick — the deferral only applies to Rule 2b's
        not-yet-risen reservation."""
        w, norad = self._prepare(qtbot, db)
        self._set_elevation(w, norad, 20.0)

        w._check_autotrack()

        w._autotrack_on_aos.assert_called_once()
        assert w._autotrack_aos_fired


class TestAutotrackOnLosGuard:
    """_autotrack_on_los() must no-op when the AOS actions for the current
    tracking target never actually fired — otherwise it tears down
    connections/recordings that were never started (e.g. Autotrack was
    disabled, or the list was switched, while a Rule 2b reservation was
    still waiting for its satellite to rise). See _autotrack_aos_fired
    (GitHub Issue #27 follow-up, 2026-08-23)."""

    def _make_window(self, qtbot, db):
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def test_noop_when_aos_never_fired(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._autotrack_aos_fired = False
        w._rig_controller = MagicMock()
        w._rig_controller.is_connected = True
        w._rig_controller.is_sdr = False

        w._autotrack_on_los()

        w._rig_controller.disconnect.assert_not_called()

    def test_runs_and_resets_flag_when_aos_fired(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._autotrack_aos_fired = True
        w._rig_controller = MagicMock()
        w._rig_controller.is_connected = True
        w._rig_controller.is_sdr = False
        w._rig2_controller = None
        w._rotator_controller = None

        w._autotrack_on_los()

        w._rig_controller.disconnect.assert_called_once()
        assert not w._autotrack_aos_fired


class TestAutotrackOnAosSkipsSdrRig:
    """_autotrack_on_aos() must not auto-connect a Rig 1/2 slot that is
    itself an SDR (SdrRigAdapter) while METEOR/HRPT reception is enabled.

    The METEOR tab manages its own SDR connection independently (it reads
    Rig Settings > SDR Settings directly and lets SatDump open the device
    itself). Letting Rig 1/2 claim the same RTL-SDR/HackRF device first
    made SatDump's own open() fail with "device claimed by second
    instance of librtlsdr" as soon as the AOS-timing fix (item 16) made
    AOS actions fire at the correct moment (GitHub Issue #27 follow-up,
    2026-08-24) -- METEOR must win the device in that case.
    """

    def _make_window(self, qtbot, db):
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        # Neutralize the rest of _autotrack_on_aos() so these tests focus
        # purely on the Rig 1/2 connect decision.
        w._autotrack_tracking_norad = 57166
        w._autotrack_iq_record = False
        w._autotrack_meteor_record = False
        w._meteor_autotrack_aos = MagicMock()
        w._rotator_controller = None
        return w

    def test_skips_rig1_connect_when_sdr_and_meteor_record_enabled(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._autotrack_meteor_record = True
        w._rig_controller = MagicMock()
        w._rig_controller.is_connected = False
        w._rig_controller.is_sdr = True
        w._rig2_controller = None

        w._autotrack_on_aos("METEOR M2-3")

        w._rig_controller.connect.assert_not_called()

    def test_connects_rig1_when_not_sdr_even_if_meteor_record_enabled(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._autotrack_meteor_record = True
        w._rig_controller = MagicMock()
        w._rig_controller.is_connected = False
        w._rig_controller.is_sdr = False
        w._rig2_controller = None

        w._autotrack_on_aos("METEOR M2-3")

        w._rig_controller.connect.assert_called_once()

    def test_connects_rig1_sdr_when_meteor_record_disabled(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._autotrack_meteor_record = False
        w._rig_controller = MagicMock()
        w._rig_controller.is_connected = False
        w._rig_controller.is_sdr = True
        w._rig2_controller = None

        w._autotrack_on_aos("METEOR M2-3")

        w._rig_controller.connect.assert_called_once()

    def test_skips_rig2_connect_when_sdr_and_meteor_record_enabled(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._autotrack_meteor_record = True
        w._rig_controller = None
        w._rig2_controller = MagicMock()
        w._rig2_controller.is_connected = False
        w._rig2_controller.is_sdr = True

        w._autotrack_on_aos("METEOR M2-3")

        w._rig2_controller.connect.assert_not_called()


class TestAutotrackSecondPassOfSameSatellite:
    """The next pass of the satellite that just ended must still fire its AOS actions.

    _autotrack_on_los() clears _autotrack_tracking_norad, while the manager
    keeps the satellite as its pick when it is also the next to rise, so
    check() returns None (Rule 1) and the tick never reached the AOS check
    (2026-12-20: the second ARICA-2 pass was not recorded).
    """

    @staticmethod
    def _fake(picked: int | None, tracking: int | None, el: float):
        from datetime import UTC, datetime, timedelta
        from unittest.mock import MagicMock

        fake = MagicMock()
        fake._autotrack_enabled = True
        fake._autotrack_tracking_norad = tracking
        fake._autotrack_aos_fired = False
        fake._autotrack_pass_meets_min_el = MagicMock(return_value=True)
        fake._at_dialog.get_timer_stop_utc.return_value = datetime.now(UTC) + timedelta(hours=1)
        fake._autotrack.is_ready = True
        fake._autotrack.current_norad = picked
        fake._autotrack.check.return_value = None
        fake._engine.observe.return_value = MagicMock(elevation_deg=el)
        fake._sat_name_cache = {68796: "ARICA-2"}
        fake._maybe_fire_autotrack_aos = MagicMock(return_value=True)
        return fake

    def test_adopts_the_managers_pick_after_los_and_fires_aos(self) -> None:
        from ui.main_window import MainWindow

        fake = self._fake(picked=68796, tracking=None, el=3.0)
        MainWindow._check_autotrack(fake)
        assert fake._autotrack_tracking_norad == 68796
        fake._maybe_fire_autotrack_aos.assert_called_once_with(68796, "ARICA-2", 3.0)

    def test_does_nothing_without_a_pick(self) -> None:
        from ui.main_window import MainWindow

        fake = self._fake(picked=None, tracking=None, el=3.0)
        fake._autotrack.next_satellite_info.return_value = None
        MainWindow._check_autotrack(fake)
        fake._maybe_fire_autotrack_aos.assert_not_called()
        assert fake._autotrack_tracking_norad is None

    def test_keeps_an_existing_tracking_target(self) -> None:
        from ui.main_window import MainWindow

        fake = self._fake(picked=57172, tracking=68796, el=3.0)
        MainWindow._check_autotrack(fake)
        assert fake._autotrack_tracking_norad == 68796


class TestAutotrackUseRotator:
    """With "Use Rotator" unchecked (omnidirectional antenna, no rotator),
    Autotrack must neither connect the rotator at AOS nor disconnect it at
    LOS; with it checked (the default) the pre-existing behavior stays."""

    def _make_window(self, qtbot, db):
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        w._autotrack_tracking_norad = 57166
        w._autotrack_iq_record = False
        w._autotrack_meteor_record = False
        w._rig_controller = None
        w._rig2_controller = None
        w._rotator_controller = MagicMock()
        return w

    def test_defaults_to_using_the_rotator(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        assert w._autotrack_use_rotator is True

    def test_aos_connects_rotator_by_default(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._rotator_controller.is_connected = False

        w._autotrack_on_aos("ARICA-2")

        w._rotator_controller.connect.assert_called_once()

    def test_aos_skips_rotator_when_not_used(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._on_autotrack_use_rotator_changed(False)
        w._rotator_controller.is_connected = False

        w._autotrack_on_aos("ARICA-2")

        w._rotator_controller.connect.assert_not_called()

    def test_los_disconnects_rotator_by_default(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._autotrack_aos_fired = True
        w._rotator_controller.is_connected = True

        w._autotrack_on_los()

        w._rotator_controller.disconnect.assert_called_once()

    def test_los_leaves_rotator_alone_when_not_used(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        w._on_autotrack_use_rotator_changed(False)
        w._autotrack_aos_fired = True
        w._rotator_controller.is_connected = True

        w._autotrack_on_los()

        w._rotator_controller.disconnect.assert_not_called()

    def test_saved_off_state_is_restored_into_mainwindow(self, qtbot, db) -> None:
        db.execute("INSERT INTO app_settings (key, value) VALUES ('autotrack_use_rotator', '0')")
        db.commit()

        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        w = MainWindow(conn=db, tle_manager=TLEManager(db))
        qtbot.addWidget(w)

        assert w._autotrack_use_rotator is False
        assert w._radio_control._rot_unused is True


class TestAutotrackRecordingCheckboxSync:
    """MainWindow must pick up the Audio/IQ/METEOR checkbox state that
    AutotrackRecordDialog restored from app_settings in its own __init__()
    (GitHub Issue #27 follow-up, 2026-08-22): a user had "METEOR / HRPT
    Reception" checked in one session, but after an app restart the
    checkbox (previously never persisted) silently reverted to unchecked,
    so Autotrack tracked the satellite correctly but never opened the
    METEOR tab at AOS. Restoring the checkbox alone is not enough --
    MainWindow's own _autotrack_meteor_record copy (read by
    _meteor_autotrack_aos()) must also reflect the restored value.
    """

    def _make_window(self, qtbot, db):
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        tle_manager = TLEManager(db)
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    def test_restored_meteor_checkbox_is_reflected_in_mainwindow_flag(self, qtbot, db) -> None:
        import json

        db.execute(
            "INSERT INTO app_settings (key, value) VALUES ('autotrack_recording_settings', ?)",
            (json.dumps({"iq_record": False, "meteor_record": True}),),
        )
        db.commit()

        w = self._make_window(qtbot, db)

        assert w._autotrack_meteor_record is True
        assert w._at_dialog.is_meteor_record_enabled() is True

    def test_no_saved_settings_defaults_to_false(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)

        assert w._autotrack_meteor_record is False
        assert w._autotrack_iq_record is False


class TestSdrPlaybackConnect:
    """IQ recording playback must build exactly one SDRPipeline in replay mode.

    Regression: _on_play_recording_requested() used to call
    _on_rig_slot_connected() itself *and* emit rig_connected (via
    RadioControlWidget.notify_playback_connected()), which MainWindow also
    listens to -- so a second pipeline was built over the same file device
    and SdrControlWidget.set_pipeline() was called again with
    is_replay=False, disabling the Offset / seek / Stop controls.
    """

    def _make_window(self, qtbot, db):
        w = MainWindow(conn=db, tle_manager=TLEManager(db))
        qtbot.addWidget(w)
        return w

    def _make_adapter(self):
        from rig.controller import RigState, SdrRigAdapter

        adapter = SdrRigAdapter()

        def _fake_connect_from_file(wav_path, start_paused: bool = False) -> bool:
            adapter.disconnect()
            adapter._sdr_device = MagicMock()
            adapter._is_replay = True
            adapter._state = RigState.CONNECTED
            return True

        adapter.connect_from_file = _fake_connect_from_file  # type: ignore[method-assign]
        return adapter

    def test_play_builds_one_replay_pipeline(self, qtbot, db, monkeypatch) -> None:
        import sdr
        import sdr.pipeline

        pipelines: list[MagicMock] = []

        def _fake_pipeline(device, parent=None):
            p = MagicMock()
            pipelines.append(p)
            return p

        monkeypatch.setattr(sdr, "SOAPY_AVAILABLE", True)
        monkeypatch.setattr(sdr.pipeline, "SDRPipeline", _fake_pipeline)

        w = self._make_window(qtbot, db)
        adapter = self._make_adapter()
        w._rig_controller = adapter
        w._rig2_controller = None
        w._radio_control.set_rig(adapter)
        w._sdr_control = MagicMock()

        w._on_play_recording_requested("/tmp/x.iq.wav")

        assert len(pipelines) == 1
        w._sdr_control.set_pipeline.assert_called_once_with(pipelines[0], is_replay=True)
        assert adapter._pipeline is pipelines[0]

    def test_reattaching_stops_the_previous_pipeline(self, qtbot, db, monkeypatch) -> None:
        import sdr
        import sdr.pipeline

        monkeypatch.setattr(sdr, "SOAPY_AVAILABLE", True)
        monkeypatch.setattr(sdr.pipeline, "SDRPipeline", lambda device, parent=None: MagicMock())

        w = self._make_window(qtbot, db)
        adapter = self._make_adapter()
        w._rig_controller = adapter
        w._rig2_controller = None
        w._sdr_control = MagicMock()
        adapter._sdr_device = MagicMock()
        stale = MagicMock()
        adapter.attach_pipeline(stale)

        w._on_rig_slot_connected(1)

        stale.stop.assert_called_once()
        assert adapter._pipeline is not stale


class TestSdrPlaybackBorrowsSlot:
    """IQ recording playback must not require an SDR to be assigned in Rig Settings.

    Without one, a Rig slot is borrowed for the playback (an unconfigured slot
    first, Rig 2 when both hold a Hamlib rig) and handed back to its own
    controller once the playback is disconnected.
    """

    def _make_window(self, qtbot, db, monkeypatch):
        import sdr
        import sdr.pipeline

        monkeypatch.setattr(sdr, "SOAPY_AVAILABLE", True)
        monkeypatch.setattr(sdr.pipeline, "SDRPipeline", lambda device, parent=None: MagicMock())
        w = MainWindow(conn=db, tle_manager=TLEManager(db))
        qtbot.addWidget(w)
        w._sdr_control = MagicMock()
        return w

    @staticmethod
    def _fake_playback(monkeypatch) -> None:
        from rig.controller import RigState, SdrRigAdapter

        def _connect_from_file(self, wav_path, start_paused: bool = False) -> bool:
            self._sdr_device = MagicMock()
            self._is_replay = True
            self._state = RigState.CONNECTED
            return True

        monkeypatch.setattr(SdrRigAdapter, "connect_from_file", _connect_from_file)

    @staticmethod
    def _hamlib_rig(connected: bool = False) -> MagicMock:
        rig = MagicMock()
        rig.is_sdr = False
        rig.is_connected = connected
        return rig

    def test_unconfigured_rig2_is_used_and_emptied_again(self, qtbot, db, monkeypatch) -> None:
        from rig.controller import SdrRigAdapter

        self._fake_playback(monkeypatch)
        w = self._make_window(qtbot, db, monkeypatch)
        rig1 = self._hamlib_rig()
        w._rig_controller = rig1
        w._rig2_controller = None

        w._on_play_recording_requested("/tmp/x.iq.wav")

        assert w._rig_controller is rig1
        assert isinstance(w._rig2_controller, SdrRigAdapter)
        assert w._rig2_controller.is_replay
        assert w._radio_control._rig2 is w._rig2_controller

        w._radio_control._on_connect_rig2()  # the Disconnect button

        assert w._rig2_controller is None
        assert w._radio_control._rig2 is None
        assert w._playback_borrow is None

    def test_rig2_is_borrowed_when_both_slots_hold_a_rig(self, qtbot, db, monkeypatch) -> None:
        from rig.controller import SdrRigAdapter

        self._fake_playback(monkeypatch)
        w = self._make_window(qtbot, db, monkeypatch)
        rig1 = self._hamlib_rig()
        rig2 = self._hamlib_rig()
        w._rig_controller = rig1
        w._rig2_controller = rig2

        w._on_play_recording_requested("/tmp/x.iq.wav")

        assert w._rig_controller is rig1
        assert isinstance(w._rig2_controller, SdrRigAdapter)

        w._radio_control._on_connect_rig2()

        assert w._rig2_controller is rig2
        assert w._radio_control._rig2 is rig2

    def test_connected_rig_is_disconnected_only_after_confirming(
        self, qtbot, db, monkeypatch
    ) -> None:
        from unittest.mock import patch

        from PySide6.QtWidgets import QMessageBox

        self._fake_playback(monkeypatch)
        w = self._make_window(qtbot, db, monkeypatch)
        rig1 = self._hamlib_rig()
        rig2 = self._hamlib_rig(connected=True)
        w._rig_controller = rig1
        w._rig2_controller = rig2

        with patch(
            "ui.main_window.QMessageBox.question", return_value=QMessageBox.StandardButton.No
        ):
            w._on_play_recording_requested("/tmp/x.iq.wav")
        rig2.disconnect.assert_not_called()
        assert w._rig2_controller is rig2

        with patch(
            "ui.main_window.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes
        ):
            w._on_play_recording_requested("/tmp/x.iq.wav")
        rig2.disconnect.assert_called_once()
        assert w._rig2_controller is not rig2

    def test_failed_open_gives_the_slot_back(self, qtbot, db, monkeypatch) -> None:
        from unittest.mock import patch

        from rig.controller import SdrRigAdapter

        monkeypatch.setattr(
            SdrRigAdapter, "connect_from_file", lambda self, wav_path, start_paused=False: False
        )
        w = self._make_window(qtbot, db, monkeypatch)
        rig2 = self._hamlib_rig()
        w._rig_controller = self._hamlib_rig()
        w._rig2_controller = rig2

        with patch("ui.main_window.QMessageBox.warning"):
            w._on_play_recording_requested("/tmp/x.iq.wav")

        assert w._rig2_controller is rig2
        assert w._playback_borrow is None

    def test_assigned_sdr_slot_is_not_borrowed(self, qtbot, db, monkeypatch) -> None:
        from rig.controller import SdrRigAdapter

        self._fake_playback(monkeypatch)
        w = self._make_window(qtbot, db, monkeypatch)
        adapter = SdrRigAdapter()
        w._rig_controller = adapter
        w._rig2_controller = self._hamlib_rig()

        w._on_play_recording_requested("/tmp/x.iq.wav")

        assert w._rig_controller is adapter
        assert w._playback_borrow is None


class TestPassPanelAutoHide:
    """The bottom pass-prediction panel auto-collapses for SDR Control like Comms tabs."""

    def _make_window(self, qtbot, db):
        from data.tle_manager import TLEManager
        from ui.main_window import MainWindow

        w = MainWindow(conn=db, tle_manager=TLEManager(db))
        qtbot.addWidget(w)
        return w

    def test_sdr_control_hides_pass_panel(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        assert w._hides_pass_panel(w._sdr_control) is True

    def test_other_resident_tabs_keep_pass_panel(self, qtbot, db) -> None:
        w = self._make_window(qtbot, db)
        assert w._hides_pass_panel(w._radio_control) is False
        assert w._hides_pass_panel(w._dashboard_view) is False
        assert w._hides_pass_panel(None) is False

    def test_non_resident_tab_hides_pass_panel(self, qtbot, db) -> None:
        from PySide6.QtWidgets import QWidget

        w = self._make_window(qtbot, db)
        other = QWidget()
        qtbot.addWidget(other)
        assert w._hides_pass_panel(other) is True


# ---------------------------------------------------------------------------
# Comms Quick Panel: opening a tab must not retarget the current satellite
# ---------------------------------------------------------------------------


class TestCommsInputRestore:
    """The SSTV/SSDV tab used to re-apply its remembered satellite (ASRTU-1) when opened,
    switching away from the JAMX01 pass Autotrack was recording (2026-10-09)."""

    @staticmethod
    def _panel(qtbot, options: list[tuple[int, str]], current: int | None, remembered: int):
        panel = SatDetailPanel()
        qtbot.addWidget(panel)
        if current is not None:
            panel.set_satellite(current, "x")
        panel.set_last_input_sources({"sstv": remembered})
        panel.set_active_comms_tab("sstv", options, tab_widget=None)
        return panel

    def test_panel_shows_the_current_satellite_not_the_remembered_one(self, qtbot) -> None:
        panel = self._panel(qtbot, [(61781, "AO-123"), (98248, "JAMX01")], 98248, 61781)
        assert panel._input_source_combo.currentData() == 98248

    def test_panel_falls_back_to_remembered_when_current_is_not_listed(self, qtbot) -> None:
        panel = self._panel(qtbot, [(61781, "AO-123")], 12345, 61781)
        assert panel._input_source_combo.currentData() == 61781

    def test_panel_keeps_a_remembered_band_entry_of_the_current_satellite(self, qtbot) -> None:
        from comms.mode_detection import band_input_value

        u = band_input_value(25544, "U")
        panel = self._panel(qtbot, [(25544, "ISS (V)"), (u, "ISS (U)")], 25544, u)
        assert panel._input_source_combo.currentData() == u

    @staticmethod
    def _fake_window(panel, selected: int | None, tracking: int | None, enabled: bool):
        calls: list[tuple[str, int]] = []
        fake = type("W", (), {})()
        fake._detail_panel = panel
        fake._selected_norad = selected
        fake._autotrack_enabled = enabled
        fake._autotrack_tracking_norad = tracking
        fake._on_comms_satellite_requested = lambda tab, n: calls.append((tab, n))
        return fake, calls

    def test_restore_does_not_switch_away_from_a_listed_current_satellite(self, qtbot) -> None:
        panel = self._panel(qtbot, [(61781, "AO-123"), (98248, "JAMX01")], 98248, 61781)
        fake, calls = self._fake_window(panel, 98248, None, False)
        MainWindow._restore_comms_satellite(fake, "sstv")
        assert calls == []

    def test_restore_does_not_switch_while_autotrack_is_tracking(self, qtbot) -> None:
        panel = self._panel(qtbot, [(61781, "AO-123")], 12345, 61781)
        fake, calls = self._fake_window(panel, 12345, 98248, True)
        MainWindow._restore_comms_satellite(fake, "sstv")
        assert calls == []

    def test_restore_still_applies_the_remembered_satellite_otherwise(self, qtbot) -> None:
        panel = self._panel(qtbot, [(61781, "AO-123")], 12345, 61781)
        fake, calls = self._fake_window(panel, 12345, None, False)
        MainWindow._restore_comms_satellite(fake, "sstv")
        assert calls == [("sstv", 61781)]


class TestTransmitterChangeHandling:
    """Re-selecting a satellite re-fills the transmitter combo several times; only the last
    change may run, and re-picking the active transmitter must not tear down a connected rig."""

    def _make_window(self, qtbot, db: sqlite3.Connection, tle_manager: TLEManager) -> MainWindow:
        w = MainWindow(conn=db, tle_manager=tle_manager)
        qtbot.addWidget(w)
        return w

    _A = {"uuid": "a", "description": "Mode V - APRS", "mode": "AFSK", "downlink_low": 145825000}
    _B = {"uuid": "b", "description": "Mode V - SSTV", "mode": "SSTV", "downlink_low": 145880000}

    def test_only_the_last_change_inside_a_hold_runs(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import MagicMock

        w = self._make_window(qtbot, db, tle_manager)
        impl = MagicMock()
        w._on_transmitter_changed_impl = impl  # type: ignore[method-assign]
        with w._held_transmitter_changes():
            w._radio_control.set_transmitters([self._A, self._B], default_index=0)
            w._radio_control.set_transmitters([self._A, self._B], default_index=1)
            impl.assert_not_called()
        impl.assert_called_once()
        assert impl.call_args.args[0]["uuid"] == "b"

    def test_changes_outside_a_hold_run_at_once(self, qtbot, db, tle_manager) -> None:
        from unittest.mock import MagicMock

        w = self._make_window(qtbot, db, tle_manager)
        impl = MagicMock()
        w._on_transmitter_changed_impl = impl  # type: ignore[method-assign]
        w._radio_control.set_transmitters([self._A, self._B], default_index=0)
        w._radio_control.set_transmitters([self._A, self._B], default_index=1)
        assert impl.call_count == 2

    def test_same_transmitter_with_a_connected_rig_is_not_reapplied(
        self, qtbot, db, tle_manager
    ) -> None:
        from unittest.mock import MagicMock

        w = self._make_window(qtbot, db, tle_manager)
        apply = MagicMock()
        w._apply_transponder_state_to_rig = apply  # type: ignore[method-assign]
        w._current_transmitter = dict(self._B)
        w._rig_controller = MagicMock(is_connected=True)
        w._on_transmitter_changed(dict(self._B))
        apply.assert_not_called()

    def test_a_different_transmitter_or_an_idle_rig_is_applied(
        self, qtbot, db, tle_manager
    ) -> None:
        from unittest.mock import MagicMock

        w = self._make_window(qtbot, db, tle_manager)
        apply = MagicMock()
        w._apply_transponder_state_to_rig = apply  # type: ignore[method-assign]
        w._current_transmitter = dict(self._A)
        w._rig_controller = MagicMock(is_connected=True)
        w._on_transmitter_changed(dict(self._B))
        assert apply.call_count == 1
        w._rig_controller = MagicMock(is_connected=False)
        w._on_transmitter_changed(dict(self._B))
        assert apply.call_count == 2


def _fake_ft991_host(rig: object, xpdr: dict[str, object] | None) -> object:
    """A stand-in MainWindow with just what _reapply_ft991_mode_on_connect() reads."""
    from types import SimpleNamespace

    errors: list[str] = []
    return SimpleNamespace(
        _rig_controller=rig,
        _rig2_controller=None,
        _current_transmitter=xpdr,
        _ctcss_tone_hz=0.0,
        _split_rigs=lambda: None,
        _rig_error=SimpleNamespace(emit=errors.append),
        errors=errors,
    )


def test_ft991_mode_is_sent_again_when_the_rig_connects(monkeypatch: pytest.MonkeyPatch) -> None:
    from rig.controller import HamlibDirectController
    from ui.main_window import MainWindow

    sent: list[tuple[object, ...]] = []

    class _Rig(HamlibDirectController):
        def __init__(self) -> None:  # no real rig
            self._model_id = 1035
            self._satmode = False

        def apply_transponder_state(self, dl_mode: str, ul_mode: str, ctcss_hz: float) -> None:
            sent.append((dl_mode, ul_mode, ctcss_hz))

    class _Sync:  # run the send thread inline
        def __init__(self, target: Any, daemon: bool = True) -> None:
            self._target = target

        def start(self) -> None:
            self._target()

    monkeypatch.setattr("ui.main_window.threading.Thread", _Sync)
    host = _fake_ft991_host(_Rig(), {"mode": "AFSK", "invert": False})
    MainWindow._reapply_ft991_mode_on_connect(host, 1)  # type: ignore[arg-type]
    assert sent == [("AFSK", "AFSK", 0.0)]
    # Nothing selected, or another rig type: nothing is sent.
    sent.clear()
    MainWindow._reapply_ft991_mode_on_connect(_fake_ft991_host(_Rig(), None), 1)  # type: ignore[arg-type]
    MainWindow._reapply_ft991_mode_on_connect(_fake_ft991_host(object(), {"mode": "FM"}), 1)  # type: ignore[arg-type]
    assert sent == []


def test_inmarsat_and_iridium_tabs_share_radar_and_detail(
    qtbot: Any, tle_manager: TLEManager, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tab last used owns the radars; Satellite Detail follows on Inmarsat/Radar only."""
    monkeypatch.setattr(MainWindow, "_station_position", lambda self: (35.68, 139.69, 40.0))
    monkeypatch.setattr("ui.iridium_overlay.load_iridium_tles", lambda: [])
    window = MainWindow(db, tle_manager)
    qtbot.addWidget(window)
    panel, radar = window._detail_panel, window._radar_view

    window._on_open_inmarsat()
    inmarsat = window._tab_widget.currentWidget()
    assert panel._name_label.text() == "Inmarsat I-6 F1"
    assert [t.name for t in radar._tracks] == ["Inmarsat I-6 F1"]

    window._tab_widget.setCurrentWidget(radar)
    assert panel._norad_label.text() == "50319"
    window._tab_widget.setCurrentWidget(window._radio_control)
    assert panel._name_label.text() == "—"  # behaves as if the tab were closed
    assert radar._override_tracks is None
    assert panel._mini_radar._override_tracks is None
    window._tab_widget.setCurrentWidget(inmarsat)
    assert panel._norad_label.text() == "50319"

    window._on_open_iridium()
    iridium = window._tab_widget.currentWidget()
    inmarsat_overlay = inmarsat.overlay  # type: ignore[attr-defined]
    assert inmarsat_overlay.suspended
    window._select_satellite_by_norad(43017)  # a selection made meanwhile stays hidden
    assert panel._name_label.text() == "—" and panel._el_label.text() == "—"
    window._tab_widget.setCurrentWidget(window._radio_control)
    assert panel._fixed is None and panel._mini_radar._override_tracks is None
    assert radar._override_tracks is None
    window._tab_widget.setCurrentWidget(iridium)
    assert panel._name_label.text() == "—" and panel._fixed == ()
    window._on_tab_close_requested(window._tab_widget.currentIndex())
    window._tab_widget.setCurrentWidget(inmarsat)
    assert not inmarsat_overlay.suspended
    assert [t.name for t in radar._tracks] == ["Inmarsat I-6 F1"]

    window._on_tab_close_requested(window._tab_widget.indexOf(inmarsat))
    assert window._sky_overlays == []
    assert radar._override_tracks is None
    assert panel._fixed is None
