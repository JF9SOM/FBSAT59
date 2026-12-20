"""SSTV decoder -- Robot36 and PD120 (the modes amateur satellites use).

A streaming decoder: audio comes in through push_samples() in chunks of any size
and images are decoded line by line as the signal goes by. It is verified
against pySSTV (an independent encoder) in tests/test_sstv_decoder.py.

How it works
------------
1. Frequency: the audio is mixed to complex baseband around 1700 Hz, low-passed
   and FM-discriminated (a streaming filter, so chunk boundaries are invisible),
   giving one frequency estimate per audio sample (1100-2300 Hz carries the
   picture; 1200 Hz is sync).
2. Start of an image: the VIS header (300 ms 1900 Hz leader, 10 ms 1200 Hz break,
   300 ms leader, start bit, 7 data bits + even parity at 1100/1300 Hz, stop bit)
   names the mode and gives the timing of the first line. When the header was
   missed (a weak signal, a recording that starts mid-image) a run of sync pulses
   spaced exactly one line period apart starts the image instead.
3. Lines: every line's 1200 Hz sync pulse is located near where the previous
   line predicts it, and the line is re-timed to it -- so a sound card whose clock
   is a little off (slant) does not skew the picture. Pixels are the mean
   frequency over each pixel's time slot (much less noise than sampling one
   instant), mapped 1500 Hz = black ... 2300 Hz = white.
4. Colour: JFIF YCbCr, as pySSTV and most SSTV software use. Robot36 sends R-Y on
   even lines and B-Y on odd ones (half the vertical chroma resolution); PD120
   sends Y, R-Y, B-Y, Y for two picture rows per radio line.
5. A fade does not end an image: a line whose pulse cannot be found is placed by the
   previous lines' timing (the sender's clock is steady), and a weaker second search
   (lowest mean frequency over a pulse length) rescues pulses the threshold search
   misses. The noise on a weak FM signal is clicks, so the audio goes through a short
   median filter and the frequency estimates are clipped to the SSTV band. Lines are
   placed on a straight line fitted through the recent sync pulses (the sender's clock
   is steady), pixels are smoothed more the noisier the line is (the spread of the flat
   sync pulse measures it), and the chroma of a noisy line is pulled towards neutral.
6. An image ends when its last line is decoded, or -- if the signal is lost -- after
   about 6 s without a sync pulse (the picture so far is kept), or when the decoder
   is stopped.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

import numpy as np
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

try:
    from scipy import ndimage as _ndi
    from scipy import signal as _sp

    _SCIPY: bool = True
except ImportError:
    _ndi = None
    _sp = None
    _SCIPY = False

FREQ_SYNC = 1200.0
FREQ_BLACK = 1500.0
FREQ_WHITE = 2300.0
FREQ_LEADER = 1900.0
_FREQ_RANGE = FREQ_WHITE - FREQ_BLACK

# Frequency-estimation front end
_MIX_HZ = 1700.0  # centre of the 1100-2300 Hz band
# Narrow enough to reject noise (at 12 dB audio SNR a 1000 Hz cutoff gives ~25 % less error than
# 1300 Hz, ~40 % less than 2200 Hz), wide enough for the 1100-2300 Hz tones around the mixer.
_LP_CUTOFF_HZ = 1000.0
_LP_TAPS = 255

# VIS header (ms)
_LEADER_MS = 300.0
_BREAK_MS = 10.0
_VIS_BIT_MS = 30.0
_VIS_TOTAL_MS = 10 * _VIS_BIT_MS  # start bit + 8 data/parity bits + stop bit
_MIN_LEADER_MS = 200.0

# Lines
_SYNC_SEARCH_BEFORE_MS = 12.0
_SYNC_SEARCH_AFTER_MS = 20.0
# Time without a sync pulse before the image is given up. A fade of a second or two is common on
# a satellite pass; the sender's line clock is steady, so the lines are placed by prediction and
# the picture picks up again when the pulses return. Only a longer loss ends the image.
_MAX_MISSED_SYNC_S = 6.0
_MIN_PARTIAL_LINES = 5  # a lost/stopped image is kept only if at least this many lines came in
_FALLBACK_PULSES = 5  # consecutive equally spaced sync pulses that start an image without a VIS

# Noise handling: frequency estimates are clipped to this range (sync 1200 ... white 2300 Hz).
_CLIP_LO_HZ = 1000.0
_CLIP_HI_HZ = 2500.0
# Line timing: every line is placed on a straight line fitted through the last _FIT_HISTORY
# sync pulses (needs _FIT_MIN_PULSES of them over _FIT_MIN_SPAN_LINES lines); a pulse more than
# _FIT_TOLERANCE_MS from that line is taken for noise.
_FIT_HISTORY = 40
_FIT_MIN_PULSES = 8
_FIT_MIN_SPAN_LINES = 10
_FIT_TOLERANCE_MS = 2.0
_FIT_INLIER_MS = 1.0  # points further than this from the fitted line are left out of it
_FIT_MIN_INLIERS = 6
# Before the fit exists, a found pulse is used only if it is this close to where the previous
# line predicts it (the VIS stop bit, 1200 Hz like a pulse, is ~9 ms away from the real one).
_EARLY_SYNC_TOLERANCE_MS = 3.0
# Pixel smoothing follows the noise. The sync pulse is a flat 1200 Hz, so its spread measures
# the noise of each line (about 55 Hz on a clean signal, 100-350 Hz on a weak one); above
# _NOISE_CLEAN_HZ the frequency estimates get a median filter of that much longer window, so a
# strong signal keeps its sharpness and a weak one is smoothed instead of speckled.
_NOISE_CLEAN_HZ = 70.0
_MEDIAN_MS_PER_HZ = 0.02
_PIXEL_MEDIAN_MAX_MS = 1.5
_NOISE_SMOOTHING = 0.4  # weight of the newest line in the running noise estimate
# Colour differences are the first thing noise ruins (a speckle of random hues). When a line is
# noisy its chroma is pulled towards neutral: the gain is 1 on a clean line and falls with the
# square of the excess noise, 1 / (1 + (excess / _CHROMA_NOISE_SCALE_HZ)^2), but not below this.
_CHROMA_NOISE_SCALE_HZ = 150.0
_CHROMA_MIN_GAIN = 0.3
# Weak-signal sync search (see SstvDecoder._locate_sync_weak)
_WEAK_SYNC_MAX_MEAN_HZ = 1400.0  # a 1200 Hz pulse in noise; black picture is 1500 Hz
_WEAK_SYNC_MAX_SHIFT_MS = 4.0  # sound-card clocks drift far less than this per line
# Weak-signal image start (see SstvDecoder._find_periodic_start): when neither a VIS header nor a
# train of clean sync pulses can be read, the audio frequency is folded at the line period and a
# periodic sync dip that stands out of the noise starts the image.
_PERIODIC_WINDOW_S = 10.0  # audio kept (and searched) while idle
_PERIODIC_INTERVAL_S = 1.0  # how often the search runs
_PERIODIC_BIN_MS = 0.5
_PERIODIC_PERIOD_SPAN = 0.004  # line period searched: nominal +-0.4 % (sound-card clock error)
_PERIODIC_PERIOD_STEP_BINS = 0.004  # period grid step (phase drift over ~70 lines stays < 1 bin)
_PERIODIC_MIN_DEPTH_HZ = 150.0  # the dip must be at least this far below the picture level
_PERIODIC_MAX_SYNC_HZ = 1550.0  # and its mean frequency must look like sync, not picture
# A weak-start image ends when the mean dip of the last _PERIODIC_LOST_LINES lines falls below
# this fraction of the dip it was found with (or this floor).
_PERIODIC_LOST_LINES = 30  # 4.5 s: a fade of a second or two must not end the picture
_PERIODIC_LOST_FRACTION = 0.25
_PERIODIC_LOST_MIN_HZ = 50.0
# The picture starts at the first line from which the mean dip of the next _PERIODIC_START_LINES
# lines reaches this fraction of the folded dip (or the floor): not in the noise before the signal.
_PERIODIC_START_LINES = 8
_PERIODIC_START_FRACTION = 0.5
_PERIODIC_START_MIN_HZ = 100.0
_PERIODIC_MIN_LINES = 45  # lines of signal in the window before the picture is started
# Tracking the dip of a weak-start image: search +-_PERIODIC_TRACK_MS around the predicted pulse,
# fit a line through the last _PERIODIC_FIT_HISTORY positions (outliers beyond
# _PERIODIC_FIT_INLIER_MS are dropped); the fit is used once it has _PERIODIC_FIT_MIN_POINTS points.
_PERIODIC_TRACK_MS = 3.0
_PERIODIC_FIT_HISTORY = 80
_PERIODIC_FIT_INLIER_MS = 1.2
_PERIODIC_FIT_MIN_POINTS = 24
_PERIODIC_MIN_SIGMAS = 10.0  # dip depth in robust standard deviations of the folded profile


@dataclass(frozen=True)
class _Mode:
    """Timing and geometry of one SSTV mode."""

    name: str
    vis: int
    width: int
    height: int  # picture rows
    line_ms: float  # one radio line
    sync_ms: float
    radio_lines: int


ROBOT36 = _Mode("Robot36", 8, 320, 240, 150.0, 9.0, 240)
PD120 = _Mode("PD120", 95, 640, 496, 508.48, 20.0, 248)
_MODES = {m.vis: m for m in (ROBOT36, PD120)}

# Robot36 line: sync 9, porch 3, Y 88, separator 4.5, porch 1.5, chroma 44 (ms)
_R36_Y_START_MS = 9.0 + 3.0
_R36_Y_MS = 88.0
_R36_SEP_MS = 4.5
_R36_C_START_MS = _R36_Y_START_MS + _R36_Y_MS + _R36_SEP_MS + 1.5
_R36_C_MS = 44.0
_R36_CHROMA_WIDTH = 160

# PD120 line: sync 20, porch 2.08, then Y(even row), R-Y, B-Y, Y(odd row), 121.6 ms each
_PD_START_MS = 20.0 + 2.08
_PD_SCAN_MS = 121.6


def _to_pixel(freq_hz: np.ndarray) -> np.ndarray:
    """Frequency (Hz) -> 0..255 (1500 Hz black, 2300 Hz white)."""
    pixels: np.ndarray = np.clip((freq_hz - FREQ_BLACK) / _FREQ_RANGE * 255.0, 0.0, 255.0)
    return pixels


def _runs(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Start and end (exclusive) indices of the runs of True in *mask*."""
    d = np.diff(np.concatenate(([0], mask.astype(np.int8), [0])))
    return np.flatnonzero(d == 1), np.flatnonzero(d == -1)


