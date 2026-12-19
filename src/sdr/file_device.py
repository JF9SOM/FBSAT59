"""File-backed pseudo SdrDevice for replaying a recorded IQ WAV file.

Lets SDRPipeline -- and everything built on top of it: the waterfall,
and Telemetry/FT4/Q65/SSTV's Direwolf-fed decoders, all of which reach it
via whichever Rig slot's SdrRigAdapter currently has a pipeline attached
-- run completely unmodified against a saved .iq.wav recording instead of
live hardware. SDRPipeline only ever calls five members on self._device
(see its own module docstring / read_samples() call sites):
sample_rate, center_freq, start_stream(), read_samples(), stop_stream().
This class duck-types all five, plus set_center_freq() and close() for
SdrRigAdapter's disconnect()/set_frequency() paths.

center_freq is fixed at 0.0 for the lifetime of the device. SDRPipeline's
_apply_doppler_correction() only resets its NCO phase when center_freq
*changes* (a real hardware retune breaking phase continuity), so keeping
it constant means the manual "Offset" control in SdrControlWidget's
playback panel -- which drives SDRPipeline.set_doppler_target() directly
-- behaves exactly like live SDR's Passband Tune: a smooth,
phase-continuous shift with no click between adjustments, and a signal
that really is at the recording's own baseband reference always displays
at its true recorded position regardless of the current Offset guess (see
docs/sdr.md's playback section for the full frame-of-reference
reasoning -- the short version: the waterfall's "target" marker moves
with Offset, the actual signal doesn't, and they coincide exactly when
Offset matches the true drift).

Reads the whole WAV into memory up front -- a several-minute VHF/UHF pass
at a typical recording sample rate (e.g. 250 kHz) is a few tens of MB at
most -- so seeking (SdrControlWidget's playback position slider) is just
an index write under a lock, no streaming file I/O or OS-level seek call,
trivially thread-safe against the pipeline thread's concurrent reads.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

# IQRecorder names its files "{norad}_{name}_{YYYYMMDDTHHMMSSZ}.iq.wav" (UTC start time).
_FILENAME_TIME_RE = re.compile(r"(\d{8}T\d{6}Z)")


def parse_start_time_from_filename(name: str) -> datetime | None:
    """UTC start time encoded in an IQ recording's file name, or None if there is none."""
    match = _FILENAME_TIME_RE.search(name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _load_iq_wav(path: Path) -> tuple[float, np.ndarray]:
    """Load an I/Q WAV as (sample rate, complex64 samples).

    float32 files (everything the recorder writes) are read straight into
    complex64 -- interleaved I,Q floats are exactly that layout -- using the
    size found by read_wav_info(), which understands the 0xFFFFFFFF "to end of
    file" size the recorder writes past 4 GiB. scipy's reader cannot load those
    files. Other formats still go through scipy.
    """
    from comms.telemetry.iq_wav import WavError, read_wav_info

    try:
        info = read_wav_info(path)
    except WavError:
        info = None
    if info is not None and info.float_samples:
        samples = np.fromfile(path, dtype=np.complex64, count=info.frames, offset=info.data_offset)
        return float(info.sample_rate), samples
    # Imported here, not at module level: scipy is an optional dependency
    # (see CLAUDE.md's optional-import notes).
    import scipy.io.wavfile as wav

    rate, data = wav.read(str(path))
    data = np.asarray(data, dtype=np.float32)
    return float(rate), (data[:, 0] + 1j * data[:, 1]).astype(np.complex64)


class SdrFileDevice:
    """Duck-typed SdrDevice that replays a recorded .iq.wav file."""

    def __init__(self, wav_path: Path, start_paused: bool = False) -> None:
        rate, samples = _load_iq_wav(Path(wav_path))
        self._samples: np.ndarray = samples
        self._sample_rate: float = rate
        self._lock = threading.Lock()
        self._pos: int = 0
        self._streaming = False
        # One-shot: the first start_stream() (SDRPipeline.run() makes it when the
        # pipeline thread starts) leaves the file paused, so a recording opened
        # from SDR Control waits for the user's first click before it plays.
        self._hold_first_start: bool = start_paused
        # Pacing reference for read_samples() -- see its docstring. Reset in
        # start_stream() and seek() so a pause/resume or a jump never leaves
        # a stale reference to catch up (or slow down) against.
        self._pace_ref_mono: float = 0.0
        self._pace_ref_pos: int = 0
        # UTC time of the first sample. The WAV holds no time, so it comes from
        # the file name when there is one and is otherwise entered by the user
        # (SdrControlWidget's "Start" field). With position_s it gives the
        # UTC time of whatever is being played, for time-stamping decoded data.
        self._start_time_utc: datetime | None = parse_start_time_from_filename(Path(wav_path).name)
        # True once the start time is trustworthy: read from the file name or set by
        # the user. A placeholder (SdrControlWidget's 00:00 for an unreadable name)
        # is not, and data stamped with it must not be published.
        self._start_time_confirmed: bool = self._start_time_utc is not None
        logger.info(
            "SdrFileDevice: loaded %s (%.1fs at %.0f Hz)",
            wav_path,
            self.duration_s,
            self._sample_rate,
        )

    # ------------------------------------------------------------------
    # SDRPipeline's required interface
    # ------------------------------------------------------------------

    @property
    def sample_rate(self) -> float:
        return self._sample_rate

    @property
    def center_freq(self) -> float:
        """Fixed at 0.0 -- see module docstring for why."""
        return 0.0

    def set_center_freq(self, freq_hz: float) -> bool:
        """No-op: center_freq never moves for a file-backed device."""
        return True

    def start_stream(self) -> bool:
        if self._hold_first_start:
            self._hold_first_start = False
            return True
        with self._lock:
            self._pace_ref_mono = time.monotonic()
            self._pace_ref_pos = self._pos
        self._streaming = True
        return True

    def stop_stream(self) -> None:
        self._streaming = False

    def read_samples(self, num_samples: int = 1024) -> np.ndarray | None:
        """Return the next *num_samples* samples, paced to real time.

        Real hardware paces reads by blocking on the USB transfer; a
        from-memory read is instant, so this sleeps out the equivalent
        wall-clock duration instead -- otherwise Direwolf's bit-sync
        timing (and the waterfall/UI update rate) would see samples
        arrive far faster than the baud rate they were recorded at.

        The sleep targets a wall-clock position computed from a fixed
        reference (_pace_ref_mono/_pace_ref_pos, set by start_stream() and
        seek()) rather than always sleeping this block's own nominal
        duration. A per-call sleep(len(block) / sample_rate) does not
        account for however long the rest of SDRPipeline.run() -- Doppler
        correction, the demodulator's resampler, IQ recording, subscriber
        callbacks -- took on the *previous* iteration, so every one of
        those adds straight onto the loop period without ever being paid
        back: confirmed live via sdr_pipeline_diag.log, where a file-
        playback session ran a steady ~8-14ms/iteration behind real time
        (worse with the demodulator active) for its entire length,
        continuously draining SDRPipeline's audio output queue until the
        writer thread ran dry and stalled -- audible as persistent
        choppiness even though the demodulated PCM itself, rendered
        offline with no timing involved, was clean. Targeting a fixed
        wall-clock reference instead sleeps *less* on an iteration that
        follows a slow one, so transient overruns are absorbed instead of
        accumulating.

        Returns None once playback has reached the end of the file (the
        same "nothing available right now" convention SdrDevice.
        read_samples() uses for a timeout), so SDRPipeline.run() just
        idles rather than erroring. SdrControlWidget's playback timer is
        what actually notices end-of-file (via at_end) and stops
        playback -- this method only ever pauses, never restarts from 0.
        """
        if not self._streaming:
            return None
        with self._lock:
            start = self._pos
            end = min(start + num_samples, len(self._samples))
            if start >= end:
                return None
            block = self._samples[start:end].copy()
            self._pos = end
            ref_mono = self._pace_ref_mono
            ref_pos = self._pace_ref_pos
        target_mono = ref_mono + (end - ref_pos) / self._sample_rate
        sleep_s = target_mono - time.monotonic()
        if sleep_s > 0:
            time.sleep(sleep_s)
        return block

    def close(self) -> None:
        self._streaming = False
        with self._lock:
            self._samples = np.zeros(0, dtype=np.complex64)

    # ------------------------------------------------------------------
    # Playback-specific extensions (SdrRigAdapter.seek_file() etc.)
    # ------------------------------------------------------------------

    @property
    def start_time_utc(self) -> datetime | None:
        """UTC time of the recording's first sample, or None if unknown."""
        return self._start_time_utc

    @property
    def start_time_confirmed(self) -> bool:
        """True if start_time_utc came from the file name or the user (not a placeholder)."""
        return self._start_time_confirmed

    def set_start_time_utc(self, when: datetime | None, confirmed: bool = True) -> None:
        """Set the recording's start time (None = unknown). A naive value is taken as UTC.

        *confirmed* is False only for a placeholder shown until the user enters the
        real time (see start_time_confirmed).
        """
        if when is not None and when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        self._start_time_utc = when
        self._start_time_confirmed = confirmed and when is not None

    @property
    def duration_s(self) -> float:
        return len(self._samples) / self._sample_rate if self._sample_rate else 0.0

    @property
    def position_s(self) -> float:
        with self._lock:
            return self._pos / self._sample_rate if self._sample_rate else 0.0

    @property
    def is_streaming(self) -> bool:
        """True while the recording is playing (False when paused, stopped or not started)."""
        return self._streaming

    @property
    def at_end(self) -> bool:
        with self._lock:
            return self._pos >= len(self._samples)

    def seek(self, position_s: float) -> None:
        """Jump the read position to *position_s* seconds from the start."""
        with self._lock:
            idx = int(position_s * self._sample_rate)
            self._pos = max(0, min(idx, len(self._samples)))
            # Restart the pacing reference from here -- otherwise
            # read_samples() would compute its target wall-clock position
            # from the pre-seek reference and either sleep far too long
            # (seeking backward) or not at all for a long stretch (seeking
            # forward).
            self._pace_ref_mono = time.monotonic()
            self._pace_ref_pos = self._pos
