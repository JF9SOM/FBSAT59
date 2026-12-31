"""Tests for the wideband raw I/Q recorder and the Iridium tab (no SDR hardware needed)."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

from sdr import raw_recorder
from sdr.device import SdrDeviceInfo
from sdr.raw_recorder import RawIqRecorder, estimate_bytes
from ui import iridium_tab


class _FakeDevice:
    """Stands in for SdrDevice: yields fixed-size raw chunks."""

    opened = False
    raw_started = False
    settings: dict[str, Any] = {}

    def __init__(self, info: SdrDeviceInfo) -> None:
        self.overflow_count = 0
        self.closed = False
        type(self).settings = {}

    def set_sample_rate(self, hz: float) -> bool:
        type(self).settings["rate"] = hz
        return True

    def set_center_freq(self, hz: float) -> bool:
        type(self).settings["center"] = hz
        return True

    def set_gain_db(self, db: float) -> bool:
        type(self).settings["gain"] = db
        return True

    def set_bias_tee(self, on: bool) -> bool:
        type(self).settings["bias"] = on
        return True

    def open(self) -> bool:
        return True

    def start_raw_stream(self) -> bool:
        return True

    def read_raw(self, num_samples: int = 262144) -> bytes | None:
        time.sleep(0.001)
        return bytes(range(256)) * 16  # 4096 bytes

    def stop_stream(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def _info() -> SdrDeviceInfo:
    return SdrDeviceInfo(driver="hackrf", label="HackRF One", serial="", hardware="")


def test_estimate_bytes() -> None:
    assert estimate_bytes(10_000_000, 60) == 1_200_000_000


def test_recorder_writes_exact_length(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(raw_recorder, "SdrDevice", _FakeDevice)
    monkeypatch.setattr(raw_recorder, "DISK_RESERVE_BYTES", 0)
    rec = RawIqRecorder(_info())
    out = tmp_path / "t.ci8"
    # 10 kHz "sample rate" for 1 s = 20000 bytes; chunks are 4096 bytes
    assert rec.start(out, center_hz=1.622e9, sample_rate_hz=10_000, gain_db=60, duration_s=1.0)
    deadline = time.monotonic() + 5
    while not rec.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    assert rec.finished and not rec.error
    assert out.stat().st_size == 20_000  # trimmed to the requested length
    assert _FakeDevice.settings["rate"] == 10_000
    assert _FakeDevice.settings["center"] == 1.622e9


def test_recorder_stop_early(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(raw_recorder, "SdrDevice", _FakeDevice)
    monkeypatch.setattr(raw_recorder, "DISK_RESERVE_BYTES", 0)
    rec = RawIqRecorder(_info())
    assert rec.start(
        tmp_path / "s.ci8", center_hz=1.622e9, sample_rate_hz=1e6, gain_db=40, duration_s=3600
    )
    time.sleep(0.1)
    rec.stop()
    assert rec.finished
    assert 0 < rec.bytes_written < estimate_bytes(1e6, 3600)


def test_recorder_refuses_without_disk_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(raw_recorder, "SdrDevice", _FakeDevice)
    rec = RawIqRecorder(_info())
    # 10 Msps for 100 years cannot fit anywhere
    ok = rec.start(
        tmp_path / "x.ci8",
        center_hz=1.622e9,
        sample_rate_hz=10e6,
        gain_db=40,
        duration_s=3.15e9,
    )
    assert not ok and "disk space" in rec.error


def test_filename_records_frequency_and_rate() -> None:
    name = iridium_tab.recording_filename(
        1.622e9, 10e6, datetime(2026, 12, 15, 10, 30, 0, tzinfo=UTC)
    )
    assert name == "iridium_20261215_103000_1622.000M_10Msps.ci8"


def test_device_info_requires_enabled_sdr() -> None:
    assert iridium_tab.device_info_from_settings({}) is None
    assert iridium_tab.device_info_from_settings({"enabled": False}) is None
    info = iridium_tab.device_info_from_settings(
        {"enabled": True, "device_label": "HackRF One", "device_args": {"driver": "hackrf"}}
    )
    assert info is not None and info.driver == "hackrf"


def test_remote_hackrf_is_recognised_as_hackrf() -> None:
    info = iridium_tab.device_info_from_settings(
        {
            "enabled": True,
            "device_args": {
                "driver": "remote",
                "remote": "192.0.2.1:55132",
                "remote:driver": "hackrf",
            },
        }
    )
    assert info is not None and info.hardware_driver == "hackrf"
    assert SdrDeviceInfo("remote", "x", "", "", {}).hardware_driver == "remote"


def test_tab_builds_and_updates_estimate(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(iridium_tab, "load_sdr_settings", lambda: {})
    tab = iridium_tab.IridiumTab()
    qtbot.addWidget(tab)
    assert "2.4 GB" in tab._lbl_estimate.text()  # 2 min at 10 Msps
    tab._spin_minutes.setValue(10)
    assert "12.0 GB" in tab._lbl_estimate.text()
    tab._on_record()  # no SDR configured: must not start anything
    assert tab._recorder is None