class _FreqDemod:
    """Streaming audio -> instantaneous frequency (Hz), one value per input sample.

    The output is delayed by the FIR's group delay, which is removed by dropping
    that many leading samples, so output sample k belongs to input sample k.
    """

    def __init__(self, sample_rate: int) -> None:
        self._rate = float(sample_rate)
        self._taps = _sp.firwin(_LP_TAPS, _LP_CUTOFF_HZ, fs=self._rate).astype(np.float64)
        self._delay = (_LP_TAPS - 1) // 2
        self._zi = np.zeros(_LP_TAPS - 1, dtype=np.complex128)
        self._n = 0  # input samples seen (mixer phase)
        self._skip = self._delay  # leading outputs still to drop
        self._prev = 0j
        # a 5-sample median (at 44.1/48 kHz) removes the clicks of a weak FM signal, which a
        # low-pass would smear over many samples; below ~25 kHz it would blur the tones, so off
        self._med = int(self._rate // 10000) | 1 if self._rate >= 25000.0 else 1
        self._tail = np.zeros(0, dtype=np.float64)  # last med-1 input samples

    def _despike(self, audio: np.ndarray) -> np.ndarray:
        """Streaming median filter. Only samples with full context are returned, so the output
        runs (med // 2) samples behind the input -- under 0.1 ms, far below SSTV timing."""
        if self._med <= 1:
            return audio
        joined = np.concatenate((self._tail, audio))
        self._tail = joined[-(self._med - 1) :]
        if len(joined) < self._med:
            return np.zeros(0, dtype=np.float64)
        half = self._med // 2
        out: np.ndarray = _sp.medfilt(joined, self._med)[half : len(joined) - half]
        return out

    def process(self, audio: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(frequency in Hz, weight) per sample; the weight is the signal power there."""
        audio = self._despike(audio.astype(np.float64))
        n = np.arange(self._n, self._n + len(audio))
        self._n += len(audio)
        mixed = audio * np.exp(-2j * np.pi * _MIX_HZ * n / self._rate)
        filtered, self._zi = _sp.lfilter(self._taps, [1.0], mixed, zi=self._zi)
        shifted = np.concatenate(([self._prev], filtered))
        self._prev = filtered[-1] if len(filtered) else self._prev
        step = shifted[1:] * np.conj(shifted[:-1])
        freq = _MIX_HZ + np.angle(step) * self._rate / (2 * np.pi)
        weight = np.abs(step)
        if self._skip:
            drop = min(self._skip, len(freq))
            self._skip -= drop
            freq = freq[drop:]
            weight = weight[drop:]
        # Click noise on a weak signal gives estimates far outside the SSTV band; clipped, one
        # spike no longer drags the average over a whole pixel or sync pulse.
        clipped: np.ndarray = np.clip(freq, _CLIP_LO_HZ, _CLIP_HI_HZ).astype(np.float32)
        return clipped, weight.astype(np.float32)


class _FreqBuffer:
    """Growing array of frequency estimates addressed by absolute sample index."""

    def __init__(self) -> None:
        self._data = np.zeros(1 << 16, dtype=np.float32)
        self._wdata = np.zeros(1 << 16, dtype=np.float32)  # weight (signal power) per sample
        self._head = 0  # index in _data of the oldest kept sample
        self._len = 0  # kept samples
        self._base = 0  # absolute index of _data[_head]

    @property
    def end(self) -> int:
        """Absolute index one past the newest sample."""
        return self._base + self._len

    @property
    def start(self) -> int:
        """Absolute index of the oldest sample still held."""
        return self._base

    def append(self, values: np.ndarray, weights: np.ndarray) -> None:
        tail = self._head + self._len
        if tail + len(values) > len(self._data):
            # compact to the front, growing if the kept samples themselves need more room
            capacity = max(len(self._data), 2 * (self._len + len(values)))
            grown = np.zeros(capacity, dtype=np.float32)
            grown[: self._len] = self._data[self._head : tail]
            wgrown = np.zeros(capacity, dtype=np.float32)
            wgrown[: self._len] = self._wdata[self._head : tail]
            self._data, self._wdata = grown, wgrown
            self._head = 0
            tail = self._len
        self._data[tail : tail + len(values)] = values
        self._wdata[tail : tail + len(values)] = weights
        self._len += len(values)

    def view(self, a: int, b: int) -> np.ndarray:
        """Samples [a, b) (clipped to what is held)."""
        a = max(a, self._base)
        b = min(b, self.end)
        if b <= a:
            return np.zeros(0, dtype=np.float32)
        lo = self._head + (a - self._base)
        return self._data[lo : lo + (b - a)]

    def weights(self, a: int, b: int) -> np.ndarray:
        """Weights of samples [a, b), same clipping as view()."""
        a = max(a, self._base)
        b = min(b, self.end)
        if b <= a:
            return np.zeros(0, dtype=np.float32)
        lo = self._head + (a - self._base)
        return self._wdata[lo : lo + (b - a)]

    def trim(self, before: int) -> None:
        """Forget samples older than absolute index *before*."""
        drop = min(max(before - self._base, 0), self._len)
        self._head += drop
        self._base += drop
        self._len -= drop


class SstvDecoder(QObject):
    """Decode SSTV images from streaming audio.

    Signals
    -------
    line_received(line_number, QImage)
        Emitted after each decoded line for progressive display.
    image_complete(QImage, str)
        Emitted when an image is finished (or given up on with most of it in
        hand). Second arg is the mode name.
    mode_detected(str)
        Emitted when the mode of a new image is identified.
    status_changed(str)
        Short human-readable status string.
    """

    line_received: Signal = Signal(int, object)
    image_complete: Signal = Signal(object, str)
    mode_detected: Signal = Signal(str)
    status_changed: Signal = Signal(str)

    def __init__(self, sample_rate: int = 44100, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.RLock()
        self._active = False
        self._rate = int(sample_rate)
        self._reset_state()

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    @property
    def sample_rate(self) -> int:
        return self._rate

    def start(self) -> None:
        """Begin accepting audio."""
        with self._lock:
            self._reset_state()
            self._active = True
        self.status_changed.emit("Listening for SSTV signal…")

    def stop(self) -> None:
        """Stop; an image in progress is kept (emitted) if enough of it arrived."""
        pending: tuple[QImage, str] | None = None
        with self._lock:
            if self._active and self._mode is not None:
                pending = self._finish_image(partial=True)
            self._active = False
            self._reset_state()
        if pending is not None:
            self.image_complete.emit(*pending)
        self.status_changed.emit("Stopped")

    def set_sample_rate(self, rate: int) -> None:
        """Change the audio sample rate (the source changed); starts a fresh search."""
        with self._lock:
            active = self._active
            self._rate = int(rate)
            self._reset_state()
            self._active = active

    def push_samples(self, samples: np.ndarray) -> None:
        """Receive audio (float32/float64, mono or (n, channels)), any chunk size.

        Safe to call from any thread. Images are decoded inline; signals are
        emitted after the internal lock is released.
        """
        if not _SCIPY:
            return
        events: list[tuple[str, tuple[Any, ...]]] = []
        with self._lock:
            if not self._active:
                return
            mono = np.asarray(samples, dtype=np.float64)
            if mono.ndim == 2:
                mono = mono.mean(axis=1)
            if len(mono) == 0:
                return
            self._buf.append(*self._demod.process(mono))
            self._advance(events)
        for name, args in events:
            getattr(self, name).emit(*args)

    # ------------------------------------------------------------------ #
    # State
    # ------------------------------------------------------------------ #

    def _reset_state(self) -> None:
        self._demod: _FreqDemod = _FreqDemod(self._rate) if _SCIPY else None  # type: ignore[assignment]
        self._buf = _FreqBuffer()
        self._search_from = 0  # abs index: nothing before this can start an image
        self._weak_from = 0  # abs index: nothing before this can start an image without a VIS
        self._weak_checked = 0  # abs index of the newest sample the periodic search has seen
        self._periodic: tuple[float, float] | None = None
        self._periodic_origin = 0.0
        self._dips: list[float] = []
        self._periodic_hist: list[tuple[int, float]] = []
        self._mode: _Mode | None = None
        self._origin = 0.0  # abs sample index (float) where the next line's sync pulse should start
        self._line = 0
        self._missed = 0
        self._decoded = 0
        self._noise_hz = 0.0  # running noise estimate of the picture being decoded
        self._sync_history: list[tuple[int, float]] = []  # (line, sync position) of found pulses
        self._y: np.ndarray | None = None  # float (rows, width) luma
        self._cr: np.ndarray | None = None  # float (rows, width) chroma, neutral 128
        self._cb: np.ndarray | None = None
        self._rgb: np.ndarray | None = None  # uint8 (rows, width, 3)

    def _ms(self, ms: float) -> float:
        return ms * self._rate / 1000.0

    # ------------------------------------------------------------------ #
    # Main loop
    # ------------------------------------------------------------------ #

    def _advance(self, events: list[tuple[str, tuple[Any, ...]]]) -> None:
        """Process everything the buffered audio allows."""
        while True:
            if self._mode is None:
                if not self._search_start(events):
                    self._trim_idle()
                    return
            elif not self._decode_line(events):
                return

    def _trim_idle(self) -> None:
        # a leader + VIS header is ~0.9 s; keep enough to find one that is still arriving
        self._search_from = max(self._search_from, self._buf.end - int(self._ms(1500.0)))
        # the periodic search needs a longer history than the VIS search
        keep = max(self._weak_from, self._buf.end - int(self._ms(_PERIODIC_WINDOW_S * 1000.0)))
        self._buf.trim(min(self._search_from, keep))

    # ------------------------------------------------------------------ #
    # Finding the start of an image
    # ------------------------------------------------------------------ #

    def _search_start(self, events: list[tuple[str, tuple[Any, ...]]]) -> bool:
        """Look for a VIS header (or, failing that, a train of sync pulses).

        Returns True when an image was started (state switched to decoding).
        """
        a = max(self._search_from, self._buf.start)
        freq = self._buf.view(a, self._buf.end)
        if len(freq) < self._ms(400.0):
            return False
        smooth = _ndi.uniform_filter1d(freq, max(1, int(self._ms(2.0))), mode="nearest")

        found = self._find_vis(smooth, a)
        if found is not None:
            mode, image_start = found
            self._start_image(mode, image_start, events, via="VIS")
            return True
        found = self._find_sync_train(smooth, a)
        if found is not None:
            mode, first_sync = found
            self._start_image(mode, first_sync, events, via="sync")
            return True
        weak = self._find_periodic_start()
        if weak is not None:
            mode, first_sync, period, depth = weak
            self._start_image(mode, first_sync, events, via="periodic", periodic=(period, depth))
            return True
        return False

    def _find_periodic_start(self) -> tuple[_Mode, float, float, float] | None:
        """Weak-signal start: (mode, first sync index, line period in samples, dip depth in Hz).

        On a signal too weak to read the VIS header or single sync pulses, the pulses still
        add up: the frequency estimates are folded at the line period, and 1200 Hz pulses one
        line apart show up as a dip far above what noise gives over dozens of lines. The line
        period is searched over a small range around the nominal one (the sender's or the
        sound card's clock is slightly off). Called at most once per _PERIODIC_INTERVAL_S.
        """
        end = self._buf.end
        if end - self._weak_checked < self._ms(_PERIODIC_INTERVAL_S * 1000.0):
            return None
        self._weak_checked = end
        a = max(self._weak_from, self._buf.start, end - int(self._ms(_PERIODIC_WINDOW_S * 1000.0)))
        freq = self._buf.view(a, end)
        bin_len = max(1, int(round(self._ms(_PERIODIC_BIN_MS))))
        nbins = len(freq) // bin_len
        if nbins * bin_len < self._ms(_PERIODIC_WINDOW_S * 1000.0) * 0.95:
            return None  # not a full window yet
        binned = freq[: nbins * bin_len].reshape(nbins, bin_len).mean(axis=1)
        bin_ms = bin_len * 1000.0 / self._rate
        for mode in (ROBOT36, PD120):
            nominal = mode.line_ms / bin_ms
            if nbins < 20 * nominal:
                continue  # fewer than ~20 lines: too little to add up
            found = self._fold_for_sync(binned, mode, nominal, bin_ms)
            if found is not None:
                first, period, depth = found
                begin = self._first_line_with_signal(binned, first, period, depth, mode, bin_ms)
                if begin is None:
                    continue  # the signal began too recently: look again with more audio
                return mode, float(a + begin * bin_len), period * bin_len, depth
        return None

    def _fold_for_sync(
        self, binned: np.ndarray, mode: _Mode, nominal: float, bin_ms: float
    ) -> tuple[float, float, float] | None:
        """(first sync position, line period, dip depth) in bins/Hz if *binned* folds to a dip."""
        idx = np.arange(len(binned), dtype=np.float64)
        nph = int(nominal)
        win = max(2, int(round(mode.sync_ms / bin_ms)))
        best: tuple[float, float, float, float] | None = None  # (depth, period, phase, sigma)
        for period in np.arange(
            nominal * (1.0 - _PERIODIC_PERIOD_SPAN),
            nominal * (1.0 + _PERIODIC_PERIOD_SPAN),
            _PERIODIC_PERIOD_STEP_BINS,
        ):
            phase = (np.mod(idx, period) / period * nph).astype(np.int64)
            counts = np.bincount(phase, minlength=nph)
            prof = np.bincount(phase, weights=binned, minlength=nph) / np.maximum(counts, 1)
            ext = np.concatenate((prof, prof[: win - 1]))
            csum = np.concatenate(([0.0], np.cumsum(ext)))
            mavg = (csum[win:] - csum[:-win])[:nph] / win
            at = int(np.argmin(mavg))
            depth = float(np.median(prof) - mavg[at])
            if best is None or depth > best[0]:
                sigma = float(1.4826 * np.median(np.abs(mavg - np.median(mavg))))
                best = (depth, float(period), at / nph * period, max(sigma, 1.0))
        if best is None:
            return None
        depth, period, first, sigma = best
        if depth < _PERIODIC_MIN_DEPTH_HZ or depth / sigma < _PERIODIC_MIN_SIGMAS:
            return None
        phase_bins = int(round(first / period * nph))
        if self._sync_mean(binned, period, phase_bins, nph, win) > _PERIODIC_MAX_SYNC_HZ:
            return None
        return first, period, depth

    @staticmethod
    def _first_line_with_signal(
        binned: np.ndarray, first: float, period: float, depth: float, mode: _Mode, bin_ms: float
    ) -> float | None:
        """Position (bins) of the first line from which the sync dip is really there.

        The window may start before the signal does; starting the picture there would put
        noise lines at its top (and make the image look lost at once).
        """
        win = max(2, int(round(mode.sync_ms / bin_ms)))
        n_lines = int((len(binned) - first) // period) - 1
        dips = np.zeros(max(n_lines, 0))
        for k in range(len(dips)):
            a = int(round(first + k * period))
            line = binned[a : a + int(period)]
            if len(line) < win:
                break
            dips[k] = float(np.median(line) - line[:win].mean())
        need = max(_PERIODIC_START_MIN_HZ, _PERIODIC_START_FRACTION * depth)
        for k in range(len(dips) - _PERIODIC_START_LINES + 1):
            if float(dips[k : k + _PERIODIC_START_LINES].mean()) >= need:
                # a period measured over only a few lines is too inexact for a whole picture
                return first + k * period if len(dips) - k >= _PERIODIC_MIN_LINES else None
        return None

    @staticmethod
    def _sync_mean(binned: np.ndarray, period: float, phase_bin: int, nph: int, win: int) -> float:
        """Mean frequency over the folded sync window starting at *phase_bin*."""
        idx = np.arange(len(binned), dtype=np.float64)
        phase = (np.mod(idx, period) / period * nph).astype(np.int64)
        rel = (phase - phase_bin) % nph
        return float(binned[rel < win].mean())

    def _find_vis(self, smooth: np.ndarray, base: int) -> tuple[_Mode, float] | None:
        """(mode, absolute index of the first line's sync pulse) of the first valid VIS header."""
        starts, ends = _runs(np.abs(smooth - FREQ_LEADER) < 120.0)
        long_runs = [
            (int(s), int(e))
            for s, e in zip(starts, ends, strict=True)
            if e - s >= self._ms(_MIN_LEADER_MS)
        ]
        for (_s1, e1), (s2, e2) in zip(long_runs, long_runs[1:], strict=False):
            gap = s2 - e1
            if not self._ms(3.0) <= gap <= self._ms(25.0):
                continue
            t0 = e2  # start of the VIS start bit
            if t0 + self._ms(_VIS_TOTAL_MS + 10.0) > len(smooth):
                # header still arriving: resume the search from this leader once more audio is in
                self._search_from = max(self._search_from, base + _s1 - int(self._ms(50.0)))
                return None
            vis = self._read_vis(smooth, t0)
            if vis is not None and vis in _MODES:
                return _MODES[vis], base + t0 + self._ms(_VIS_TOTAL_MS)
        return None

    def _read_vis(self, smooth: np.ndarray, t0: int) -> int | None:
        """The VIS code (even parity checked) whose start bit begins at index *t0*, or None."""

        def mean_at(centre_ms: float) -> float:
            c = t0 + self._ms(centre_ms)
            half = self._ms(_VIS_BIT_MS * 0.3)
            return float(np.mean(smooth[int(c - half) : int(c + half)]))

        if abs(mean_at(_VIS_BIT_MS / 2) - FREQ_SYNC) > 100.0:  # start bit
            return None
        bits = [1 if mean_at(_VIS_BIT_MS * (1.5 + k)) < FREQ_SYNC else 0 for k in range(8)]
        if sum(bits) % 2 != 0:
            return None
        return sum(b << k for k, b in enumerate(bits[:7]))

    def _find_sync_train(self, smooth: np.ndarray, base: int) -> tuple[_Mode, float] | None:
        """A run of sync pulses one line period apart: (mode, index of the first pulse)."""
        starts, ends = _runs(np.abs(smooth - FREQ_SYNC) < 150.0)
        for mode in (ROBOT36, PD120):
            period = self._ms(mode.line_ms)
            tol = self._ms(2.5 if mode is ROBOT36 else 6.0)
            pulses = [
                int(s)
                for s, e in zip(starts, ends, strict=True)
                if self._ms(mode.sync_ms * 0.55) <= e - s <= self._ms(mode.sync_ms * 1.5)
            ]
            run_start = 0
            for i in range(1, len(pulses) + 1):
                if i < len(pulses) and abs((pulses[i] - pulses[i - 1]) - period) <= tol:
                    continue
                if i - run_start >= _FALLBACK_PULSES:
                    return mode, float(base + pulses[run_start])
                run_start = i
        return None

    def _start_image(
        self,
        mode: _Mode,
        first_sync: float,
        events: list[tuple[str, tuple[Any, ...]]],
        via: str,
        periodic: tuple[float, float] | None = None,
    ) -> None:
        self._mode = mode
        self._periodic = periodic  # (line period in samples, dip depth in Hz) of a weak-start image
        self._periodic_origin = first_sync
        self._dips = []
        self._periodic_hist = []
        self._origin = first_sync
        self._line = 0
        self._missed = 0
        self._decoded = 0
        self._noise_hz = 0.0
        self._sync_history = []
        h, w = mode.height, mode.width
        self._y = np.zeros((h, w))
        self._cr = np.full((h, w), 128.0)
        self._cb = np.full((h, w), 128.0)
        self._rgb = np.zeros((h, w, 3), dtype=np.uint8)
        self._buf.trim(int(first_sync - self._ms(60.0)))
        events.append(("mode_detected", (mode.name,)))
        events.append(("status_changed", (f"{mode.name} image started ({via})",)))

    # ------------------------------------------------------------------ #
    # Decoding lines
    # ------------------------------------------------------------------ #

    def _decode_line(self, events: list[tuple[str, tuple[Any, ...]]]) -> bool:
        """Decode the next line if all of its audio is here. False = wait for more audio."""
        mode = self._mode
        assert mode is not None
        period = self._ms(mode.line_ms)
        if self._buf.end < self._origin + period + self._ms(_SYNC_SEARCH_AFTER_MS) + 8:
            return False

        if self._periodic is not None:
            # weak start: the pulses cannot be found one by one, so every line sits on the line
            # clock measured over the whole window (a sender's clock is steady for 36 s)
            sync = self._periodic_sync(mode)
            self._update_noise(sync, mode)
            self._dips.append(self._dip_depth(sync, mode))
            if mode is ROBOT36:
                self._decode_robot36_line(sync)
            else:
                self._decode_pd120_line(sync)
            self._decoded += 1
            self._origin = sync + period
            self._line += 1
            return self._after_line(events, mode, periodic_lost=self._periodic_lost())

        found = self._locate_sync(mode)
        fitted = self._fitted_sync()
        if (
            found is not None
            and fitted is not None
            and abs(found - fitted) > self._ms(_FIT_TOLERANCE_MS)
        ):
            found = None  # a noise dip, not the pulse: the line clock says it is elsewhere
        if found is None:
            self._missed += 1
        else:
            self._missed = 0
            self._update_noise(found, mode)
            self._sync_history.append((self._line, found))
            del self._sync_history[:-_FIT_HISTORY]
            fitted = self._fitted_sync()
        # The sender's line clock is steady, so every line is placed on the straight line
        # through the recent pulses: a single pulse found in noise is off by up to a pixel or
        # two, which showed as ragged, shifted lines. Without a fit yet, use the pulse itself.
        if fitted is not None:
            sync = fitted
        elif found is not None and abs(found - self._origin) <= self._ms(_EARLY_SYNC_TOLERANCE_MS):
            sync = found
        else:
            sync = self._origin

        if mode is ROBOT36:
            self._decode_robot36_line(sync)
        else:
            self._decode_pd120_line(sync)
        self._decoded += 1
        self._origin = sync + period
        self._line += 1
        return self._after_line(events, mode, periodic_lost=False)

    def _periodic_sync(self, mode: _Mode) -> float:
        """Sync position of the current line of a weak-start image.

        The measured line clock (origin + line * period) places the line; the lowest-mean
        position near it is recorded for every line, and a robust straight-line fit through
        those corrects the small error of the measured period over the whole picture.
        """
        assert self._periodic is not None
        model = self._periodic_origin + self._line * self._periodic[0]
        pred = model + self._periodic_correction(self._line)
        n = max(2, int(self._ms(mode.sync_ms)))
        a = int(pred - self._ms(_PERIODIC_TRACK_MS))
        freq = self._buf.view(a, int(pred + self._ms(_PERIODIC_TRACK_MS)) + n)
        if len(freq) > n:
            csum = np.concatenate(([0.0], np.cumsum(freq, dtype=np.float64)))
            means = (csum[n:] - csum[:-n]) / n
            pos = float(max(a, self._buf.start) + int(np.argmin(means)))
            self._periodic_hist.append((self._line, pos - model))
            del self._periodic_hist[:-_PERIODIC_FIT_HISTORY]
        return float(pred)

    def _periodic_correction(self, line: int) -> float:
        """Offset (samples) of *line* from the measured clock, from the tracked dip positions."""
        hist = self._periodic_hist
        if len(hist) < _PERIODIC_FIT_MIN_POINTS:
            return 0.0
        lines = np.array([h[0] for h in hist], dtype=np.float64)
        res = np.array([h[1] for h in hist], dtype=np.float64)
        slope, offset = 0.0, float(np.median(res))
        tol = self._ms(_PERIODIC_FIT_INLIER_MS)
        for _ in range(4):
            inliers = np.abs(res - (slope * lines + offset)) <= tol
            if int(inliers.sum()) < _PERIODIC_FIT_MIN_POINTS // 2:
                return 0.0
            slope, offset = np.polyfit(lines[inliers], res[inliers], 1)
        return float(slope * line + offset)

    def _dip_depth(self, sync: float, mode: _Mode) -> float:
        """How far the predicted sync pulse sits below the rest of its line (Hz)."""
        line = self._buf.view(int(sync), int(sync + self._ms(mode.line_ms)))
        pulse = self._buf.view(int(sync), int(sync + self._ms(mode.sync_ms)))
        if len(line) == 0 or len(pulse) == 0:
            return 0.0
        return float(np.median(line) - np.mean(pulse))

    def _periodic_lost(self) -> bool:
        """True when the last lines of a weak-start image show no sync dip any more."""
        assert self._periodic is not None
        recent = self._dips[-_PERIODIC_LOST_LINES:]
        if len(recent) < _PERIODIC_LOST_LINES:
            return False
        return float(np.mean(recent)) < max(
            _PERIODIC_LOST_MIN_HZ, _PERIODIC_LOST_FRACTION * self._periodic[1]
        )

    def _after_line(
        self,
        events: list[tuple[str, tuple[Any, ...]]],
        mode: _Mode,
        *,
        periodic_lost: bool,
    ) -> bool:
        """Emit the line just decoded; end the image when it is complete or the signal is gone."""
        events.append(("line_received", (self._line - 1, self._qimage())))
        events.append(("status_changed", (f"{mode.name}: line {self._line}/{mode.radio_lines}",)))
        self._buf.trim(int(self._origin - self._ms(_SYNC_SEARCH_BEFORE_MS) - 8))

        if self._line >= mode.radio_lines:
            events.append(("image_complete", (self._qimage(), mode.name)))
            events.append(("status_changed", (f"{mode.name}: image received",)))
            self._end_image()
        elif periodic_lost or (
            self._periodic is None
            and self._missed >= max(8, int(_MAX_MISSED_SYNC_S * 1000.0 / mode.line_ms + 0.5))
        ):
            # the lines since the last sync pulse are noise: blank them, keep the rest
            first_bad = self._line - (_PERIODIC_LOST_LINES if periodic_lost else self._missed)
            self._rgb[(first_bad if mode is ROBOT36 else 2 * first_bad) :] = 0  # type: ignore[index]
            self._decoded = first_bad
            pending = self._finish_image(partial=True)
            if pending is not None:
                events.append(("image_complete", pending))
                events.append(
                    ("status_changed", (f"{pending[1]}: signal lost, partial image kept",))
                )
        return True

    def _locate_sync(self, mode: _Mode) -> float | None:
        """Absolute index of the sync pulse near where it is expected, or None."""
        a = int(self._origin - self._ms(_SYNC_SEARCH_BEFORE_MS))
        freq = self._buf.view(a, int(self._origin + self._ms(_SYNC_SEARCH_AFTER_MS + mode.sync_ms)))
        if len(freq) == 0:
            return None
        smooth = _ndi.uniform_filter1d(freq, max(1, int(self._ms(1.0))), mode="nearest")
        starts, ends = _runs(np.abs(smooth - FREQ_SYNC) < 150.0)
        base = max(a, self._buf.start)
        # The pulse start is biased late (the tone before it can be anywhere from 1500 to
        # 2300 Hz, so the 1350 Hz threshold is crossed after the true edge); its end, a
        # 1200 -> 1500 Hz step, is crossed at the midpoint. So position it by its end.
        best: float | None = None
        best_dist = float("inf")
        for s, e in zip(starts, ends, strict=True):
            if e - s < self._ms(mode.sync_ms * 0.5):
                continue
            start = base + e - self._ms(mode.sync_ms)
            dist = abs(start - self._origin)
            if dist < best_dist:
                best, best_dist = float(start), dist
        if best is None:
            best = self._locate_sync_weak(mode, freq, base)
        return best

    def _locate_sync_weak(self, mode: _Mode, freq: np.ndarray, base: int) -> float | None:
        """Sync pulse in a noisy line, found by the lowest mean frequency over a pulse length.

        The threshold search above wants the 1200 Hz pulse to stay inside +-150 Hz for half its
        length, which a weak signal often fails. Averaging over the whole pulse is far less
        sensitive to noise, so the best-matching position is accepted when its mean is well
        below the 1500 Hz black level and not far from where the previous line predicts it.
        """
        n = max(2, int(self._ms(mode.sync_ms)))
        if len(freq) <= n:
            return None
        csum = np.concatenate(([0.0], np.cumsum(freq, dtype=np.float64)))
        means = (csum[n:] - csum[:-n]) / n
        i = int(np.argmin(means))
        if means[i] > _WEAK_SYNC_MAX_MEAN_HZ:
            return None
        start = float(base + i)
        if abs(start - self._origin) > self._ms(_WEAK_SYNC_MAX_SHIFT_MS):
            return None
        return start

    def _fitted_sync(self) -> float | None:
        """Sync position of the current line from a robust straight-line fit through the pulses.

        The first pulses of a picture are not always trustworthy: the VIS stop bit is also a
        1200 Hz tone and can be taken for the first line's pulse, and noise gives stray ones.
        The line is therefore started from medians (a few outliers cannot move them), the
        points more than _FIT_INLIER_MS from it are dropped, and the rest are fitted.
        """
        hist = self._sync_history
        if len(hist) < _FIT_MIN_PULSES or hist[-1][0] - hist[0][0] < _FIT_MIN_SPAN_LINES:
            return None
        lines = np.array([h[0] for h in hist], dtype=np.float64)
        pos = np.array([h[1] for h in hist], dtype=np.float64)
        step = np.diff(pos) / np.maximum(np.diff(lines), 1.0)
        slope = float(np.median(step))
        offset = float(np.median(pos - slope * lines))
        for _ in range(3):
            inliers = np.abs(pos - (slope * lines + offset)) <= self._ms(_FIT_INLIER_MS)
            if int(inliers.sum()) < _FIT_MIN_INLIERS:
                return None
            if inliers.all():
                break
            slope, offset = np.polyfit(lines[inliers], pos[inliers], 1)
        else:
            inliers = np.abs(pos - (slope * lines + offset)) <= self._ms(_FIT_INLIER_MS)
        if int(inliers.sum()) < _FIT_MIN_INLIERS:
            return None
        slope, offset = np.polyfit(lines[inliers], pos[inliers], 1)
        return float(slope * self._line + offset)

    def _median_ms(self) -> float:
        """Length of the median filter that the current noise level calls for."""
        extra = (self._noise_hz - _NOISE_CLEAN_HZ) * _MEDIAN_MS_PER_HZ
        return float(min(max(extra, 0.0), _PIXEL_MEDIAN_MAX_MS))

    def _chroma_gain(self) -> float:
        """How much of the received chroma to keep at the current noise level (0.3 .. 1)."""
        excess = max(self._noise_hz - _NOISE_CLEAN_HZ, 0.0) / _CHROMA_NOISE_SCALE_HZ
        return max(1.0 / (1.0 + excess * excess), _CHROMA_MIN_GAIN)

    def _update_noise(self, sync: float, mode: _Mode) -> None:
        """Fold the spread of this line's (flat) sync pulse into the running noise estimate."""
        seg = self._buf.view(int(sync + self._ms(1.5)), int(sync + self._ms(mode.sync_ms * 0.9)))
        if len(seg) < 8:
            return
        spread = float(np.median(np.abs(seg - np.median(seg))) * 1.4826)
        self._noise_hz += _NOISE_SMOOTHING * (spread - self._noise_hz)

    def _scan(self, sync: float, start_ms: float, dur_ms: float, pixels: int) -> np.ndarray:
        """Power-weighted mean frequency of *pixels* equal slots over [sync+start, +dur) (Hz).

        A sample taken while the signal is faded or buried in noise carries a meaningless
        frequency; weighting by the signal power there makes such samples count for little.
        """
        a = int(round(sync + self._ms(start_ms)))
        b = int(round(sync + self._ms(start_ms + dur_ms)))
        seg = self._buf.view(a, b)
        if len(seg) < pixels:
            return np.full(pixels, FREQ_BLACK)
        w = self._buf.weights(a, b)
        k = int(self._ms(self._median_ms())) | 1
        if k >= 3:
            # outlier-robust smoothing, with context from either side of the slot so that its
            # ends are not distorted by the filter edge
            pad = k // 2
            wide = self._buf.view(a - pad, b + pad)
            if len(wide) == len(seg) + 2 * pad:
                seg = _sp.medfilt(wide, k)[pad : pad + len(seg)]
        edges = np.round(np.linspace(0, len(seg), pixels + 1)).astype(int)
        fsum = np.concatenate(([0.0], np.cumsum(seg * w, dtype=np.float64)))
        wsum = np.concatenate(([0.0], np.cumsum(w, dtype=np.float64)))
        plain = np.concatenate(([0.0], np.cumsum(seg, dtype=np.float64)))
        widths = np.maximum(np.diff(edges), 1)
        wt = wsum[edges[1:]] - wsum[edges[:-1]]
        weighted = (fsum[edges[1:]] - fsum[edges[:-1]]) / np.maximum(wt, 1e-12)
        flat = (plain[edges[1:]] - plain[edges[:-1]]) / widths
        means: np.ndarray = np.where(wt > 1e-12, weighted, flat)
        return means

    def _decode_robot36_line(self, sync: float) -> None:
        w = ROBOT36.width
        y = _to_pixel(self._scan(sync, _R36_Y_START_MS, _R36_Y_MS, w))
        c = _to_pixel(self._scan(sync, _R36_C_START_MS, _R36_C_MS, _R36_CHROMA_WIDTH))
        c = 128.0 + (c - 128.0) * self._chroma_gain()
        chroma = np.repeat(c, w // _R36_CHROMA_WIDTH)
        row = self._line
        self._y[row] = y  # type: ignore[index]
        # even lines carry R-Y, odd lines B-Y; a pair of rows shares both
        pair = row - (row % 2)
        target = self._cr if row % 2 == 0 else self._cb
        target[pair] = chroma  # type: ignore[index]
        target[pair + 1] = chroma  # type: ignore[index]
        self._render_rows(pair, row + 1)

    def _decode_pd120_line(self, sync: float) -> None:
        w = PD120.width
        s = _PD_START_MS
        y0 = _to_pixel(self._scan(sync, s, _PD_SCAN_MS, w))
        cr = _to_pixel(self._scan(sync, s + _PD_SCAN_MS, _PD_SCAN_MS, w))
        cb = _to_pixel(self._scan(sync, s + 2 * _PD_SCAN_MS, _PD_SCAN_MS, w))
        y1 = _to_pixel(self._scan(sync, s + 3 * _PD_SCAN_MS, _PD_SCAN_MS, w))
        gain = self._chroma_gain()
        cr = 128.0 + (cr - 128.0) * gain
        cb = 128.0 + (cb - 128.0) * gain
        r0 = 2 * self._line
        self._y[r0] = y0  # type: ignore[index]
        self._y[r0 + 1] = y1  # type: ignore[index]
        for r in (r0, r0 + 1):
            self._cr[r] = cr  # type: ignore[index]
            self._cb[r] = cb  # type: ignore[index]
        self._render_rows(r0, r0 + 2)

    def _render_rows(self, a: int, b: int) -> None:
        """YCbCr (JFIF) -> RGB for picture rows [a, b)."""
        y, cr, cb = self._y[a:b], self._cr[a:b] - 128.0, self._cb[a:b] - 128.0  # type: ignore[index]
        rgb = np.stack((y + 1.402 * cr, y - 0.344136 * cb - 0.714136 * cr, y + 1.772 * cb), axis=-1)
        self._rgb[a:b] = np.clip(np.round(rgb), 0, 255).astype(np.uint8)  # type: ignore[index]

    def _qimage(self) -> QImage:
        assert self._rgb is not None
        h, w = self._rgb.shape[:2]
        contiguous = np.ascontiguousarray(self._rgb)
        return QImage(contiguous.data, w, h, w * 3, QImage.Format.Format_RGB888).copy()

    # ------------------------------------------------------------------ #
    # Ending an image
    # ------------------------------------------------------------------ #

    def _finish_image(self, *, partial: bool) -> tuple[QImage, str] | None:
        """End the current image; returns (image, mode) if enough of it is worth keeping."""
        mode = self._mode
        result: tuple[QImage, str] | None = None
        if partial and mode is not None and self._decoded >= _MIN_PARTIAL_LINES:
            result = (self._qimage(), mode.name)
        self._end_image()
        return result

    def _end_image(self) -> None:
        """Back to searching for the next image, after the audio decoded so far."""
        self._search_from = int(self._origin) if self._mode is not None else self._search_from
        self._weak_from = max(self._weak_from, self._search_from)
        self._mode = None
        self._periodic = None
        self._y = self._cr = self._cb = self._rgb = None
        self._buf.trim(self._search_from)
