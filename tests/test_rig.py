"""
Unit tests for rig/controller.py.

All tests pass even when Hamlib is not installed (CI).
No network connection required (httpx is mocked).
"""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from rig.controller import (
    _FT991_MODE_MAP,
    _FTX1_MODE_CODES,
    _SATNOGS_TO_RIGCTLD_MODE,
    HAMLIB_AVAILABLE,
    FrequencyState,
    HamlibDirectController,
    HamlibNetController,
    HamlibRotatorController,
    HamlibVersionChecker,
    RigControlError,
    RigInfo,
    RigState,
    RotatorState,
    SdrRigAdapter,
    VersionInfo,
    _build_mode_map,
    _check_rig_ok,
    _MockRig,
    _open_rig_with_retry,
    normalize_civ_addr,
    release_superseded_direct,
    select_tx_rig,
)

# ---------------------------------------------------------------------------
# Mode map
# ---------------------------------------------------------------------------


class TestModeMap:
    def test_contains_fm(self) -> None:
        m = _build_mode_map()
        assert "FM" in m

    def test_contains_ssb(self) -> None:
        m = _build_mode_map()
        assert "SSB" in m

    def test_all_values_are_int(self) -> None:
        for v in _build_mode_map().values():
            assert isinstance(v, int)

    def test_known_modes_present(self) -> None:
        m = _build_mode_map()
        for mode in ("FM", "SSB", "USB", "LSB", "CW", "CW-R", "DIGITALVOICE", "BPSK", "AFSK", "AM"):
            assert mode in m


class TestFt4DataModeMapping:
    """FT4 calling-frequency transponders use mode="USB-D"/"LSB-D" (data-mode
    equivalents of USB/LSB, e.g. DATA-USB on Yaesu rigs). Every mode
    lookup table that a transponder mode string can pass through must
    recognize them, or the rig silently falls back to FM (community
    transmitters RS-44/JO-97/MO-122 FT4 calling frequencies)."""

    def test_mode_map_has_data_modes(self) -> None:
        m = _build_mode_map()
        assert "USB-D" in m
        assert "LSB-D" in m
        assert m["USB-D"] != m["LSB-D"]

    def test_ftx1_mode_codes_has_data_modes(self) -> None:
        assert _FTX1_MODE_CODES["USB-D"] == "C"  # DATA-USB
        assert _FTX1_MODE_CODES["LSB-D"] == "8"  # DATA-LSB
        for mode in ("FM-D", "AFSK", "GMSK", "FSK", "GFSK"):
            assert _FTX1_MODE_CODES[mode] == "A"  # DATA-FM (FTX-1 CAT manual, MD P2)
        assert _FTX1_MODE_CODES["FM"] == "4"

    def test_direct_mode_sends_data_fm_as_pktfm_except_on_rigs_that_ignore_it(self) -> None:
        from types import SimpleNamespace

        from rig.controller import _build_live_hamlib_mode_map

        hl = SimpleNamespace(
            RIG_MODE_FM=32,
            RIG_MODE_PKTFM=4096,
            RIG_MODE_USB=4,
            RIG_MODE_LSB=8,
            RIG_MODE_CW=2,
            RIG_MODE_CWR=128,
            RIG_MODE_AM=1,
            RIG_MODE_PKTUSB=2048,
            RIG_MODE_PKTLSB=1024,
        )
        ic9700 = _build_live_hamlib_mode_map(hl, 3081)
        for mode in ("AFSK", "GMSK", "FSK", "GFSK", "FM-D"):
            assert ic9700[mode] == 4096
        assert ic9700["FM"] == 32
        # IC-9100 / IC-910 / IC-821H ignore PKTFM: they keep plain FM.
        for model in (3068, 3044, 3034):
            old = _build_live_hamlib_mode_map(hl, model)
            for mode in ("AFSK", "GMSK", "FSK", "GFSK", "FM-D"):
                assert old[mode] == 32

    def test_ic9700_sub_vfo_civ_sets_the_data_flag_for_data_fm(self) -> None:
        from rig.controller import _ICOM_CIV_MODE_CODES

        for mode in ("AFSK", "GMSK", "FSK", "GFSK", "FM-D"):
            assert _ICOM_CIV_MODE_CODES[mode] == (0x05, True)
        assert _ICOM_CIV_MODE_CODES["FM"] == (0x05, False)

    def test_rigctld_mode_names_send_data_signals_as_pktfm(self) -> None:
        from rig.controller import _RIGCTLD_MODE_TO_SATNOGS, _SATNOGS_TO_RIGCTLD_MODE

        for mode in ("AFSK", "GMSK", "FSK", "GFSK", "FM-D"):
            assert _SATNOGS_TO_RIGCTLD_MODE[mode] == "PKTFM"
        assert _RIGCTLD_MODE_TO_SATNOGS["PKTFM"] == "FM-D"

    def test_ft991_mode_map_has_data_modes(self) -> None:
        assert _FT991_MODE_MAP["USB-D"] == "C"  # DATA-USB
        assert _FT991_MODE_MAP["LSB-D"] == "8"  # DATA-LSB
        assert _FT991_MODE_MAP["GMSK"] == "A"  # DATA-FM (not plain FM)
        assert _FT991_MODE_MAP["FSK"] == "A"
        assert _FT991_MODE_MAP["GFSK"] == "A"
        assert _FT991_MODE_MAP["AFSK"] == "A"  # 1200 baud APRS digipeaters: DATA-FM

    def test_satnogs_to_rigctld_mode_has_data_modes(self) -> None:
        assert _SATNOGS_TO_RIGCTLD_MODE["USB-D"] == "PKTUSB"
        assert _SATNOGS_TO_RIGCTLD_MODE["LSB-D"] == "PKTLSB"


# ---------------------------------------------------------------------------
# CI-V address normalisation
# ---------------------------------------------------------------------------


class TestNormalizeCivAddr:
    """Icom rig CI-V Address menus display e.g. "A2h" (trailing-h hex
    convention); Hamlib's strtol()-based config parser and Python's
    int(x, 16) both expect a leading "0x" instead, so a trailing "h" must
    be stripped before either parser sees it."""

    def test_plain_hex(self) -> None:
        assert normalize_civ_addr("A2") == "0xA2"

    def test_trailing_h(self) -> None:
        assert normalize_civ_addr("A2h") == "0xA2"

    def test_trailing_uppercase_h(self) -> None:
        assert normalize_civ_addr("A2H") == "0xA2"

    def test_already_prefixed(self) -> None:
        assert normalize_civ_addr("0xA2") == "0xA2"

    def test_strips_whitespace(self) -> None:
        assert normalize_civ_addr("  a2  ") == "0xa2"

    def test_empty_stays_empty(self) -> None:
        assert normalize_civ_addr("") == ""

    def test_result_parses_as_hex(self) -> None:
        assert int(normalize_civ_addr("A2h"), 16) == 0xA2
        assert int(normalize_civ_addr("65"), 16) == 0x65


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


class TestDataClasses:
    def test_rig_state_enum(self) -> None:
        assert RigState.DISCONNECTED.value == "disconnected"
        assert RigState.CONNECTED.value == "connected"

    def test_rig_info_fields(self) -> None:
        info = RigInfo(
            model_id=3081,
            model_name="IC-9700",
            port="/dev/ttyUSB0",
            baud_rate=9600,
            state=RigState.CONNECTED,
        )
        assert info.model_id == 3081
        assert info.state == RigState.CONNECTED

    def test_frequency_state_defaults(self) -> None:
        fs = FrequencyState()
        assert fs.freq_hz == 0.0
        assert fs.mode == "FM"
        assert fs.ctcss_tone == 0.0

    def test_rotator_state_defaults(self) -> None:
        rs = RotatorState()
        assert rs.azimuth_deg == 0.0
        assert rs.elevation_deg == 0.0
        assert not rs.is_moving

    def test_version_info_outdated_message(self) -> None:
        vi = VersionInfo(
            installed="4.5.0",
            latest="4.6.0",
            is_outdated=True,
            release_url="https://example.com",
        )
        assert "4.5.0" in vi.warning_message
        assert "4.6.0" in vi.warning_message

    def test_version_info_not_outdated_no_message(self) -> None:
        vi = VersionInfo(installed="4.6.0", latest="4.6.0", is_outdated=False)
        assert vi.warning_message == ""


# ---------------------------------------------------------------------------
# _MockRig
# ---------------------------------------------------------------------------


class TestMockRig:
    def setup_method(self) -> None:
        self.rig = _MockRig(1)

    def test_set_get_freq(self) -> None:
        self.rig.set_freq(0, 145_800_000.0)
        assert self.rig.get_freq(0) == 145_800_000.0

    def test_set_get_mode(self) -> None:
        self.rig.set_mode(0, 2, 3000)  # (vfo, mode, passband)
        mode, pb = self.rig.get_mode(0)
        assert mode == 2
        assert pb == 3000

    def test_set_split_vfo_no_error(self) -> None:
        self.rig.set_split_vfo(0, 1, 0)

    def test_set_split_freq_no_error(self) -> None:
        self.rig.set_split_freq(0, 145_800_000.0)

    def test_func_and_level_no_error(self) -> None:
        self.rig.set_func(0, 0, 1)
        self.rig.set_level(0, 0, 885)

    def test_close_no_error(self) -> None:
        self.rig.close()


# ---------------------------------------------------------------------------
# HamlibDirectController — mock environment
# ---------------------------------------------------------------------------


