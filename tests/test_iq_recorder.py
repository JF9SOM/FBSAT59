"""Tests for the streaming IQ recorder (crash-safe WAV writing)."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sdr import recorder as rec_mod
from sdr.recorder import IQRecorder, _StreamingWavWriter


def _read_header(path: Path) -> tuple[int, int, int, int]:
    """Return (riff_size, sample_rate, channels, data_size) from a CF32 WAV."""
    raw = path.read_bytes()[:56]
    assert raw[:4] == b"RIFF" and raw[8:12] == b"WAVE"
    riff_size = struct.unpack("<I", raw[4:8])[0]
    fmt_tag, channels, rate = struct.unpack("<HHI", raw[20:28])
    assert fmt_tag == 3
    assert raw[36:40] == b"fact" and raw[48:52] == b"data"
    data_size = struct.unpack("<I", raw[52:56])[0]
    return riff_size, rate, channels, data_size


def test_stop_finalises_header_and_data(tmp_path: Path) -> None:
    rec = IQRecorder(save_dir=tmp_path)
    path = rec.start(sample_rate=250_000, norad=1, sat_name="T")
    iq = (np.arange(1000) + 1j * np.arange(1000)).astype(np.complex64)
    rec.put_samples(iq)
    rec.put_samples(iq)
    rec.stop()
    riff, rate, ch, data = _read_header(path)
    assert (rate, ch, data) == (250_000, 2, 2000 * 8)
    assert riff == 56 - 8 + data
    assert path.stat().st_size == 56 + data
    body = np.frombuffer(path.read_bytes()[56:], dtype=np.float32).reshape(-1, 2)
    assert body[5, 0] == 5.0 and body[5, 1] == 5.0


def test_no_samples_leaves_no_file(tmp_path: Path) -> None:
    rec = IQRecorder(save_dir=tmp_path)
    rec.start(sample_rate=250_000)
    rec.stop()
    assert list(tmp_path.iterdir()) == []


def test_data_survives_without_close(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A writer that is never closed (crash) still leaves data + a valid header."""
    monkeypatch.setattr(rec_mod, "_HEADER_REFRESH_S", 0.0)
    path = tmp_path / "crash.iq.wav"
    w = _StreamingWavWriter(path, 48_000)
    w.write(np.ones(800, dtype=np.float32))
    w.write(np.ones(800, dtype=np.float32))  # triggers a header refresh + flush
    _, rate, ch, data = _read_header(path)  # no close() called
    assert (rate, ch) == (48_000, 2)
    assert data == 1600 * 4


def test_cached_rotator_position_does_not_wait_for_io_lock() -> None:
    """get_cached_position() must return even while the I/O lock is held."""
    import threading

    from rig.controller import HamlibRotatorController

    ctrl = HamlibRotatorController(net_mode=True)
    with ctrl._lock:
        ctrl._rotor_state.azimuth_deg = 123.4
        ctrl._rotor_state.elevation_deg = 45.6
    result: list[float] = []
    with ctrl._io_lock:  # simulate a background transaction stuck on I/O

        def _read() -> None:
            result.append(ctrl.get_cached_position().azimuth_deg)

        t = threading.Thread(target=_read)
        t.start()
        t.join(timeout=2.0)
        assert not t.is_alive()
    assert result == [123.4]


def test_unchanged_sdr_settings_keep_the_live_adapter() -> None:
    from types import SimpleNamespace

    from ui.main_window import MainWindow

    live = SimpleNamespace(is_sdr=True, is_connected=True)
    cfg = {"device_label": "HackRF", "gain_db": 110}
    check: Any = MainWindow._sdr_adapter_unchanged
    assert check(live, dict(cfg), dict(cfg))
    assert not check(live, dict(cfg), {**cfg, "gain_db": 40})
    assert not check(live, None, dict(cfg))
    assert not check(SimpleNamespace(is_sdr=True, is_connected=False), dict(cfg), dict(cfg))
    assert not check(SimpleNamespace(is_sdr=False, is_connected=True), dict(cfg), dict(cfg))
    assert not check(None, dict(cfg), dict(cfg))


def _block(n: int, amp: float, clipped_frac: float) -> np.ndarray:
    iq = np.full(n, amp + 0j, dtype=np.complex64)
    iq[: int(n * clipped_frac)] = 1.0 + 0j
    return iq


def test_clipping_is_measured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = IQRecorder(save_dir=tmp_path)
    rec.start(sample_rate=250_000)
    t = [100.0]
    monkeypatch.setattr(rec_mod.time, "monotonic", lambda: t[0])
    rec._clip_bucket_start = t[0]
    for _ in range(3):  # three 1 s buckets with 10 % of samples at full scale
        rec.put_samples(_block(1000, 0.1, 0.10))
        t[0] += 1.0
        rec.put_samples(_block(1000, 0.1, 0.10))
    rec.stop()
    assert 0.09 < rec.clip_fraction_recent < 0.11
    assert 0.09 < rec.clip_fraction_max < 0.11
    assert 0.09 < rec.clip_fraction_average < 0.11


def test_clean_signal_reports_no_clipping(tmp_path: Path) -> None:
    rec = IQRecorder(save_dir=tmp_path)
    rec.start(sample_rate=250_000)
    rec.put_samples(_block(1000, 0.1, 0.0))
    rec.stop()
    assert rec.clip_fraction_average == 0.0 and rec.clip_fraction_max == 0.0


