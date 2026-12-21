"""Tests for the wideband-power-versus-time analysis of an IQ recording."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from sdr.band_power import band_power_series, window_step
from sdr.recorder import _StreamingWavWriter

RATE = 200_000


def _recording(path: Path, lift_db: float, on: tuple[int, int], seconds: int = 30) -> None:
    """Noise plus a narrow strong line; noise in the +-30..80 kHz band is lifted during *on*."""
    rng = np.random.default_rng(1)
    w = _StreamingWavWriter(path, RATE)
    t = np.arange(RATE) / RATE
    for s in range(seconds):
        iq = (rng.standard_normal(RATE) + 1j * rng.standard_normal(RATE)) * 0.01
        iq = iq.astype(np.complex64) + 0.2 * np.exp(2j * np.pi * 5_000 * t).astype(np.complex64)
        if on[0] <= s < on[1]:
            # Extra wideband noise only in the signal band.
            spec = np.fft.fft(rng.standard_normal(RATE) + 1j * rng.standard_normal(RATE))
            f = np.fft.fftfreq(RATE, 1 / RATE)
            spec[(np.abs(f) < 30_000) | (np.abs(f) > 80_000)] = 0
            extra = np.fft.ifft(spec)
            extra *= 0.01 * np.sqrt(10 ** (lift_db / 10) - 1)
            iq = iq + extra.astype(np.complex64)
        w.write(iq)
    w.close()


def test_a_wideband_lift_shows_as_a_step_and_a_line_does_not(tmp_path: Path) -> None:
    path = tmp_path / "x.iq.wav"
    _recording(path, lift_db=1.0, on=(10, 20))
    res = band_power_series(path, signal_khz=(30, 80), ref_khz=(85, 95), step_s=1.0, duty=1.0)
    assert len(res.times_s) == 30
    step = window_step(res.times_s, res.signal_db, 10, 20)
    assert step is not None and 0.7 < step.delta_db < 1.3 and step.significance > 5
    # The reference band is not lifted, and the 5 kHz line (outside both bands) is ignored.
    ref_step = window_step(res.times_s, res.ref_db, 10, 20)
    assert ref_step is not None and abs(ref_step.delta_db) < 0.3


def test_no_signal_gives_no_significant_step(tmp_path: Path) -> None:
    path = tmp_path / "y.iq.wav"
    _recording(path, lift_db=0.0, on=(0, 0))
    res = band_power_series(path, signal_khz=(30, 80), ref_khz=(85, 95), step_s=1.0, duty=1.0)
    step = window_step(res.times_s, res.signal_db, 10, 20)
    assert step is not None and abs(step.significance) < 4


def test_window_step_needs_points_on_both_sides() -> None:
    t = np.arange(5.0)
    assert window_step(t, t, 0, 10) is None