class TestHamlibDirectController:
    def _make_ctrl(self) -> HamlibDirectController:
        return HamlibDirectController(
            model_id=1,
            port="/dev/null",
            baud_rate=9600,
        )

    def test_initial_state_disconnected(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.state == RigState.DISCONNECTED
        assert not ctrl.is_connected

    def test_connect_succeeds_in_mock_mode(self) -> None:
        ctrl = self._make_ctrl()
        # Without Hamlib, falls back to _MockRig so connect() returns True
        if not HAMLIB_AVAILABLE:
            assert ctrl.connect() is True
            assert ctrl.is_connected

    def test_disconnect_from_disconnected_is_safe(self) -> None:
        ctrl = self._make_ctrl()
        ctrl.disconnect()  # should not raise

    def test_set_frequency_when_disconnected_returns_false(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.set_frequency(145_800_000.0) is False

    def test_get_frequency_when_disconnected_returns_minus1(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.get_frequency() == -1.0

    def test_set_mode_when_disconnected_returns_false(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.set_mode("FM") is False

    def test_get_mode_when_disconnected_returns_fm(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.get_mode() == "FM"

    def test_get_rig_info_when_disconnected_returns_none(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.get_rig_info() is None

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_full_workflow_in_mock_mode(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.connect()
        assert ctrl.is_connected

        assert ctrl.set_frequency(145_800_000.0)
        assert ctrl.get_frequency() == 145_800_000.0

        assert ctrl.set_mode("FM", 15000)
        assert ctrl.get_mode() == "FM"

        assert ctrl.set_ctcss_tone(88.5)
        assert ctrl.set_ctcss_tone(0.0)
        assert ctrl.set_dcs_code(23)
        assert ctrl.set_dcs_code(0)
        assert ctrl.set_vfo("VFOB")

        info = ctrl.get_rig_info()
        assert info is not None
        assert info.state == RigState.CONNECTED

        ctrl.disconnect()
        assert not ctrl.is_connected

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_connect_twice_is_idempotent(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.connect()
        assert ctrl.connect()  # second call also returns True
        ctrl.disconnect()

    def test_mode_to_hamlib_unknown_falls_back_to_fm(self) -> None:
        ctrl = self._make_ctrl()
        fm_val = ctrl._mode_to_hamlib("FM")
        assert ctrl._mode_to_hamlib("UNKNOWN_MODE") == fm_val

    def test_hamlib_to_mode_roundtrip(self) -> None:
        ctrl = self._make_ctrl()
        for mode_str in ("FM", "SSB", "CW"):
            code = ctrl._mode_to_hamlib(mode_str)
            assert ctrl._hamlib_to_mode(code) == mode_str

    # -- satellite duplex (mock mode) --

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_connect_calls_init_split(self) -> None:
        """connect() calls set_split_vfo on the rig to enable split mode."""
        ctrl = self._make_ctrl()
        assert ctrl.connect()
        assert ctrl.is_connected  # split init failure is non-fatal

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_last_freqs_none_after_connect(self) -> None:
        """_last_dl_hz and _last_ul_hz are None right after connect()."""
        ctrl = self._make_ctrl()
        ctrl.connect()
        assert ctrl._last_dl_hz is None
        assert ctrl._last_ul_hz is None

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_last_freqs_reset_on_disconnect(self) -> None:
        """disconnect() resets _last_dl_hz and _last_ul_hz to None."""
        ctrl = self._make_ctrl()
        ctrl.connect()
        ctrl._last_dl_hz = 435_000_000.0
        ctrl._last_ul_hz = 145_000_000.0
        ctrl.disconnect()
        assert ctrl._last_dl_hz is None
        assert ctrl._last_ul_hz is None

    def test_set_vfo_frequencies_disconnected_returns_false(self) -> None:
        """set_vfo_frequencies returns False when not connected."""
        ctrl = self._make_ctrl()
        assert ctrl.set_vfo_frequencies(435_000_000.0, 145_000_000.0) is False

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_set_vfo_frequencies_sets_dl_and_ul(self) -> None:
        """On first call, sets both DL and UL via set_freq (not set_split_freq).

        set_split_freq is unreliable on generic rigs (e.g. IC-705 — passing
        either the RX vfo or RIG_VFO_CURR overwrites VFOA instead of VFOB,
        confirmed live), so UL now uses set_freq(tx_vfo, ...) directly, same
        as DL.
        """
        ctrl = self._make_ctrl()
        ctrl.connect()
        mock_rig = MagicMock(error_status=0)
        ctrl._rig = mock_rig
        result = ctrl.set_vfo_frequencies(435_000_000.0, 145_000_000.0)
        assert result is True
        assert ctrl._last_dl_hz == 435_000_000.0
        assert ctrl._last_ul_hz == 145_000_000.0
        assert mock_rig.set_freq.call_count == 2
        mock_rig.set_freq.assert_any_call(0, 435_000_000)
        mock_rig.set_freq.assert_any_call(0, 145_000_000)
        mock_rig.set_split_freq.assert_not_called()

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_set_vfo_frequencies_delta_suppression_below_1hz(self) -> None:
        """Does not send when frequency change is less than 1 Hz."""
        ctrl = self._make_ctrl()
        ctrl.connect()
        ctrl._last_dl_hz = 435_000_000.0
        mock_rig = MagicMock(error_status=0)
        ctrl._rig = mock_rig
        ctrl.set_vfo_frequencies(435_000_000.5, None)
        mock_rig.set_freq.assert_not_called()
        assert ctrl._last_dl_hz == 435_000_000.0  # not updated

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_set_vfo_frequencies_sends_at_1hz_boundary(self) -> None:
        """Sends when frequency change is exactly 1 Hz."""
        ctrl = self._make_ctrl()
        ctrl.connect()
        ctrl._last_dl_hz = 435_000_000.0
        mock_rig = MagicMock(error_status=0)
        ctrl._rig = mock_rig
        ctrl.set_vfo_frequencies(435_000_001.0, None)
        mock_rig.set_freq.assert_called_once()
        assert ctrl._last_dl_hz == 435_000_001.0

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_set_vfo_frequencies_first_call_always_sends(self) -> None:
        """When _last_dl_hz is None (just connected), always sends regardless of value.

        Both DL and UL go through set_freq (see test_set_vfo_frequencies_sets_dl_and_ul
        for why set_split_freq is no longer used).
        """
        ctrl = self._make_ctrl()
        ctrl.connect()
        assert ctrl._last_dl_hz is None
        mock_rig = MagicMock(error_status=0)
        ctrl._rig = mock_rig
        ctrl.set_vfo_frequencies(435_000_000.0, 145_000_000.0)
        assert mock_rig.set_freq.call_count == 2
        mock_rig.set_split_freq.assert_not_called()

    def test_send_mode_only_disconnected_does_not_raise(self) -> None:
        """send_mode_only is a no-op when not connected."""
        ctrl = self._make_ctrl()
        ctrl.send_mode_only("FM", "FM")  # must not raise

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_send_mode_only_calls_set_mode_twice(self) -> None:
        """send_mode_only opens a fresh Rig and calls set_mode for DL and UL."""
        ctrl = self._make_ctrl()
        mock_rig_inst = MagicMock()
        mock_rig_inst.error_status = 0
        mock_hamlib = MagicMock()
        mock_hamlib.Rig.return_value = mock_rig_inst
        mock_hamlib.RIG_MODE_FM = 32
        mock_hamlib.RIG_MODE_USB = 4
        mock_hamlib.RIG_MODE_LSB = 8
        mock_hamlib.RIG_MODE_CW = 2
        mock_hamlib.RIG_MODE_CWR = 128
        mock_hamlib.RIG_MODE_AM = 1
        mock_hamlib.RIG_MODE_PKTFM = 4096
        mock_hamlib.RIG_MODE_PKTUSB = 2048
        mock_hamlib.RIG_VFO_A = 1
        mock_hamlib.RIG_VFO_B = 2
        with (
            patch("rig.controller.HAMLIB_AVAILABLE", True),
            patch.dict("sys.modules", {"Hamlib": mock_hamlib}),
        ):
            ctrl.send_mode_only("USB", "FM")
        assert mock_rig_inst.set_mode.call_count == 2

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_send_mode_only_correct_mode_constants(self) -> None:
        """set_mode receives the correct Hamlib mode constants for DL and UL.

        Python binding arg order is set_mode(mode, passband, vfo), so mode is args[0].
        """
        ctrl = self._make_ctrl()
        mock_rig_inst = MagicMock()
        mock_rig_inst.error_status = 0
        mock_hamlib = MagicMock()
        mock_hamlib.Rig.return_value = mock_rig_inst
        mock_hamlib.RIG_MODE_FM = 32
        mock_hamlib.RIG_MODE_USB = 4
        mock_hamlib.RIG_MODE_LSB = 8
        mock_hamlib.RIG_MODE_CW = 2
        mock_hamlib.RIG_MODE_CWR = 128
        mock_hamlib.RIG_MODE_AM = 1
        mock_hamlib.RIG_MODE_PKTFM = 4096
        mock_hamlib.RIG_MODE_PKTUSB = 2048
        mock_hamlib.RIG_VFO_A = 1
        mock_hamlib.RIG_VFO_B = 2
        with (
            patch("rig.controller.HAMLIB_AVAILABLE", True),
            patch.dict("sys.modules", {"Hamlib": mock_hamlib}),
        ):
            ctrl.send_mode_only("USB", "FM")
        # mode is args[0] per Python Hamlib binding: set_mode(mode, passband, vfo)
        called_modes = {call.args[0] for call in mock_rig_inst.set_mode.call_args_list}
        assert 4 in called_modes  # RIG_MODE_USB = 4
        assert 32 in called_modes  # RIG_MODE_FM  = 32


# ---------------------------------------------------------------------------
# HamlibDirectController generic (non-satmode, non-FT991) UL write path —
# the set_vfo(VFOA) display-restore step, and why FTX-1F must not receive it
# ---------------------------------------------------------------------------


class TestGenericDirectUlWriteVfoRestore:
    """set_vfo_frequencies()'s generic branch (model not satmode, not
    FT-991) is shared by IC-705 and FTX-1F. The set_vfo(VFOA) restore after
    the UL write was added (commit 6885275, 2026-07-06) specifically for
    Icom CI-V's "CURR stuck on VFO-B" display quirk, confirmed on IC-705 --
    but for FTX-1F, set_vfo(VFOA) sends raw CAT "VS0;", which (confirmed
    live 2026-07-20) resets TX from Sub back to Main, undoing
    _init_split()'s "FT1;" on every single UL update. FTX-1F must be
    excluded from this restore."""

    def _make_connected_ctrl(self, model_id: int) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=model_id, port="/dev/null")
        ctrl._rig = MagicMock(error_status=0)
        fake_hamlib = MagicMock()
        fake_hamlib.RIG_VFO_A = 101
        fake_hamlib.RIG_VFO_B = 102
        fake_hamlib.RIG_VFO_MAIN = 103
        fake_hamlib.RIG_VFO_SUB = 104
        ctrl._hamlib = fake_hamlib
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_ic705_still_restores_vfoa_after_ul_write(self) -> None:
        ctrl = self._make_connected_ctrl(model_id=3085)  # IC-705
        assert ctrl.set_vfo_frequencies(145_800_000.0, 435_000_000.0) is True
        ctrl._rig.set_freq.assert_any_call(102, 435_000_000)  # RIG_VFO_B
        ctrl._rig.set_vfo.assert_called_once_with(101)  # RIG_VFO_A

    def test_ftx1_skips_vfoa_restore_after_ul_write(self) -> None:
        ctrl = self._make_connected_ctrl(model_id=1051)  # FTX-1F
        assert ctrl.set_vfo_frequencies(145_800_000.0, 435_000_000.0) is True
        # The UL write itself must still happen -- only the restore is skipped.
        ctrl._rig.set_freq.assert_any_call(102, 435_000_000)  # RIG_VFO_B
        ctrl._rig.set_vfo.assert_not_called()


class TestGenericDirectCatErrorDetection:
    """Direct mode's generic branch (FTX-1F/IC-705/FT-991-when-not-in-TX)
    previously never checked set_freq()'s outcome at all -- a silently
    failing/ignored CAT write (e.g. testing whether a rig other than
    FT-991 also ignores frequency changes while transmitting) left no
    trace anywhere. _check_rig_ok() now raises so the failure reaches
    fbsat59.log via the normal RigControlError path (see docs/hamlib.md
    "FT4 送信中ドップラー残差補正")."""

    def _make_connected_ctrl(self, model_id: int) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=model_id, port="/dev/null")
        ctrl._rig = MagicMock(error_status=0)
        fake_hamlib = MagicMock()
        fake_hamlib.RIG_VFO_A = 101
        fake_hamlib.RIG_VFO_B = 102
        ctrl._hamlib = fake_hamlib
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_ftx1_dl_write_failure_raises(self) -> None:
        ctrl = self._make_connected_ctrl(model_id=1051)  # FTX-1F
        ctrl._rig.error_status = -1
        with pytest.raises(RigControlError, match="FTX-1 DL set_freq"):
            ctrl.set_vfo_frequencies(145_800_000.0, None)

    def test_ic705_ul_write_failure_raises(self) -> None:
        ctrl = self._make_connected_ctrl(model_id=3085)  # IC-705
        ctrl._last_dl_hz = 145_800_000.0  # DL already current -- only UL is written this cycle
        ctrl._rig.error_status = -1
        with pytest.raises(RigControlError, match="generic UL set_freq"):
            ctrl.set_vfo_frequencies(145_800_000.0, 435_000_000.0)

    def test_ftx1_successful_writes_do_not_raise(self) -> None:
        ctrl = self._make_connected_ctrl(model_id=1051)  # FTX-1F
        assert ctrl.set_vfo_frequencies(145_800_000.0, 435_000_000.0) is True


class TestFt991DirectSkipsWritesWhileTransmitting:
    """FT-991/FT-991A ignore a frequency write while transmitting -- the same
    hardware behavior confirmed for NET mode/rigctld (see
    test_ft991_skips_doppler_writes_while_tracking_through_tx below) applies
    regardless of the CAT transport used to reach the radio, so Direct
    mode's generic branch must skip DL/UL writes too while
    _tracking_through_tx() is True, instead of only NET mode."""

    def _make_connected_ctrl(self, model_id: int = 1035) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=model_id, port="/dev/null")
        ctrl._rig = MagicMock(error_status=0)
        fake_hamlib = MagicMock()
        fake_hamlib.RIG_VFO_A = 101
        fake_hamlib.RIG_VFO_B = 102
        ctrl._hamlib = fake_hamlib
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_skips_dl_and_ul_writes_while_tracking_through_tx(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl.set_ptt(True, freeze_doppler=False)
        with patch("os.open") as mock_open:
            assert ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0) is True
        ctrl._rig.set_freq.assert_not_called()
        mock_open.assert_not_called()  # the raw FB write never happened either
        assert ctrl._last_dl_hz is None
        assert ctrl._last_ul_hz is None

    def test_resumes_writes_after_ptt_off(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl.set_ptt(True, freeze_doppler=False)
        with patch("os.open"):
            ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)  # skipped, see above
        ctrl.set_ptt(False)
        ctrl._ptt_off_at -= 10.0  # the post-TX settle time has passed
        with (
            patch("os.open", return_value=7) as mock_open,
            patch("os.write") as mock_write,
            patch("os.close"),
        ):
            assert ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0) is True
        ctrl._rig.set_freq.assert_called_once_with(101, 435_600_000)  # DL
        mock_open.assert_called_once()
        mock_write.assert_called_once_with(7, b"FB145900000;")  # raw UL write
        assert ctrl._last_dl_hz == 435_600_000.0
        assert ctrl._last_ul_hz == 145_900_000.0

    def test_other_generic_direct_rigs_keep_tracking_through_tx(self) -> None:
        """FTX-1F/IC-705 share this same generic branch but are not FT-991 --
        they must keep writing during TX (IC-705: Issue #16 confirmed Icom
        accepts it; FTX-1F: no evidence it behaves like FT-991)."""
        ctrl = self._make_connected_ctrl(model_id=3085)  # IC-705
        ctrl.set_ptt(True, freeze_doppler=False)
        assert ctrl.set_vfo_frequencies(145_800_000.0, 435_000_000.0) is True
        ctrl._rig.set_freq.assert_any_call(102, 435_000_000)  # UL write happened


class TestDirectRadioTypeSplitRoles:
    """radio_type ("rx_only" / "tx_only") must be honoured in Direct mode
    too, so a dual-rig setup (Rig 1 = DL only, Rig 2 = UL only) never writes
    the other direction's frequency to either rig."""

    def _make_connected_ctrl(self, radio_type: str) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=3085, port="/dev/null", radio_type=radio_type)
        ctrl._rig = MagicMock(error_status=0)
        fake_hamlib = MagicMock()
        fake_hamlib.RIG_VFO_A = 101
        fake_hamlib.RIG_VFO_B = 102
        fake_hamlib.RIG_VFO_MAIN = 103
        fake_hamlib.RIG_VFO_SUB = 104
        ctrl._hamlib = fake_hamlib
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_rx_only_skips_uplink(self) -> None:
        ctrl = self._make_connected_ctrl("rx_only")
        assert ctrl.set_vfo_frequencies(145_800_000.0, 435_000_000.0) is True
        ctrl._rig.set_freq.assert_called_once_with(101, 145_800_000)

    def test_tx_only_is_simplex_on_uplink(self) -> None:
        ctrl = self._make_connected_ctrl("tx_only")
        assert ctrl.set_vfo_frequencies(145_800_000.0, 435_000_000.0) is True
        # The uplink is the rig's single frequency on VFOA; VFOB / split unused.
        ctrl._rig.set_freq.assert_called_once_with(101, 435_000_000)

    def test_full_duplex_writes_both(self) -> None:
        ctrl = self._make_connected_ctrl("full_duplex")
        assert ctrl.set_vfo_frequencies(145_800_000.0, 435_000_000.0) is True
        ctrl._rig.set_freq.assert_any_call(101, 145_800_000)
        ctrl._rig.set_freq.assert_any_call(102, 435_000_000)


class TestTxOnlySimplexNoSplit:
    """A TX-only rig is plain simplex: no split init, no VFO switching."""

    def test_direct_init_split_skipped(self) -> None:
        ctrl = HamlibDirectController(model_id=1035, port="/dev/null", radio_type="tx_only")
        ctrl._rig = MagicMock()
        with patch("builtins.open", side_effect=AssertionError("no serial write")):
            ctrl._init_split()  # must return before any raw CAT write
        ctrl._rig.set_split_vfo.assert_not_called()

    def test_net_init_vfo_sends_no_split_command(self) -> None:
        ctrl = HamlibNetController(radio_type="tx_only", ctcss_method="ft991")
        sent: list[str] = []
        ctrl._cmd = lambda c: sent.append(c) or "RPRT 0"  # type: ignore[method-assign]
        ctrl._init_vfo()
        assert not any(c.startswith("S ") for c in sent)  # no split command

    def test_net_full_duplex_still_inits_split(self) -> None:
        ctrl = HamlibNetController(radio_type="full_duplex", ctcss_method="ft991")
        sent: list[str] = []
        ctrl._cmd = lambda c: sent.append(c) or "RPRT 0"  # type: ignore[method-assign]
        ctrl._init_vfo()
        assert "S 1 Main" in sent

    def test_net_send_mode_only_uses_single_vfo(self) -> None:
        ctrl = HamlibNetController(radio_type="tx_only", ctcss_method="hamlib")
        sent: list[str] = []
        sock = MagicMock()
        sock.recv.return_value = b"RPRT 0\n"
        sock.sendall.side_effect = lambda b: sent.append(b.decode().strip())
        with patch("rig.controller.socket.socket", return_value=sock):
            ctrl.send_mode_only("USB", "LSB")
        assert sent == ["M USB 0"]

    def test_ft991_raw_cat_mode_has_no_sv_swap(self) -> None:
        ctrl = HamlibDirectController(model_id=1035, port="/dev/null", radio_type="tx_only")
        written: list[bytes] = []
        ser = MagicMock()
        ser.__enter__.return_value = ser
        ser.write.side_effect = written.append
        with patch("serial.Serial", return_value=ser), patch("rig.controller.time.sleep"):
            ctrl._apply_mode_and_ctcss_cat_ft991("USB", "LSB", 0.0)
        assert b"SV;" not in written
        assert written[0] == b"MD02;"  # USB code, on VFOA only


class TestFt991CtcssOffReachesBothVfos:
    """CTCSS OFF must be sent to VFO-B (TX in the satellite split) as well as VFO-A.

    A tone left on VFO-B showed ENC on every transmission and added a sub-audible
    tone to the G3RUH data; CT00 sent only on VFO-A did not clear it.
    """

    @staticmethod
    def _direct_commands(ctcss_hz: float, radio_type: str = "full_duplex") -> list[bytes]:
        ctrl = HamlibDirectController(model_id=1035, port="/dev/null", radio_type=radio_type)
        written: list[bytes] = []
        ser = MagicMock()
        ser.__enter__.return_value = ser
        ser.write.side_effect = written.append
        with patch("serial.Serial", return_value=ser), patch("rig.controller.time.sleep"):
            ctrl._apply_mode_and_ctcss_cat_ft991("GMSK", "GMSK", ctcss_hz)
        return written

    def test_direct_off_inside_the_vfo_b_swap_and_on_vfo_a(self) -> None:
        written = self._direct_commands(0.0)
        # mode + CTCSS OFF on VFO-B inside the swap, then mode + OFF on VFO-A
        assert written[:6] == [b"SV;", b"MD0A;", b"CT00;", b"SV;", b"MD0A;", b"CT00;"]

    def test_direct_with_a_tone_is_unchanged(self) -> None:
        written = self._direct_commands(67.0)
        assert written[:4] == [b"SV;", b"MD0A;", b"SV;", b"MD0A;"]
        assert b"CT02;" in written
        assert b"CT00;" not in written[:6]

    def test_direct_simplex_tx_rig_has_no_swap(self) -> None:
        written = self._direct_commands(0.0, radio_type="tx_only")
        assert b"SV;" not in written
        assert written[:2] == [b"MD0A;", b"CT00;"]

    @staticmethod
    def _net_sent(tone_hz: float, radio_type: str = "full_duplex") -> list[str]:
        ctrl = HamlibNetController(radio_type=radio_type, ctcss_method="ft991")
        sent: list[str] = []
        sock = MagicMock()
        sock.recv.return_value = b"RPRT 0\n"
        sock.sendall.side_effect = lambda b: sent.append(b.decode().strip())
        with patch("rig.controller.socket.socket", return_value=sock):
            ctrl.send_ctcss_cat(tone_hz, "CN00{tone:03d};CT02;", "CT00;")
        assert sent[-1] == "+f"  # the sequence ends by waiting for rigctld
        return sent[:-1]

    def test_net_off_goes_to_vfo_b_then_vfo_a(self) -> None:
        sent = self._net_sent(0.0)
        assert sent == ["w SV;", "w CT00;", "w SV;", "w CT00;"]

    def test_net_with_a_tone_sends_no_swap(self) -> None:
        sent = self._net_sent(67.0)
        assert "w SV;" not in sent
        assert sent == ["w CN00000;", "w CT02;"]

    def test_net_simplex_tx_rig_sends_a_single_off(self) -> None:
        assert self._net_sent(0.0, radio_type="tx_only") == ["w CT00;"]


class TestSelectTxRig:
    """select_tx_rig() picks the rig that keys PTT / receives CTCSS."""

    def test_rig2_tx_only_is_chosen(self) -> None:
        rig1 = HamlibDirectController(model_id=1, port="/dev/null", radio_type="rx_only")
        rig2 = HamlibDirectController(model_id=1, port="/dev/null", radio_type="tx_only")
        assert select_tx_rig(rig1, rig2) is rig2

    def test_rig1_tx_only_is_chosen(self) -> None:
        rig1 = HamlibDirectController(model_id=1, port="/dev/null", radio_type="tx_only")
        rig2 = HamlibDirectController(model_id=1, port="/dev/null", radio_type="rx_only")
        assert select_tx_rig(rig1, rig2) is rig1

    def test_single_rig_falls_back_to_rig1(self) -> None:
        rig1 = HamlibDirectController(model_id=1, port="/dev/null")
        assert select_tx_rig(rig1, None) is rig1

    def test_sdr_is_never_chosen(self) -> None:
        rig1 = MagicMock(spec=[])  # no _radio_type, like SdrRigAdapter
        rig2 = HamlibDirectController(model_id=1, port="/dev/null", radio_type="tx_only")
        assert select_tx_rig(rig1, rig2) is rig2

    def test_no_rigs(self) -> None:
        assert select_tx_rig(None, None) is None


class TestTxOnlySatmodeRigIsSimplex:
    def test_ic9700_tx_only_is_not_satmode(self) -> None:
        assert HamlibDirectController(model_id=3081, port="/dev/null").is_satmode
        assert not HamlibDirectController(
            model_id=3081, port="/dev/null", radio_type="tx_only"
        ).is_satmode


class TestIc9700ScopeSelectRestore:
    """GitHub Issue #25: IC-9700's front-panel spectrum scope/waterfall
    tracks a separate, persistent CI-V setting (27 12, "Main/Sub scope
    setting") that is entirely independent of VFO-select (07). An earlier
    fix that called Hamlib's set_vfo(MAIN) on every periodic Doppler UL
    write succeeded on every call (confirmed live: 114/114) yet never
    moved the displayed scope, because 07 was simply the wrong command.
    The real fix sends CI-V 27 12 00 once, piggybacked on the existing
    pyserial window _send_sub_mode_civ_pyserial() already opens for the
    Sub DATA-mode-flag fix (GitHub Issue #16) -- since this is a
    persistent rig setting, not a transient display state, one send at
    transponder selection (Stage 1) is enough; no per-cycle repeat is
    needed. Restricted to IC-9700 (_SATMODE_USE_VFO_SUB) only, since this
    command has not been verified on IC-9100/910H/821H."""

    class _FakeSerial:
        """Records every frame written, and ACKs each one immediately
        (this suite only cares about which frames get sent, not their
        reply payloads -- unlike the mode/DATA-flag tests elsewhere,
        which parse the readback)."""

        def __init__(self, *args: object, **kwargs: object) -> None:
            self.written: list[bytes] = []
            self._last_write = b""

        def write(self, data: bytes) -> None:
            self._last_write = bytes(data)
            self.written.append(self._last_write)

        def flush(self) -> None:
            pass

        def read_until(self, _terminator: bytes = b"\xfd") -> bytes:
            # Every reply is a plausible-looking ACK/readback frame; the
            # generic tail byte (0x06 for mode/data queries) is harmless
            # for frames this suite doesn't inspect the contents of.
            return bytes([0xFE, 0xFE, 0xE0, 0xA2, self._last_write[4], 0x00, 0xFD])

        def close(self) -> None:
            pass

    def _make_ctrl(self, model_id: int) -> HamlibDirectController:
        return HamlibDirectController(model_id=model_id, port="/dev/null", baud_rate=19200)

    def _run_and_capture_frames(self, ctrl: HamlibDirectController) -> list[bytes]:
        fake_serial_module = MagicMock()
        instances: list[TestIc9700ScopeSelectRestore._FakeSerial] = []

        def _make_fake(*args: object, **kwargs: object) -> TestIc9700ScopeSelectRestore._FakeSerial:
            inst = TestIc9700ScopeSelectRestore._FakeSerial(*args, **kwargs)
            instances.append(inst)
            return inst

        fake_serial_module.Serial.side_effect = _make_fake
        with patch.dict("sys.modules", {"serial": fake_serial_module}):
            ctrl._send_sub_mode_civ_pyserial("USB")
        assert len(instances) == 1
        return instances[0].written

    def test_ic9700_sends_scope_select_main_once(self) -> None:
        ctrl = self._make_ctrl(model_id=3081)  # IC-9700
        frames = self._run_and_capture_frames(ctrl)
        scope_frames = [f for f in frames if len(f) >= 6 and f[4] == 0x27 and f[5] == 0x12]
        assert len(scope_frames) == 1
        assert scope_frames[0] == bytes([0xFE, 0xFE, 0xA2, 0xE0, 0x27, 0x12, 0x00, 0xFD])
        # Sent last, after the 07 D0 (Select Main) restore.
        assert frames[-1] == scope_frames[0]

    def test_ic9100_does_not_send_scope_select(self) -> None:
        """IC-9100 is not in _SATMODE_USE_VFO_SUB -- this command has not
        been verified against that rig, so it must not be sent."""
        ctrl = self._make_ctrl(model_id=3068)  # IC-9100
        frames = self._run_and_capture_frames(ctrl)
        scope_frames = [f for f in frames if len(f) >= 6 and f[4] == 0x27 and f[5] == 0x12]
        assert scope_frames == []


class TestIc9700SplitOnRawCiv:
    """GitHub Issue #35: the IC-9700 pre-connect same-band preset used Hamlib's
    set_split_vfo(), which fails with error -1 and left the rig on its old
    frequency. Split ON is now a raw CI-V frame (0F 01)."""

    def _run(self, replies: list[bytes]) -> list[bytes]:
        ctrl = HamlibDirectController(model_id=3081, port="/dev/null")
        written: list[bytes] = []
        queue = list(replies)

        class _Ser:
            def write(self, data: bytes) -> None:
                written.append(bytes(data))

            def flush(self) -> None:
                pass

            def read_until(self, _t: bytes) -> bytes:
                return queue.pop(0) if queue else b""

            def close(self) -> None:
                pass

        fake = MagicMock()
        fake.Serial.side_effect = lambda *a, **k: _Ser()
        with patch.dict("sys.modules", {"serial": fake}):
            ctrl._send_split_on_civ_pyserial()
        return written

    def test_sends_split_on_to_the_ic9700_default_address(self) -> None:
        ack = bytes([0xFE, 0xFE, 0xE0, 0xA2, 0xFB, 0xFD])
        written = self._run([ack])
        assert written == [bytes([0xFE, 0xFE, 0xA2, 0xE0, 0x0F, 0x01, 0xFD])]

    def test_skips_the_echo_before_the_ack(self) -> None:
        echo = bytes([0xFE, 0xFE, 0xA2, 0xE0, 0x0F, 0x01, 0xFD])
        ack = bytes([0xFE, 0xFE, 0xE0, 0xA2, 0xFB, 0xFD])
        assert len(self._run([echo, ack])) == 1

    def test_no_ack_raises(self) -> None:
        with pytest.raises(RigControlError):
            self._run([])


class TestReceiveOnlyTransponderOnSatmodeRig:
    """GitHub Issue #36: a downlink-only transmitter (ISS SSTV) used to leave the IC-9700
    in SAT mode with split on. It must use plain VFO-A receive instead."""

    def _ctrl(self, dl: float | None, ul: float | None) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=3081, port="/dev/null")
        ctrl._rig = MagicMock()
        ctrl._rig.error_status = 0
        fake_hamlib = MagicMock()
        fake_hamlib.RIG_VFO_A = 1
        fake_hamlib.RIG_VFO_B = 2
        fake_hamlib.RIG_VFO_MAIN = 4194304
        ctrl._hamlib = fake_hamlib
        ctrl._transponder_dl_hz = dl
        ctrl._transponder_ul_hz = ul
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_rx_only_detection(self) -> None:
        assert self._ctrl(437_550_000.0, None)._transponder_is_rx_only()
        assert not self._ctrl(437_550_000.0, 145_900_000.0)._transponder_is_rx_only()
        assert not self._ctrl(None, None)._transponder_is_rx_only()

    def test_split_verify_resends_on_mismatch(self) -> None:
        ctrl = self._ctrl(437_550_000.0, None)
        with (
            patch.object(ctrl, "_read_split_civ_pyserial", side_effect=[True, False]),
            patch.object(ctrl, "_send_split_civ_pyserial") as send,
        ):
            ctrl._ensure_split_state_civ(False, "test")
        send.assert_called_once_with(False)

    def test_split_verify_no_resend_when_matching(self) -> None:
        ctrl = self._ctrl(437_550_000.0, None)
        with (
            patch.object(ctrl, "_read_split_civ_pyserial", return_value=False),
            patch.object(ctrl, "_send_split_civ_pyserial") as send,
        ):
            ctrl._ensure_split_state_civ(False, "test")
        send.assert_not_called()

    def test_init_split_does_not_enter_satmode(self) -> None:
        ctrl = self._ctrl(437_550_000.0, None)
        ctrl._init_split()
        assert ctrl._satmode_active is False

    def test_init_split_enters_satmode_with_an_uplink(self) -> None:
        ctrl = self._ctrl(435_612_000.0, 145_993_000.0)
        ctrl._init_split()
        assert ctrl._satmode_active is True

    def test_init_split_does_not_enter_satmode_for_same_band(self) -> None:
        ctrl = self._ctrl(145_800_000.0, 145_900_000.0)
        ctrl._init_split()
        assert ctrl._satmode_active is False

    def test_doppler_writes_downlink_on_vfo_a_without_satmode(self) -> None:
        ctrl = self._ctrl(437_550_000.0, None)
        ctrl._satmode_active = True
        ctrl.set_vfo_frequencies(437_546_000.0, None)
        calls = [c.args for c in ctrl._rig.set_freq.call_args_list]
        assert calls == [(ctrl._vfo_str_to_const("VFOA"), 437_546_000)]
        ctrl._rig.set_func.assert_called_with(ctrl._hamlib.RIG_FUNC_SATMODE, 0)
        assert ctrl._satmode_active is False


class TestPttDopplerFreeze:
    """set_ptt(freeze_doppler=...) decides whether Doppler tracking continues
    through the TX window. Packet bursts (APRS, AX100 Digi) keep the default
    freeze so the carrier cannot jump mid-packet; tone modes (FT4 ~5 s, Q65 up
    to 60 s) pass False, because freezing smears their signal across the
    passband (GitHub Issue #16)."""

    def _make_connected_ctrl(self) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=3085, port="/dev/null")  # IC-705
        ctrl._rig = MagicMock(error_status=0)
        fake_hamlib = MagicMock()
        fake_hamlib.RIG_VFO_A = 101
        fake_hamlib.RIG_VFO_B = 102
        ctrl._hamlib = fake_hamlib
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_default_freezes_doppler_during_tx(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl.set_ptt(True)
        assert ctrl._ptt_active is True
        assert ctrl._doppler_frozen is True
        ctrl._rig.set_freq.reset_mock()
        # Frozen: the write is swallowed.
        assert ctrl.set_vfo_frequencies(145_800_000.0, 435_000_000.0) is True
        ctrl._rig.set_freq.assert_not_called()

    def test_tone_mode_keeps_tracking_during_tx(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl.set_ptt(True, freeze_doppler=False)
        assert ctrl._ptt_active is True
        assert ctrl._doppler_frozen is False
        ctrl._rig.set_freq.reset_mock()
        assert ctrl.set_vfo_frequencies(145_800_000.0, 435_000_000.0) is True
        ctrl._rig.set_freq.assert_any_call(101, 145_800_000)  # DL still tracked
        ctrl._rig.set_freq.assert_any_call(102, 435_000_000)  # UL still tracked

    def test_unkeying_clears_both_flags(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl.set_ptt(True, freeze_doppler=False)
        ctrl.set_ptt(False)
        assert ctrl._ptt_active is False
        assert ctrl._doppler_frozen is False

    def test_pending_frequencies_recorded_even_while_frozen(self) -> None:
        """The values handed over while frozen must still be remembered, so
        _flush_pending_frequencies() has something current to replay."""
        ctrl = self._make_connected_ctrl()
        ctrl.set_ptt(True)  # frozen
        ctrl.set_vfo_frequencies(145_800_123.0, 435_000_456.0)
        assert ctrl._pending_dl_hz == 145_800_123.0
        assert ctrl._pending_ul_hz == 435_000_456.0


class TestPreTxUplinkFlush:
    """Satmode throttles UL writes (20 Hz for non-FM) to spare IC-9100's
    display, which leaves Sub up to 20 Hz stale at any instant. Harmless
    while receiving, but not at the moment a tone mode keys up: the first
    in-TX correction is a whole Doppler cycle away, so the transmission
    would start off-frequency and then step. set_ptt(freeze_doppler=False)
    flushes the newest computed pair first (GitHub Issue #16)."""

    def _make_satmode_ctrl(self) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=3081, port="/dev/null")  # IC-9700
        ctrl._rig = MagicMock()
        fake_hamlib = MagicMock()
        fake_hamlib.RIG_VFO_MAIN = 4194304
        fake_hamlib.RIG_VFO_SUB = 8388608
        fake_hamlib.RIG_VFO_TX = 16777216
        fake_hamlib.RIG_PTT_ON = 1
        fake_hamlib.RIG_PTT_OFF = 0
        ctrl._hamlib = fake_hamlib
        ctrl._rig.error_status = 0
        ctrl._current_dl_mode = "USB-D"  # non-FM -> 20 Hz UL throttle
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_stale_uplink_is_flushed_before_keying(self) -> None:
        ctrl = self._make_satmode_ctrl()
        # First cycle establishes both VFOs (cross-band satmode).
        ctrl.set_vfo_frequencies(435_612_000.0, 145_993_000.0)
        ctrl._rig.set_freq.reset_mock()
        # Next cycles drift the UL by less than the 20 Hz throttle, so the
        # rig is never told -- Sub is now stale by 8 Hz.
        ctrl.set_vfo_frequencies(435_611_950.0, 145_992_992.0)
        assert ctrl._rig.set_freq.call_count == 1  # DL only
        ctrl._rig.set_freq.reset_mock()

        ctrl.set_ptt(True, freeze_doppler=False)

        # Keying flushed the pending UL so the carrier comes up on frequency.
        ctrl._rig.set_freq.assert_any_call(8388608, 145_992_992)  # RIG_VFO_SUB
        ctrl._rig.set_ptt.assert_called_once()

    def test_no_flush_when_freezing(self) -> None:
        """Packet modes keep the default freeze and must not be given a
        surprise frequency write on the way into TX."""
        ctrl = self._make_satmode_ctrl()
        ctrl.set_vfo_frequencies(435_612_000.0, 145_993_000.0)
        ctrl.set_vfo_frequencies(435_611_950.0, 145_992_992.0)
        ctrl._rig.set_freq.reset_mock()

        ctrl.set_ptt(True)

        ctrl._rig.set_freq.assert_not_called()

    def test_uplink_write_suppressed_within_1s_floor_while_transmitting(self) -> None:
        """GitHub Issue #26: while transmitting, UL writes are governed by a
        flat 1s floor (_TX_UL_MIN_INTERVAL_S) instead of a delta threshold --
        a small in-TX drift must NOT reach the rig again less than a second
        after the previous write, no matter how far it has moved."""
        ctrl = self._make_satmode_ctrl()
        ctrl.set_vfo_frequencies(435_612_000.0, 145_993_000.0)
        ctrl.set_ptt(True, freeze_doppler=False)  # flushes UL, resets the floor
        ctrl._rig.set_freq.reset_mock()

        # DL held fixed so only the UL write is under test here (DL uses its
        # own always-1 Hz threshold, unaffected by this change, and would
        # otherwise also fire and confuse the assertion below). 15 Hz would
        # have crossed even the old 20 Hz *outside-TX* UL threshold, yet
        # must still be suppressed here: less than 1s has elapsed since the
        # flush's write.
        ctrl.set_vfo_frequencies(435_612_000.0, 145_992_985.0)

        ctrl._rig.set_freq.assert_not_called()

    def test_uplink_written_once_1s_floor_elapses_while_transmitting(self) -> None:
        """Once the 1s floor has elapsed, the next cycle's UL value reaches
        the rig even if it only drifted by a few Hz."""
        ctrl = self._make_satmode_ctrl()
        ctrl.set_vfo_frequencies(435_612_000.0, 145_993_000.0)
        ctrl.set_ptt(True, freeze_doppler=False)  # flushes UL, resets the floor
        ctrl._rig.set_freq.reset_mock()
        ctrl._last_ul_update_time = time.monotonic() - 2.0  # simulate 2s elapsed

        ctrl.set_vfo_frequencies(435_611_990.0, 145_992_997.0)  # UL moved 3 Hz

        ctrl._rig.set_freq.assert_any_call(8388608, 145_992_997)  # RIG_VFO_SUB

    def test_downlink_write_suppressed_within_3s_floor_while_transmitting(self) -> None:
        """GitHub Issue #26: DL is *also* throttled while transmitting (see
        _TX_DL_MIN_INTERVAL_S) instead of using the normal 1 Hz delta
        threshold -- our own TX audio for this period is never decoded, so
        a stale DL has no functional effect until the next RX period, and
        skipping the write further cuts CAT traffic competing with the TX
        audio callback thread for the GIL."""
        ctrl = self._make_satmode_ctrl()
        ctrl.set_vfo_frequencies(435_612_000.0, 145_993_000.0)
        ctrl.set_ptt(True, freeze_doppler=False)  # flushes, resets both floors
        ctrl._rig.set_freq.reset_mock()

        # UL held fixed so only the DL write is under test here. 10 Hz would
        # have crossed even the old 1 Hz *outside-TX* DL threshold, yet must
        # still be suppressed here: less than 3s have elapsed since the
        # flush's write.
        ctrl.set_vfo_frequencies(435_611_990.0, 145_993_000.0)

        ctrl._rig.set_freq.assert_not_called()

    def test_downlink_written_once_3s_floor_elapses_while_transmitting(self) -> None:
        """Once the 3s floor has elapsed, the next cycle's DL value reaches
        the rig even if it only drifted by a few Hz."""
        ctrl = self._make_satmode_ctrl()
        ctrl.set_vfo_frequencies(435_612_000.0, 145_993_000.0)
        ctrl.set_ptt(True, freeze_doppler=False)  # flushes, resets both floors
        ctrl._rig.set_freq.reset_mock()
        ctrl._last_dl_update_time = time.monotonic() - 4.0  # simulate 4s elapsed

        ctrl.set_vfo_frequencies(435_611_995.0, 145_993_000.0)  # DL moved 5 Hz

        ctrl._rig.set_freq.assert_any_call(4194304, 435_611_995)  # RIG_VFO_MAIN


class TestRigCmdLockReentrancy:
    """GitHub Issue #26: once Hamlib's SWIG binding is built with -threads,
    the GIL no longer accidentally serialises every Hamlib call across
    threads, so _rig_cmd_lock now explicitly guards every public CAT-call
    method on HamlibDirectController (set_frequency/set_mode/get_mode/
    set_ctcss_tone/set_dcs_code/set_vfo/set_ptt), not just set_vfo_frequencies.
    _rig_cmd_lock is an RLock rather than a plain Lock specifically because
    some internal call chains re-enter it on the same thread (e.g.
    _set_vfo_frequencies_locked() -> _satmode_exit() -> self.set_mode())."""

    def _make_satmode_ctrl(self) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=3081, port="/dev/null")  # IC-9700
        ctrl._rig = MagicMock()
        fake_hamlib = MagicMock()
        fake_hamlib.RIG_VFO_MAIN = 4194304
        fake_hamlib.RIG_VFO_SUB = 8388608
        fake_hamlib.RIG_VFO_TX = 16777216
        fake_hamlib.RIG_PTT_ON = 1
        fake_hamlib.RIG_PTT_OFF = 0
        ctrl._hamlib = fake_hamlib
        ctrl._rig.error_status = 0
        ctrl._current_dl_mode = "FM"
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_lock_is_reentrant_but_still_excludes_other_threads(self) -> None:
        """Direct semantics check of the lock object itself: the owning
        thread can re-acquire it without blocking, but a different thread
        genuinely blocks until it is released."""
        ctrl = self._make_satmode_ctrl()
        lock = ctrl._rig_cmd_lock

        # Same thread: re-entry must not block.
        with lock, lock:
            pass  # would deadlock here if this were a plain Lock

        # Different thread: must actually block while held.
        other_thread_acquired = threading.Event()
        release_now = threading.Event()

        def _holder() -> None:
            with lock:
                other_thread_acquired.set()
                release_now.wait(timeout=5.0)

        holder_thread = threading.Thread(target=_holder, daemon=True)
        holder_thread.start()
        assert other_thread_acquired.wait(timeout=5.0)

        acquired_immediately = lock.acquire(timeout=0.05)
        if acquired_immediately:
            lock.release()
        release_now.set()
        holder_thread.join(timeout=5.0)
        assert not acquired_immediately, "a second thread must not acquire a held RLock"

    def test_satmode_exit_reentrant_set_mode_does_not_deadlock(self) -> None:
        """_set_vfo_frequencies_locked() holds _rig_cmd_lock, then the
        same-band fallback calls _satmode_exit(), which calls self.set_mode()
        -- now also lock-guarded. Runs in a background thread with a
        timeout so a regression to a plain Lock fails this test instead of
        hanging the whole suite."""
        ctrl = self._make_satmode_ctrl()
        # First call establishes cross-band satmode (different bands).
        ctrl.set_vfo_frequencies(435_612_000.0, 145_993_000.0)

        result: dict[str, bool] = {}

        def _trigger_same_band() -> None:
            # Same VHF band on both DL and UL -> _is_same_band -> _satmode_exit().
            result["ok"] = ctrl.set_vfo_frequencies(145_800_000.0, 145_825_000.0)

        t = threading.Thread(target=_trigger_same_band, daemon=True)
        t.start()
        t.join(timeout=5.0)
        assert not t.is_alive(), "deadlocked: _rig_cmd_lock is not reentrant"
        assert result.get("ok") is True


# ---------------------------------------------------------------------------
# HamlibDirectController satmode (IC-9100/9700) — Hamlib return-code checks
# ---------------------------------------------------------------------------


class TestCheckRigOk:
    """_check_rig_ok() reads rig.error_status, NOT the Hamlib call's own
    return value -- Hamlib's Python binding returns None from Rig methods
    regardless of outcome (confirmed empirically, both on Linux and
    reported live on Windows), so the return value can never be used."""

    def test_passes_when_error_status_is_ok(self) -> None:
        rig = MagicMock()
        rig.error_status = 0
        _check_rig_ok(rig, "some step")  # must not raise

    def test_raises_with_step_name_and_code_on_failure(self) -> None:
        rig = MagicMock()
        rig.error_status = -6  # RIG_EIO
        with pytest.raises(RigControlError, match="some step") as exc_info:
            _check_rig_ok(rig, "some step")
        assert "-6" in str(exc_info.value)

    def test_ignores_the_calls_own_return_value(self) -> None:
        """A call returning None (the real, always-happens case) must not
        be mistaken for failure as long as error_status is 0."""
        rig = MagicMock()
        rig.open.return_value = None
        rig.error_status = 0
        rig.open()
        _check_rig_ok(rig, "open()")  # must not raise despite None return


class TestOpenRigWithRetry:
    """_open_rig_with_retry() works around a Windows-specific quirk where
    Hamlib's own rig.open() (for Icom rigs, which runs an internal CI-V
    echo-status probe as part of opening) can time out on the very first
    attempt even with a verified-correct port/baud/CI-V address, with no
    retry inside Hamlib itself for this specific failure. See its
    docstring for the full account (confirmed live 2026-07-20, Windows 11
    + IC-9100)."""

    def test_succeeds_immediately_when_error_status_is_ok(self) -> None:
        rig = MagicMock()
        rig.error_status = 0
        with patch("rig.controller.time.sleep"):
            _open_rig_with_retry(rig, "some step")
        rig.open.assert_called_once()
        rig.close.assert_not_called()

    def test_succeeds_on_a_later_attempt(self) -> None:
        """A transient failure (e.g. the Windows COM-port timing quirk)
        followed by success on retry must not raise."""
        rig = MagicMock()
        statuses = iter([-5, -5, 0])  # fails twice, then succeeds
        type(rig).error_status = property(lambda self: next(statuses))
        with patch("rig.controller.time.sleep"):
            _open_rig_with_retry(rig, "some step", attempts=3, retry_delay=0.01)
        assert rig.open.call_count == 3
        assert rig.close.call_count == 2  # once between each failed attempt

    def test_raises_after_exhausting_all_attempts(self) -> None:
        rig = MagicMock()
        rig.error_status = -5
        with (
            patch("rig.controller.time.sleep"),
            pytest.raises(RigControlError, match="some step") as exc_info,
        ):
            _open_rig_with_retry(rig, "some step", attempts=3, retry_delay=0.01)
        assert rig.open.call_count == 3
        assert "-5" in str(exc_info.value)


class TestSatmodeHamlibReturnCodeChecks:
    """_apply_mode_and_ctcss_hamlib() (IC-9100/9700 Direct-mode cross-band
    path) must surface a real Hamlib failure instead of reporting success.

    IMPORTANT (discovered empirically against the bundled 4.7.1 build, both
    on Linux and reported live on Windows): Rig methods (open/close/
    set_freq/set_mode/set_func/set_split_vfo) all return None regardless of
    outcome -- the real per-call result lives in `rig.error_status`
    (RIG_OK=0, negative RIG_E* on failure) and must be read from there
    instead. Every mock below therefore sets each method's return_value to
    None (matching real Hamlib) and drives the check purely via
    `error_status`, so this test suite cannot pass by accident if the
    return-value-based mistake is ever reintroduced. See _check_rig_ok()."""

    def _make_ctrl(self) -> HamlibDirectController:
        # model_id=3068 -> IC-9100, a satmode rig not in _SATMODE_USE_VFO_SUB
        # (so the cross-band UL preset uses RIG_VFO_TX).
        ctrl = HamlibDirectController(model_id=3068, port="/dev/null", baud_rate=19200)
        # Cross-band transponder (different DL/UL bands) so
        # _apply_mode_and_ctcss_hamlib takes the SAT-mode sequence branch
        # rather than the same-band VFO-A/B fallback.
        ctrl._transponder_dl_hz = 435612000.0  # UHF
        ctrl._transponder_ul_hz = 145993000.0  # VHF
        return ctrl

    @staticmethod
    def _mock_hamlib(mock_rig_inst: MagicMock, error_status: int = 0) -> MagicMock:
        """Build a mock Hamlib module. Every Rig method returns None (real
        Hamlib behaviour); `error_status` (constant here, since a static
        mock cannot model it changing per-call) drives _check_rig_ok()."""
        mock_hamlib = MagicMock()
        mock_hamlib.Rig.return_value = mock_rig_inst
        mock_hamlib.RIG_MODE_FM = 32
        mock_hamlib.RIG_MODE_USB = 4
        mock_hamlib.RIG_MODE_LSB = 8
        mock_hamlib.RIG_MODE_CW = 2
        mock_hamlib.RIG_MODE_CWR = 128
        mock_hamlib.RIG_MODE_AM = 1
        mock_hamlib.RIG_MODE_PKTUSB = 2048
        mock_hamlib.RIG_MODE_PKTLSB = 1024
        mock_hamlib.RIG_VFO_MAIN = 4194304
        mock_hamlib.RIG_VFO_SUB = 8388608
        mock_hamlib.RIG_VFO_TX = 16777216
        mock_hamlib.RIG_FUNC_SATMODE = 1
        mock_hamlib.RIG_FUNC_TONE = 2
        for name in (
            "open",
            "close",
            "set_func",
            "set_freq",
            "set_mode",
            "set_ctcss_tone",
            "set_vfo",
        ):
            getattr(mock_rig_inst, name).return_value = None
        # get_mode() is a real (mode, width) getter, unlike the setters above
        # (see class docstring) — used by the DIAG mode read-back added for
        # GitHub Issue #16.  The exact value doesn't matter to these tests
        # (only that it unpacks like the real Python binding does).
        mock_rig_inst.get_mode.return_value = (mock_hamlib.RIG_MODE_USB, 0)
        mock_rig_inst.error_status = error_status
        return mock_hamlib

    @staticmethod
    def _mock_serial_module() -> MagicMock:
        """Build a fake `serial` module for _send_sub_mode_civ_pyserial()
        (GitHub Issue #16 — the Sub DATA-mode flag is now written via raw
        CI-V over pyserial instead of Hamlib's set_mode(), since Hamlib's
        own legacy data-mode command does not stick on Sub for this rig
        family). Needed so these tests don't depend on pyserial actually
        being importable / a real serial port being present -- see this
        class's docstring for why every Hamlib call is mocked the same way.

        Replies just need to be shaped plausibly enough for
        _send_sub_mode_civ_pyserial()'s own parsing (reply[4] etc.) to not
        choke; the exact mode/filter values read back don't matter to
        these tests (they only check _check_rig_ok()'s Hamlib-side
        error-status handling, which this pyserial step is not part of).
        """

        class _FakeSerial:
            def __init__(self, *args: object, **kwargs: object) -> None:
                self._last_write = b""

            def write(self, data: bytes) -> None:
                self._last_write = bytes(data)

            def flush(self) -> None:
                pass

            def read_until(self, _terminator: bytes = b"\xfd") -> bytes:
                w = self._last_write
                if len(w) >= 5 and w[4] == 0x04:
                    return bytes([0xFE, 0xFE, 0xE0, 0xA2, 0x04, 0x00, 0x01, 0xFD])
                if len(w) == 7 and w[4] == 0x1A and w[5] == 0x06:
                    return bytes([0xFE, 0xFE, 0xE0, 0xA2, 0x1A, 0x06, 0x01, 0xFD])
                return bytes([0xFE, 0xFE, 0xE0, 0xA2, 0xFB, 0xFD])

            def close(self) -> None:
                pass

        mock_serial = MagicMock()
        mock_serial.Serial.side_effect = _FakeSerial
        return mock_serial

    def test_happy_path_returns_true_and_clears_last_error(self) -> None:
        """error_status == 0 (RIG_OK) throughout -> success, despite every
        Hamlib call itself returning None."""
        ctrl = self._make_ctrl()
        mock_rig_inst = MagicMock()
        mock_hamlib = self._mock_hamlib(mock_rig_inst, error_status=0)
        with (
            patch("rig.controller.HAMLIB_AVAILABLE", True),
            patch.dict(
                "sys.modules", {"Hamlib": mock_hamlib, "serial": self._mock_serial_module()}
            ),
            patch("rig.controller.time.sleep"),
        ):
            ok = ctrl._apply_mode_and_ctcss_hamlib("USB", "LSB", 0.0)
        assert ok is True
        assert ctrl._last_hamlib_error is None

    def test_error_status_failure_is_reported_not_swallowed(self) -> None:
        """A non-zero rig.error_status (e.g. a Windows COM-port timing
        glitch, or a rejected CI-V command) must make
        _apply_mode_and_ctcss_hamlib() return False with a specific reason,
        not silently report success like before this change (real symptom
        reported by a Windows 11 IC-9100 user: Connect succeeds, but mode
        is never actually set on the rig)."""
        ctrl = self._make_ctrl()
        mock_rig_inst = MagicMock()
        mock_hamlib = self._mock_hamlib(mock_rig_inst, error_status=-5)  # RIG_ETIMEOUT
        with (
            patch("rig.controller.HAMLIB_AVAILABLE", True),
            patch.dict(
                "sys.modules", {"Hamlib": mock_hamlib, "serial": self._mock_serial_module()}
            ),
            patch("rig.controller.time.sleep"),
        ):
            ok = ctrl._apply_mode_and_ctcss_hamlib("USB", "LSB", 0.0)
        assert ok is False
        assert ctrl._last_hamlib_error is not None
        assert "-5" in ctrl._last_hamlib_error

    def test_apply_transponder_state_raises_with_specific_reason(self) -> None:
        """apply_transponder_state() must propagate the specific failure
        reason (not a generic "apply failed") so it reaches the status bar
        via main_window.py's existing RigControlError handling."""
        ctrl = self._make_ctrl()
        mock_rig_inst = MagicMock()
        mock_hamlib = self._mock_hamlib(mock_rig_inst, error_status=-9)  # RIG_ERJCTED
        with (
            patch("rig.controller.HAMLIB_AVAILABLE", True),
            patch.dict(
                "sys.modules", {"Hamlib": mock_hamlib, "serial": self._mock_serial_module()}
            ),
            patch("rig.controller.time.sleep"),
            pytest.raises(RigControlError, match="-9"),
        ):
            ctrl.apply_transponder_state("USB", "LSB", 0.0)


class TestApplyModeCtcssLive:
    """apply_mode_ctcss_live() (GitHub Issues #21/#22) must change mode/CTCSS
    on an already-connected cross-band satmode rig without touching
    connection state at all -- the CW/DATA toggle buttons rely on this to
    avoid a disconnect+reconnect cycle on every mode change mid-pass."""

    def _make_connected_ctrl(
        self, mock_rig_inst: MagicMock, *, satmode_active: bool = True
    ) -> HamlibDirectController:
        """mock_rig_inst must be the same instance _mock_hamlib() configured
        (mock_hamlib.Rig.return_value) so it starts out as the already-open
        session -- error_status must be readable on it from the very first
        _check_rig_ok() call, before _resend_mode_ctcss_via_rig() even
        reopens a session of its own."""
        ctrl = HamlibDirectController(model_id=3068, port="/dev/null", baud_rate=19200)
        ctrl._state = RigState.CONNECTED
        ctrl._satmode_active = satmode_active
        ctrl._rig = mock_rig_inst
        return ctrl

    @staticmethod
    def _mock_hamlib(mock_rig_inst: MagicMock, error_status: int = 0) -> MagicMock:
        """Same shape as TestSatmodeHamlibReturnCodeChecks._mock_hamlib():
        every Rig method returns None (real Hamlib behaviour) and
        error_status drives _check_rig_ok()."""
        mock_hamlib = MagicMock()
        mock_hamlib.Rig.return_value = mock_rig_inst
        mock_hamlib.RIG_MODE_FM = 32
        mock_hamlib.RIG_MODE_USB = 4
        mock_hamlib.RIG_MODE_LSB = 8
        mock_hamlib.RIG_MODE_CW = 2
        mock_hamlib.RIG_MODE_CWR = 128
        mock_hamlib.RIG_VFO_MAIN = 4194304
        mock_hamlib.RIG_VFO_SUB = 8388608
        mock_hamlib.RIG_FUNC_TONE = 2
        mock_hamlib.RIG_FUNC_SATMODE = 1
        for name in (
            "open",
            "close",
            "set_freq",
            "set_mode",
            "set_ctcss_tone",
            "set_vfo",
            "set_func",
        ):
            getattr(mock_rig_inst, name).return_value = None
        mock_rig_inst.error_status = error_status
        return mock_hamlib

    @staticmethod
    def _mock_serial_module() -> MagicMock:
        """Same fake as TestSatmodeHamlibReturnCodeChecks._mock_serial_module()
        for _send_sub_mode_civ_pyserial()'s CI-V exchange."""

        class _FakeSerial:
            def __init__(self, *args: object, **kwargs: object) -> None:
                self._last_write = b""

            def write(self, data: bytes) -> None:
                self._last_write = bytes(data)

            def flush(self) -> None:
                pass

            def read_until(self, _terminator: bytes = b"\xfd") -> bytes:
                w = self._last_write
                if len(w) >= 5 and w[4] == 0x04:
                    return bytes([0xFE, 0xFE, 0xE0, 0xA2, 0x04, 0x00, 0x01, 0xFD])
                if len(w) == 7 and w[4] == 0x1A and w[5] == 0x06:
                    return bytes([0xFE, 0xFE, 0xE0, 0xA2, 0x1A, 0x06, 0x01, 0xFD])
                return bytes([0xFE, 0xFE, 0xE0, 0xA2, 0xFB, 0xFD])

            def close(self) -> None:
                pass

        mock_serial = MagicMock()
        mock_serial.Serial.side_effect = _FakeSerial
        return mock_serial

    def test_success_updates_modes_and_stays_connected(self) -> None:
        """A CW toggle (cross-band, satmode already active) must succeed
        without ever leaving RigState.CONNECTED -- no disconnect."""
        mock_rig_inst = MagicMock()
        mock_hamlib = self._mock_hamlib(mock_rig_inst, error_status=0)
        ctrl = self._make_connected_ctrl(mock_rig_inst)
        with (
            patch.dict(
                "sys.modules", {"Hamlib": mock_hamlib, "serial": self._mock_serial_module()}
            ),
            patch("rig.controller.time.sleep"),
        ):
            ctrl.apply_mode_ctcss_live("CW", "CW", 0.0)
        assert ctrl.is_connected
        assert ctrl._current_dl_mode == "CW"
        assert ctrl._current_ul_mode == "CW"
        assert ctrl._last_hamlib_error is None

    def test_raises_when_not_connected(self) -> None:
        ctrl = HamlibDirectController(model_id=3068, port="/dev/null", baud_rate=19200)
        with pytest.raises(RigControlError, match="not connected"):
            ctrl.apply_mode_ctcss_live("CW", "CW", 0.0)

    def test_raises_when_not_cross_band(self) -> None:
        """Same-band duplex (satmode not active) is out of scope for this
        method -- the caller must fall back to the existing
        disconnect+reconnect path for that rare case."""
        ctrl = self._make_connected_ctrl(MagicMock(), satmode_active=False)
        with pytest.raises(RigControlError, match="cross-band"):
            ctrl.apply_mode_ctcss_live("CW", "CW", 0.0)

    def test_ci_v_failure_is_raised_not_swallowed(self) -> None:
        """A rejected CI-V command must surface as RigControlError to the
        caller (main_window._apply_mode_toggle_to_rig(), which shows it on
        the status bar) instead of being silently logged only, unlike the
        Stage-2-resend-on-connect caller which intentionally swallows it."""
        mock_rig_inst = MagicMock()
        mock_hamlib = self._mock_hamlib(mock_rig_inst, error_status=-5)
        ctrl = self._make_connected_ctrl(mock_rig_inst)
        # Issue #37: a failure now triggers an auto-reconnect first; the error
        # only surfaces when that reconnect fails too.
        ctrl.connect = MagicMock(return_value=False)  # type: ignore[method-assign]
        with (
            patch.dict(
                "sys.modules", {"Hamlib": mock_hamlib, "serial": self._mock_serial_module()}
            ),
            patch("rig.controller.time.sleep"),
            pytest.raises(RigControlError, match="-5"),
        ):
            ctrl.apply_mode_ctcss_live("CW", "CW", 0.0)


# ---------------------------------------------------------------------------
# HamlibNetController — socket mocked
# ---------------------------------------------------------------------------


class TestDirectFailedPttOn:
    """A failed key-up must not leave the TX-window flags set."""

    def _ctrl(self) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=1035, port="/dev/null")
        ctrl._rig = MagicMock(error_status=0)
        ctrl._hamlib = MagicMock()
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_exception_on_key_up_clears_flags(self) -> None:
        ctrl = self._ctrl()
        ctrl._rig.set_ptt.side_effect = RuntimeError("cat error")
        assert ctrl.set_ptt(True) is False
        assert ctrl._ptt_active is False
        assert ctrl._doppler_frozen is False

    def test_hamlib_error_status_on_key_up_is_a_failure(self) -> None:
        # The SWIG binding never raises: a CAT failure only sets error_status.
        ctrl = self._ctrl()
        ctrl._rig.error_status = -6
        assert ctrl.set_ptt(True) is False
        assert ctrl._ptt_active is False
        assert ctrl._doppler_frozen is False

    def test_hamlib_error_status_on_un_key_is_a_failure(self) -> None:
        ctrl = self._ctrl()
        assert ctrl.set_ptt(True) is True
        ctrl._rig.error_status = -6
        assert ctrl.set_ptt(False) is False

    def test_not_connected_key_up_clears_flags(self) -> None:
        ctrl = HamlibDirectController(model_id=1035, port="/dev/null")
        assert ctrl.set_ptt(True) is False
        assert ctrl._ptt_active is False
        assert ctrl._doppler_frozen is False

    def test_successful_key_up_sets_flags(self) -> None:
        ctrl = self._ctrl()
        assert ctrl.set_ptt(True) is True
        assert ctrl._ptt_active is True
        assert ctrl._doppler_frozen is True


class TestHamlibNetController:
    def _make_ctrl(self, ctcss_method: str = "hamlib") -> HamlibNetController:
        return HamlibNetController(host="localhost", port=4532, ctcss_method=ctcss_method)

    def test_initial_state_disconnected(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.state == RigState.DISCONNECTED

    def test_connect_fails_when_no_server(self) -> None:
        ctrl = self._make_ctrl()
        # Mock socket to avoid environment dependency
        with patch("rig.controller.socket.socket") as mock_cls:
            mock_sock = MagicMock()
            mock_sock.connect.side_effect = ConnectionRefusedError("connection refused")
            mock_cls.return_value = mock_sock
            result = ctrl.connect()
        assert result is False
        assert ctrl.state == RigState.ERROR

    def test_operations_when_disconnected_are_safe(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.set_frequency(145_800_000.0) is False
        assert ctrl.get_frequency() == -1.0
        assert ctrl.set_mode("FM") is False
        assert ctrl.get_mode() == "FM"
        # set_ctcss_tone is exercised separately below: unlike these, it
        # intentionally opens an independent socket when disconnected (see
        # test_set_ctcss_tone_disconnected_*), so it isn't a pure no-op here.
        assert ctrl.set_dcs_code(23) is False
        assert ctrl.set_vfo("VFOA") is False
        assert ctrl.get_rig_info() is None

    def test_set_ctcss_tone_disconnected_uses_independent_socket(self) -> None:
        """set_ctcss_tone() opens its own socket when not yet connected (e.g.
        transponder selected before Connect is pressed), instead of silently
        no-op'ing like it used to when it only used self._cmd(). It also
        selects VFOB first (confirmed live: the IC-705 stores CTCSS tone
        independently per VFO, so writing without switching lands it on
        whatever VFO send_mode_only() left selected — VFOA/downlink), and
        enables the encoder via "U TONE 1" — confirmed live that "C" only
        sets the tone frequency and does NOT enable the encoder on its own."""
        ctrl = self._make_ctrl()
        assert ctrl._sock is None
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            result = ctrl.set_ctcss_tone(74.4)
        assert result is True
        data = b"".join(sent)
        assert b"C 744\n" in data
        assert b"U TONE 1\n" in data
        idx_vfob = data.index(b"V VFOB\n")
        idx_c = data.index(b"C 744\n")
        idx_tone = data.index(b"U TONE 1\n")
        idx_vfoa = data.index(b"V VFOA\n")
        assert idx_vfob < idx_c < idx_tone < idx_vfoa

    def test_set_ctcss_tone_disconnected_zero_skips_c_disables_tone(self) -> None:
        """tone_hz <= 0 skips "C" (rigctld rejects tone 0 with RPRT -9,
        confirmed live) and only disables the encoder via "U TONE 0"."""
        ctrl = self._make_ctrl()
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            result = ctrl.set_ctcss_tone(0.0)
        assert result is True
        data = b"".join(sent)
        assert b"C " not in data
        assert b"U TONE 0\n" in data

    def test_set_ctcss_tone_disconnected_connect_failure_returns_false(self) -> None:
        ctrl = self._make_ctrl()
        with patch("rig.controller.socket.socket") as mock_cls:
            mock_sock = MagicMock()
            mock_sock.connect.side_effect = ConnectionRefusedError("connection refused")
            mock_cls.return_value = mock_sock
            result = ctrl.set_ctcss_tone(74.4)
        assert result is False

    def test_disconnect_when_disconnected_is_safe(self) -> None:
        ctrl = self._make_ctrl()
        ctrl.disconnect()

    def _make_connected_ctrl(self, ctcss_method: str = "hamlib") -> HamlibNetController:
        """Returns a connected controller with a mock socket injected."""
        ctrl = self._make_ctrl(ctcss_method=ctcss_method)
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        ctrl._sock = mock_sock
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_set_ctcss_tone_sends_c_command(self) -> None:
        """set_ctcss_tone() sends rigctld's dedicated "C" command, not "L CTCSS_TONE".

        "L CTCSS_TONE {value}" is rejected by rigctld with RPRT -11
        (ENAVAIL) since CTCSS_TONE is not a LEVEL — confirmed live against
        an IC-705, where this previously silently failed to change the tone.
        Also selects VFOB first and restores VFOA after (see the
        disconnected-path test above for why).
        """
        ctrl = self._make_connected_ctrl()
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        result = ctrl.set_ctcss_tone(74.4)
        assert result is True
        sent = b"".join(calls)
        assert b"C 744\n" in sent
        assert b"U TONE 1\n" in sent
        assert b"L CTCSS_TONE" not in sent
        idx_vfob = sent.index(b"V VFOB\n")
        idx_c = sent.index(b"C 744\n")
        idx_tone = sent.index(b"U TONE 1\n")
        idx_vfoa = sent.index(b"V VFOA\n")
        assert idx_vfob < idx_c < idx_tone < idx_vfoa

    def test_set_frequency_sends_command(self) -> None:
        ctrl = self._make_connected_ctrl()
        result = ctrl.set_frequency(145_800_000.0)
        assert result is True
        ctrl._sock.sendall.assert_called()  # type: ignore[union-attr]

    def test_get_frequency_parses_response(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.return_value = b"145800000\nRPRT 0\n"  # type: ignore[union-attr]
        freq = ctrl.get_frequency()
        assert freq == 145_800_000.0

    def test_get_frequency_returns_minus1_on_bad_response(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.return_value = b"RPRT -1\n"  # type: ignore[union-attr]
        freq = ctrl.get_frequency()
        assert freq == -1.0

    def test_set_mode_sends_command(self) -> None:
        ctrl = self._make_connected_ctrl()
        result = ctrl.set_mode("FM", 15000)
        assert result is True
        ctrl._sock.sendall.assert_called()  # type: ignore[union-attr]

    def test_get_mode_parses_fm(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.return_value = b"FM\nRPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.get_mode() == "FM"

    def test_get_mode_parses_usb_as_ssb(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.return_value = b"USB\nRPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.get_mode() == "SSB"

    def test_get_rig_info_returns_host_port(self) -> None:
        """get_rig_info returns host:port as model_name (no socket I/O)."""
        ctrl = self._make_connected_ctrl()
        ctrl._sock.reset_mock()  # type: ignore[union-attr]
        info = ctrl.get_rig_info()
        assert info is not None
        assert "localhost" in info.port
        assert info.model_name == "localhost:4532"
        ctrl._sock.sendall.assert_not_called()  # type: ignore[union-attr]

    def test_disconnect_closes_socket(self) -> None:
        ctrl = self._make_connected_ctrl()
        sock = ctrl._sock
        ctrl.disconnect()
        sock.close.assert_called()  # type: ignore[union-attr]
        assert ctrl.state == RigState.DISCONNECTED

    # -- VFO control --

    def test_is_connected_false_when_sock_none(self) -> None:
        """is_connected is False when _sock is None, even if state is CONNECTED."""
        ctrl = self._make_ctrl()
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        assert ctrl._sock is None
        assert ctrl.is_connected is False

    def test_normalize_vfo_known_names(self) -> None:
        """_normalize_vfo returns known VFO strings unchanged."""
        assert HamlibNetController._normalize_vfo("VFOA") == "VFOA"
        assert HamlibNetController._normalize_vfo("VFOB") == "VFOB"
        assert HamlibNetController._normalize_vfo("Main") == "Main"
        assert HamlibNetController._normalize_vfo("Sub") == "Sub"

    def test_vfo_mode_false_sends_v_then_f(self) -> None:
        """When vfo_mode=False, sends V {vfo}\\nF {freq} in that order."""
        ctrl = self._make_connected_ctrl()
        ctrl._vfo_mode = False
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl.set_frequency(144_800_000.0, "VFOA")
        sent = b"".join(calls)
        assert b"V VFOA\n" in sent
        assert b"F 144800000\n" in sent
        assert sent.index(b"V VFOA\n") < sent.index(b"F 144800000\n")

    def test_vfo_mode_true_sends_set_freq(self) -> None:
        """When vfo_mode=True, sends \\\\set_freq {vfo} {freq}."""
        ctrl = self._make_connected_ctrl()
        ctrl._vfo_mode = True
        ctrl.set_frequency(144_800_000.0, "VFOA")
        ctrl._sock.sendall.assert_called_with(b"\\set_freq VFOA 144800000\n")  # type: ignore[union-attr]

    def test_set_frequency_raises_rig_control_error_on_failure(self) -> None:
        """Raises RigControlError when RPRT != 0 is returned while connected."""
        ctrl = self._make_connected_ctrl()
        ctrl._vfo_mode = True
        ctrl._sock.recv.return_value = b"RPRT -1\n"  # type: ignore[union-attr]
        with pytest.raises(RigControlError):
            ctrl.set_frequency(144_800_000.0, "VFOA")

    def test_detect_vfo_mode_true(self) -> None:
        """_detect_vfo_mode() returns True when rigctld responds with "1\\nRPRT 0"."""
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.return_value = b"1\nRPRT 0\n"  # type: ignore[union-attr]
        assert ctrl._detect_vfo_mode() is True

    def test_detect_vfo_mode_false(self) -> None:
        """_detect_vfo_mode() returns False when rigctld responds with "0\\nRPRT 0"."""
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.return_value = b"0\nRPRT 0\n"  # type: ignore[union-attr]
        assert ctrl._detect_vfo_mode() is False

    def test_detect_vfo_mode_unsupported(self) -> None:
        """_detect_vfo_mode() returns False when rigctld responds with RPRT -1 (unsupported)."""
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.return_value = b"RPRT -1\n"  # type: ignore[union-attr]
        assert ctrl._detect_vfo_mode() is False

    def test_detect_vfo_mode_timeout_keeps_connection(self) -> None:
        """Returns False on timeout without disrupting the connection."""
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.side_effect = TimeoutError("timed out")  # type: ignore[union-attr]
        result = ctrl._detect_vfo_mode()
        assert result is False
        # socket is not closed
        assert ctrl._sock is not None
        # connection state remains CONNECTED
        assert ctrl.state == RigState.CONNECTED

    def test_set_frequency_disconnected_returns_false(self) -> None:
        """set_frequency returns False when disconnected (no exception)."""
        ctrl = self._make_ctrl()
        assert ctrl.set_frequency(144_800_000.0, "VFOA") is False

    def test_set_frequency_vfob(self) -> None:
        """Sends V VFOB and F commands when VFOB is specified."""
        ctrl = self._make_connected_ctrl()
        ctrl._vfo_mode = False
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl.set_frequency(145_900_000.0, "VFOB")
        sent = b"".join(calls)
        assert b"V VFOB\n" in sent
        assert b"F 145900000\n" in sent

    # -- set_vfo_frequencies --

    def test_set_vfo_frequencies_disconnected_returns_false(self) -> None:
        """Returns False when disconnected (no exception)."""
        ctrl = self._make_ctrl()
        assert ctrl.set_vfo_frequencies(145_000_000.0, 144_000_000.0) is False

    def test_set_vfo_frequencies_first_cycle_sends_F_I_only(self) -> None:
        """On first call (_last=None), sends only F/I and never sends f/i.
        No readback, no leading dial check — sequence: F → I
        """
        ctrl = self._make_connected_ctrl()
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl.set_vfo_frequencies(145_000_000.0, 144_000_000.0)
        sent = b"".join(calls)
        assert b"F 145000000\n" in sent
        assert b"I 144000000\n" in sent
        assert b"f\n" not in sent
        assert b"i\n" not in sent
        assert b"\\set_freq" not in sent
        assert b"\\set_split_freq" not in sent
        assert b"\\set_split_vfo" not in sent

    def test_set_vfo_frequencies_dl_only_no_tx(self) -> None:
        """When ul_hz=None, sends only the RX cycle (F only) and skips the TX cycle.
        On first call (_last=None), no readback or leading check — sends F only.
        """
        ctrl = self._make_connected_ctrl()
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl.set_vfo_frequencies(145_000_000.0, None)
        sent = b"".join(calls)
        assert b"F 145000000\n" in sent
        assert b"f\n" not in sent
        assert b"I " not in sent
        assert b"i\n" not in sent

    def test_set_vfo_frequencies_raises_on_rprt_error(self) -> None:
        """Raises RigControlError when RPRT != 0."""
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.return_value = b"RPRT -1\n"  # type: ignore[union-attr]
        with pytest.raises(RigControlError):
            ctrl.set_vfo_frequencies(145_000_000.0, 144_000_000.0)

    def test_set_vfo_frequencies_first_cycle_no_f_i(self) -> None:
        """On first call (_last=None), never sends f/i (no leading check, no readback).
        Avoids CAT delay immediately after S 1 Main. First-cycle sequence: F → I only.
        """
        ctrl = self._make_connected_ctrl()
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl.set_vfo_frequencies(145_000_000.0, 144_000_000.0)
        sent = b"".join(calls)
        assert b"F 145000000\n" in sent
        assert b"I 144000000\n" in sent
        assert b"f\n" not in sent
        assert b"i\n" not in sent

    def test_set_vfo_frequencies_sends_nothing_when_freq_unchanged(self) -> None:
        """Sends nothing (no F, I, f, or i) when frequency is unchanged (diff < 1 Hz)."""
        ctrl = self._make_connected_ctrl()
        ctrl._last_dl_hz = 145_000_000.0
        ctrl._last_ul_hz = 144_000_000.0
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        result = ctrl.set_vfo_frequencies(145_000_000.0, 144_000_000.0)
        assert calls == []  # nothing sent
        assert result is True

    def test_set_vfo_frequencies_sends_F_when_freq_changes_by_1hz(self) -> None:
        """Sends F when frequency changes by 1 Hz or more (boundary test)."""
        ctrl = self._make_connected_ctrl()
        ctrl._last_dl_hz = 145_000_000.0
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl.set_vfo_frequencies(145_000_001.0, None)
        sent = b"".join(calls)
        assert b"F 145000001\n" in sent

    def test_set_vfo_frequencies_skips_F_when_change_less_than_1hz(self) -> None:
        """Does not send F when change is 0.9 Hz (boundary test)."""
        ctrl = self._make_connected_ctrl()
        ctrl._last_dl_hz = 145_000_000.9
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl.set_vfo_frequencies(145_000_000.0, None)  # diff = 0.9 Hz < 1.0
        sent = b"".join(calls)
        assert b"F " not in sent

    def test_disconnect_resets_last_frequencies(self) -> None:
        """disconnect() resets _last_dl_hz and _last_ul_hz to None."""
        ctrl = self._make_connected_ctrl()
        ctrl._last_dl_hz = 145_000_000.0
        ctrl._last_ul_hz = 144_000_000.0
        ctrl.disconnect()
        assert ctrl._last_dl_hz is None
        assert ctrl._last_ul_hz is None

    def test_set_vfo_frequencies_sends_F_when_last_is_none(self) -> None:
        """_last_dl_hz=None（connect直後）は値に関わらず必ず F/I を送る。"""
        ctrl = self._make_connected_ctrl()
        assert ctrl._last_dl_hz is None
        assert ctrl._last_ul_hz is None
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl.set_vfo_frequencies(435_000_000.0, 145_000_000.0)
        sent = b"".join(calls)
        assert b"F 435000000\n" in sent
        assert b"I 145000000\n" in sent

    def test_connect_resets_last_frequencies(self) -> None:
        """connect() 後は _last_dl_hz と _last_ul_hz が必ず None にリセットされる。"""
        ctrl = self._make_ctrl()
        with patch("rig.controller.socket.socket") as mock_cls:
            mock_sock = MagicMock()
            mock_sock.recv.return_value = b"RPRT 0\n"
            mock_cls.return_value = mock_sock
            ctrl.connect()
        assert ctrl._last_dl_hz is None
        assert ctrl._last_ul_hz is None

    def test_set_vfo_frequencies_second_cycle_sends_F_only_on_change(self) -> None:
        """2 サイクル目以降は f/i を送らず、変化があるときのみ F を送る。"""
        ctrl = self._make_connected_ctrl()
        ctrl._last_dl_hz = 145_000_000.0  # 2サイクル目を再現
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl.set_vfo_frequencies(145_001_000.0, None)
        sent = b"".join(calls)
        assert b"f\n" not in sent  # f/i は一切送らない
        assert b"F 145001000\n" in sent

    def test_set_vfo_frequencies_skips_tx_when_disconnected_between_rx_and_tx(self) -> None:
        """RX サイクル後に切断した場合 TX サイクルをスキップして True を返す。

        シナリオ: 同一周波数（F 送信なし） → RX/TX 間のガードが切断を検出
        """
        from unittest.mock import PropertyMock

        ctrl = self._make_connected_ctrl()
        ctrl._last_dl_hz = 145_000_000.0  # 変化なし → F 送信なし
        ctrl._last_ul_hz = None
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]

        # is_connected: 初回 True（入り口通過）→ ガード False（TX スキップ）
        with patch.object(
            HamlibNetController, "is_connected", new_callable=PropertyMock
        ) as mock_prop:
            mock_prop.side_effect = [True, False]
            result = ctrl.set_vfo_frequencies(145_000_000.0, 144_000_000.0)

        assert result is True
        assert b"F " not in b"".join(calls)
        assert b"I " not in b"".join(calls)

    def test_connect_sends_split_vfob_for_generic_rig(self) -> None:
        """connect() sends S 1 VFOB (split ON) for generic rigs like IC-705."""
        ctrl = self._make_ctrl()  # default ctcss_method="hamlib"
        with patch("rig.controller.socket.socket") as mock_cls:
            mock_sock = MagicMock()
            mock_sock.recv.return_value = b"RPRT 0\n"
            mock_cls.return_value = mock_sock
            result = ctrl.connect()
        assert result is True
        sent = b"".join(call.args[0] for call in mock_sock.sendall.call_args_list)
        assert b"S 1 VFOB\n" in sent

    def test_connect_sends_split_main_for_ftx1(self) -> None:
        """connect() still sends S 1 Main (split ON) for FTX-1F."""
        ctrl = self._make_ctrl(ctcss_method="ftx1")
        with patch("rig.controller.socket.socket") as mock_cls:
            mock_sock = MagicMock()
            mock_sock.recv.return_value = b"RPRT 0\n"
            mock_cls.return_value = mock_sock
            result = ctrl.connect()
        assert result is True
        sent = b"".join(call.args[0] for call in mock_sock.sendall.call_args_list)
        assert b"S 1 Main\n" in sent

    def test_init_vfo_timeout_disconnects(self) -> None:
        """S 1 Main がタイムアウトすると _cmd() がソケットを閉じて DISCONNECTED になる。

        raw socket 直接アクセスではなく _cmd() 経由にしたことで、
        タイムアウト後の応答データがバッファに残留してコマンド応答がずれる
        バッファ汚染を起こさなくなった。
        """
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.side_effect = TimeoutError("timed out")  # type: ignore[union-attr]
        ctrl._init_vfo()  # should not raise
        assert ctrl._sock is None
        assert ctrl.state == RigState.DISCONNECTED

    def test_connect_returns_false_when_S1Main_fails(self) -> None:
        """S 1 Main がタイムアウトした場合 connect() は False を返し ERROR 状態になる。

        以前は _init_vfo() 失敗を無視して True を返していたため、
        接続ボタンが「接続済み」のまま固まる問題があった。
        """
        ctrl = self._make_ctrl()
        with patch("rig.controller.socket.socket") as mock_cls:
            mock_sock = MagicMock()
            # TCP 接続自体は成功、S 1 Main の recv でタイムアウト
            mock_sock.connect.return_value = None
            mock_sock.recv.side_effect = TimeoutError("timed out")
            mock_cls.return_value = mock_sock
            result = ctrl.connect()
        assert result is False
        assert ctrl.state == RigState.ERROR
        assert ctrl._sock is None

    # -- _init_vfo: split ON --

    def test_init_vfo_generic_sends_s1vfob(self) -> None:
        """_init_vfo() sends S 1 VFOB for generic (non-Yaesu) rigs like IC-705.

        IC-705 has no true Main/Sub VFO concept; "S 1 Main" gets misparsed
        by its Hamlib backend and inverts which VFO becomes RX/TX (confirmed
        live). Plain VFOA/VFOB split works correctly instead.
        """
        ctrl = self._make_connected_ctrl()  # default ctcss_method="hamlib"
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl._init_vfo()
        sent = b"".join(calls)
        assert b"S 1 VFOB\n" in sent
        assert b"S 1 Main\n" not in sent

    def test_init_vfo_ftx1_sends_s1main(self) -> None:
        """_init_vfo() still sends S 1 Main for FTX-1F (ctcss_method='ftx1')."""
        ctrl = self._make_connected_ctrl(ctcss_method="ftx1")
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl._init_vfo()
        sent = b"".join(calls)
        assert b"S 1 Main\n" in sent

    def test_init_vfo_yaesu_cat_resets_uplink(self) -> None:
        r"""_init_vfo() sends "\uplink 0" after split init for ftx1/ft991.

        rigctld shares one RIG object across all TCP clients, so a past
        client on the same port (e.g. GPredict, which rig_set_uplink()'s own
        doc comment says this API exists for) may have left rs->uplink set
        to 1 or 2. Hamlib's rig_get_freq() then returns a frozen cached
        value for the ignored VFO indefinitely (not on any timeout) until
        reset -- this caused the Lock dial-feedback feature's live_dl read
        to freeze for arbitrary durations (confirmed 2026-07-20). Reset
        unconditionally on every connect.
        """
        ctrl = self._make_connected_ctrl(ctcss_method="ftx1")
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl._init_vfo()
        sent = b"".join(calls)
        assert b"\\uplink 0\n" in sent

    def test_init_vfo_generic_does_not_reset_uplink(self) -> None:
        r"""Generic (non-Yaesu-CAT) rigs don't get the "\uplink 0" reset.

        Only ftx1/ft991 NET mode ever calls get_frequency()/
        get_split_frequency() via the Lock feature, so the reset is scoped
        to that same condition rather than sent unconditionally.
        """
        ctrl = self._make_connected_ctrl()  # default ctcss_method="hamlib"
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl._init_vfo()
        sent = b"".join(calls)
        assert b"\\uplink 0\n" not in sent

    # -- _send_split_init_independent: same generic-vs-Yaesu split as _init_vfo --

    def test_send_split_init_independent_generic_sends_s1vfob(self) -> None:
        """Generic rigs (e.g. IC-705) also get a trailing V VFOA to force the
        display to refresh — confirmed live that the write lands correctly
        internally but the screen doesn't update without reselecting VFOA."""
        ctrl = self._make_ctrl()  # default ctcss_method="hamlib"
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl._send_split_init_independent()
        data = b"".join(sent)
        assert b"S 1 VFOB\n" in data
        assert b"S 1 Main\n" not in data
        assert b"V VFOA\n" in data

    def test_send_split_init_independent_ftx1_sends_s1main(self) -> None:
        """FTX-1F must not get the generic-rig V VFOA display-refresh call —
        it's unnecessary and unvalidated for the Yaesu Main/Sub convention."""
        ctrl = self._make_ctrl(ctcss_method="ftx1")
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl._send_split_init_independent()
        data = b"".join(sent)
        assert b"S 1 Main\n" in data
        assert b"V VFOA\n" not in data

    # -- _send_freq_preset_independent: same generic-vs-Yaesu V VFOA scoping --

    def test_send_freq_preset_independent_generic_sends_v_vfoa(self) -> None:
        ctrl = self._make_ctrl()  # default ctcss_method="hamlib"
        ctrl._transponder_dl_hz = 145_920_000.0
        ctrl._transponder_ul_hz = 435_830_000.0
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl._send_freq_preset_independent()
        data = b"".join(sent)
        assert b"F 145920000\n" in data
        assert b"I 435830000\n" in data
        assert b"V VFOA\n" in data
        assert data.index(b"I 435830000\n") < data.index(b"V VFOA\n")

    def test_send_freq_preset_independent_ftx1_no_v_vfoa(self) -> None:
        ctrl = self._make_ctrl(ctcss_method="ftx1")
        ctrl._transponder_dl_hz = 145_920_000.0
        ctrl._transponder_ul_hz = 435_830_000.0
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl._send_freq_preset_independent()
        data = b"".join(sent)
        assert b"F 145920000\n" in data
        assert b"I 435830000\n" in data
        assert b"V VFOA\n" not in data

    # -- _cmd_raw: query commands (lowercase) must not wait for RPRT --
    #
    # Confirmed live (2026-07-15, FTX-1F): a successful query response (e.g.
    # "f" -> "435612000\n") never includes an RPRT line -- RPRT only appears
    # on the query's *error* path. The old unconditional "wait for RPRT"
    # loop therefore blocked every query until the socket timeout, which
    # was misdiagnosed for years as "get_freq doesn't work on this rig".

    def test_get_frequency_query_response_without_rprt_returns_immediately(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.return_value = b"435612000\n"  # type: ignore[union-attr]
        freq = ctrl.get_frequency()
        assert freq == 435_612_000.0
        # A single recv() call was enough -- the loop did not keep polling
        # waiting for an RPRT line that was never coming.
        ctrl._sock.recv.assert_called_once()  # type: ignore[union-attr]

    def test_get_split_frequency_query_response_without_rprt(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.return_value = b"145993000\n"  # type: ignore[union-attr]
        freq = ctrl.get_split_frequency()
        assert freq == 145_993_000.0
        ctrl._sock.sendall.assert_called_with(b"i\n")  # type: ignore[union-attr]

    def test_cmd_raw_set_command_still_waits_for_rprt_across_fragments(self) -> None:
        """Set commands (uppercase) are unaffected by the query fix -- they
        still read until RPRT appears, even if the response arrives split
        across multiple recv() calls."""
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.side_effect = [b"RP", b"RT 0\n"]  # type: ignore[union-attr]
        with ctrl._cmd_lock:
            resp = ctrl._cmd_raw("F 145800000")
        assert resp == "RPRT 0"
        assert ctrl._sock.recv.call_count == 2  # type: ignore[union-attr]

    # -- PTT off must not depend on the shared command socket --
    #
    # ft4_decode.log 2026-09-21 / 09-28: rigctld stopped answering a mid-TX
    # Doppler "F", the 10 s timeout closed the shared socket, and the queued
    # "T 0" then found _sock None and sent nothing -- the rig stayed keyed.

    @staticmethod
    def _fake_ptt_socket(replies: list[bytes]) -> tuple[MagicMock, list[bytes]]:
        sent: list[bytes] = []
        sock = MagicMock(spec=socket.socket)
        sock.sendall.side_effect = lambda data: sent.append(data)
        sock.recv.side_effect = replies
        return sock, sent

    def test_ptt_off_sent_on_fresh_socket_even_after_shared_socket_dropped(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl.set_ptt(True, freeze_doppler=False)
        ctrl._sock = None  # what a timed-out _cmd_raw leaves behind
        with ctrl._lock:
            ctrl._state = RigState.DISCONNECTED
        sock, sent = self._fake_ptt_socket([b"RPRT 0\n"])
        with patch("rig.controller.socket.socket", return_value=sock):
            assert ctrl.set_ptt(False) is True
        assert sent == [b"T 0\n"]

    def test_ptt_off_does_not_wait_for_cmd_lock(self) -> None:
        ctrl = self._make_connected_ctrl()
        sock, sent = self._fake_ptt_socket([b"RPRT 0\n"])
        with ctrl._cmd_lock, patch("rig.controller.socket.socket", return_value=sock):
            # _cmd_lock is held, as by a Doppler "F" stuck waiting on rigctld.
            assert ctrl.set_ptt(False) is True
        assert sent == [b"T 0\n"]

    def test_ptt_off_reuses_the_shared_connection_when_it_is_free(self) -> None:
        """2026-09-29: FT4 un-keys roughly every 15s; unconditionally opening a
        new connection for every one of those, on top of the Doppler thread's
        own ~1/s traffic, turned out to add enough load to an already-fragile
        rigctld/FT-991A link to make disconnects *more* frequent (RS-44 pass,
        09-29: identical churn seen with CAT and DTR PTT alike, so not a PTT
        line-current-vs-CAT issue, and ground WSJT-X sessions on the same
        rigctld setup were unaffected -- pointing at FBSAT59's own connection
        pattern). Reusing the shared connection when nothing else is using it
        removes that added churn in the common case."""
        ctrl = self._make_connected_ctrl()  # ctrl._sock.recv() -> b"RPRT 0\n"
        with patch("rig.controller.socket.socket") as mock_cls:
            assert ctrl.set_ptt(False) is True
        mock_cls.assert_not_called()
        assert ctrl._sock.sendall.call_args.args[0] == b"T 0\n"  # type: ignore[union-attr]

    def test_ptt_off_falls_back_when_the_shared_connection_is_stuck(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.side_effect = OSError("stuck")  # type: ignore[union-attr]
        sock, sent = self._fake_ptt_socket([b"RPRT 0\n"])
        with patch("rig.controller.socket.socket", return_value=sock):
            assert ctrl.set_ptt(False) is True
        assert sent == [b"T 0\n"]

    def test_ptt_off_retries_until_rigctld_answers(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.side_effect = OSError("stuck")  # type: ignore[union-attr]  # shared connection unusable
        bad, _ = self._fake_ptt_socket([b"RPRT -1\n"])
        good, sent = self._fake_ptt_socket([b"RPRT 0\n"])
        with (
            patch("rig.controller.socket.socket", side_effect=[bad, good]),
            patch("rig.controller.time.sleep"),
        ):
            assert ctrl.set_ptt(False) is True
        assert sent == [b"T 0\n"]

    def test_ptt_off_reports_failure_after_all_attempts(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl._sock.recv.side_effect = OSError("stuck")  # type: ignore[union-attr]  # shared connection unusable
        with (
            patch("rig.controller.socket.socket", side_effect=ConnectionRefusedError("down")),
            patch("rig.controller.time.sleep"),
        ):
            assert ctrl.set_ptt(False) is False

    def test_ptt_off_when_never_connected_or_keyed_sends_nothing(self) -> None:
        ctrl = self._make_ctrl()
        with patch("rig.controller.socket.socket") as mock_cls:
            assert ctrl.set_ptt(False) is False
        mock_cls.assert_not_called()

    def test_socket_loss_while_keyed_forces_ptt_off(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl.set_ptt(True, freeze_doppler=False)
        ctrl._sock.sendall.side_effect = TimeoutError("timed out")  # type: ignore[union-attr]
        with patch.object(ctrl, "_emergency_ptt_off_async") as emergency, ctrl._cmd_lock:
            ctrl._cmd_raw("F 435600000")
        emergency.assert_called_once()

    def test_socket_loss_while_not_keyed_does_not_touch_ptt(self) -> None:
        ctrl = self._make_connected_ctrl()
        ctrl._sock.sendall.side_effect = TimeoutError("timed out")  # type: ignore[union-attr]
        with patch.object(ctrl, "_emergency_ptt_off_async") as emergency, ctrl._cmd_lock:
            ctrl._cmd_raw("F 435600000")
        emergency.assert_not_called()

    # -- FT-991 ignores frequency writes while transmitting: skip them --

    def test_ft991_skips_doppler_writes_while_tracking_through_tx(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl.set_ptt(True, freeze_doppler=False)
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]  # drop the "T 1"
        assert ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0) is True
        ctrl._sock.sendall.assert_not_called()  # type: ignore[union-attr]
        assert ctrl._last_dl_hz is None
        assert ctrl._last_ul_hz is None

    def test_ft991_resumes_doppler_writes_after_ptt_off(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        sock, _ = self._fake_ptt_socket([b"RPRT 0\n"])
        ctrl.set_ptt(True, freeze_doppler=False)
        with patch("rig.controller.socket.socket", return_value=sock):
            ctrl.set_ptt(False)
        ctrl._ptt_off_at -= 10.0  # the post-TX settle time has passed
        with patch.object(ctrl, "_cat_answers", return_value=True):  # rig answers again
            ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)
        sent = b"".join(c.args[0] for c in ctrl._sock.sendall.call_args_list)  # type: ignore[union-attr]
        assert b"F 435600000\n" in sent
        assert b"I 145900000\n" in sent

    def test_ft991_holds_writes_right_after_ptt_off(self) -> None:
        """The first F sent 0.13 s after PTT off hung rigctld for 10 s
        (2026-10-05 pass): FT-991 writes stay suspended for a settle time."""
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        sock, _ = self._fake_ptt_socket([b"RPRT 0\n"])
        ctrl.set_ptt(True, freeze_doppler=False)
        with patch("rig.controller.socket.socket", return_value=sock):
            ctrl.set_ptt(False)
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0) is True
        ctrl._sock.sendall.assert_not_called()  # type: ignore[union-attr]
        assert ctrl._last_dl_hz is None

    def test_ft991_write_waiting_on_cmd_lock_is_dropped_if_tx_starts(self) -> None:
        """A write that passed the guard and then waited behind the command
        lock (a reconnect's "S 1 Main") must not go out once TX has begun."""
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl._cmd_lock.acquire()
        results: list[bool] = []
        t = threading.Thread(
            target=lambda: results.append(ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0))
        )
        t.start()
        time.sleep(0.2)  # the write is now blocked on _cmd_lock, guard already passed
        ctrl._ptt_active = True  # TX starts meanwhile
        ctrl._doppler_frozen = False
        ctrl._cmd_lock.release()
        t.join(2.0)
        assert results == [True]
        ctrl._sock.sendall.assert_not_called()  # type: ignore[union-attr]

    def test_non_ft991_not_held_after_ptt_off(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="hamlib")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl._ptt_off_at = time.monotonic()  # PTT was just released
        ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)
        sent = b"".join(c.args[0] for c in ctrl._sock.sendall.call_args_list)  # type: ignore[union-attr]
        assert b"F 435600000\n" in sent

    def test_last_ul_hz_property_mirrors_internal_state(self) -> None:
        """RigController.last_ul_hz -- the public property FT4's TX-time
        residual Doppler correction reads -- must reflect _last_ul_hz: None
        before any write, frozen during FT-991 TX (skipped above), updated
        after PTT off."""
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.last_ul_hz is None
        ctrl.set_ptt(True, freeze_doppler=False)
        ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)  # skipped while keyed
        assert ctrl.last_ul_hz is None
        sock, _ = self._fake_ptt_socket([b"RPRT 0\n"])
        with patch("rig.controller.socket.socket", return_value=sock):
            ctrl.set_ptt(False)
        ctrl._ptt_off_at -= 10.0  # the post-TX settle time has passed
        with patch.object(ctrl, "_cat_answers", return_value=True):  # rig answers again
            ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)
        assert ctrl.last_ul_hz == 145_900_000.0

    def test_failed_ptt_on_does_not_leave_doppler_suppressed(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT -1\n"  # type: ignore[union-attr]
        assert ctrl.set_ptt(True, freeze_doppler=False) is False
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)
        sent = b"".join(c.args[0] for c in ctrl._sock.sendall.call_args_list)  # type: ignore[union-attr]
        assert b"F 435600000\n" in sent

    def test_non_ft991_keeps_tracking_through_tx(self) -> None:
        # Icom rigs accept mid-TX frequency changes (GitHub Issue #16).
        ctrl = self._make_connected_ctrl(ctcss_method="hamlib")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl.set_ptt(True, freeze_doppler=False)
        ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)
        sent = b"".join(c.args[0] for c in ctrl._sock.sendall.call_args_list)  # type: ignore[union-attr]
        assert b"F 435600000\n" in sent
        assert b"I 145900000\n" in sent

    # -- FT-991 VFO swap safety (2026-10-07: a lost closing SV mirrored the RX audio) --

    @staticmethod
    def _socket_factory(
        scripts: list[list[bytes | Exception]],
    ) -> tuple[Any, list[bytes]]:
        """socket.socket replacement: each new socket follows the next script.

        A script lists, per recv() call, the bytes to return (or an exception);
        sendall() on a script entry that is an Exception at position 'send:N'
        is not modelled -- use ``fail_send_at`` via the sent-counting wrapper.
        """
        sent: list[bytes] = []
        it = iter(scripts)

        def make(*_a: Any, **_k: Any) -> MagicMock:
            sock = MagicMock()
            script = next(it, [b"RPRT 0\n"] * 20)
            sock.recv.side_effect = script
            sock.sendall.side_effect = lambda data: sent.append(data)
            return sock

        return make, sent

    def test_ctcss_off_restores_the_swap_when_the_closing_sv_fails(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        sent: list[bytes] = []
        socks: list[MagicMock] = []

        def make(*_a: Any, **_k: Any) -> MagicMock:
            sock = MagicMock()
            sock.recv.return_value = b"RPRT 0\n"
            first = not socks

            def _send(data: bytes) -> None:
                # the first connection dies when the closing SV is written
                if first and data == b"w SV;\n" and sent.count(b"w SV;\n") == 1:
                    raise BrokenPipeError(32, "Broken pipe")
                sent.append(data)

            sock.sendall.side_effect = _send
            socks.append(sock)
            return sock

        with patch("rig.controller.socket.socket", side_effect=make):
            ctrl.send_ctcss_cat(0.0, "CN00{tone:03d};CT02;", "CT00;")
        # SV, CT00 on the first connection; the lost SV is re-sent on a new one.
        assert sent.count(b"w SV;\n") == 2
        assert len(socks) == 2

    def test_mode_verify_resends_the_modes_when_rx_sideband_is_wrong(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        done = [b"RPRT 0\n"] * 4 + [b"get_freq:\nFrequency: 435612000\nRPRT 0\n"]
        factory, sent = self._socket_factory(
            [
                done,  # send_mode_only: MD, SV, MD, SV, barrier
                [b"PKTLSB\n2400\n"],  # read-back: wrong sideband
                [b"PKTLSB\n2400\n"],  # still wrong on the re-read
                done,  # the modes sent again
                [b"PKTUSB\n2400\n"],  # read-back after the fix
            ]
        )
        with (
            patch("rig.controller.socket.socket", side_effect=factory),
            patch("rig.controller.time.sleep"),
        ):
            ctrl.send_mode_only("USB-D", "LSB-D")
        assert sent.count(b"m\n") == 3
        assert sent.count(b"w MD0C;\n") == 2
        assert sent.count(b"w SV;\n") == 4  # both sequences bracketed, no lone SV

    def test_mode_verify_reports_a_rig_that_stays_wrong(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        done = [b"RPRT 0\n"] * 4 + [b"get_freq:\nFrequency: 435612000\nRPRT 0\n"]
        wrong = [b"PKTLSB\n2400\n"]
        factory, _sent = self._socket_factory([wrong, wrong, done, wrong, wrong])
        with (
            patch("rig.controller.socket.socket", side_effect=factory),
            patch("rig.controller.time.sleep"),
        ):
            assert ctrl.verify_mode("USB-D", "LSB-D") is False

    def test_connect_waits_for_a_registered_mode_setup(self) -> None:
        ctrl = HamlibNetController(host="localhost", port=4532, ctcss_method="ft991")
        order: list[str] = []
        release = threading.Event()

        def _setup() -> None:
            release.wait(2.0)
            order.append("setup done")

        run = ctrl.wrap_mode_setup(_setup)  # registered before the worker starts

        def _socket(*_a: Any, **_k: Any) -> MagicMock:
            order.append("connect")
            sock = MagicMock()
            sock.recv.return_value = b"RPRT 0\n"
            return sock

        with patch("rig.controller.socket.socket", side_effect=_socket):
            connecting = threading.Thread(target=ctrl.connect)
            connecting.start()
            connecting.join(0.2)
            assert connecting.is_alive() and order == []
            worker = threading.Thread(target=run)
            worker.start()
            release.set()
            worker.join(2.0)
            connecting.join(2.0)
        assert order == ["setup done", "connect"]
        assert ctrl.is_connected and not ctrl.mode_setup_pending

    def test_a_failing_mode_setup_does_not_block_connect(self) -> None:
        ctrl = HamlibNetController(host="localhost", port=4532, ctcss_method="ft991")

        def _boom() -> None:
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            ctrl.wrap_mode_setup(_boom)()
        assert ctrl.wait_mode_setup(0.0)

    def test_mode_verify_ignores_a_read_that_was_too_early(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        factory, sent = self._socket_factory(
            [[b"RPRT 0\n"] * 6, [b"PKTLSB\n2400\n"], [b"PKTUSB\n2400\n"]]
        )
        with (
            patch("rig.controller.socket.socket", side_effect=factory),
            patch("rig.controller.time.sleep"),
        ):
            ctrl.send_mode_only("USB-D", "LSB-D")
        assert sent.count(b"m\n") == 2
        assert sent.count(b"w SV;\n") == 2  # no corrective swap

    def test_mode_verify_leaves_a_correct_rig_alone(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        factory, sent = self._socket_factory([[b"RPRT 0\n"] * 6, [b"PKTUSB\n2400\n"]])
        with (
            patch("rig.controller.socket.socket", side_effect=factory),
            patch("rig.controller.time.sleep"),
        ):
            ctrl.send_mode_only("USB-D", "LSB-D")
        assert sent.count(b"m\n") == 1
        assert sent.count(b"w SV;\n") == 2

    # -- slot windows (a late CAT command must never reach the rig) --

    def test_late_write_never_reaches_the_rig(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.write_ul_hz(145_990_000.0, lambda: False) is False
        ctrl._sock.sendall.assert_not_called()  # type: ignore[union-attr]
        assert ctrl.last_ul_hz is None
        assert ctrl.write_ul_hz(145_990_000.0, lambda: True) is True
        assert ctrl.last_ul_hz == 145_990_000.0

    def test_late_read_is_skipped(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.read_dial_hz(lambda: False) == (None, None)
        ctrl._sock.sendall.assert_not_called()  # type: ignore[union-attr]

    # -- uplink hold (FT4 ADC TX) --

    def test_hold_ul_keeps_dl_tracking_but_freezes_ul(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="hamlib")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)
        ctrl.set_hold_ul(True)
        ctrl.set_ptt(True, freeze_doppler=False)
        ctrl.set_vfo_frequencies(435_600_500.0, 145_900_300.0)
        sent = self._sent(ctrl)
        assert b"F 435600500\n" in sent  # the downlink still tracks
        assert b"I 145900300\n" not in sent
        assert ctrl.last_ul_hz == 145_900_000.0
        ctrl.set_hold_ul(False)
        ctrl.set_vfo_frequencies(435_600_500.0, 145_900_300.0)
        assert b"I 145900300\n" in self._sent(ctrl)

    def test_hold_ul_before_any_uplink_write_changes_nothing(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="hamlib")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl.set_hold_ul(True)
        ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)
        assert b"I 145900000\n" in self._sent(ctrl)  # nothing to freeze yet

    # -- slot-synchronous CAT (FT4 ADC RX) --

    def _sent(self, ctrl: HamlibNetController) -> bytes:
        return b"".join(c.args[0] for c in ctrl._sock.sendall.call_args_list)  # type: ignore[union-attr]

    def test_slot_sync_silences_the_per_second_writes(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl.set_slot_sync(True)
        assert ctrl.slot_sync is True
        assert ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0) is True
        ctrl._sock.sendall.assert_not_called()  # type: ignore[union-attr]
        ctrl.set_slot_sync(False)
        ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)
        assert b"F 435600000\n" in self._sent(ctrl)

    def test_ftx1_net_supports_slot_sync_and_is_never_blocked(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ftx1")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.supports_slot_sync is True
        ctrl.set_slot_sync(True)
        assert ctrl.slot_sync is True
        ctrl.set_ptt(True, freeze_doppler=False)
        assert ctrl.cat_blocked is False
        assert ctrl.write_dl_hz(435_618_000.0) is True  # no CAT-answer probe either
        assert ctrl.write_ul_hz(145_991_000.0) is True
        sent = self._sent(ctrl)
        assert b"F 435618000\n" in sent and b"I 145991000\n" in sent

    def test_generic_net_rig_supports_slot_sync_but_not_satmode_rigs(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="hamlib")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.supports_slot_sync is True  # e.g. IC-705
        ctrl.set_slot_sync(True)
        assert ctrl.write_dl_hz(435_618_000.0) is True
        assert ctrl.write_ul_hz(145_991_000.0) is True
        assert b"V VFO" not in self._sent(ctrl)  # no VFO select of our own
        # CAT is assumed to be ignored while keyed, as on the FT-991
        ctrl.set_ptt(True, freeze_doppler=False)
        assert ctrl.cat_blocked is True
        assert ctrl.write_dl_hz(435_618_000.0) is False
        ctrl._is_satmode_rig = True
        assert ctrl.supports_slot_sync is True  # an Icom SAT-mode rig, cross-band
        ctrl._is_same_band = True
        assert ctrl.supports_slot_sync is False  # same-band pairs are not covered

    # -- Icom SAT-mode rigs over rigctld (IC-9100/9700/910H/821H), cross-band --

    def _satmode_ctrl(self) -> HamlibNetController:
        ctrl = self._make_connected_ctrl(ctcss_method="hamlib")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl._is_satmode_rig = True
        ctrl.set_transponder_freqs(435_640_000.0, 145_940_000.0)  # RS-44: cross-band
        return ctrl

    def test_satmode_net_slot_writes_are_plain_f_and_i(self) -> None:
        ctrl = self._satmode_ctrl()
        assert ctrl.supports_slot_sync is True
        ctrl.set_slot_sync(True)
        assert ctrl.write_dl_hz(435_618_000.0) is True
        assert ctrl.write_ul_hz(145_991_000.0) is True
        sent = self._sent(ctrl)
        assert b"F 435618000\n" in sent and b"I 145991000\n" in sent
        assert ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0) is True  # silenced
        assert b"F 435600000" not in self._sent(ctrl)

    def test_satmode_net_waits_for_stage2_before_slot_sync(self) -> None:
        ctrl = self._satmode_ctrl()
        ctrl._pending_mode_net = True
        ctrl.set_current_modes("USB", "LSB")
        assert ctrl.supports_slot_sync is False  # Stage 2 still to come
        ctrl.set_slot_sync(True)
        assert ctrl.slot_sync is False  # per-second tracking carries on meanwhile
        with (
            patch.object(ctrl, "send_mode_only") as send_mode,
            patch.object(ctrl, "_apply_ctcss_civ_direct"),
        ):
            seen: list[bool] = []
            send_mode.side_effect = lambda *a: seen.append(ctrl.supports_slot_sync)
            ctrl._resend_stage2()
        assert seen == [False]  # not even while the resend is running
        assert ctrl.supports_slot_sync is True  # done: the FT4 tab may take over
        ctrl.set_slot_sync(True)
        assert ctrl.slot_sync is True

    def test_satmode_net_falls_back_to_per_second_tracking_on_a_same_band_pair(self) -> None:
        ctrl = self._satmode_ctrl()
        ctrl.set_slot_sync(True)
        assert ctrl.slot_sync is True
        ctrl.set_transponder_freqs(145_825_000.0, 145_825_000.0)  # ISS APRS: same-band
        assert ctrl.slot_sync is False
        ctrl.set_vfo_frequencies(145_825_000.0, 145_825_000.0)
        assert b"F 145825000\n" in self._sent(ctrl)

    def test_custom_cat_net_rig_is_not_supported(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="custom_cat")
        assert ctrl.supports_slot_sync is False

    def test_ftx1_net_has_no_ft991_mode_restore(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ftx1")
        ctrl.set_current_modes("USB-D", "LSB-D")
        assert ctrl.restore_rx_mode() is None

    def test_slot_sync_is_refused_on_other_rigs(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="custom_cat")
        ctrl.set_slot_sync(True)
        assert ctrl.slot_sync is False
        assert ctrl.supports_slot_sync is False

    def test_write_dl_and_ul_once(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.write_dl_hz(435_618_000.0) is True
        assert ctrl.write_ul_hz(145_991_000.0) is True
        sent = self._sent(ctrl)
        assert b"F 435618000\n" in sent and b"I 145991000\n" in sent
        assert ctrl.last_dl_hz == 435_618_000.0
        assert ctrl.last_ul_hz == 145_991_000.0

    def test_write_is_refused_while_keyed_and_just_after(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl.set_ptt(True, freeze_doppler=False)
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.cat_blocked is True
        assert ctrl.write_dl_hz(435_618_000.0) is False
        sock, _ = self._fake_ptt_socket([b"RPRT 0\n"])
        with patch("rig.controller.socket.socket", return_value=sock):
            ctrl.set_ptt(False)
        assert ctrl.write_dl_hz(435_618_000.0) is False  # still inside the settle time
        ctrl._ptt_off_at -= 10.0
        assert ctrl.cat_blocked is False
        # After a transmission the write first waits for the rig to answer CAT
        # (probed over a real socket, so it must not depend on a local rigctld here).
        with patch.object(ctrl, "_cat_answers", return_value=True):
            assert ctrl.write_dl_hz(435_618_000.0) is True

    def test_a_rejected_write_does_not_move_the_recorded_dial(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.return_value = b"RPRT -1\n"  # type: ignore[union-attr]
        assert ctrl.write_dl_hz(435_618_000.0) is False
        assert ctrl.last_dl_hz is None

    def test_read_dial_returns_what_the_radio_reports(self) -> None:
        ctrl = self._make_connected_ctrl(ctcss_method="ft991")
        ctrl._sock.recv.side_effect = [b"435618000\n", b"145991000\n"]  # type: ignore[union-attr]
        assert ctrl.read_dial_hz() == (435_618_000.0, 145_991_000.0)
        ctrl._sock.recv.side_effect = None  # type: ignore[union-attr]
        ctrl._sock.recv.return_value = b"RPRT 0\n"  # type: ignore[union-attr]
        ctrl.set_ptt(True, freeze_doppler=False)
        assert ctrl.read_dial_hz() == (None, None)  # not while keyed

    # -- read_dl_ul_independent: Lock dial feedback --

    def test_read_dl_ul_independent_yaesu_cat_reads_both(self) -> None:
        ctrl = self._make_ctrl(ctcss_method="ftx1")
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.side_effect = [b"RPRT 0\n", b"435612020\n", b"145993000\n"]
        sent: list[bytes] = []
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            result = ctrl.read_dl_ul_independent()
        assert result == (435_612_020.0, 145_993_000.0)
        data = b"".join(sent)
        assert data == b"S 1 Main\nf\ni\n"

    def test_read_dl_ul_independent_none_for_non_yaesu_cat(self) -> None:
        """Only verified against Yaesu-CAT NET-mode rigs (2026-07-15) --
        must not be used for satmode/generic rigs it was never tested on."""
        ctrl = self._make_ctrl(ctcss_method="icom_civ")
        with patch("rig.controller.socket.socket") as mock_cls:
            result = ctrl.read_dl_ul_independent()
        assert result is None
        mock_cls.assert_not_called()

    def test_read_dl_ul_independent_returns_none_on_connect_failure(self) -> None:
        ctrl = self._make_ctrl(ctcss_method="ft991")
        with patch("rig.controller.socket.socket") as mock_cls:
            mock_sock = MagicMock()
            mock_sock.connect.side_effect = ConnectionRefusedError("refused")
            mock_cls.return_value = mock_sock
            result = ctrl.read_dl_ul_independent()
        assert result is None

    # -- set_vfo_frequencies: F/I only, no M --

    def test_set_vfo_frequencies_sends_no_mode_command(self) -> None:
        """set_vfo_frequencies() sends no M command."""
        ctrl = self._make_connected_ctrl()
        calls: list[bytes] = []
        ctrl._sock.sendall.side_effect = lambda data: calls.append(data)  # type: ignore[union-attr]
        ctrl.set_vfo_frequencies(145_000_000.0, 144_000_000.0)
        sent = b"".join(calls)
        assert b"M " not in sent
        assert b"F 145000000\n" in sent
        assert b"I 144000000\n" in sent

    # -- send_mode_only --

    def test_send_mode_only_generic_sends_v_vfob_ul_v_vfoa_dl(self) -> None:
        """Generic rigs (e.g. IC-705): V VFOB → M {ul} 0 → V VFOA → M {dl} 0.

        "Main"/"Sub" naming is Yaesu-specific (see test_send_mode_only_ftx1_*
        below); generic rigs have no such concept and use plain VFOA/VFOB.
        """
        ctrl = self._make_ctrl()  # default ctcss_method="hamlib"
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl.send_mode_only("FM", "FM")
        data = b"".join(sent)
        assert b"V VFOB\n" in data
        assert b"M FM 0\n" in data
        assert b"V VFOA\n" in data
        assert b"V Sub\n" not in data
        assert b"V Main\n" not in data
        assert data.index(b"V VFOB\n") < data.index(b"V VFOA\n")

    def test_send_mode_only_generic_invert_usb_dl_lsb_ul(self) -> None:
        """invert=True case: ul=LSB (VFOB/TX) is sent before dl=USB (VFOA/RX)."""
        ctrl = self._make_ctrl()
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl.send_mode_only("USB", "LSB")  # dl=USB, ul=LSB (RS-44 style)
        data = b"".join(sent)
        # V VFOB must precede M LSB 0 (uplink/TX)
        assert b"V VFOB\n" in data
        assert b"M LSB 0\n" in data
        idx_vfob = data.index(b"V VFOB\n")
        idx_lsb = data.index(b"M LSB 0\n")
        assert idx_vfob < idx_lsb
        # V VFOA must precede M USB 0 (downlink/RX) and come after V VFOB
        assert b"V VFOA\n" in data
        assert b"M USB 0\n" in data
        idx_vfoa = data.index(b"V VFOA\n")
        idx_usb = data.index(b"M USB 0\n")
        assert idx_vfoa < idx_usb
        assert idx_vfob < idx_vfoa

    def test_send_mode_only_generic_ends_with_split_init(self) -> None:
        """send_mode_only re-sends S 1 VFOB at the end for generic non-satmode rigs.

        V VFOA (used to set DL mode) leaves TX on VFOA. A trailing S 1 VFOB
        restores TX=VFOB (uplink) immediately at transponder selection.
        """
        ctrl = self._make_ctrl()
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl.send_mode_only("USB", "USB")
        data = b"".join(sent)
        assert b"S 1 VFOB\n" in data

    def test_send_mode_only_ftx1_sends_v_sub_ul_v_main_dl(self) -> None:
        """FTX-1F (ctcss_method='ftx1') still sends V Sub → M {ul} 0 → V Main → M {dl} 0."""
        ctrl = self._make_ctrl(ctcss_method="ftx1")
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl.send_mode_only("FM", "FM")
        data = b"".join(sent)
        assert b"V Sub\n" in data
        assert b"M FM 0\n" in data
        assert b"V Main\n" in data
        assert data.index(b"V Sub\n") < data.index(b"V Main\n")

    def test_send_mode_only_ftx1_ends_with_split_init(self) -> None:
        """FTX-1F still re-sends S 1 Main at the end (rigctld backend quirk)."""
        ctrl = self._make_ctrl(ctcss_method="ftx1")
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl.send_mode_only("USB", "USB")
        data = b"".join(sent)
        assert b"S 1 Main\n" in data

    def test_send_mode_only_unknown_mode_falls_back_to_fm(self) -> None:
        """Unmapped modes (e.g. SSTV, SSDV, DOKA) must fall back to FM rather
        than silently sending no CAT command at all — leaving the rig parked
        in whatever mode a previously selected transponder had set is exactly
        the bug that made APRS/SSTV transponders appear stuck in CW after
        testing an FT4/CW-mode transponder beforehand."""
        ctrl = self._make_ctrl()
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl.send_mode_only("SSTV", "SSTV")
        data = b"".join(sent)
        assert b"M FM 0\n" in data

    def test_send_mode_only_ft991_unknown_mode_falls_back_to_fm(self) -> None:
        """Same fallback, but for the ctcss_method == "ft991" raw-CAT branch
        (e.g. an FTX-1F configured with ctcss_method="ft991"): a mode absent from
        the map (SSTV here) must still send MD0 4; (FM) rather than skipping the CAT
        command."""
        ctrl = HamlibNetController(host="localhost", port=4532, ctcss_method="ft991")
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl.send_mode_only("SSTV", "SSTV")
        data = b"".join(sent)
        assert b"w MD04;\n" in data

    def test_send_mode_only_ft991_afsk_is_data_fm(self) -> None:
        """1200 baud APRS digipeaters (SATNOGS AFSK) go to DATA-FM, like the 9k6 ones."""
        ctrl = HamlibNetController(host="localhost", port=4532, ctcss_method="ft991")
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl.send_mode_only("AFSK", "AFSK")
        assert b"w MD0A;\n" in b"".join(sent)

    def test_send_mode_only_ssb_maps_to_usb(self) -> None:
        """SSB は rigctld の USB として送信される。"""
        ctrl = self._make_ctrl()
        sent: list[bytes] = []
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"RPRT 0\n"
        mock_sock.sendall.side_effect = lambda data: sent.append(data)
        with patch("rig.controller.socket.socket", return_value=mock_sock):
            ctrl.send_mode_only("SSB", "SSB")
        data = b"".join(sent)
        assert b"M USB 0\n" in data

    def test_send_mode_only_silently_ignores_oserror(self) -> None:
        """OSError（接続失敗など）を無視して例外を送出しない。"""
        ctrl = self._make_ctrl()
        with patch("rig.controller.socket.socket") as mock_cls:
            mock_cls.return_value.connect.side_effect = OSError("refused")
            ctrl.send_mode_only("FM", "FM")  # must not raise

    def test_send_mode_only_uses_independent_socket(self) -> None:
        """send_mode_only は main の _sock を使わず独立したソケットを開く。"""
        ctrl = self._make_connected_ctrl()
        original_sock = ctrl._sock
        # Create the new-socket mock before entering the patch block so that
        # socket.socket is still the real class and spec= doesn't fail.
        mock_new_sock = MagicMock(spec=socket.socket)
        mock_new_sock.recv.return_value = b"RPRT 0\n"
        with patch("rig.controller.socket.socket", return_value=mock_new_sock):
            ctrl.send_mode_only("FM", "FM")
        assert ctrl._sock is original_sock  # main socket unchanged


# ---------------------------------------------------------------------------
# HamlibRotatorController
# ---------------------------------------------------------------------------


class TestSouthInitOffset:
    """Test the 180-degree AZ offset computation used in south-init rotator mode."""

    @staticmethod
    def _apply(az: float) -> float:
        return (az + 180) % 360

    def test_north_maps_to_south(self) -> None:
        assert self._apply(0.0) == pytest.approx(180.0)

    def test_south_maps_to_north(self) -> None:
        assert self._apply(180.0) == pytest.approx(0.0)

    def test_east_maps_to_west(self) -> None:
        assert self._apply(90.0) == pytest.approx(270.0)

    def test_near_zero_forward(self) -> None:
        assert self._apply(350.0) == pytest.approx(170.0)

    def test_near_zero_reverse(self) -> None:
        assert self._apply(10.0) == pytest.approx(190.0)

    def test_identity_after_double_offset(self) -> None:
        az = 137.5
        assert self._apply(self._apply(az)) == pytest.approx(az)


class TestHamlibRotatorController:
    @pytest.fixture(autouse=True)
    def _isolate_rot_record_log(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Prevent catch-up slew-speed measurements (see
        _record_measured_slew_speed()) from writing to the real
        rot-record.log during tests. Without this, every pytest run
        pollutes the user's real log file with synthetic test values.
        """
        monkeypatch.setattr("rig.controller.get_rotor_record_logger", lambda: MagicMock())

    def _make_ctrl(self) -> HamlibRotatorController:
        return HamlibRotatorController(model_id=1, port="/dev/null")

    def test_initial_state_disconnected(self) -> None:
        ctrl = self._make_ctrl()
        assert not ctrl.is_connected

    def test_connect_mock_mode(self) -> None:
        if not HAMLIB_AVAILABLE:
            ctrl = self._make_ctrl()
            assert ctrl.connect()
            assert ctrl.is_connected
            ctrl.disconnect()

    def test_operations_when_disconnected_are_safe(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.set_position(180.0, 45.0) is False
        state = ctrl.get_position()
        assert state.azimuth_deg == 0.0
        assert ctrl.stop() is False
        assert ctrl.park() is False

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_full_workflow_mock(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.connect()

        assert ctrl.set_position(180.0, 45.0)
        state = ctrl.get_position()
        assert state.azimuth_deg == 180.0
        assert state.elevation_deg == 45.0
        assert state.is_moving

        assert ctrl.stop()
        assert ctrl.park()
        ctrl.disconnect()
        assert not ctrl.is_connected

    def test_net_mode_connect_fails_without_server(self) -> None:
        ctrl = HamlibRotatorController(net_mode=True, net_host="localhost", net_port=4533)
        # ソケット接続をモックして環境依存を排除する
        with patch("rig.controller.socket.socket") as mock_cls:
            mock_sock = MagicMock()
            mock_sock.connect.side_effect = ConnectionRefusedError("connection refused")
            mock_cls.return_value = mock_sock
            result = ctrl.connect()
        assert result is False

    def _make_net_ctrl_connected(self) -> HamlibRotatorController:
        ctrl = HamlibRotatorController(net_mode=True)
        mock_sock = MagicMock(spec=socket.socket)
        mock_sock.recv.return_value = b"180.0\n45.0\nRPRT 0\n"
        ctrl._sock = mock_sock
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_net_set_position_sends_command(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        assert ctrl.set_position(270.0, 30.0)
        ctrl._sock.sendall.assert_called()  # type: ignore[union-attr]

    def test_net_get_position_parses_response(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        state = ctrl.get_position()
        assert state.azimuth_deg == 180.0
        assert state.elevation_deg == 45.0

    def test_zero_crossing_forward_reenters_catchup(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._last_az = 350.0
        ctrl._catching_up = False
        assert ctrl.set_position(1.0, 10.0)
        assert ctrl._catching_up
        assert ctrl._last_az == pytest.approx(1.0)

    def test_zero_crossing_reverse_reenters_catchup(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._last_az = 5.0
        ctrl._catching_up = False
        assert ctrl.set_position(355.0, 10.0)
        assert ctrl._catching_up
        assert ctrl._last_az == pytest.approx(355.0)

    def test_zero_crossing_with_predictor_aims_ahead(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._last_az = 350.0
        ctrl._catching_up = False
        ctrl.set_predictor(lambda lead_s: (15.0, 40.0))
        assert ctrl.set_position(1.0, 10.0)
        assert ctrl._catching_up
        assert ctrl._last_az == pytest.approx(15.0)

    def test_zero_crossing_predictor_below_horizon_holds(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._last_az = 350.0
        ctrl._catching_up = False
        ctrl.set_predictor(lambda lead_s: (15.0, -3.0))
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.set_position(1.0, 10.0) is True
        assert ctrl._catching_up is False
        assert ctrl._last_az == pytest.approx(350.0)  # unchanged, not re-jumped
        p_calls = [
            c
            for c in ctrl._sock.sendall.call_args_list  # type: ignore[union-attr]
            if c.args[0].startswith(b"P ")
        ]
        assert p_calls == []

    def test_wrap_catchup_gates_on_departure_from_origin(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        # Rotator's real position when the wrap begins.
        ctrl._sock.recv.return_value = b"0.2\n31.0\nRPRT 0\n"  # type: ignore[union-attr]
        ctrl._last_az = 1.2  # tracking near due-north just before the wrap
        ctrl._catching_up = False
        assert ctrl.set_position(359.4, 31.4)  # reverse wrap (last<90, az>270)
        assert ctrl._catching_up is True
        assert ctrl._catch_up_wrap_origin_az == pytest.approx(0.2)
        assert ctrl._last_az == pytest.approx(359.4)  # no predictor -> live position

        # Next poll: the rotor has moved only a few degrees from its origin
        # (0.2 -> 3.8), which is numerically "close" to the target (359.4)
        # via the shortest-path metric -- exactly the false-positive
        # scenario. The departure gate must prevent a premature exit.
        ctrl._sock.recv.return_value = b"3.8\n31.5\nRPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.set_position(359.3, 31.5)
        assert ctrl._catching_up is True  # must not have exited

    def test_wrap_catchup_clears_gate_after_departure(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._catching_up = True
        ctrl._catch_up_wrap_origin_az = 0.2
        ctrl._last_az = 359.4  # target
        # Rotor has now moved far enough from its origin (0.2 -> 20.0, a
        # ~19.8 degree departure, past the 10-degree margin) but is still
        # far from the target.
        ctrl._sock.recv.return_value = b"20.0\n31.5\nRPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.set_position(300.0, 31.5)
        assert ctrl._catching_up is True  # still catching up — far from target
        assert ctrl._catch_up_wrap_origin_az is None  # gate cleared

    def test_wrap_catchup_exits_once_near_target_after_departure(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._catching_up = True
        ctrl._catch_up_wrap_origin_az = None  # already departed, gate cleared
        ctrl._last_az = 359.4  # target
        ctrl._sock.recv.return_value = b"357.0\n31.5\nRPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.set_position(300.0, 31.5)
        assert ctrl._catching_up is False  # genuinely arrived

    def test_initial_jump_does_not_set_wrap_origin(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        assert ctrl.set_position(200.0, 25.0)
        assert ctrl._catch_up_wrap_origin_az is None

    def _make_tracking_ctrl(self) -> HamlibRotatorController:
        ctrl = self._make_net_ctrl_connected()  # rotor reads az=180
        ctrl.set_assumed_slew_speed(3.0)
        ctrl._last_az = 170.0
        ctrl._catching_up = False
        return ctrl

    def test_fast_pass_intercept_sends_rotor_ahead_once(self) -> None:
        ctrl = self._make_tracking_ctrl()
        # Sat az races at 13 deg/s (rotor manages 3) and then levels off.
        ctrl.set_predictor(lambda t: (min(170.0 + 13.0 * t, 260.0), 80.0))
        assert ctrl.set_position(170.0, 80.0)
        assert ctrl._catching_up
        assert ctrl._last_az == pytest.approx(260.0)

    def test_ordinary_pass_is_not_intercepted(self) -> None:
        ctrl = self._make_tracking_ctrl()
        ctrl.set_predictor(lambda t: (170.0 + 1.0 * t, 30.0))
        assert ctrl.set_position(170.0, 30.0)
        assert not ctrl._catching_up
        assert ctrl._last_az == pytest.approx(170.0)

    def test_fast_pass_intercept_uses_current_elevation_not_predicted(self) -> None:
        ctrl = self._make_tracking_ctrl()
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        # The predictor's elevation at the intercept arrival time (10.0) is
        # far from the live elevation passed to set_position() (80.0) — the
        # single P command must use the live elevation (see
        # _try_fast_pass_intercept()'s docstring and
        # scripts/test_rotator_resend_stutter.py: resending every cycle to
        # chase the live elevation instead would roughly halve the
        # rotator's effective slew speed on real hardware).
        ctrl.set_predictor(lambda t: (min(170.0 + 13.0 * t, 260.0), 10.0))
        assert ctrl.set_position(170.0, 80.0)
        p_calls = [
            c.args[0]
            for c in ctrl._sock.sendall.call_args_list  # type: ignore[union-attr]
            if c.args[0].startswith(b"P ")
        ]
        assert p_calls == [b"P 260.0 80.0\n"]

    def test_fast_pass_intercept_skipped_when_point_below_horizon(self) -> None:
        ctrl = self._make_tracking_ctrl()
        ctrl.set_predictor(lambda t: (min(170.0 + 13.0 * t, 260.0), -1.0))
        assert ctrl.set_position(170.0, 80.0)
        assert not ctrl._catching_up
        assert ctrl._last_az == pytest.approx(170.0)

    def test_fast_pass_intercept_skipped_across_seam(self) -> None:
        ctrl = self._make_tracking_ctrl()
        ctrl._sock.recv.return_value = b"350.0\n45.0\nRPRT 0\n"  # type: ignore[union-attr]
        ctrl._last_az = 340.0
        # Target races from 340 across the seam to 20 and beyond.
        ctrl.set_predictor(lambda t: ((340.0 + 13.0 * t) % 360.0, 80.0))
        assert ctrl.set_position(340.0, 80.0)
        assert not ctrl._catching_up
        assert ctrl._last_az == pytest.approx(340.0)

    def test_initial_jump_no_predictor_uses_current_position(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        assert ctrl.set_position(200.0, 25.0)
        assert ctrl._last_az == pytest.approx(200.0)
        assert ctrl._catching_up

    def test_initial_jump_predictor_aims_ahead(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_predictor(lambda lead_s: (210.0, 30.0))
        assert ctrl.set_position(200.0, 25.0)
        assert ctrl._last_az == pytest.approx(210.0)
        assert ctrl._catching_up

    def test_initial_jump_predictor_below_horizon_holds(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_predictor(lambda lead_s: (210.0, -5.0))
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.set_position(200.0, 25.0) is True
        assert ctrl._last_az is None
        assert ctrl._catching_up is False
        p_calls = [
            c
            for c in ctrl._sock.sendall.call_args_list  # type: ignore[union-attr]
            if c.args[0].startswith(b"P ")
        ]
        assert p_calls == []

    def test_initial_jump_predictor_exception_falls_back(self) -> None:
        ctrl = self._make_net_ctrl_connected()

        def boom(lead_s: float) -> tuple[float, float]:
            raise RuntimeError("boom")

        ctrl.set_predictor(boom)
        assert ctrl.set_position(200.0, 25.0)
        assert ctrl._last_az == pytest.approx(200.0)

    def test_initial_jump_lead_seconds_uncapped(self) -> None:
        ctrl = self._make_net_ctrl_connected()  # get_position() reports az=180.0
        ctrl.set_assumed_slew_speed(1.0)
        received_lead: list[float] = []

        def predictor(lead_s: float) -> tuple[float, float]:
            received_lead.append(lead_s)
            return 5.0, 25.0

        ctrl.set_predictor(predictor)
        assert ctrl.set_position(0.0, 25.0)
        # No cap: az_diff(180, 0) = 180 deg (opposite side, not a boundary
        # crossing) -> lead_s = 180 / 1.0 deg/s = 180s.
        assert received_lead == [pytest.approx(180.0)]

    def test_lead_target_uses_long_path_when_boundary_crossed(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_assumed_slew_speed(1.0)
        ctrl._sock.recv.return_value = b"0.1\n30.0\nRPRT 0\n"  # type: ignore[union-attr]
        received_lead: list[float] = []

        def predictor(lead_s: float) -> tuple[float, float]:
            received_lead.append(lead_s)
            return 5.0, 25.0

        ctrl.set_predictor(predictor)
        target = ctrl._lead_target(360.0, 25.0)
        assert target == (5.0, 25.0)
        # Short-path distance is 0.1 deg, but origin (0.1) and target
        # (360.0) straddle the 0/360 seam, so the Hamlib backend is forced
        # the long way around -- the long-path distance (359.9 deg) must be
        # used to size the lead time, not the short one.
        assert received_lead == [pytest.approx(359.9)]

    def test_lead_target_uses_short_path_when_not_boundary_crossed(self) -> None:
        ctrl = self._make_net_ctrl_connected()  # get_position() reports az=180.0
        ctrl.set_assumed_slew_speed(1.0)
        received_lead: list[float] = []

        def predictor(lead_s: float) -> tuple[float, float]:
            received_lead.append(lead_s)
            return 5.0, 25.0

        ctrl.set_predictor(predictor)
        target = ctrl._lead_target(190.0, 25.0)
        assert target == (5.0, 25.0)
        # origin=180, target=190: not a boundary crossing, short-path
        # distance (10 deg) is used directly.
        assert received_lead == [pytest.approx(10.0)]

    def test_wrap_catchup_uses_long_path_lead_target(self) -> None:
        # Regression test for a reported deadlock: origin and live satellite
        # position both near the 0/360 seam (e.g. 0.1 -> 360.0) must not
        # produce a near-identical "trivial" lead target, or the departure
        # gate can never clear since the rotor has no real distance to
        # travel toward it.
        ctrl = self._make_net_ctrl_connected()
        ctrl._sock.recv.return_value = b"0.1\n11.5\nRPRT 0\n"  # type: ignore[union-attr]
        ctrl._last_az = 0.1
        ctrl._catching_up = False
        ctrl.set_predictor(lambda lead_s: (180.0, 40.0))  # a genuinely far point
        assert ctrl.set_position(360.0, 11.5)
        assert ctrl._catching_up is True
        assert ctrl._last_az == pytest.approx(180.0)  # far target, not ~360/0
        assert ctrl._catch_up_wrap_origin_az == pytest.approx(0.1)

    def test_catchup_exit_compares_against_target_not_live_satellite(self) -> None:
        # get_position() (via _make_net_ctrl_connected's mock) always reports
        # the rotator's real azimuth as 180.0.
        ctrl = self._make_net_ctrl_connected()
        ctrl._last_az = 200.0  # target we're moving toward, 20 deg from rot_az
        ctrl._catching_up = True
        # The live satellite position (182.0) is within 5 deg of the
        # rotator's real position (180.0) — under the old design (comparing
        # against the live satellite position) this alone would end
        # catch-up early. It must not, since the target (200.0) is still 20
        # deg away.
        assert ctrl.set_position(182.0, 10.0)
        assert ctrl._catching_up is True
        assert ctrl._last_az == pytest.approx(200.0)

    def test_catchup_exit_when_rotator_reaches_target(self) -> None:
        ctrl = self._make_net_ctrl_connected()  # get_position() reports rot_az=180.0
        ctrl._last_az = 183.0  # target close to the rotator's real position
        ctrl._catching_up = True
        # Live satellite position is far away — exit must be driven by
        # reaching the target, not by the live satellite position.
        assert ctrl.set_position(50.0, 10.0)
        assert ctrl._catching_up is False

    def test_catchup_never_times_out(self) -> None:
        # There is no elapsed-time timeout: catch-up must keep waiting no
        # matter how long the rotator takes, as long as it hasn't reached
        # the target — see docs/hamlib.md for why a time-based safety net
        # was removed (it only ever misfired, cutting off legitimately slow
        # but still-progressing catch-ups).
        ctrl = self._make_net_ctrl_connected()  # get_position() reports rot_az=180.0
        ctrl._last_az = 300.0  # far from rot_az — az_diff exceeds the threshold
        ctrl._catching_up = True
        assert ctrl.set_position(50.0, 10.0) is True
        assert ctrl._catching_up is True  # still waiting, no timeout retry fired
        assert ctrl._last_az == pytest.approx(300.0)  # target unchanged, not resent

    def test_default_assumed_slew_speed_is_2_5(self) -> None:
        ctrl = HamlibRotatorController(net_mode=True)
        assert ctrl._assumed_slew_deg_per_s == pytest.approx(2.5)

    def test_set_assumed_slew_speed_overrides_default(self) -> None:
        ctrl = HamlibRotatorController(net_mode=True)
        ctrl.set_assumed_slew_speed(3.3)
        assert ctrl._assumed_slew_deg_per_s == pytest.approx(3.3)

    def test_record_measured_slew_speed_applies_safety_margin(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._catch_up_measure_start_time = 1000.0
        ctrl._catch_up_measure_start_az = 0.0
        observed: list[float] = []
        ctrl.set_slew_speed_observer(observed.append)
        # Mock the clock for an exact elapsed time instead of a real
        # backdated delta, whose gap to "now" depends on test execution
        # speed and could push a tight pytest.approx over its tolerance.
        with patch("rig.controller.time.monotonic", return_value=1050.0):
            # Traveled 100 deg in 50s -> measured 2.0 deg/s, * 0.8 margin = 1.6.
            ctrl._record_measured_slew_speed(100.0)
        assert ctrl._assumed_slew_deg_per_s == pytest.approx(1.6)
        assert observed == [pytest.approx(1.6)]
        # Measurement state is consumed so a later completion doesn't reuse it.
        assert ctrl._catch_up_measure_start_time is None
        assert ctrl._catch_up_measure_start_az is None

    def test_record_measured_slew_speed_wraps_across_seam(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._catch_up_measure_start_time = 1000.0
        ctrl._catch_up_measure_start_az = 350.0
        # _catch_up_measure_long_path defaults to False -- this episode was
        # not flagged as boundary-forced, so the plain short-path distance
        # is used (contrast with test_record_measured_slew_speed_uses_long_
        # path_when_flagged below).
        observed: list[float] = []
        ctrl.set_slew_speed_observer(observed.append)
        with patch("rig.controller.time.monotonic", return_value=1050.0):
            # 350 -> 10 is a 20 deg short-path distance across the 0/360
            # seam, not the naive |350-10|=340. 20/50s=0.4 deg/s, *0.8=0.32.
            ctrl._record_measured_slew_speed(10.0)
        assert ctrl._assumed_slew_deg_per_s == pytest.approx(0.32)

    def test_record_measured_slew_speed_uses_long_path_when_flagged(self) -> None:
        # Regression test for a reported bug: when the catch-up episode was
        # boundary-forced (the Hamlib SkyWatcher backend forced the long way
        # around -- see _lead_target()'s docstring), the rotor's real
        # travel distance is the LONG arc, not the short one between its
        # start and end azimuths. Using the short arc (as the original
        # implementation did) silently produced a measured speed roughly
        # an order of magnitude too slow, which then got persisted as the
        # new assumed speed -- exactly backwards from what this feature is
        # supposed to achieve.
        ctrl = self._make_net_ctrl_connected()
        ctrl._catch_up_measure_start_time = 1000.0
        ctrl._catch_up_measure_start_az = 0.0
        ctrl._catch_up_measure_long_path = True
        observed: list[float] = []
        ctrl.set_slew_speed_observer(observed.append)
        with patch("rig.controller.time.monotonic", return_value=1050.0):
            # Short-path(0.0, 100.0) would be 100 deg, but long_path means
            # the rotor actually traveled the other way around: 360-100=260
            # deg in 50s -> 5.2 deg/s measured, * 0.8 margin = 4.16.
            ctrl._record_measured_slew_speed(100.0)
        assert ctrl._assumed_slew_deg_per_s == pytest.approx(4.16)
        assert observed == [pytest.approx(4.16)]
        # The flag is consumed (like the other measurement state) so a
        # later, unrelated completion doesn't inherit it.
        assert ctrl._catch_up_measure_long_path is False

    def test_record_measured_slew_speed_skips_short_distance(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._catch_up_measure_start_time = 1000.0
        ctrl._catch_up_measure_start_az = 100.0
        before = ctrl._assumed_slew_deg_per_s
        observed: list[float] = []
        ctrl.set_slew_speed_observer(observed.append)
        with patch("rig.controller.time.monotonic", return_value=1010.0):
            # Only 2 deg of travel (<= _CATCH_UP_THRESHOLD) — too noisy to trust.
            ctrl._record_measured_slew_speed(102.0)
        assert ctrl._assumed_slew_deg_per_s == pytest.approx(before)
        assert observed == []

    def test_record_measured_slew_speed_noop_without_start(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        before = ctrl._assumed_slew_deg_per_s
        observed: list[float] = []
        ctrl.set_slew_speed_observer(observed.append)
        ctrl._record_measured_slew_speed(50.0)  # no catch-up episode was recorded
        assert ctrl._assumed_slew_deg_per_s == pytest.approx(before)
        assert observed == []

    def test_initial_jump_catchup_completion_triggers_slew_speed_measurement(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._sock.recv.side_effect = [  # type: ignore[union-attr]
            b"0.0\n10.0\nRPRT 0\n",  # origin read inside _lead_target()
            b"0.0\n10.0\nRPRT 0\n",  # origin read again right after, for measurement start
            b"RPRT 0\n",  # _send_p()'s discarded RPRT for the initial jump P command
            b"100.0\n20.0\nRPRT 0\n",  # rotor position on the next set_position() poll
            b"RPRT 0\n",  # _send_p()'s discarded RPRT for the fall-through tracking command
        ]
        ctrl.set_predictor(lambda lead_s: (105.0, 20.0))
        observed: list[float] = []
        ctrl.set_slew_speed_observer(observed.append)

        # Mock the clock instead of backdating by a real wall-clock delta,
        # so the elapsed time (and therefore the measured speed) is exact
        # rather than off by whatever the test itself takes to execute.
        with patch("rig.controller.time.monotonic", side_effect=[1000.0, 1040.0]):
            assert ctrl.set_position(50.0, 20.0)  # initial jump -> target 105.0
            assert ctrl._catching_up is True

            assert ctrl.set_position(102.0, 20.0)  # rotor now at 100.0, within 5 deg of 105.0
            assert ctrl._catching_up is False
        # distance |100.0 - 0.0| = 100 deg over 40s -> measured 2.5 deg/s,
        # * 0.8 safety margin = 2.0 deg/s.
        assert observed == [pytest.approx(2.0)]
        assert ctrl._assumed_slew_deg_per_s == pytest.approx(2.0)

    def test_wrap_catchup_completion_measures_long_path_distance(self) -> None:
        # End-to-end regression test for a reported real-hardware bug: a
        # boundary-forced 0-degree wrap catch-up (origin near 0, live
        # satellite near 360 -- see test_wrap_catchup_uses_long_path_lead_
        # target) must, on completion, measure the rotor's real slew speed
        # using the LONG path it actually traveled, not the trivial short
        # path between its start (~0) and end (~338) azimuths.
        ctrl = self._make_net_ctrl_connected()
        ctrl._sock.recv.side_effect = [  # type: ignore[union-attr]
            b"0.1\n11.5\nRPRT 0\n",  # origin read inside _lead_target() for the wrap re-entry
            b"0.1\n11.5\nRPRT 0\n",  # origin read again right after, for the wrap-departure gate
            b"RPRT 0\n",  # _send_p()'s discarded RPRT for the wrap re-entry P command
            b"337.7\n30.0\nRPRT 0\n",  # rotor position once caught up near the far target
            b"RPRT 0\n",  # _send_p()'s discarded RPRT for the fall-through tracking command
        ]
        ctrl._last_az = 0.1
        ctrl._catching_up = False
        ctrl.set_predictor(lambda lead_s: (342.4, 28.1))
        observed: list[float] = []
        ctrl.set_slew_speed_observer(observed.append)

        with patch("rig.controller.time.monotonic", side_effect=[1000.0, 1081.85]):
            assert ctrl.set_position(360.0, 11.5)  # crosses zero -> wrap re-entry
            assert ctrl._catching_up is True
            assert ctrl._catch_up_measure_long_path is True

            assert ctrl.set_position(353.1, 30.0)  # rotor now at 337.7, within 5 deg of 342.4
            assert ctrl._catching_up is False
        # Short-path(0.1, 337.7) is only 22.4 deg -- the buggy old result --
        # but the rotor was forced the long way around, so the real
        # distance is 360-22.4=337.6 deg over 81.85s -> ~4.125 deg/s
        # measured, * 0.8 margin ~= 3.3 deg/s.
        expected = (337.6 / 81.85) * 0.8
        assert observed == [pytest.approx(expected, rel=1e-3)]
        assert ctrl._assumed_slew_deg_per_s == pytest.approx(expected, rel=1e-3)

    def test_net_stop_sends_command(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        assert ctrl.stop()
        ctrl._sock.sendall.assert_called_with(b"S\n")  # type: ignore[union-attr]

    def test_net_park_sends_command(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        assert ctrl.park()
        ctrl._sock.sendall.assert_called_with(b"K\n")  # type: ignore[union-attr]

    def test_goto_disconnected_returns_false(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.goto(120.0, 20.0) is False

    def test_net_goto_sends_p_and_resets_catchup(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        # Pretend a tracking cycle had left the controller mid-catch-up.
        ctrl._last_az = 200.0
        ctrl._catching_up = True
        ctrl._catch_up_wrap_origin_az = 195.0

        assert ctrl.goto(90.0, 15.0)

        sent = ctrl._sock.sendall.call_args[0][0]  # type: ignore[union-attr]
        assert sent == b"P 90.0 15.0\n"
        # Catch-up state cleared so the next set_position() re-enters the
        # initial-jump phase from wherever the manual move ended.
        assert ctrl._last_az is None
        assert ctrl._catching_up is False
        assert ctrl._catch_up_wrap_origin_az is None

    def test_net_goto_clamps_elevation(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        assert ctrl.goto(45.0, 120.0)
        sent = ctrl._sock.sendall.call_args[0][0]  # type: ignore[union-attr]
        assert sent == b"P 45.0 90.0\n"

    @pytest.mark.skipif(HAMLIB_AVAILABLE, reason="mock-only test")
    def test_goto_then_set_position_reenters_initial_jump(self) -> None:
        ctrl = self._make_ctrl()
        assert ctrl.connect()
        assert ctrl.set_position(180.0, 45.0)  # initial jump -> catch-up
        assert ctrl._catching_up
        assert ctrl.goto(10.0, 5.0)
        assert ctrl._last_az is None
        assert not ctrl._catching_up
        # Resumed tracking: first set_position() after goto is a fresh initial jump.
        assert ctrl.set_position(200.0, 30.0)
        assert ctrl._catching_up
        assert ctrl._last_az == pytest.approx(200.0)
        ctrl.disconnect()

    # -- next-AOS parking (below-horizon target -> park at next AOS) ----- #

    def test_initial_jump_below_horizon_with_next_aos_jumps_there(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_predictor(lambda lead_s: (210.0, -5.0))  # lead target below horizon
        ctrl.set_next_aos_predictor(lambda: 77.0)
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.set_position(200.0, 25.0) is True
        assert ctrl._catching_up is True
        assert ctrl._awaiting_aos is True
        assert ctrl._last_az == pytest.approx(77.0)
        p_sent = [
            c.args[0]
            for c in ctrl._sock.sendall.call_args_list  # type: ignore[union-attr]
            if c.args[0].startswith(b"P ")
        ]
        assert p_sent == [b"P 77.0 0.0\n"]

    def test_wrap_catchup_below_horizon_with_next_aos_jumps_there(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._last_az = 350.0
        ctrl._catching_up = False
        ctrl.set_predictor(lambda lead_s: (15.0, -3.0))  # lead target below horizon
        ctrl.set_next_aos_predictor(lambda: 123.4)
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.set_position(1.0, 10.0) is True  # crosses zero (last=350, az=1)
        assert ctrl._catching_up is True
        assert ctrl._awaiting_aos is True
        assert ctrl._last_az == pytest.approx(123.4)
        p_sent = [
            c.args[0]
            for c in ctrl._sock.sendall.call_args_list  # type: ignore[union-attr]
            if c.args[0].startswith(b"P ")
        ]
        assert p_sent == [b"P 123.4 0.0\n"]

    def test_los_during_tracking_jumps_to_next_aos(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._last_az = 100.0  # no crossed_zero relative to any az (100 is neither <90 nor >270)
        ctrl._catching_up = False
        ctrl.set_next_aos_predictor(lambda: 55.5)
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.set_position(95.0, -2.0) is True  # LOS: elevation below horizon
        assert ctrl._catching_up is True
        assert ctrl._awaiting_aos is True
        assert ctrl._last_az == pytest.approx(55.5)
        p_sent = [
            c.args[0]
            for c in ctrl._sock.sendall.call_args_list  # type: ignore[union-attr]
            if c.args[0].startswith(b"P ")
        ]
        assert p_sent == [b"P 55.5 0.0\n"]

    def test_los_within_pass_margin_keeps_tracking(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._last_az = 100.0
        ctrl._catching_up = False
        ctrl.set_next_aos_predictor(lambda: 55.5)
        ctrl.set_pass_margin(60.0)
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.set_position(95.0, -2.0) is True  # just after LOS
        assert ctrl._awaiting_aos is False
        assert ctrl._last_az == pytest.approx(95.0)
        p_sent = [
            c.args[0]
            for c in ctrl._sock.sendall.call_args_list  # type: ignore[union-attr]
            if c.args[0].startswith(b"P ")
        ]
        assert p_sent == [b"P 95.0 0.0\n"]

    def test_los_after_pass_margin_jumps_to_next_aos(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._last_az = 100.0
        ctrl._catching_up = False
        ctrl.set_next_aos_predictor(lambda: 55.5)
        ctrl.set_pass_margin(60.0)
        assert ctrl.set_position(95.0, -2.0) is True
        ctrl._los_time = time.monotonic() - 61.0  # margin elapsed
        assert ctrl.set_position(94.0, -4.0) is True
        assert ctrl._awaiting_aos is True
        assert ctrl._last_az == pytest.approx(55.5)

    def test_park_wait_leaves_early_when_aos_within_margin(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_park((10.0, 0.0), after_pass=True)
        ctrl.set_next_aos_predictor(lambda: 77.0)
        ctrl.set_pass_margin(60.0)
        eta = {"s": 300.0}
        ctrl.set_next_aos_eta_predictor(lambda: eta["s"])
        ctrl._awaiting_aos = True  # already parked
        ctrl._catching_up = False
        ctrl._last_az = 10.0
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.set_position(70.0, -10.0) is True  # AOS still 5 min away
        assert ctrl._last_az == pytest.approx(10.0)
        eta["s"] = 50.0
        assert ctrl.set_position(70.0, -3.0) is True  # within the margin
        assert ctrl._last_az == pytest.approx(77.0)
        assert ctrl._catching_up is True
        assert ctrl._awaiting_aos is True

    def test_los_during_tracking_without_next_aos_predictor_falls_back(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._last_az = 100.0
        ctrl._catching_up = False
        # No set_next_aos_predictor() call -- pre-existing behavior must be
        # unchanged: keep sending the live (below-horizon) azimuth with
        # elevation clamped to 0.
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.set_position(95.0, -2.0) is True
        assert ctrl._catching_up is False
        assert ctrl._awaiting_aos is False
        assert ctrl._last_az == pytest.approx(95.0)
        p_sent = [
            c.args[0]
            for c in ctrl._sock.sendall.call_args_list  # type: ignore[union-attr]
            if c.args[0].startswith(b"P ")
        ]
        assert p_sent == [b"P 95.0 0.0\n"]

    def test_next_aos_predictor_returning_none_falls_back_to_holding(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_predictor(lambda lead_s: (210.0, -5.0))
        ctrl.set_next_aos_predictor(lambda: None)
        ctrl._sock.sendall.reset_mock()  # type: ignore[union-attr]
        assert ctrl.set_position(200.0, 25.0) is True
        assert ctrl._last_az is None
        assert ctrl._catching_up is False
        assert ctrl._awaiting_aos is False
        p_calls = [
            c
            for c in ctrl._sock.sendall.call_args_list  # type: ignore[union-attr]
            if c.args[0].startswith(b"P ")
        ]
        assert p_calls == []

    def test_next_aos_predictor_exception_falls_back_to_holding(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_predictor(lambda lead_s: (210.0, -5.0))

        def boom() -> float:
            raise RuntimeError("boom")

        ctrl.set_next_aos_predictor(boom)
        assert ctrl.set_position(200.0, 25.0) is True
        assert ctrl._last_az is None
        assert ctrl._catching_up is False
        assert ctrl._awaiting_aos is False

    def test_awaiting_aos_holds_until_elevation_positive_then_resumes(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_predictor(lambda lead_s: (210.0, -5.0))
        ctrl.set_next_aos_predictor(lambda: 77.0)
        assert ctrl.set_position(200.0, 25.0) is True  # jumps to the parked AOS point
        assert ctrl._awaiting_aos is True
        assert ctrl._catching_up is True

        # Rotor arrives at the parked point (77.0, within threshold).
        ctrl._sock.recv.return_value = b"76.5\n0.0\nRPRT 0\n"  # type: ignore[union-attr]
        assert ctrl.set_position(200.0, -4.0) is True  # still below horizon
        assert ctrl._catching_up is False
        assert ctrl._awaiting_aos is True  # stays parked, not falling through

        # Still below horizon on a later cycle -- must not send anything.
        ctrl._sock.sendall.reset_mock()
        assert ctrl.set_position(180.0, -1.0) is True
        ctrl._sock.sendall.assert_not_called()
        assert ctrl._awaiting_aos is True

        # Target finally rises -- resume tracking from scratch. Clear the
        # lead predictor so the fresh initial jump goes straight to the
        # live (now above-horizon) position rather than immediately
        # re-triggering another below-horizon AOS wait.
        ctrl.set_predictor(None)
        assert ctrl.set_position(78.0, 3.0) is True
        assert ctrl._awaiting_aos is False
        assert ctrl._catching_up is True  # fresh initial jump entered
        assert ctrl._last_az == pytest.approx(78.0)

    # -- stop point (seam), flip and park ------------------------------- #

    @staticmethod
    def _p_sent(ctrl: HamlibRotatorController) -> list[bytes]:
        return [
            c.args[0]
            for c in ctrl._sock.sendall.call_args_list  # type: ignore[union-attr]
            if c.args[0].startswith(b"P ")
        ]

    def test_default_frame_is_identity(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl._send_p(359.5, 12.0)
        assert self._p_sent(ctrl) == [b"P 359.5 12.0\n"]

    def test_south_stop_frame_converts_to_wire_and_back(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_frame(180.0, False)
        ctrl._send_p(10.0, 20.0)
        assert self._p_sent(ctrl) == [b"P 190.0 20.0\n"]
        # The rotator reports wire azimuth 190 -> controller frame 10.
        ctrl._sock.recv.return_value = b"190.0\n20.0\nRPRT 0\n"  # type: ignore[union-attr]
        state = ctrl.get_position()
        assert state.azimuth_deg == pytest.approx(10.0)
        assert state.elevation_deg == pytest.approx(20.0)
        assert state.flipped is False

    def test_flip_sends_reversed_elevation_and_reads_back_true_elevation(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_frame(180.0, True)
        ctrl.set_flip(True)
        ctrl._send_p(150.0, 30.0)
        # Controller-frame azimuth 150 on a south stop is wire azimuth 330;
        # the flipped pose sends elevation 180 - 30.
        assert self._p_sent(ctrl) == [b"P 330.0 150.0\n"]
        ctrl._sock.recv.return_value = b"330.0\n150.0\nRPRT 0\n"  # type: ignore[union-attr]
        state = ctrl.get_position()
        assert state.azimuth_deg == pytest.approx(150.0)
        assert state.elevation_deg == pytest.approx(30.0)
        assert state.flipped is True

    def test_flip_ignored_when_not_flip_capable(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_flip(True)
        ctrl._send_p(100.0, 30.0)
        assert self._p_sent(ctrl) == [b"P 100.0 30.0\n"]

    def test_manual_goto_past_90_when_flip_capable(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_frame(0.0, True)
        assert ctrl.goto(180.0, 150.0)
        assert self._p_sent(ctrl) == [b"P 180.0 150.0\n"]
        # Reported back as the flipped pose: the antenna points at 30 deg.
        state = ctrl.get_cached_position()
        assert state.elevation_deg == pytest.approx(30.0)
        assert state.flipped is True

    def test_manual_goto_clamped_to_180(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_frame(0.0, True)
        assert ctrl.goto(10.0, 200.0)
        assert self._p_sent(ctrl) == [b"P 10.0 180.0\n"]

    def test_goto_never_flips(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_frame(0.0, True)
        ctrl.set_flip(True)
        assert ctrl.goto(90.0, 15.0)
        assert self._p_sent(ctrl) == [b"P 90.0 15.0\n"]

    def test_park_goes_to_configured_position(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_park((0.0, 5.0))
        assert ctrl.park()
        assert self._p_sent(ctrl) == [b"P 0.0 5.0\n"]
        # Not the rotator's own park command.
        sent = [c.args[0] for c in ctrl._sock.sendall.call_args_list]  # type: ignore[union-attr]
        assert b"K\n" not in sent

    def test_park_after_pass_waits_at_park_position_at_los(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_park((300.0, 0.0), after_pass=True)
        ctrl.set_next_aos_predictor(lambda: 77.0)
        ctrl._last_az = 120.0
        ctrl._catching_up = False
        assert ctrl.set_position(121.0, -1.0) is True  # LOS
        assert self._p_sent(ctrl) == [b"P 300.0 0.0\n"]
        assert ctrl._awaiting_aos is True

    def test_park_after_pass_off_still_goes_to_next_aos(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_park((300.0, 0.0), after_pass=False)
        ctrl.set_next_aos_predictor(lambda: 77.0)
        ctrl._last_az = 120.0
        ctrl._catching_up = False
        assert ctrl.set_position(121.0, -1.0) is True
        assert self._p_sent(ctrl) == [b"P 77.0 0.0\n"]

    def test_park_after_pass_ignores_flip_for_the_park_pose(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_frame(0.0, True)
        ctrl.set_flip(True)  # next pass is flipped
        ctrl.set_park((300.0, 0.0), after_pass=True)
        ctrl._last_az = 120.0
        ctrl._catching_up = False
        assert ctrl.set_position(121.0, -1.0) is True
        assert self._p_sent(ctrl) == [b"P 300.0 0.0\n"]

    def test_disconnect_moves_to_park_when_enabled(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_park((0.0, 0.0), on_disconnect=True)
        sock = ctrl._sock
        ctrl.disconnect()
        sent = [c.args[0] for c in sock.sendall.call_args_list]  # type: ignore[union-attr]
        assert sent == [b"P 0.0 0.0\n"]

    def test_disconnect_without_park_on_disconnect_sends_nothing(self) -> None:
        ctrl = self._make_net_ctrl_connected()
        ctrl.set_park((0.0, 0.0), on_disconnect=False)
        sock = ctrl._sock
        ctrl.disconnect()
        sock.sendall.assert_not_called()  # type: ignore[union-attr]


class _FakeHamlibRot:
    """Stand-in for a Hamlib Rot handle.

    Like the real Python binding, none of its methods raise on failure: the
    outcome is only visible in error_status (0 = ok, negative = failed).
    """

    def __init__(self, error_status: int = 0) -> None:
        self.error_status = error_status
        self.set_calls: list[tuple[float, float]] = []
        self.get_calls = 0
        self.closed = False

    def set_conf(self, name: str, value: str) -> None:
        pass

    def open(self) -> None:
        pass

    def set_position(self, az: float, el: float) -> None:
        self.set_calls.append((az, el))

    def get_position(self) -> tuple[float, float]:
        self.get_calls += 1
        # Real failed reads return garbage rather than raising.
        return (8.3e20, 0.0) if self.error_status != 0 else (120.0, 30.0)

    def close(self) -> None:
        self.closed = True


class TestHamlibRotatorUnreachable:
    """A missing / silent rotator must end up UNREACHABLE, never CONNECTED.

    Hamlib's Python binding does not raise on a failed open()/set_position()/
    get_position(); it only sets error_status. Regression for the Autotrack
    run where a rotator that was not attached at all still showed a green
    "Connected" and was sent position commands for a whole pass.
    """

    @pytest.fixture(autouse=True)
    def _isolate_rot_record_log(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("rig.controller.get_rotor_record_logger", lambda: MagicMock())

    @staticmethod
    def _direct_ctrl(rot: _FakeHamlibRot) -> HamlibRotatorController:
        """A Direct-mode controller already CONNECTED to the given fake handle."""
        ctrl = HamlibRotatorController(model_id=2801, port="/dev/cu.fake")
        ctrl._rot = rot
        ctrl._hamlib = object()
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    @staticmethod
    def _net_ctrl(replies: list[bytes]) -> HamlibRotatorController:
        ctrl = HamlibRotatorController(net_mode=True)
        sock = MagicMock(spec=socket.socket)
        sock.recv.side_effect = replies
        ctrl._sock = sock
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def _connect_with_fake_hamlib(
        self, monkeypatch: pytest.MonkeyPatch, rot: _FakeHamlibRot, *, probe_ok: bool = True
    ) -> tuple[HamlibRotatorController, bool]:
        import sys
        import types

        fake_module = types.SimpleNamespace(Rot=lambda model_id: rot)
        monkeypatch.setitem(sys.modules, "Hamlib", fake_module)
        monkeypatch.setattr("rig.controller.HAMLIB_AVAILABLE", True)
        ctrl = HamlibRotatorController(model_id=2801, port="/dev/cu.missing")
        monkeypatch.setattr(ctrl, "_probe_rotator_open", lambda: probe_ok)
        return ctrl, ctrl.connect()

    # -- connect() -----------------------------------------------------

    def test_connect_open_error_status_is_unreachable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rot = _FakeHamlibRot(error_status=-6)  # RIG_EIO, as for a missing port
        ctrl, result = self._connect_with_fake_hamlib(monkeypatch, rot)
        assert result is False
        assert ctrl.state == RigState.UNREACHABLE
        assert not ctrl.is_connected
        assert rot.closed

    def test_connect_open_ok_is_connected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rot = _FakeHamlibRot(error_status=0)
        ctrl, result = self._connect_with_fake_hamlib(monkeypatch, rot)
        assert result is True
        assert ctrl.state == RigState.CONNECTED

    def test_connect_probe_failure_is_unreachable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        ctrl, result = self._connect_with_fake_hamlib(monkeypatch, _FakeHamlibRot(), probe_ok=False)
        assert result is False
        assert ctrl.state == RigState.UNREACHABLE

    def test_net_connect_refused_is_unreachable(self) -> None:
        ctrl = HamlibRotatorController(net_mode=True, net_host="localhost", net_port=4533)
        with patch("rig.controller.socket.socket") as mock_cls:
            mock_cls.return_value.connect.side_effect = ConnectionRefusedError("refused")
            assert ctrl.connect() is False
        assert ctrl.state == RigState.UNREACHABLE

    def test_reconnect_after_unreachable_can_succeed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        ctrl, result = self._connect_with_fake_hamlib(monkeypatch, _FakeHamlibRot(-6))
        assert result is False
        good = _FakeHamlibRot(0)
        import sys
        import types

        monkeypatch.setitem(sys.modules, "Hamlib", types.SimpleNamespace(Rot=lambda m: good))
        assert ctrl.connect() is True
        assert ctrl.state == RigState.CONNECTED

    # -- mid-session loss (Direct mode) --------------------------------
    #
    # Only a *sustained* outage (no success for _UNREACHABLE_AFTER_S = 30 s)
    # drops the connection; shorter failures are ignored. `clock` is a fake
    # time.monotonic() so these tests don't sleep.

    @pytest.fixture()
    def clock(self, monkeypatch: pytest.MonkeyPatch) -> list[float]:
        now = [1000.0]

        class _FakeTime:
            def __getattr__(self, name: str) -> object:
                return getattr(time, name)

            @staticmethod
            def monotonic() -> float:
                return now[0]

        monkeypatch.setattr("rig.controller.time", _FakeTime())
        return now

    @staticmethod
    def _at(clock: list[float], seconds: float) -> None:
        clock[0] = 1000.0 + seconds

    def test_direct_failures_shorter_than_30s_are_ignored(self, clock: list[float]) -> None:
        rot = _FakeHamlibRot(error_status=-1)
        ctrl = self._direct_ctrl(rot)
        for t in (0.0, 10.0, 20.0, 29.0):
            self._at(clock, t)
            ctrl.get_position()
        assert ctrl.is_connected
        assert not rot.closed

    def test_direct_failures_lasting_30s_mark_unreachable(self, clock: list[float]) -> None:
        rot = _FakeHamlibRot(error_status=-1)
        ctrl = self._direct_ctrl(rot)
        for t in (0.0, 15.0, 30.0):
            self._at(clock, t)
            ctrl.get_position()
        assert ctrl.state == RigState.UNREACHABLE
        assert rot.closed

    def test_direct_failed_read_does_not_publish_garbage(self, clock: list[float]) -> None:
        ctrl = self._direct_ctrl(_FakeHamlibRot(error_status=-1))
        state = ctrl.get_position()
        assert state.azimuth_deg == 0.0  # not the 8.3e20 the failed read returned

    def test_direct_success_restarts_the_failure_window(self, clock: list[float]) -> None:
        rot = _FakeHamlibRot(error_status=-1)
        ctrl = self._direct_ctrl(rot)
        for t in (0.0, 20.0):
            self._at(clock, t)
            ctrl.get_position()
        self._at(clock, 25.0)
        rot.error_status = 0
        assert ctrl.get_position().azimuth_deg == 120.0  # success ends the run
        rot.error_status = -1
        for t in (30.0, 55.0):  # a new run: only 25 s old at t=55
            self._at(clock, t)
            ctrl.get_position()
        assert ctrl.is_connected
        self._at(clock, 60.0)  # 30 s since the run began at t=30
        ctrl.get_position()
        assert ctrl.state == RigState.UNREACHABLE

    def test_direct_long_gap_between_failures_starts_a_new_window(self, clock: list[float]) -> None:
        ctrl = self._direct_ctrl(_FakeHamlibRot(error_status=-1))
        self._at(clock, 0.0)
        ctrl.get_position()
        self._at(clock, 100.0)  # no evidence for 100 s: not one continuous outage
        ctrl.get_position()
        assert ctrl.is_connected
        self._at(clock, 129.0)
        ctrl.get_position()
        assert ctrl.is_connected
        self._at(clock, 130.0)
        ctrl.get_position()
        assert ctrl.state == RigState.UNREACHABLE

    def test_direct_failed_set_position_counts_too(self, clock: list[float]) -> None:
        rot = _FakeHamlibRot(error_status=-1)
        ctrl = self._direct_ctrl(rot)
        for t in (0.0, 15.0, 30.0):
            self._at(clock, t)
            ctrl._send_p(100.0, 10.0)
        assert ctrl.state == RigState.UNREACHABLE

    def test_no_commands_sent_once_unreachable(self, clock: list[float]) -> None:
        rot = _FakeHamlibRot(error_status=-1)
        ctrl = self._direct_ctrl(rot)
        for t in (0.0, 15.0, 30.0):
            self._at(clock, t)
            ctrl.get_position()
        sent = len(rot.set_calls)
        gets = rot.get_calls
        assert ctrl.set_position(200.0, 20.0) is False
        assert ctrl.get_position().azimuth_deg == 0.0
        assert ctrl.goto(10.0, 5.0) is False
        assert ctrl.stop() is False
        assert ctrl.park() is False
        assert len(rot.set_calls) == sent
        assert rot.get_calls == gets

    def test_user_disconnect_is_not_overridden_by_late_failure(self, clock: list[float]) -> None:
        ctrl = self._direct_ctrl(_FakeHamlibRot(error_status=-1))
        ctrl.disconnect()
        for t in (0.0, 30.0):
            self._at(clock, t)
            ctrl._record_io_result(False, "get_position")
        assert ctrl.state == RigState.DISCONNECTED

    # -- mid-session loss (NET mode, rotctld) --------------------------

    def test_net_rprt_error_replies_mark_unreachable(self, clock: list[float]) -> None:
        # rotctld is up but its rotator is gone: every "p" answers RPRT -6.
        ctrl = self._net_ctrl([b"RPRT -6\n"] * 3)
        for t in (0.0, 15.0, 30.0):
            self._at(clock, t)
            ctrl.get_position()
        assert ctrl.state == RigState.UNREACHABLE

    def test_net_closed_socket_marks_unreachable(self, clock: list[float]) -> None:
        ctrl = self._net_ctrl([b""] * 3)
        for t in (0.0, 15.0, 30.0):
            self._at(clock, t)
            ctrl.get_position()
        assert ctrl.state == RigState.UNREACHABLE

    def test_net_short_error_burst_is_ignored(self, clock: list[float]) -> None:
        ctrl = self._net_ctrl([b"RPRT -6\n"] * 3 + [b"180.0\n45.0\n"])
        for t in (0.0, 5.0, 10.0, 15.0):
            self._at(clock, t)
            ctrl.get_position()
        assert ctrl.is_connected

    def test_net_p_command_error_reply_counts(self, clock: list[float]) -> None:
        ctrl = self._net_ctrl([b"RPRT -6\n"] * 3)
        for t in (0.0, 15.0, 30.0):
            self._at(clock, t)
            ctrl._send_p(90.0, 10.0)
        assert ctrl.state == RigState.UNREACHABLE

    def test_net_healthy_replies_stay_connected(self, clock: list[float]) -> None:
        ctrl = self._net_ctrl([b"RPRT 0\n", b"180.0\n45.0\n"] * 5)
        for i in range(5):
            self._at(clock, i * 20.0)
            ctrl._send_p(180.0, 45.0)
            ctrl.get_position()
        assert ctrl.is_connected

    def test_net_send_oserror_is_counted_and_raised(self, clock: list[float]) -> None:
        ctrl = self._net_ctrl([])
        assert ctrl._sock is not None
        ctrl._sock.sendall.side_effect = BrokenPipeError("gone")  # type: ignore[attr-defined]
        for t in (0.0, 15.0, 30.0):
            self._at(clock, t)
            with pytest.raises(OSError):
                ctrl._send_p(90.0, 10.0)
        assert ctrl.state == RigState.UNREACHABLE


# ---------------------------------------------------------------------------
# HamlibVersionChecker
# ---------------------------------------------------------------------------


class TestHamlibVersionChecker:
    def test_get_installed_version_returns_string(self) -> None:
        checker = HamlibVersionChecker()
        ver = checker.get_installed_version()
        assert isinstance(ver, str)
        assert len(ver) > 0

    def test_not_installed_returns_not_installed(self) -> None:
        if not HAMLIB_AVAILABLE:
            checker = HamlibVersionChecker()
            assert checker.get_installed_version() == "not installed"

    def test_version_lt_basic(self) -> None:
        assert HamlibVersionChecker._version_lt("4.5.0", "4.6.0")
        assert HamlibVersionChecker._version_lt("4.5.0", "4.5.1")
        assert HamlibVersionChecker._version_lt("3.9.9", "4.0.0")
        assert not HamlibVersionChecker._version_lt("4.6.0", "4.5.0")
        assert not HamlibVersionChecker._version_lt("4.6.0", "4.6.0")

    def test_version_lt_handles_non_numeric(self) -> None:
        # クラッシュしないことを確認
        assert isinstance(HamlibVersionChecker._version_lt("4.5.x", "4.6.0"), bool)

    @pytest.mark.asyncio
    async def test_check_version_network_error_returns_safe_result(self) -> None:
        """ネットワーク不通時は is_outdated=False で返す。"""
        checker = HamlibVersionChecker()
        with patch("rig.controller.httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.get.side_effect = httpx.ConnectError("unreachable")
            mock_client_cls.return_value = mock_client

            result = await checker.check_version()

        assert isinstance(result, VersionInfo)
        assert result.is_outdated is False
        assert isinstance(result.installed, str)

    @pytest.mark.asyncio
    async def test_check_version_detects_outdated(self) -> None:
        """インストール版より新しいリリースがある場合 is_outdated=True。"""
        checker = HamlibVersionChecker()

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "tag_name": "v99.0.0",
            "html_url": "https://github.com/Hamlib/Hamlib/releases/tag/v99.0.0",
        }
        mock_response.raise_for_status = MagicMock()

        with patch("rig.controller.httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client_cls.return_value = mock_client

            # Hamlib がない環境では "not installed" → is_outdated=False になるので
            # インストール済みバージョンをモックする
            with patch.object(checker, "get_installed_version", return_value="4.5.0"):
                result = await checker.check_version()

        assert result.latest == "99.0.0"
        assert result.is_outdated is True
        assert "99.0.0" in result.warning_message

    @pytest.mark.asyncio
    async def test_check_version_not_outdated_when_current(self) -> None:
        """インストール版が最新と同じなら is_outdated=False。"""
        checker = HamlibVersionChecker()

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "tag_name": "v4.5.0",
            "html_url": "https://example.com",
        }
        mock_response.raise_for_status = MagicMock()

        with patch("rig.controller.httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client_cls.return_value = mock_client

            with patch.object(checker, "get_installed_version", return_value="4.5.0"):
                result = await checker.check_version()

        assert result.is_outdated is False
        assert result.warning_message == ""


# ---------------------------------------------------------------------------
# SdrRigAdapter retune deadband
# ---------------------------------------------------------------------------


class _FakeSdrDevice:
    """Minimal stand-in recording every set_center_freq() call.

    `writes` only records *accepted* calls; `attempts` counts every call
    regardless of outcome, used to distinguish "retried and failed again"
    from "correctly not retried at all"."""

    def __init__(self) -> None:
        self.writes: list[float] = []
        self.attempts: int = 0
        self.center_freq: float = 0.0
        self.fail_next = False

    def set_center_freq(self, freq_hz: float) -> bool:
        self.attempts += 1
        if self.fail_next:
            self.fail_next = False
            return False
        self.writes.append(freq_hz)
        self.center_freq = freq_hz
        return True


class TestSdrRetuneDeadband:
    """Slow Doppler drift must not re-lock the tuner PLL every cycle."""

    def _adapter(self) -> tuple[SdrRigAdapter, _FakeSdrDevice]:
        adapter = SdrRigAdapter()
        dev = _FakeSdrDevice()
        adapter._sdr_device = dev  # type: ignore[assignment]
        return adapter, dev

    def test_first_write_always_applied(self) -> None:
        adapter, dev = self._adapter()
        assert adapter.set_frequency(435_612_000.0) is True
        assert dev.writes == [435_612_000.0]

    def test_default_deadband_is_disabled(self) -> None:
        """As of 2026-09-15 the deadband defaults to 0 -- every Doppler
        cycle writes the SDR, since (unlike a mechanical rig's CAT bus) an
        SDR tuner PLL has no meaningful retune-rate limit. See
        _SDR_RETUNE_DEADBAND_HZ's docstring for the history."""
        adapter, dev = self._adapter()
        for hz in (435_612_000.0, 435_612_010.0, 435_612_020.0):
            assert adapter.set_frequency(hz) is True
        assert dev.writes == [435_612_000.0, 435_612_010.0, 435_612_020.0]

    def test_small_doppler_drift_suppressed(self) -> None:
        adapter, dev = self._adapter()
        adapter.set_retune_deadband(200.0)
        adapter.set_frequency(435_612_000.0)
        # 50 Hz per cycle: +50/+100/+150 all stay under the 200 Hz deadband.
        for i in range(1, 4):
            assert adapter.set_frequency(435_612_000.0 + 50.0 * i) is True
        assert dev.writes == [435_612_000.0]

    def test_drift_beyond_deadband_writes_once(self) -> None:
        adapter, dev = self._adapter()
        adapter.set_retune_deadband(200.0)
        adapter.set_frequency(435_612_000.0)
        adapter.set_frequency(435_612_150.0)  # inside
        adapter.set_frequency(435_612_250.0)  # crosses -> written
        adapter.set_frequency(435_612_300.0)  # inside again, new reference
        assert dev.writes == [435_612_000.0, 435_612_250.0]

    def test_deadband_is_measured_from_last_write_not_last_request(self) -> None:
        """Suppressed requests must not creep the reference frequency.

        Otherwise a long run of sub-deadband steps would never write at
        all, and the SDR would drift arbitrarily far off frequency.
        """
        adapter, dev = self._adapter()
        adapter.set_retune_deadband(200.0)
        adapter.set_frequency(435_612_000.0)
        for i in range(1, 9):
            adapter.set_frequency(435_612_000.0 + 60.0 * i)
        # +60/+120/+180 suppressed, +240 lands and becomes the new
        # reference; +300/+360/+420 are then suppressed relative to it and
        # +480 lands.  A reference that crept with every request would
        # instead never write again after the first one.
        assert dev.writes == [435_612_000.0, 435_612_240.0, 435_612_480.0]

    def test_invalidate_forces_next_write(self) -> None:
        adapter, dev = self._adapter()
        adapter.set_retune_deadband(200.0)
        adapter.set_frequency(435_612_000.0)
        adapter.invalidate_retune_cache()
        # 100 Hz -- the smallest Passband Tune step, well under the deadband.
        assert adapter.set_frequency(435_612_100.0) is True
        assert dev.writes == [435_612_000.0, 435_612_100.0]

    def test_failed_write_is_not_cached(self) -> None:
        """A rejected retune must not become the deadband reference."""
        adapter, dev = self._adapter()
        dev.fail_next = True
        assert adapter.set_frequency(435_612_000.0) is False
        assert dev.writes == []
        assert adapter.set_frequency(435_612_010.0) is True
        assert dev.writes == [435_612_010.0]

    def test_zero_deadband_restores_per_cycle_retuning(self) -> None:
        adapter, dev = self._adapter()
        adapter.set_retune_deadband(0.0)
        for hz in (435_612_000.0, 435_612_001.0, 435_612_002.0):
            adapter.set_frequency(hz)
        assert len(dev.writes) == 3

    def test_disconnect_clears_reference(self) -> None:
        adapter, dev = self._adapter()
        adapter.set_frequency(435_612_000.0)
        adapter.disconnect()
        adapter._sdr_device = dev  # type: ignore[assignment]
        assert adapter.set_frequency(435_612_010.0) is True
        assert dev.writes == [435_612_000.0, 435_612_010.0]

    def test_set_vfo_frequencies_ignores_uplink(self) -> None:
        adapter, dev = self._adapter()
        adapter.set_vfo_frequencies(435_612_000.0, 145_993_000.0)
        adapter.set_vfo_frequencies(None, 145_994_000.0)
        assert dev.writes == [435_612_000.0]

    def test_no_device_returns_false(self) -> None:
        adapter = SdrRigAdapter()
        assert adapter.set_frequency(435_612_000.0) is False


class _FakePipeline:
    """Stand-in for SDRPipeline recording every set_doppler_target() call,
    without needing a real QThread/QApplication (see test_sdr_pipeline.py
    for the real pipeline's own NCO math tests)."""

    def __init__(self, effective_center_freq: float = 0.0) -> None:
        self.targets: list[float | None] = []
        self.effective_center_freq = effective_center_freq
        self.lo_offsets: list[float] = []

    def set_lo_offset(self, offset_hz: float) -> None:
        self.lo_offsets.append(offset_hz)

    def set_doppler_target(self, freq_hz: float | None) -> None:
        self.targets.append(freq_hz)
        if freq_hz is not None:
            self.effective_center_freq = freq_hz


class TestSdrRigAdapterDigitalDopplerTracking:
    """With a pipeline attached, set_frequency() tracks via the pipeline's
    NCO on every call and only rarely touches hardware — see
    _SDR_HW_RETUNE_MARGIN_HZ's docstring."""

    def _adapter_with_pipeline(
        self, effective_center_freq: float = 0.0
    ) -> tuple[SdrRigAdapter, _FakeSdrDevice, _FakePipeline]:
        adapter = SdrRigAdapter()
        dev = _FakeSdrDevice()
        pipeline = _FakePipeline(effective_center_freq)
        adapter._sdr_device = dev  # type: ignore[assignment]
        adapter._pipeline = pipeline  # type: ignore[assignment]
        return adapter, dev, pipeline

    def test_first_call_retunes_hardware_and_sets_target(self) -> None:
        adapter, dev, pipeline = self._adapter_with_pipeline()
        assert adapter.set_frequency(435_612_000.0) is True
        assert dev.writes == [435_612_000.0]
        assert pipeline.targets == [435_612_000.0]

    def test_small_drift_updates_target_every_call_without_retuning_hardware(self) -> None:
        adapter, dev, pipeline = self._adapter_with_pipeline()
        adapter.set_frequency(435_612_000.0)
        # Realistic Doppler drift, well under the 50 kHz margin.
        for hz in (435_612_050.0, 435_612_100.0, 435_612_150.0):
            assert adapter.set_frequency(hz) is True
        # Hardware touched once (the first call); the NCO target tracks
        # every single call, unlike the no-pipeline deadband path.
        assert dev.writes == [435_612_000.0]
        assert pipeline.targets == [
            435_612_000.0,
            435_612_050.0,
            435_612_100.0,
            435_612_150.0,
        ]

    def test_drift_beyond_margin_retunes_hardware(self) -> None:
        adapter, dev, pipeline = self._adapter_with_pipeline()
        adapter.set_frequency(435_612_000.0)
        # 600 kHz away -- beyond the margin (540 kHz at the default 2.4 MHz rate).
        far = 435_612_000.0 + 600_000.0
        assert adapter.set_frequency(far) is True
        assert dev.writes == [435_612_000.0, far]
        assert pipeline.targets == [435_612_000.0, far]

    def test_get_frequency_returns_pipeline_effective_center_freq(self) -> None:
        adapter, _dev, _pipeline = self._adapter_with_pipeline(effective_center_freq=437_123_000.0)
        assert adapter.get_frequency() == 437_123_000.0

    def test_get_frequency_falls_back_to_hardware_without_pipeline(self) -> None:
        adapter = SdrRigAdapter()
        dev = _FakeSdrDevice()
        dev.center_freq = 145_825_000.0
        adapter._sdr_device = dev  # type: ignore[assignment]
        assert adapter.get_frequency() == 145_825_000.0

    def test_invalidate_retune_cache_forces_hardware_retune_within_margin(self) -> None:
        adapter, dev, pipeline = self._adapter_with_pipeline()
        adapter.set_frequency(435_612_000.0)
        adapter.invalidate_retune_cache()
        # Small drift that would normally stay under the margin.
        adapter.set_frequency(435_612_050.0)
        assert dev.writes == [435_612_000.0, 435_612_050.0]
        assert pipeline.targets == [435_612_000.0, 435_612_050.0]

    def test_failed_hardware_retune_does_not_update_target(self) -> None:
        adapter, dev, pipeline = self._adapter_with_pipeline()
        dev.fail_next = True
        assert adapter.set_frequency(435_612_000.0) is False
        assert dev.writes == []
        assert pipeline.targets == []

    def test_failed_hardware_retune_is_not_retried_every_cycle(self) -> None:
        """Regression guard (2026-09-16, live): a target outside the
        tuner's range (e.g. an S-band downlink on an RTL-SDR) must not be
        retried every single call — at the SDR Doppler worker's fixed 50ms
        cadence that produced a continuous setFrequency-failed flood from
        SoapySDR's driver."""
        adapter, dev, _pipeline = self._adapter_with_pipeline()
        dev.fail_next = True
        assert adapter.set_frequency(2_244_608_930.0) is False
        assert dev.attempts == 1

        # A near-identical target on the very next cycle (realistic
        # ephemeris-driven drift is only a few Hz) must not touch hardware
        # again — the failed value is now cached as the reference, so this
        # cycle is treated the same as any other in-margin update (digital
        # target tracked, hardware left alone -> True), not re-attempted.
        dev.fail_next = True  # would fail again if (wrongly) attempted
        assert adapter.set_frequency(2_244_608_918.0) is True
        assert dev.attempts == 1
        assert dev.writes == []

        # Only once the target genuinely moves past the margin does this
        # become eligible for another real attempt.
        dev.fail_next = False  # never consumed above (attempt was skipped) -- reset for this one
        far = 2_244_608_930.0 + 600_000.0
        assert adapter.set_frequency(far) is True
        assert dev.attempts == 2
        assert dev.writes == [far]


# ---------------------------------------------------------------------------
# SdrRigAdapter — IQ recording playback (connect_from_file / is_replay)
# ---------------------------------------------------------------------------


def _write_tiny_wav(path: Path, num_samples: int = 100, sample_rate: int = 1000) -> None:
    """Write a minimal valid .iq.wav for connect_from_file() to load.

    Skips the test (not a failure) if scipy isn't installed, matching
    test_sdr_pipeline.py's convention -- SdrFileDevice.__init__ (via
    scipy.io.wavfile.read()) is what actually needs it, not
    SdrRigAdapter.connect_from_file() itself.
    """
    pytest.importorskip("scipy")
    import numpy as np
    import scipy.io.wavfile as wav

    stereo = np.zeros((num_samples, 2), dtype=np.float32)
    wav.write(str(path), sample_rate, stereo)


class TestSdrRigAdapterFilePlayback:
    """connect_from_file() / is_replay — see docs/sdr.md's playback section."""

    def test_connect_from_file_opens_device_and_sets_replay_state(self, tmp_path: Path) -> None:
        adapter = SdrRigAdapter()
        wav_path = tmp_path / "68795_OrigamiSat-2_20260918T072530Z.iq.wav"
        _write_tiny_wav(wav_path)

        assert adapter.connect_from_file(wav_path) is True
        assert adapter.is_connected is True
        assert adapter.is_replay is True
        assert adapter.sdr_device is not None
        assert adapter.file_playback_duration_s == pytest.approx(0.1)

    def test_connect_from_file_disconnects_previous_connection_first(self, tmp_path: Path) -> None:
        """A live connection (or an earlier recording) must not leak past a
        new connect_from_file() call."""
        adapter = SdrRigAdapter()
        dev = _FakeSdrDevice()
        adapter._sdr_device = dev  # type: ignore[assignment]
        with adapter._lock:
            adapter._state = RigState.CONNECTED

        wav_path = tmp_path / "test.iq.wav"
        _write_tiny_wav(wav_path)
        assert adapter.connect_from_file(wav_path) is True
        assert adapter.sdr_device is not dev
        assert adapter.is_replay is True

    def test_connect_from_file_failure_sets_error_state(self, tmp_path: Path) -> None:
        pytest.importorskip("scipy")
        adapter = SdrRigAdapter()
        missing = tmp_path / "does_not_exist.iq.wav"
        assert adapter.connect_from_file(missing) is False
        assert adapter.is_connected is False
        assert adapter.is_replay is False

    def test_disconnect_resets_is_replay(self, tmp_path: Path) -> None:
        adapter = SdrRigAdapter()
        wav_path = tmp_path / "test.iq.wav"
        _write_tiny_wav(wav_path)
        adapter.connect_from_file(wav_path)
        assert adapter.is_replay is True
        adapter.disconnect()
        assert adapter.is_replay is False
        assert adapter.is_connected is False

    def test_seek_file_and_position_properties_delegate_to_device(self, tmp_path: Path) -> None:
        adapter = SdrRigAdapter()
        wav_path = tmp_path / "test.iq.wav"
        _write_tiny_wav(wav_path, num_samples=1000, sample_rate=1000)  # 1.0s
        adapter.connect_from_file(wav_path)

        assert adapter.file_playback_position_s == pytest.approx(0.0)
        adapter.seek_file(0.4)
        assert adapter.file_playback_position_s == pytest.approx(0.4)
        assert adapter.file_playback_at_end is False

    def test_playback_properties_are_harmless_without_a_file_device(self) -> None:
        """Same properties on a fresh (or live-hardware) adapter must not
        raise -- SdrControlWidget's polling timer calls these
        unconditionally regardless of connection state."""
        adapter = SdrRigAdapter()
        assert adapter.is_replay is False
        assert adapter.file_playback_position_s == 0.0
        assert adapter.file_playback_duration_s == 0.0
        assert adapter.file_playback_at_end is False
        adapter.seek_file(1.0)  # no-op, must not raise


class TestFt991DirectSlotSync:
    """FT4 ADC RX on an FT-991 in Direct mode: one write per period, nothing late."""

    def _ctrl(self, model_id: int = 1035) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=model_id, port="/dev/null")
        ctrl._rig = MagicMock(error_status=0)
        fake = MagicMock()
        fake.RIG_VFO_A = 101
        fake.RIG_VFO_B = 102
        fake.rig_strrmode.return_value = "PKTUSB"
        ctrl._hamlib = fake
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_only_ft991_and_ftx1_support_it(self) -> None:
        assert self._ctrl(1035).supports_slot_sync
        assert self._ctrl(1051).supports_slot_sync  # FTX-1F
        ctrl = self._ctrl(3073)  # any other model
        ctrl.set_slot_sync(True)
        assert not ctrl.slot_sync
        assert not ctrl.supports_slot_sync

    def test_slot_sync_silences_the_per_second_loop(self) -> None:
        ctrl = self._ctrl()
        ctrl.set_slot_sync(True)
        assert ctrl.slot_sync
        assert ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0) is True
        ctrl._rig.set_freq.assert_not_called()
        ctrl.set_slot_sync(False)
        ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0)
        ctrl._rig.set_freq.assert_called()

    def test_downlink_write_goes_to_vfo_a_and_is_recorded(self) -> None:
        ctrl = self._ctrl()
        assert ctrl.write_dl_hz(435_618_000.0) is True
        ctrl._rig.set_freq.assert_called_once_with(101, 435_618_000)
        assert ctrl.last_dl_hz == 435_618_000.0

    def test_late_write_never_reaches_the_rig(self) -> None:
        ctrl = self._ctrl()
        assert ctrl.write_dl_hz(435_618_000.0, lambda: False) is False
        ctrl._rig.set_freq.assert_not_called()
        assert ctrl.write_ul_hz(145_990_000.0, lambda: False) is False
        assert ctrl.last_ul_hz is None

    def test_uplink_is_sent_as_raw_fb(self) -> None:
        ctrl = self._ctrl()
        with (
            patch("os.open", return_value=7) as op,
            patch("os.write") as wr,
            patch("os.close") as cl,
        ):
            assert ctrl.write_ul_hz(145_991_234.0) is True
        op.assert_called_once()
        wr.assert_called_once_with(7, b"FB145991234;")
        cl.assert_called_once_with(7)
        assert ctrl.last_ul_hz == 145_991_234.0

    def test_nothing_is_sent_while_keyed(self) -> None:
        ctrl = self._ctrl()
        ctrl.set_ptt(True, freeze_doppler=False)
        assert ctrl.cat_blocked
        assert ctrl.write_dl_hz(435_618_000.0) is False
        assert ctrl.read_dial_hz() == (None, None)
        assert ctrl.read_mode_name() is None

    def test_read_back_and_mode(self) -> None:
        ctrl = self._ctrl()
        ctrl._rig.get_freq.return_value = 435_618_010.0
        ctrl._rig.get_mode.return_value = (2048, 3000)
        assert ctrl.read_dial_hz() == (435_618_010.0, None)
        assert ctrl.read_mode_name() == "PKTUSB"
        assert ctrl.read_dial_hz(lambda: False) == (None, None)


class TestFtx1DirectSlotSync:
    """FT4 ADC on an FTX-1F in Direct mode: plain Hamlib writes, CAT never blocked."""

    def _ctrl(self) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=1051, port="/dev/null")
        ctrl._rig = MagicMock(error_status=0)
        fake = MagicMock()
        fake.RIG_VFO_A = 101
        fake.RIG_VFO_B = 102
        fake.rig_strrmode.return_value = "PKTUSB"
        ctrl._hamlib = fake
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_downlink_and_uplink_are_hamlib_writes_to_vfo_a_and_b(self) -> None:
        ctrl = self._ctrl()
        assert ctrl.write_dl_hz(435_618_000.0) is True
        assert ctrl.write_ul_hz(145_991_234.0) is True
        calls = [c.args for c in ctrl._rig.set_freq.call_args_list]
        assert calls == [(101, 435_618_000), (102, 145_991_234)]
        assert ctrl.last_dl_hz == 435_618_000.0
        assert ctrl.last_ul_hz == 145_991_234.0

    def test_no_raw_serial_write_is_made(self) -> None:
        ctrl = self._ctrl()
        with patch("os.open") as op:
            assert ctrl.write_ul_hz(145_991_234.0) is True
        op.assert_not_called()

    def test_cat_is_not_blocked_while_keyed(self) -> None:
        ctrl = self._ctrl()
        ctrl.set_ptt(True, freeze_doppler=False)
        assert not ctrl.cat_blocked
        assert ctrl.write_dl_hz(435_618_000.0) is True
        ctrl._rig.get_freq.return_value = 435_618_010.0
        assert ctrl.read_dial_hz() == (435_618_010.0, None)

    def test_late_write_never_reaches_the_rig(self) -> None:
        ctrl = self._ctrl()
        assert ctrl.write_ul_hz(145_990_000.0, lambda: False) is False
        ctrl._rig.set_freq.assert_not_called()

    def test_slot_sync_silences_the_per_second_loop(self) -> None:
        ctrl = self._ctrl()
        ctrl.set_slot_sync(True)
        assert ctrl.slot_sync
        assert ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0) is True
        ctrl._rig.set_freq.assert_not_called()


class TestIc705DirectSlotSync:
    """FT4 ADC on an IC-705 in Direct mode: the proven generic write sequence, once per period."""

    def _ctrl(self) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=3085, port="/dev/null")
        ctrl._rig = MagicMock(error_status=0)
        fake = MagicMock()
        fake.RIG_VFO_A = 101
        fake.RIG_VFO_B = 102
        fake.rig_strrmode.return_value = "PKTUSB"
        ctrl._hamlib = fake
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_cat_is_assumed_blocked_while_keyed_like_the_ft991(self) -> None:
        ctrl = self._ctrl()
        assert ctrl.supports_slot_sync
        assert not ctrl.cat_blocked
        ctrl.set_ptt(True, freeze_doppler=False)
        assert ctrl.cat_blocked
        assert ctrl.write_dl_hz(435_618_000.0) is False
        ctrl._rig.set_freq.assert_not_called()

    def test_downlink_is_one_set_freq_on_vfo_a(self) -> None:
        ctrl = self._ctrl()
        assert ctrl.write_dl_hz(435_618_000.0) is True
        assert [c.args for c in ctrl._rig.set_freq.call_args_list] == [(101, 435_618_000)]
        ctrl._rig.set_vfo.assert_not_called()

    def test_uplink_write_reselects_vfo_a_afterwards(self) -> None:
        ctrl = self._ctrl()
        order: list[str] = []
        ctrl._rig.set_freq.side_effect = lambda vfo, hz: order.append(f"freq{vfo}:{hz}")
        ctrl._rig.set_vfo.side_effect = lambda vfo: order.append(f"vfo{vfo}")
        with patch("rig.controller.time.sleep"):
            assert ctrl.write_ul_hz(145_991_234.0) is True
        # VFO-B is written, then VFO-A is selected again (otherwise the rig keeps
        # receiving on the uplink or swaps TX/RX).
        assert order == ["freq102:145991234", "vfo101"]
        assert ctrl.last_ul_hz == 145_991_234.0

    def test_no_raw_serial_write_is_made(self) -> None:
        ctrl = self._ctrl()
        with patch("os.open") as op, patch("rig.controller.time.sleep"):
            ctrl.write_ul_hz(145_991_234.0)
        op.assert_not_called()

    def test_late_write_never_reaches_the_rig(self) -> None:
        ctrl = self._ctrl()
        assert ctrl.write_ul_hz(145_990_000.0, lambda: False) is False
        ctrl._rig.set_freq.assert_not_called()
        ctrl._rig.set_vfo.assert_not_called()


class TestIc9100DirectSlotSync:
    """FT4 ADC on an Icom SAT-mode rig in Direct mode (cross-band), plain Hamlib calls."""

    def _ctrl(self, model_id: int = 3068) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=model_id, port="/dev/null")
        ctrl._rig = MagicMock(error_status=0)
        fake = MagicMock()
        fake.RIG_VFO_A = 101
        fake.RIG_VFO_B = 102
        fake.RIG_VFO_MAIN = 103
        fake.RIG_VFO_SUB = 104
        fake.RIG_VFO_TX = 105
        fake.rig_strrmode.return_value = "PKTUSB"
        ctrl._hamlib = fake
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        ctrl._satmode_active = True
        ctrl._transponder_dl_hz = 435_640_000.0
        ctrl._transponder_ul_hz = 145_940_000.0
        return ctrl

    def test_supported_for_the_sat_mode_rigs(self) -> None:
        for model in (3068, 3044, 3034, 3081):
            assert self._ctrl(model).supports_slot_sync

    def test_the_ic9700_uplink_goes_to_vfo_sub(self) -> None:
        ctrl = self._ctrl(3081)
        assert ctrl.write_dl_hz(435_618_000.0) is True
        assert ctrl.write_ul_hz(145_991_234.0) is True
        calls = [c.args for c in ctrl._rig.set_freq.call_args_list]
        assert calls == [(103, 435_618_000), (104, 145_991_234)]  # MAIN, then SUB (not TX)

    def test_same_band_pairs_and_inactive_satmode_are_not_covered(self) -> None:
        ctrl = self._ctrl()
        ctrl._transponder_ul_hz = 145_800_000.0
        ctrl._transponder_dl_hz = 145_825_000.0
        assert not ctrl.supports_slot_sync
        ctrl = self._ctrl()
        ctrl._satmode_active = False
        assert not ctrl.supports_slot_sync

    def test_waits_for_stage2_to_be_finished(self) -> None:
        ctrl = self._ctrl()
        ctrl._pending_mode_ctcss = True
        assert not ctrl.supports_slot_sync
        ctrl.set_slot_sync(True)
        assert not ctrl.slot_sync
        ctrl._pending_mode_ctcss = False
        ctrl._stage2_running = True  # the resend itself is still going on
        assert not ctrl.supports_slot_sync
        ctrl._stage2_running = False
        assert ctrl.supports_slot_sync
        ctrl.set_slot_sync(True)
        assert ctrl.slot_sync

    def test_downlink_goes_to_main_and_uplink_to_vfo_tx(self) -> None:
        ctrl = self._ctrl()
        assert ctrl.write_dl_hz(435_618_000.0) is True
        assert ctrl.last_written_vfo_is_main()
        assert ctrl.write_ul_hz(145_991_234.0) is True
        assert not ctrl.last_written_vfo_is_main()
        calls = [c.args for c in ctrl._rig.set_freq.call_args_list]
        assert calls == [(103, 435_618_000), (105, 145_991_234)]
        ctrl._rig.set_vfo.assert_not_called()  # no VFO select of our own

    def test_read_back_is_skipped_right_after_an_uplink_write(self) -> None:
        ctrl = self._ctrl()
        ctrl._rig.get_freq.return_value = 435_618_010.0
        ctrl._rig.get_mode.return_value = (2048, 3000)
        ctrl.write_ul_hz(145_991_234.0)
        assert ctrl.read_dial_hz() == (None, None)
        assert ctrl.read_mode_name() is None
        ctrl._rig.get_freq.assert_not_called()
        ctrl.write_dl_hz(435_618_000.0)
        assert ctrl.read_dial_hz() == (435_618_010.0, None)
        assert ctrl._rig.get_freq.call_args.args == (103,)  # Main
        assert ctrl.read_mode_name() == "PKTUSB"

    def test_uplink_is_written_first_so_the_rig_ends_on_main(self) -> None:
        assert self._ctrl().slot_ul_before_dl is True
        assert self._ctrl(1035).slot_ul_before_dl is False

    def test_nothing_is_sent_while_keyed(self) -> None:
        ctrl = self._ctrl()
        ctrl.set_ptt(True, freeze_doppler=False)
        assert ctrl.cat_blocked
        assert ctrl.write_dl_hz(435_618_000.0) is False
        ctrl._rig.set_freq.assert_not_called()

    def test_slot_sync_silences_the_per_second_loop(self) -> None:
        ctrl = self._ctrl()
        ctrl.set_slot_sync(True)
        assert ctrl.set_vfo_frequencies(435_600_000.0, 145_900_000.0) is True
        ctrl._rig.set_freq.assert_not_called()


def test_direct_mode_read_takes_the_callers_window() -> None:
    """The FT4 tab passes its deadline check to read_mode_name() on every rig."""
    ctrl = HamlibDirectController(model_id=1035, port="/dev/null")
    ctrl._rig = MagicMock(error_status=0)
    fake = MagicMock()
    fake.RIG_VFO_A = 101
    fake.rig_strrmode.return_value = "PKTUSB"
    ctrl._hamlib = fake
    ctrl._rig.get_mode.return_value = (2048, 3000)
    with ctrl._lock:
        ctrl._state = RigState.CONNECTED
    assert ctrl.read_mode_name(lambda: True) == "PKTUSB"
    assert ctrl.read_mode_name(lambda: False) is None
    assert ctrl.read_mode_name() == "PKTUSB"


class TestDirectHandleDiagnostics:
    """A second Hamlib handle on the same serial port must show up in the log."""

    def test_second_handle_on_the_same_port_is_reported(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        import logging

        a = HamlibDirectController(model_id=1035, port="/dev/cu.test-port")
        b = HamlibDirectController(model_id=1035, port="/dev/cu.test-port")
        with caplog.at_level(logging.INFO, logger="rig.controller"):
            a._diag_register_handle()
            b._diag_register_handle()
        msgs = [r.getMessage() for r in caplog.records]
        assert any("other handles open on the same port: none" in m for m in msgs)
        warn = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warn) == 1 and f"#{a._diag_id}" in warn[0].getMessage()
        assert "listed=True" in b.diag_state()
        a._diag_unregister_handle()
        b._diag_unregister_handle()
        assert "listed=False" in a.diag_state()


class TestReleaseSupersededDirect:
    """Rig Settings > OK replaces the controller: the old Direct one is closed first."""

    def _connected(self) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=1035, port="/dev/cu.test-port-2")
        ctrl._rig = MagicMock(error_status=0)
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_old_connected_direct_controller_is_closed(self) -> None:
        old, new = (
            self._connected(),
            HamlibDirectController(model_id=1035, port="/dev/cu.test-port-2"),
        )
        rig = old._rig
        assert release_superseded_direct(old, new) is True
        rig.close.assert_called_once()
        assert not old.is_connected

    def test_nothing_is_closed_when_it_is_still_the_live_controller(self) -> None:
        ctrl = self._connected()
        assert release_superseded_direct(ctrl, ctrl) is False
        assert ctrl.is_connected

    def test_a_controller_that_is_not_connected_or_not_direct_is_left_alone(self) -> None:
        idle = HamlibDirectController(model_id=1035, port="/dev/cu.test-port-2")
        assert release_superseded_direct(idle, object()) is False
        assert release_superseded_direct(None, object()) is False
        assert release_superseded_direct(MagicMock(), object()) is False


class _FakeIc910Rig:
    """Stand-in for a Hamlib Rig: records calls, rejects VFO_TX like a real
    IC-910H does (Hamlib error -1) while a write to the current VFO works."""

    def __init__(self, tx_ok: bool = False, curr_ok: bool = True) -> None:
        self.error_status = 0
        self.calls: list[tuple[str, int]] = []
        self._tx_ok = tx_ok
        self._curr_ok = curr_ok

    def set_freq(self, vfo: int, hz: int) -> None:
        self.calls.append(("set_freq", vfo))
        ok = self._tx_ok if vfo == 105 else self._curr_ok
        self.error_status = 0 if ok else -1

    def set_vfo(self, vfo: int) -> None:
        self.calls.append(("set_vfo", vfo))
        # A real rig reports an error for set_vfo(SUB); it must be ignored.
        self.error_status = -1 if vfo == 104 else 0


class TestIc910UlWriteFallback:
    """IC-910H (model 3044) rejects set_freq(VFO_TX) with Hamlib error -1 on
    every UL write (GitHub Issue #33). The UL write falls back to selecting
    Sub, writing the current VFO and selecting Main again."""

    def _make_ctrl(self, rig: _FakeIc910Rig) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=3044, port="/dev/null")
        ctrl._rig = rig
        fake_hamlib = MagicMock()
        fake_hamlib.RIG_VFO_MAIN = 103
        fake_hamlib.RIG_VFO_SUB = 104
        fake_hamlib.RIG_VFO_TX = 105
        fake_hamlib.RIG_VFO_CURR = 106
        ctrl._hamlib = fake_hamlib
        return ctrl

    def test_falls_back_to_sub_select_when_vfo_tx_is_rejected(self) -> None:
        rig = _FakeIc910Rig(tx_ok=False)
        ctrl = self._make_ctrl(rig)
        ctrl._write_satmode_ul_freq(rig, 145_850_000, "test")
        assert rig.calls == [
            ("set_freq", 105),  # VFO_TX: rejected
            ("set_vfo", 104),  # select Sub
            ("set_freq", 106),  # write the current VFO
            ("set_vfo", 103),  # back to Main
        ]
        assert ctrl._ul_write_method == "sub_select"

    def test_later_writes_skip_the_rejected_vfo_tx(self) -> None:
        rig = _FakeIc910Rig(tx_ok=False)
        ctrl = self._make_ctrl(rig)
        ctrl._write_satmode_ul_freq(rig, 145_850_000, "test")
        rig.calls.clear()
        ctrl._write_satmode_ul_freq(rig, 145_850_100, "test")
        assert rig.calls == [("set_vfo", 104), ("set_freq", 106), ("set_vfo", 103)]

    def test_keeps_vfo_tx_when_the_rig_accepts_it(self) -> None:
        rig = _FakeIc910Rig(tx_ok=True)
        ctrl = self._make_ctrl(rig)
        ctrl._write_satmode_ul_freq(rig, 145_850_000, "test")
        assert rig.calls == [("set_freq", 105)]
        assert ctrl._ul_write_method == "tx"

    def test_raises_when_no_method_works(self) -> None:
        rig = _FakeIc910Rig(tx_ok=False, curr_ok=False)
        ctrl = self._make_ctrl(rig)
        with pytest.raises(RigControlError):
            ctrl._write_satmode_ul_freq(rig, 145_850_000, "test")
        assert ctrl._ul_write_method is None

    def test_cross_band_doppler_write_reaches_the_sub_vfo(self) -> None:
        rig = _FakeIc910Rig(tx_ok=False)
        ctrl = self._make_ctrl(rig)
        ctrl._hamlib.RIG_VFO_A = 101
        ctrl._hamlib.RIG_VFO_B = 102
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        assert ctrl.set_vfo_frequencies(436_800_000.0, 145_850_000.0) is True
        assert ("set_freq", 106) in rig.calls
        assert ctrl._ul_write_method == "sub_select"


class TestHamlibTraceViaCrt:
    def test_not_used_off_windows(self) -> None:
        from rig.controller import _open_trace_file_via_crt

        with patch("rig.controller.sys.platform", "darwin"):
            assert _open_trace_file_via_crt(MagicMock(), "/tmp/x.log") is False


class TestLiveCtcssAutoReconnect:
    """Issue #37: a failed live mode/CTCSS change must auto-reconnect."""

    def _ctrl(self) -> HamlibDirectController:
        ctrl = HamlibDirectController(model_id=3081, port="/dev/null")
        ctrl._rig = MagicMock(error_status=0)
        ctrl._satmode_active = True
        with ctrl._lock:
            ctrl._state = RigState.CONNECTED
        return ctrl

    def test_failure_triggers_reconnect_and_no_error(self) -> None:
        ctrl = self._ctrl()

        def fail() -> None:
            ctrl._last_hamlib_error = "stage2: boom (Hamlib error -9)"

        ctrl._resend_mode_ctcss_via_rig = fail  # type: ignore[method-assign]
        ctrl.disconnect = MagicMock()  # type: ignore[method-assign]
        ctrl.connect = MagicMock(return_value=True)  # type: ignore[method-assign]
        with patch("rig.controller.time.sleep"):
            ctrl.apply_mode_ctcss_live("FM", "FM", 74.4)
        ctrl.disconnect.assert_called_once()
        ctrl.connect.assert_called_once()
        assert ctrl._pending_mode_ctcss is True

    def test_failed_reconnect_still_raises(self) -> None:
        ctrl = self._ctrl()

        def fail() -> None:
            ctrl._last_hamlib_error = "stage2: boom"

        ctrl._resend_mode_ctcss_via_rig = fail  # type: ignore[method-assign]
        ctrl.disconnect = MagicMock()  # type: ignore[method-assign]
        ctrl.connect = MagicMock(return_value=False)  # type: ignore[method-assign]
        with patch("rig.controller.time.sleep"), pytest.raises(RigControlError):
            ctrl.apply_mode_ctcss_live("FM", "FM", 74.4)


class TestConnectWaitsForPortLock:
    """Issue #37: Connect must not open COM while a disconnected-state
    mode/CTCSS write holds _port_lock."""

    def test_satmode_connect_waits_for_port_lock(self) -> None:
        import threading as _th

        ctrl = HamlibDirectController(model_id=3081, port="/dev/null")
        mock_rig = MagicMock(error_status=0)
        fake_hamlib = MagicMock()
        fake_hamlib.Rig.return_value = mock_rig
        opened = _th.Event()
        ctrl._port_lock.acquire()
        released = False
        try:
            with (
                patch.dict("sys.modules", {"Hamlib": fake_hamlib}),
                patch("rig.controller.HAMLIB_AVAILABLE", True),
                patch("rig.controller.time.sleep"),
                patch(
                    "rig.controller._open_rig_with_retry",
                    side_effect=lambda *a, **k: opened.set(),
                ),
            ):
                t = _th.Thread(target=ctrl.connect, daemon=True)
                t.start()
                assert not opened.wait(0.5)  # blocked while the lock is held
                ctrl._port_lock.release()
                released = True
                assert opened.wait(5.0)
                t.join(5.0)
        finally:
            if not released:
                ctrl._port_lock.release()


class TestSdrRigAdapterLoOffset:
    """LO offset: the hardware is parked off the signal, the pipeline target stays on it."""

    def _adapter(
        self, lo_hz: float, rate_hz: float = 4_000_000
    ) -> tuple[SdrRigAdapter, _FakeSdrDevice, _FakePipeline]:
        adapter = SdrRigAdapter()
        adapter.set_audio_params(sample_rate_hz=rate_hz, lo_offset_hz=lo_hz)
        dev = _FakeSdrDevice()
        pipeline = _FakePipeline(0.0)
        adapter._sdr_device = dev  # type: ignore[assignment]
        adapter._pipeline = pipeline  # type: ignore[assignment]
        return adapter, dev, pipeline

    def test_hardware_is_tuned_above_the_signal_but_target_is_the_signal(self) -> None:
        adapter, dev, pipeline = self._adapter(700_000)
        assert adapter.set_frequency(5_840_000_000.0) is True
        assert dev.writes == [5_840_700_000.0]
        assert pipeline.targets == [5_840_000_000.0]

    def test_zero_offset_is_unchanged(self) -> None:
        adapter, dev, _pipeline = self._adapter(0)
        adapter.set_frequency(5_840_000_000.0)
        assert dev.writes == [5_840_000_000.0]

    def test_offset_too_large_for_the_sample_rate_is_ignored(self) -> None:
        # 0.45 x 2 MHz = 900 kHz, so 1 MHz does not fit.
        adapter, dev, _pipeline = self._adapter(1_000_000, rate_hz=2_000_000)
        adapter.set_frequency(5_840_000_000.0)
        assert dev.writes == [5_840_000_000.0]

    def test_without_a_pipeline_the_offset_is_not_applied(self) -> None:
        # No digital correction to take it out again, so the LO must sit on the signal.
        adapter, dev, _pipeline = self._adapter(700_000)
        adapter._pipeline = None
        adapter.set_frequency(5_840_000_000.0)
        assert dev.writes == [5_840_000_000.0]


class TestSdrRigAdapterHwRetuneMargin:
    """The hardware is not retuned during a pass, even at 5.84 GHz (+-135 kHz Doppler)."""

    def _adapter(
        self, rate_hz: float, lo_hz: float = 0.0
    ) -> tuple[SdrRigAdapter, _FakeSdrDevice, _FakePipeline]:
        adapter = SdrRigAdapter()
        adapter.set_audio_params(sample_rate_hz=rate_hz, lo_offset_hz=lo_hz)
        dev = _FakeSdrDevice()
        pipeline = _FakePipeline(0.0)
        adapter._sdr_device = dev  # type: ignore[assignment]
        adapter._pipeline = pipeline  # type: ignore[assignment]
        return adapter, dev, pipeline

    def test_margin_scales_with_sample_rate_and_lo_offset(self) -> None:
        assert self._adapter(4_000_000, 700_000)[0]._hw_retune_margin_hz() == 550_000
        assert self._adapter(2_000_000)[0]._hw_retune_margin_hz() == 450_000
        # Never below the 50 kHz floor, even at a low sample rate.
        assert self._adapter(100_000)[0]._hw_retune_margin_hz() == 50_000

    def test_whole_pass_at_5840_mhz_needs_one_retune(self) -> None:
        adapter, dev, pipeline = self._adapter(2_000_000)
        nominal = 5_840_000_000.0
        # Doppler sweeps from +135 kHz (AOS) to -135 kHz (LOS).
        for k in range(0, 271):
            adapter.set_frequency(nominal + 135_000.0 - k * 1_000.0)
        assert len(dev.writes) == 1
        assert len(pipeline.targets) == 271

    def test_a_large_jump_still_retunes(self) -> None:
        adapter, dev, _pipeline = self._adapter(2_000_000)
        adapter.set_frequency(5_840_000_000.0)
        adapter.set_frequency(5_840_000_000.0 + 2_000_000.0)
        assert len(dev.writes) == 2


class TestAttachPipelineLoOffset:
    def test_offset_is_handed_to_the_pipeline(self) -> None:
        adapter = SdrRigAdapter()
        adapter.set_audio_params(sample_rate_hz=4_000_000, lo_offset_hz=700_000)
        pipeline = _FakePipeline()
        adapter.attach_pipeline(pipeline)  # type: ignore[arg-type]
        assert pipeline.lo_offsets == [700_000]

    def test_replay_gets_no_offset(self) -> None:
        adapter = SdrRigAdapter()
        adapter.set_audio_params(sample_rate_hz=4_000_000, lo_offset_hz=700_000)
        adapter._is_replay = True
        pipeline = _FakePipeline()
        adapter.attach_pipeline(pipeline)  # type: ignore[arg-type]
        assert pipeline.lo_offsets == [0.0]

    def test_offset_that_does_not_fit_the_rate_is_zero(self) -> None:
        adapter = SdrRigAdapter()
        adapter.set_audio_params(sample_rate_hz=1_000_000, lo_offset_hz=700_000)
        pipeline = _FakePipeline()
        adapter.attach_pipeline(pipeline)  # type: ignore[arg-type]
        assert pipeline.lo_offsets == [0.0]
