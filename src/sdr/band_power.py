"""Wideband power versus time for an IQ recording ("is a wide signal there?").

A wide, weak signal (e.g. OrigamiSat-2's 500 kbps BPSK, 1.5 MHz wide) does not show
as a line in a waterfall: it only lifts the noise floor across its band by a small
amount. Averaging over a second gives a very small statistical error, so a lift of
a few tenths of a dB shows up as a step when the transmission starts or stops.

The level of each band is the *median* of its FFT-bin powers (scaled by 1/ln 2 to a
mean), so narrow lines such as the HackRF's LO spike do not disturb it, while a
signal that lifts every bin of the band does.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from comms.telemetry.iq_wav import read_wav_info

_FFT = 1024


@dataclass
class BandPowerSeries:
    """Result of band_power_series(): one value per *step_s* seconds of the recording."""

    sample_rate: float
    times_s: np.ndarray  # centre of each window, seconds from the start of the file
    signal_db: np.ndarray  # level of the signal band, dB (arbitrary reference)
    ref_db: np.ndarray  # level of the reference band, dB (same reference)


def _band_mask(freqs: np.ndarray, band_khz: tuple[float, float]) -> np.ndarray:
    """Bins whose |frequency| lies within *band_khz* (both sidebands)."""
    lo, hi = band_khz[0] * 1e3, band_khz[1] * 1e3
    mask: np.ndarray = (np.abs(freqs) >= lo) & (np.abs(freqs) <= hi)
    return mask


def _level_db(psd: np.ndarray, mask: np.ndarray) -> float:
    """Median-based band level in dB (robust to narrow lines)."""
    return float(10.0 * math.log10(max(np.median(psd[mask]) / math.log(2.0), 1e-30)))


def band_power_series(
    path: Path,
    signal_khz: tuple[float, float],
    ref_khz: tuple[float, float],
    step_s: float = 1.0,
    duty: float = 0.25,
    progress: Callable[[float], None] | None = None,
) -> BandPowerSeries:
    """Signal-band and reference-band levels, one point per *step_s* seconds.

    *signal_khz* and *ref_khz* are (low, high) offsets from the file centre, applied
    to both sidebands. Only the first *duty* fraction of every step is analysed (the
    rest is skipped), which keeps a 10-minute 2 MHz recording to well under a minute.
    """
    info = read_wav_info(path)
    rate = info.sample_rate
    if info.frames <= 0 or not info.float_samples:
        raise ValueError("a float32 I/Q WAV with data is needed")
    step = int(step_s * rate)
    take = max(_FFT * 4, int(step * duty)) // _FFT * _FFT
    freqs = np.fft.fftfreq(_FFT, 1.0 / rate)
    sig_mask = _band_mask(freqs, signal_khz)
    ref_mask = _band_mask(freqs, ref_khz)
    if not sig_mask.any() or not ref_mask.any():
        raise ValueError("a band holds no FFT bins at this sample rate")
    window = np.hanning(_FFT).astype(np.float32)
    mm = np.memmap(
        path, dtype=np.complex64, mode="r", offset=info.data_offset, shape=(info.frames,)
    )
    n_steps = info.frames // step
    times, sig, ref = [], [], []
    for k in range(n_steps):
        x = np.nan_to_num(np.asarray(mm[k * step : k * step + take]))
        frames = x.reshape(-1, _FFT) * window
        psd = (np.abs(np.fft.fft(frames, axis=1)) ** 2).mean(axis=0)
        times.append((k + 0.5) * step_s)
        sig.append(_level_db(psd, sig_mask))
        ref.append(_level_db(psd, ref_mask))
        if progress is not None:
            progress((k + 1) / n_steps)
    return BandPowerSeries(rate, np.array(times), np.array(sig), np.array(ref))


@dataclass
class StepResult:
    """Mean level inside a window minus outside it."""

    delta_db: float
    sigma_db: float  # standard error of delta_db (from the scatter of the points)

    @property
    def significance(self) -> float:
        """delta / sigma: above about 5 the step is unlikely to be chance."""
        return self.delta_db / self.sigma_db if self.sigma_db > 0 else 0.0


def window_step(
    times_s: np.ndarray, level_db: np.ndarray, start_s: float, end_s: float
) -> StepResult | None:
    """Level inside [start_s, end_s] minus the level outside it, or None if either is empty."""
    inside = (times_s >= start_s) & (times_s <= end_s)
    outside = ~inside
    if inside.sum() < 3 or outside.sum() < 3:
        return None
    a, b = level_db[inside], level_db[outside]
    sigma = math.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))
    return StepResult(float(a.mean() - b.mean()), sigma)
