"""Noncoherent 9600 baud 2-FSK detector for the Geoscan platform (CC1125 framing).

gr-satellites decodes Geoscan frames with an FM discriminator and a clock-recovery loop.
On weak passes that loses most frames: a real Geoscan-5 recording (2026-12-20) sent about
540 frames in four repeats of one picture but gr-satellites returned 26. The two FSK tones
are 9.6 kHz apart at 9600 baud (modulation index 1), so they are orthogonal over one symbol
and a pair of matched tone filters (noncoherent energy detection) works well below the
discriminator's threshold.

Pipeline: shift the carrier to zero, resample to 8 samples/symbol, then for every sample
compare the energy of the +4.8 kHz and -4.8 kHz tones over one symbol. For each of the 8
timing phases the soft symbols are searched for the sync word ``0x930B51DE``; the 74 bytes
after it are de-whitened (CC11xx PN9) and accepted when the CC11xx CRC-16 matches. A few
sampling offsets and bit flips of the least reliable bits are tried before giving up.

Frame format (same as gr-satellites' GEOSCAN deframer): sync word, 74 bytes of PN9-whitened
data (72 bytes of payload and the big-endian CRC-16 with polynomial 0x8005, initial 0xFFFF).
"""

from __future__ import annotations

import contextlib
import queue
import threading
from dataclasses import dataclass
from itertools import combinations
from typing import Any

import numpy as np
from PySide6.QtCore import QThread, Signal

try:
    from scipy import signal as sp_signal

    _SCIPY_AVAILABLE: bool = True
except ImportError:
    sp_signal = None
    _SCIPY_AVAILABLE = False

BAUD = 9600
SPS = 8  # samples per symbol after resampling
FRAME_BYTES = 74  # payload (72) + CRC-16 (2)
PAYLOAD_BYTES = 72
SYNC_WORD = 0x930B51DE
_SYNC_BITS = np.array([(SYNC_WORD >> (31 - i)) & 1 for i in range(32)], dtype=np.int8)
_SYNC_MAX_ERRORS = 5
_FLIP_CANDIDATES = 16  # weakest bits considered for CRC-guided repair
_MAX_FLIPS = 2
_TIMING_OFFSETS = (0, -1, 1, -2, 2)  # sample offsets tried around the sync-derived timing


def pn9_sequence(length: int) -> bytes:
    """The CC11xx data whitening sequence (x^9 + x^5 + 1, seed 0x1FF), *length* bytes."""
    lfsr = 0x1FF
    out = bytearray()
    for _ in range(length):
        out.append(lfsr & 0xFF)
        for _bit in range(8):
            lfsr = (lfsr >> 1) | (((lfsr ^ (lfsr >> 5)) & 1) << 8)
    return bytes(out)


_PN9 = np.frombuffer(pn9_sequence(FRAME_BYTES), dtype=np.uint8)