def _tone(freq: float, rate: float, n: int) -> np.ndarray:
    t = np.arange(n) / rate
    return np.exp(2j * np.pi * freq * t).astype(np.complex64)


def test_decimator_keeps_in_band_tone_and_removes_alias() -> None:
    d = rec_mod._Decimator(4)  # 1 MS/s -> 250 kS/s
    keep = d.process(_tone(20_000, 1_000_000, 200_000))
    keep = keep[200:]  # skip the filter start-up
    assert 0.95 < np.abs(keep).mean() < 1.05
    d2 = rec_mod._Decimator(4)
    alias = d2.process(_tone(240_000, 1_000_000, 200_000))[200:]  # would fold into band
    assert np.abs(alias).mean() < 0.01  # > 40 dB down


def test_decimator_is_continuous_across_blocks() -> None:
    x = _tone(30_000, 1_000_000, 50_000)
    whole = rec_mod._Decimator(4).process(x)
    d = rec_mod._Decimator(4)
    parts = [d.process(x[i : i + 777]) for i in range(0, len(x), 777)]
    joined = np.concatenate(parts)
    n = min(len(whole), len(joined))
    assert np.allclose(whole[:n], joined[:n], atol=1e-4)


def test_recorder_decimates_to_requested_bandwidth(tmp_path: Path) -> None:
    rec = IQRecorder(save_dir=tmp_path)
    path = rec.start(sample_rate=250_000, input_rate=1_000_000.0)
    rec.put_samples(_tone(20_000, 1_000_000, 100_000))
    rec.stop()
    _, rate, _, data = _read_header(path)
    assert rate == 250_000
    assert 24_000 < data // 8 <= 25_000  # ~100k samples / 4


def test_recorder_rate_when_ratio_is_not_an_integer(tmp_path: Path) -> None:
    rec = IQRecorder(save_dir=tmp_path)
    path = rec.start(sample_rate=250_000, input_rate=1_400_000.0)  # factor 5 -> 280 kS/s
    rec.put_samples(_tone(20_000, 1_400_000, 70_000))
    rec.stop()
    assert _read_header(path)[1] == 280_000


def test_recorder_never_records_wider_than_the_stream(tmp_path: Path) -> None:
    rec = IQRecorder(save_dir=tmp_path)
    path = rec.start(sample_rate=1_000_000, input_rate=250_000.0)
    rec.put_samples(_tone(20_000, 250_000, 5_000))
    rec.stop()
    assert _read_header(path)[1] == 250_000


def _write_capped_header(path: Path, rate: int, n_frames: int) -> np.ndarray:
    """A recorder-style WAV whose data size field holds the 0xFFFFFFFF "to end of file" value."""
    iq = (np.arange(n_frames) + 1j * (np.arange(n_frames) + 0.5)).astype(np.complex64)
    w = _StreamingWavWriter(path, rate)
    w.write(iq)
    w.close()
    raw = bytearray(path.read_bytes())
    raw[52:56] = struct.pack("<I", 0xFFFFFFFF)
    path.write_bytes(bytes(raw))
    return iq


def test_wav_info_reads_past_4gib_when_size_field_is_capped(tmp_path: Path) -> None:
    from comms.telemetry.iq_wav import read_wav_info

    path = tmp_path / "big.iq.wav"
    _write_capped_header(path, 1_000_000, 8)
    frames = (4 * 2**30) // 8 + 1000  # more than the 32-bit size field can hold
    with open(path, "r+b") as f:
        f.truncate(56 + frames * 8)  # sparse: takes no disk space
    info = read_wav_info(path)
    assert info.frames == frames
    assert info.sample_rate == 1_000_000


def test_file_device_loads_capped_header_file(tmp_path: Path) -> None:
    from sdr.file_device import SdrFileDevice

    path = tmp_path / "99_X_20261219T060000Z.iq.wav"
    iq = _write_capped_header(path, 250_000, 500)
    dev = SdrFileDevice(path)
    assert dev.sample_rate == 250_000
    assert np.array_equal(dev._samples, iq)


def test_record_bandwidths_offer_2_and_4_mhz_and_never_exceed_the_stream(tmp_path: Path) -> None:
    from ui.sdr_control_widget import _REC_BANDWIDTHS

    offered = [hz for _label, hz in _REC_BANDWIDTHS]
    assert 2_000_000 in offered and 4_000_000 in offered
    rec = IQRecorder(save_dir=tmp_path)
    # A 2 MHz stream asked to record 4 MHz is written at the stream's own 2 MHz.
    path = rec.start(sample_rate=4_000_000, norad=1, sat_name="T", input_rate=2_000_000)
    rec.put_samples(np.zeros(100, dtype=np.complex64))
    rec.stop()
    assert _read_header(path)[1] == 2_000_000
    # A 4 MHz stream asked for 2 MHz is decimated by 2.
    path = rec.start(sample_rate=2_000_000, norad=2, sat_name="T", input_rate=4_000_000)
    rec.put_samples(np.zeros(4000, dtype=np.complex64))
    rec.stop()
    assert _read_header(path)[1] == 2_000_000