def crc16_cc11xx(data: bytes) -> int:
    """CRC-16, polynomial 0x8005, initial value 0xFFFF, MSB first (the CC11xx hardware CRC)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x8005) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def check_frame(whitened: np.ndarray) -> bytes | None:
    """De-whiten 74 bytes and return the 72-byte payload if the CRC-16 matches."""
    raw = bytes(whitened ^ _PN9)
    if crc16_cc11xx(raw[:PAYLOAD_BYTES]) == int.from_bytes(raw[PAYLOAD_BYTES:], "big"):
        return raw[:PAYLOAD_BYTES]
    return None


def _pack(bits: np.ndarray) -> np.ndarray:
    return np.packbits(bits.astype(np.uint8))


def _tone_energy_difference(y: np.ndarray) -> np.ndarray:
    """Per-sample ``(E(+) - E(-)) / (E(+) + E(-))`` of the two tones over one symbol."""
    n = np.arange(SPS)
    # +-4.8 kHz at 8 samples/symbol is +-1/16 cycle per sample: one full turn... half a cycle
    # difference per symbol, i.e. orthogonal over the 8-sample window.
    up = np.exp(-2j * np.pi * n / (2 * SPS))
    down = np.conj(up)
    e_up = np.abs(np.convolve(y, up[::-1], mode="valid")) ** 2
    e_down = np.abs(np.convolve(y, down[::-1], mode="valid")) ** 2
    return np.asarray((e_up - e_down) / (e_up + e_down + 1e-20))


def _sync_hits(bits: np.ndarray) -> np.ndarray:
    """Start indices in *bits* where the sync word matches within the error limit."""
    if len(bits) < 32 + FRAME_BYTES * 8:
        return np.empty(0, dtype=np.int64)
    view = np.lib.stride_tricks.sliding_window_view(bits, 32)
    errors = np.count_nonzero(view != _SYNC_BITS, axis=1)
    return np.flatnonzero(errors <= _SYNC_MAX_ERRORS)


def _crc_of_unit_bit(bit: int) -> int:
    """How flipping *bit* (0 = first bit of the 74 bytes) changes ``crc ^ received_crc``."""
    if bit >= PAYLOAD_BYTES * 8:
        return 1 << (15 - (bit - PAYLOAD_BYTES * 8))
    data = bytearray(PAYLOAD_BYTES)
    data[bit // 8] = 0x80 >> (bit % 8)
    crc = 0  # the CRC is linear: with a zero initial value a single bit gives its own effect
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x8005) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


_SYNDROME = [_crc_of_unit_bit(b) for b in range(FRAME_BYTES * 8)]


def plausible(frame: bytes) -> bool:
    """True for a frame that looks like a real Geoscan frame (guards CRC-guided repairs).

    A 16-bit CRC accepts about one wrong guess in 65536 and the repair tries thousands, so a
    repaired frame must also be one of the kinds seen so far: a beacon, a GNSS frame or a
    picture chunk whose offset is a multiple of 54 within a small JPEG.
    """
    if frame[:2] == b"\x84\x8a":
        return True
    if frame[:2] != b"\x0f\x98":
        return False
    if frame[4:6] in (b"\xbd\x42", b"\xbd\x43"):
        return True
    offset = int.from_bytes(frame[9:13], "little")
    return frame[4:6] == b"\xee\x31" and offset % 54 == 0 and offset <= 60000


def _try_frame(soft: np.ndarray) -> tuple[bytes, int] | None:
    """Decide the 592 soft symbols *soft*; repair a few weak bits if the CRC fails."""
    bits = (soft > 0).astype(np.uint8)
    whitened = _pack(bits)
    frame = check_frame(whitened)
    if frame is not None:
        return frame, 0
    raw = bytes(whitened ^ _PN9)
    syndrome = crc16_cc11xx(raw[:PAYLOAD_BYTES]) ^ int.from_bytes(raw[PAYLOAD_BYTES:], "big")
    weakest = [int(i) for i in np.argsort(np.abs(soft))[:_FLIP_CANDIDATES]]
    for count in range(1, _MAX_FLIPS + 1):
        matches = [
            combo for combo in combinations(weakest, count) if _xor_syndrome(combo) == syndrome
        ]
        if len(matches) == 1:  # several equally good repairs: cannot tell which is right
            trial = bits.copy()
            trial[list(matches[0])] ^= 1
            frame = check_frame(_pack(trial))
            if frame is not None and plausible(frame):
                return frame, count
        if matches:
            return None
    return None


def _xor_syndrome(combo: tuple[int, ...]) -> int:
    acc = 0
    for bit in combo:
        acc ^= _SYNDROME[bit]
    return acc


@dataclass(frozen=True)
class GeoscanFrame:
    """One CRC-valid frame: where it was, its 72 payload bytes and how reliable it is."""

    sample: int  # index of the sync word in the 8 samples/symbol stream
    payload: bytes
    flips: int  # weak bits corrected through the CRC (0 = received cleanly)
    quality: float  # mean |soft symbol| of the frame (diagnostics only)


def decode_symbols(d: np.ndarray, start: int = 0) -> list[GeoscanFrame]:
    """Frames in the soft-decision stream *d* (one value per sample, positive = +4.8 kHz)."""
    found: dict[bytes, GeoscanFrame] = {}
    frame_len = FRAME_BYTES * 8
    for polarity in (1.0, -1.0):
        for phase in range(SPS):
            soft = polarity * d[phase::SPS]
            bits = (soft > 0).astype(np.int8)
            for hit in _sync_hits(bits):
                body = hit + 32
                if body + frame_len > len(soft):
                    continue
                sample0 = phase + body * SPS
                symbols = soft[body : body + frame_len]
                result = _try_frame(symbols)
                if result is None:
                    # Retry with the symbol clock shifted by a sample or two
                    for shift in _TIMING_OFFSETS[1:]:
                        first = sample0 + shift
                        last = first + frame_len * SPS
                        if first < 0 or last > len(d):
                            continue
                        symbols = polarity * d[first:last:SPS]
                        result = _try_frame(symbols)
                        if result is not None:
                            break
                if result is None:
                    continue
                payload, flips = result
                quality = float(np.mean(np.abs(symbols)))
                old = found.get(payload)
                if old is None or (flips, -quality) < (old.flips, -old.quality):
                    found[payload] = GeoscanFrame(
                        start + phase + int(hit) * SPS, payload, flips, quality
                    )
    return sorted(found.values(), key=lambda f: f.sample)


def to_symbol_samples(iq: np.ndarray, sample_rate: float, center_hz: float = 0.0) -> np.ndarray:
    """Shift *center_hz* to zero and resample *iq* to 8 samples/symbol."""
    if not _SCIPY_AVAILABLE:
        raise RuntimeError("scipy is not installed")
    t = np.arange(len(iq)) / sample_rate
    shifted = iq * np.exp(-2j * np.pi * center_hz * t)
    target = BAUD * SPS
    from fractions import Fraction

    ratio = Fraction(target / sample_rate).limit_denominator(2000)
    return np.asarray(sp_signal.resample_poly(shifted, ratio.numerator, ratio.denominator))


def track_center(y: np.ndarray, block: int = SPS * BAUD // 4) -> np.ndarray:
    """Remove the slow carrier drift (Doppler, oscillator) from *y*, which is at 8 samples/symbol.

    Every quarter second the centroid of the signal spectrum is the carrier offset (the data is
    whitened, so the two tones are equally strong); blocks without a signal hold the last value.
    """
    rate = BAUD * SPS
    nblocks = max(1, len(y) // block)
    freqs = np.fft.fftfreq(block, 1.0 / rate)
    inband = np.abs(freqs) < 9000.0
    noise_region = (np.abs(freqs) > 15000.0) & (np.abs(freqs) < 30000.0)
    window = np.hanning(block)
    centers = np.full(nblocks, np.nan)
    for i in range(nblocks):
        seg = y[i * block : (i + 1) * block]
        if len(seg) < block:
            break
        power = np.abs(np.fft.fft(seg * window)) ** 2
        floor = np.median(power[noise_region])
        excess = np.clip(power[inband] - 1.5 * floor, 0.0, None)
        if excess.sum() > 0.05 * floor * inband.sum():
            centers[i] = float((freqs[inband] * excess).sum() / excess.sum())
    valid = np.flatnonzero(~np.isnan(centers))
    if len(valid) == 0:
        return y
    centers = np.interp(np.arange(nblocks), valid, centers[valid])
    per_sample = np.interp(np.arange(len(y)), (np.arange(nblocks) + 0.5) * block, centers)
    phase = 2 * np.pi * np.cumsum(per_sample) / rate
    return np.asarray(y * np.exp(-1j * phase))


def decode_iq(iq: np.ndarray, sample_rate: float, center_hz: float = 0.0) -> list[GeoscanFrame]:
    """Decode every Geoscan frame in *iq* (complex baseband).

    ``GeoscanFrame.sample`` is in the 8 samples/symbol stream; seconds = sample / 76800.
    """
    y = track_center(to_symbol_samples(iq, sample_rate, center_hz))
    return decode_symbols(_tone_energy_difference(y))


SYMBOL_STREAM_RATE = BAUD * SPS
_CHUNK_S = 6.0
_OVERLAP_S = 0.6  # longer than a frame (about 70 ms) so none is cut at a chunk boundary
_DEDUP_WINDOW_S = 0.3


def signal_present(iq: np.ndarray, sample_rate: float) -> bool:
    """Cheap check that a 9600 baud FSK signal (+-9 kHz of spectrum) is in *iq*."""
    if len(iq) < 4096:
        return False
    nfft = 4096
    count = len(iq) // nfft
    blocks = np.asarray(iq[: count * nfft]).reshape(count, nfft)
    power = (np.abs(np.fft.fft(blocks * np.hanning(nfft), axis=1)) ** 2).mean(axis=0)
    freqs = np.fft.fftfreq(nfft, 1.0 / sample_rate)
    inband = np.abs(freqs) < 9000.0
    outband = (np.abs(freqs) > 15000.0) & (np.abs(freqs) < 30000.0)
    if not outband.any():
        return True
    return bool(power[inband].mean() > 1.15 * np.median(power[outband]))


class GeoscanFskStream:
    """Feeds arbitrary I/Q blocks to the Geoscan detector, chunked with overlap."""

    def __init__(self, sample_rate: float) -> None:
        self._rate = float(sample_rate)
        self._chunk = int(_CHUNK_S * self._rate)
        self._overlap = int(_OVERLAP_S * self._rate)
        self._buf = np.zeros(0, dtype=np.complex64)
        self._buf_start = 0  # absolute index of _buf[0]
        self._recent: dict[bytes, float] = {}
        self.last_frame_times: list[float] = []  # seconds of each frame feed()/flush() returned

    def reset(self) -> None:
        """Forget buffered samples and recent frames."""
        self._buf = np.zeros(0, dtype=np.complex64)
        self._buf_start = 0
        self._recent.clear()

    def feed(self, iq: np.ndarray) -> list[GeoscanFrame]:
        """Add I/Q samples; return newly decoded (de-duplicated) frames."""
        self._buf = np.concatenate([self._buf, np.asarray(iq, dtype=np.complex64)])
        out: list[GeoscanFrame] = []
        self.last_frame_times = []
        while len(self._buf) >= self._chunk:
            out.extend(self._decode_buffer())
            drop = len(self._buf) - self._overlap
            self._buf = self._buf[drop:]
            self._buf_start += drop
        return out

    def flush(self) -> list[GeoscanFrame]:
        """Decode whatever is buffered (end of stream)."""
        self.last_frame_times = []
        out = self._decode_buffer() if len(self._buf) >= 8192 else []
        self._buf = np.zeros(0, dtype=np.complex64)
        return out

    def _decode_buffer(self) -> list[GeoscanFrame]:
        if not signal_present(self._buf, self._rate):
            return []
        t0 = self._buf_start / self._rate
        fresh: list[GeoscanFrame] = []
        for frame in decode_iq(self._buf, self._rate):
            t_abs = t0 + frame.sample / SYMBOL_STREAM_RATE
            prev = self._recent.get(frame.payload)
            self._recent[frame.payload] = t_abs
            if prev is not None and abs(t_abs - prev) < _DEDUP_WINDOW_S:
                continue
            fresh.append(frame)
            self.last_frame_times.append(t_abs)
        horizon = t0 - 2 * _CHUNK_S
        for key in [k for k, v in self._recent.items() if v < horizon]:
            del self._recent[key]
        return fresh


class GeoscanFskSdrDemod(QThread):
    """Runs a GeoscanFskStream on an SDR pipeline's raw I/Q in a worker thread.

    Usage: ``demod = GeoscanFskSdrDemod(int(pipeline._device.sample_rate))``, connect
    ``frame_received`` (payload bytes, weak bits corrected), ``demod.start()``,
    ``pipeline.subscribe(demod.push_samples)``; undo with unsubscribe and ``demod.stop()``.
    """

    frame_received: Signal = Signal(bytes, int)

    def __init__(self, sample_rate: int, parent: Any = None) -> None:
        super().__init__(parent)
        self._stream = GeoscanFskStream(sample_rate)
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=256)
        self._stop_event = threading.Event()

    def push_samples(self, iq: np.ndarray) -> None:
        """Receive one I/Q block from SDRPipeline.subscribe() (any thread)."""
        with contextlib.suppress(queue.Full):  # behind: dropping a block only costs frames
            self._q.put_nowait(iq.astype(np.complex64))

    def stop(self) -> None:
        """Stop the worker thread."""
        self._stop_event.set()
        self.wait(3000)

    def run(self) -> None:
        """Decode queued blocks until stopped."""
        while not self._stop_event.is_set():
            try:
                iq = self._q.get(timeout=0.1)
            except queue.Empty:
                continue
            for frame in self._stream.feed(iq):
                self.frame_received.emit(frame.payload, frame.flips)


class GeoscanFskFileDecoder(QThread):
    """Decode a whole I/Q recording with the Geoscan detector, faster than real time.

    Signals: ``frame_found(payload, seconds, flips)``, ``progress(fraction, frames)``,
    ``decoded(recording seconds, elapsed seconds, frames)``, ``failed(message)``.
    """

    frame_found: Signal = Signal(bytes, float, int)
    progress: Signal = Signal(float, int)
    decoded: Signal = Signal(float, float, int)
    failed: Signal = Signal(str)

    _PROGRESS_INTERVAL_S = 0.25

    def __init__(self, path: Any, parent: Any = None) -> None:
        super().__init__(parent)
        self._path = path
        self._cancel = threading.Event()

    def cancel(self) -> None:
        """Ask the worker to stop at the next block and wait for it."""
        self._cancel.set()
        self.wait(5000)

    def run(self) -> None:
        """Read the file block by block and emit every frame found."""
        import time

        from comms.telemetry.iq_wav import WavError, iter_iq_blocks, read_wav_info

        if not _SCIPY_AVAILABLE:
            self.failed.emit("scipy is not installed")
            return
        try:
            info = read_wav_info(self._path)
        except (WavError, ValueError) as exc:
            self.failed.emit(str(exc))
            return
        stream = GeoscanFskStream(info.sample_rate)
        started = last_report = time.monotonic()
        frames = 0
        done = 0
        try:
            for block in iter_iq_blocks(self._path, info):
                if self._cancel.is_set():
                    return
                for frame, when in zip(stream.feed(block), stream.last_frame_times, strict=True):
                    frames += 1
                    self.frame_found.emit(frame.payload, when, frame.flips)
                done += len(block)
                now = time.monotonic()
                if now - last_report >= self._PROGRESS_INTERVAL_S:
                    last_report = now
                    self.progress.emit(done / max(info.frames, 1), frames)
            for frame, when in zip(stream.flush(), stream.last_frame_times, strict=True):
                frames += 1
                self.frame_found.emit(frame.payload, when, frame.flips)
        except OSError as exc:
            self.failed.emit(str(exc))
            return
        self.progress.emit(1.0, frames)
        self.decoded.emit(info.duration_s, time.monotonic() - started, frames)
