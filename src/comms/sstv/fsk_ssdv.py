"""SSDV from a raw 2FSK downlink (800 baud, tones 1600 Hz apart), e.g. HADES-SA.

Why this exists
---------------
HADES-SA (NORAD 68446, 436.875 MHz, SatNOGS "FSK 800 bps 1600 Hz separation") sends
SSDV images as bare 2FSK: no AX.25/HDLC and no CCSDS framing, so neither the
"SSDV (AX.25)" mode (Direwolf) nor the "SSDV (CCSDS BPSK 9k6)" mode (ASRTU-1) can see it.

Stream format (found by analysing a real pass on 2026-10-12)
------------------------------------------------------------
* 800 baud 2FSK, tone spacing 1600 Hz (modulation index 2). Bit 1 is the *lower* tone.
* Each packet is the standard 256-byte SSDV packet (header, 205 payload bytes, CRC-32,
  32 Reed-Solomon parity bytes) **without** its leading ``55 66``; the callsign field
  starts with ``BF 35``, which therefore doubles as the sync word. 252 bytes follow the
  sync word, then ``0x55`` filler. Rebuilding ``55 66 BF 35`` + 252 bytes gives a packet
  the stock ``ssdv`` tool decodes (the CRC-32 only checks out with that exact prefix).
* This is AMSAT-EA's "Genesis" family framing, documented in "HADES-SA SpinnyONE
  Transmissions Description" (V1.0, 2026-02-06): training ``AA..``, sync ``BF 35``, size,
  type/address nibbles (address 3 = HADES-SA), data, CRC-16. SSDV is type 10 (size 251,
  type/address ``A3``), so ``BF 35 FB A3`` is really sync + size + type/address, which the
  SSDV tool reads as the callsign. The other packets of the cycle (telemetry types 1-5, 8,
  9, 12, 14, 15, CODEC2 voice type 11, PN9 type 13) share the sync word and are not
  SSDV; they are rejected by the CRC-32 / header checks below.

Demodulation
------------
Non-coherent: the I/Q is decimated to 12.5 kHz, the two tone frequencies are found from
a 6 s spectrum, each symbol is correlated with both tones and the stronger one wins.
Symbol timing is the phase that maximises the decision margin. Windows overlap by half
and only sync words in the first half are taken, so a packet is never split by a window
edge.

A packet whose CRC-32 is valid is reported as verified. One whose CRC fails (bit errors)
is still reported -- ssdv's Reed-Solomon decoder can repair up to 16 bad bytes -- but only
if its sync word has at most one bit error and its header looks like SSDV.
"""

from __future__ import annotations

import math
import queue
import threading
import zlib
from typing import Any, NamedTuple

import numpy as np
from PySide6.QtCore import QThread, Signal

try:
    from scipy import signal as sp_signal

    _SCIPY_AVAILABLE: bool = True
except ImportError:
    sp_signal = None
    _SCIPY_AVAILABLE = False

BAUD = 800
TONE_SEPARATION_HZ = 1600.0
WORK_RATE = 12500  # Hz; 15.625 samples per symbol
SYNC_WORD = b"\xbf\x35"
BODY_BYTES = 252  # bytes after the sync word
PACKET_PREFIX = b"\x55\x66" + SYNC_WORD  # restores a standard 256-byte SSDV packet
PACKET_SIZE = 256
_CRC_END = PACKET_SIZE - 4 - 32  # CRC-32 covers packet[1:_CRC_END]

_WINDOW_S = 6.0
_STEP_S = 3.0
_WINDOW = int(_WINDOW_S * WORK_RATE)
_STEP = int(_STEP_S * WORK_RATE)
_STEP_SYMBOLS = int(_STEP_S * BAUD)  # sync hits are taken from the first half only
# The 200 baud downlink ("FSK 200 bps 1125 Hz separation") carries the same packets four
# times slower: one SSDV packet takes 2064 / 200 = 10.3 s, so the window must hold a whole
# packet after a sync word found in its first _SLOW_STEP_S seconds. The tone spacing is
# nominally 1125 Hz and was measured at 1150-1190 Hz on real passes (2026-10-30, 2026-11-12).
SLOW_BAUD = 200
SLOW_SEPARATIONS = tuple(float(v) for v in range(1050, 1260, 10))
_SLOW_WINDOW_S = 14.0
_SLOW_STEP_S = 3.5
_SLOW_WINDOW = int(_SLOW_WINDOW_S * WORK_RATE)
_SLOW_STEP = int(_SLOW_STEP_S * WORK_RATE)
_SLOW_STEP_SYMBOLS = int(_SLOW_STEP_S * SLOW_BAUD)
# Tone search: the pair must lie within +-_SEARCH_HZ of the centre, and each tone must
# stand out from the median of the smoothed spectrum by this power ratio (about 7 dB).
_SEARCH_HZ = 5500.0
_TONE_RATIO = 5.0
_SPECTRUM_FFT = 1 << 17
SYNC_BITS = np.unpackbits(np.frombuffer(SYNC_WORD, dtype=np.uint8))
_MAX_SYNC_ERRORS_VERIFIED = 2
_MAX_SYNC_ERRORS_UNVERIFIED = 1
_SYNC_MERGE_SYMBOLS = 40  # candidates closer than this are the same packet
SAMPLES_PER_SYMBOL = WORK_RATE / BAUD
# Per-packet timing refinement: offsets (in samples) tried around the window-wide phase.
_REFINE_OFFSETS = tuple(np.arange(-2.0, 2.01, 0.5).tolist())
# Decimator overlap-save margins, in units of `up` output samples / `down` input samples.
_DROP_UNITS = 16
_TAIL_UNITS = 32


class FskSsdvPacket(NamedTuple):
    """One SSDV packet from the 2FSK stream."""

    data: bytes  # 256 bytes, starting with 55 66
    verified: bool  # CRC-32 valid (no bit errors); False = left to ssdv's RS decoder
    time_s: float = 0.0  # sync word, seconds from the first sample fed


def crc_ok(packet: bytes) -> bool:
    """True if a 256-byte SSDV packet's CRC-32 matches."""
    if len(packet) != PACKET_SIZE:
        return False
    return zlib.crc32(packet[1:_CRC_END]) == int.from_bytes(packet[_CRC_END : _CRC_END + 4], "big")


def header_plausible(packet: bytes) -> bool:
    """Cheap SSDV header sanity check for a packet whose CRC failed.

    Header after ``55 66``: callsign(4), image id, packet id(2), width/16, height/16,
    flags, MCU offset, MCU index(2).
    """
    if len(packet) != PACKET_SIZE:
        return False
    width, height = packet[9], packet[10]
    return 1 <= width <= 64 and 1 <= height <= 64


class Decimator:
    """Streaming I/Q decimation to WORK_RATE (overlap-save around scipy's resample_poly)."""

    def __init__(self, sample_rate: float) -> None:
        rate = int(round(sample_rate))
        g = math.gcd(rate, WORK_RATE)
        self.up = WORK_RATE // g
        self.down = rate // g
        self._pending = np.zeros(0, dtype=np.complex64)
        self._tail = np.zeros(0, dtype=np.complex64)
        # Work on blocks of about a quarter second.
        self._min_units = max(1, int(0.25 * WORK_RATE / self.up))

    def push(self, iq: np.ndarray) -> np.ndarray:
        """Add raw I/Q; return the newly available samples at WORK_RATE."""
        self._pending = np.concatenate([self._pending, np.asarray(iq, dtype=np.complex64)])
        units = len(self._pending) // self.down
        if units < self._min_units:
            return np.zeros(0, dtype=np.complex64)
        n = units * self.down
        x = np.concatenate([self._tail, self._pending[:n]])
        self._pending = self._pending[n:]
        y = np.asarray(sp_signal.resample_poly(x, self.up, self.down), dtype=np.complex64)
        drop = _DROP_UNITS * self.up if len(self._tail) else 0
        hold = _DROP_UNITS * self.up
        keep_raw = min(len(x), _TAIL_UNITS * self.down)
        self._tail = x[len(x) - keep_raw :].copy()
        return y[drop : max(drop, len(y) - hold)]


def find_tones(
    seg: np.ndarray,
    ratio: float = _TONE_RATIO,
    separations: tuple[float, ...] | None = None,
) -> tuple[float, float] | None:
    """Frequencies (Hz, low and high) of the FSK tone pair in *seg*, or None if absent.

    *separations* are the tone spacings (Hz) to try (default: TONE_SEPARATION_HZ only); the
    pair with the strongest lines wins.
    """
    n = len(seg)
    if n < WORK_RATE:
        return None
    spec = np.abs(np.fft.fft(seg * np.hanning(n), _SPECTRUM_FFT)) ** 2
    spec = np.fft.fftshift(spec)
    freqs = np.fft.fftshift(np.fft.fftfreq(_SPECTRUM_FFT, 1.0 / WORK_RATE))
    bin_hz = WORK_RATE / _SPECTRUM_FFT
    width = max(1, int(round(30.0 / bin_hz)))
    csum = np.concatenate([[0.0], np.cumsum(spec)])
    half = width // 2
    idx = np.arange(_SPECTRUM_FFT)
    lo = np.clip(idx - half, 0, _SPECTRUM_FFT)
    hi = np.clip(idx + half + 1, 0, _SPECTRUM_FFT)
    smooth = (csum[hi] - csum[lo]) / (hi - lo)
    band = np.abs(freqs) < _SEARCH_HZ
    floor = float(np.median(smooth[band]))
    if floor <= 0.0:
        return None
    best_score = 0.0
    best_pair: tuple[int, int] | None = None
    for separation in separations or (TONE_SEPARATION_HZ,):
        sep = int(round(separation / bin_hz))
        first = np.flatnonzero(band & (freqs <= _SEARCH_HZ - separation))
        if len(first) == 0:
            continue
        score = smooth[first] * smooth[first + sep]
        top = int(np.argmax(score))
        if float(score[top]) > best_score:
            best_score, best_pair = float(score[top]), (int(first[top]), sep)
    if best_pair is None:
        return None
    best, sep = best_pair
    if smooth[best] < ratio * floor or smooth[best + sep] < ratio * floor:
        return None
    return float(freqs[best]), float(freqs[best + sep])


def tone_sums(seg: np.ndarray, f_low: float, f_high: float) -> tuple[np.ndarray, np.ndarray]:
    """Running sums of *seg* mixed with each tone (symbol energies are differences of these)."""
    t = np.arange(len(seg)) / WORK_RATE
    c_high = np.concatenate([[0], np.cumsum(seg * np.exp(-2j * np.pi * f_high * t))])
    c_low = np.concatenate([[0], np.cumsum(seg * np.exp(-2j * np.pi * f_low * t))])
    return c_high, c_low


def symbol_energies(
    c_high: np.ndarray,
    c_low: np.ndarray,
    start: float,
    count: int,
    sps: float = SAMPLES_PER_SYMBOL,
) -> tuple[np.ndarray, np.ndarray]:
    """Per-symbol energy at each tone for *count* symbols of *sps* samples from *start*."""
    pos = start + np.arange(count + 1) * sps
    grid = np.arange(len(c_high))
    high = np.interp(pos, grid, c_high.real) + 1j * np.interp(pos, grid, c_high.imag)
    low = np.interp(pos, grid, c_low.real) + 1j * np.interp(pos, grid, c_low.imag)
    return np.abs(np.diff(high)) ** 2, np.abs(np.diff(low)) ** 2


def best_phase(c_high: np.ndarray, c_low: np.ndarray, sps: float = SAMPLES_PER_SYMBOL) -> float:
    """Symbol timing phase (in samples) with the largest average decision margin."""
    n = len(c_high) - 1
    best_score = -1.0
    best = 0.0
    for phase in np.arange(0.0, sps, 0.5):
        count = int((n - phase) / sps) - 1
        e_high, e_low = symbol_energies(c_high, c_low, phase, count, sps)
        score = float(np.sum(np.abs(e_high - e_low) / (e_high + e_low + 1e-12)))
        if score > best_score:
            best_score, best = score, float(phase)
    return best


def sync_candidates(
    bits: np.ndarray, need: int | None = None, step_symbols: int = _STEP_SYMBOLS
) -> list[tuple[int, int]]:
    """Positions ``(bit_index, sync_errors)`` where the sync word matches with few errors.

    Only positions in the first half window are taken (the second half is the first half
    of the next window), and only where a whole packet follows (*need* bits from the
    start of the sync word; default: an SSDV packet).
    """
    n = len(bits)
    if need is None:
        need = 16 + 8 * BODY_BYTES
    if n < need:
        return []
    count = n - 15
    errors = np.zeros(count, dtype=np.int32)
    for k in range(16):
        errors += bits[k : k + count] != SYNC_BITS[k]
    stop = min(count, step_symbols, n - need + 1)
    return [
        (int(i), int(errors[i])) for i in np.flatnonzero(errors[:stop] <= _MAX_SYNC_ERRORS_VERIFIED)
    ]


def refine_packet(
    c_high: np.ndarray,
    c_low: np.ndarray,
    start: float,
    count: int | None = None,
    sps: float = SAMPLES_PER_SYMBOL,
) -> tuple[np.ndarray, np.ndarray]:
    """Re-time one packet: try small timing offsets, keep the one that captures most energy.

    The window-wide timing phase is a compromise; locally a fraction of a symbol (or
    more, after a deep fade) can be better. *count* is the number of symbols after
    the start (default: a whole SSDV packet). Returns the per-symbol energies at each tone.
    """
    if count is None:
        count = 16 + 8 * BODY_BYTES
    best_score = -1.0
    best: tuple[np.ndarray, np.ndarray] | None = None
    for offset in _REFINE_OFFSETS:
        e_high, e_low = symbol_energies(c_high, c_low, start + offset, count, sps)
        score = float(np.sum(np.maximum(e_high, e_low)))
        if score > best_score:
            best_score, best = score, (e_high, e_low)
    assert best is not None
    return best


def decode_window(
    seg: np.ndarray,
    baud: float = BAUD,
    separations: tuple[float, ...] | None = None,
    step_symbols: int = _STEP_SYMBOLS,
) -> list[FskSsdvPacket]:
    """Decode one window of I/Q at WORK_RATE into SSDV packets (2FSK at *baud*)."""
    tones = find_tones(seg, separations=separations)
    if tones is None:
        return []
    sps = WORK_RATE / baud
    c_high, c_low = tone_sums(seg, tones[0], tones[1])
    phase = best_phase(c_high, c_low, sps)
    n = len(c_high) - 1
    e_high, e_low = symbol_energies(c_high, c_low, phase, int((n - phase) / sps) - 1, sps)
    margin = e_high - e_low
    candidates: list[tuple[int, int, float]] = []
    for polarity in (-1.0, 1.0):  # bit 1 is the low tone, so the normal polarity is -1
        bits = ((polarity * margin) > 0).astype(np.uint8)
        candidates.extend((i, e, polarity) for i, e in sync_candidates(bits, None, step_symbols))
    # One packet can be found in both polarities or one bit apart: keep the best of each.
    candidates.sort(key=lambda c: (c[1], c[0]))
    kept: list[tuple[int, int, float]] = []
    for cand in candidates:
        if any(abs(cand[0] - k[0]) < _SYNC_MERGE_SYMBOLS for k in kept):
            continue
        kept.append(cand)
    kept.sort(key=lambda c: c[0])
    packets: list[FskSsdvPacket] = []
    for index, _errors, polarity in kept:
        eh, el = refine_packet(c_high, c_low, phase + index * sps, None, sps)
        bits = ((polarity * (eh - el)) > 0).astype(np.uint8)
        errors = int(np.count_nonzero(bits[:16] != SYNC_BITS))
        if errors > _MAX_SYNC_ERRORS_VERIFIED:
            continue
        packet = PACKET_PREFIX + np.packbits(bits[16:]).tobytes()
        at = float(phase + index * sps) / WORK_RATE
        if crc_ok(packet):
            packets.append(FskSsdvPacket(packet, True, at))
        elif errors <= _MAX_SYNC_ERRORS_UNVERIFIED and header_plausible(packet):
            packets.append(FskSsdvPacket(packet, False, at))
    return packets


def decode_window_slow(seg: np.ndarray) -> list[FskSsdvPacket]:
    """Decode one window of I/Q at WORK_RATE into SSDV packets (200 baud downlink)."""
    return decode_window(seg, SLOW_BAUD, SLOW_SEPARATIONS, _SLOW_STEP_SYMBOLS)


class FskSsdvStream:
    """Feeds arbitrary I/Q blocks to the 2FSK SSDV demodulator."""

    def __init__(self, sample_rate: float) -> None:
        self._rate = float(sample_rate)
        self._decimator = Decimator(self._rate)
        self._buf = np.zeros(0, dtype=np.complex64)
        self._slow_buf = np.zeros(0, dtype=np.complex64)
        self._dropped = 0  # samples removed from the front of self._buf
        self._slow_dropped = 0

    def reset(self) -> None:
        """Forget buffered samples."""
        self._dropped = self._slow_dropped = 0
        self._buf = np.zeros(0, dtype=np.complex64)
        self._slow_buf = np.zeros(0, dtype=np.complex64)
        self._decimator = Decimator(self._rate)

    def feed(self, iq: np.ndarray) -> list[FskSsdvPacket]:
        """Add I/Q samples; return the SSDV packets found in the completed windows.

        Both downlinks (800 baud and 200 baud) are tried: only one is on the air at a
        time, and a window without that signal yields nothing (no CRC-32 match).
        """
        if not _SCIPY_AVAILABLE:
            return []
        y = self._decimator.push(iq)
        if len(y):
            self._buf = np.concatenate([self._buf, y])
            self._slow_buf = np.concatenate([self._slow_buf, y])
        out: list[FskSsdvPacket] = []
        while len(self._buf) >= _WINDOW:
            t0 = self._dropped / WORK_RATE
            out.extend(p._replace(time_s=t0 + p.time_s) for p in decode_window(self._buf[:_WINDOW]))
            self._buf = self._buf[_STEP:]
            self._dropped += _STEP
        while len(self._slow_buf) >= _SLOW_WINDOW:
            t0 = self._slow_dropped / WORK_RATE
            out.extend(
                p._replace(time_s=t0 + p.time_s)
                for p in decode_window_slow(self._slow_buf[:_SLOW_WINDOW])
            )
            self._slow_buf = self._slow_buf[_SLOW_STEP:]
            self._slow_dropped += _SLOW_STEP
        return out


class FskSsdvSdrDemod(QThread):
    """Runs a FskSsdvStream on an SDR pipeline's raw I/Q in a worker thread.

    Usage
    -----
    demod = FskSsdvSdrDemod(sample_rate=int(pipeline._device.sample_rate))
    demod.packet_received.connect(consumer)   # (bytes: 256-byte packet, bool: CRC valid)
    demod.start()
    pipeline.subscribe(demod.push_samples)
    ...
    pipeline.unsubscribe(demod.push_samples)
    demod.stop()
    """

    packet_received: Signal = Signal(bytes, bool)

    def __init__(self, sample_rate: int, parent: Any = None) -> None:
        super().__init__(parent)
        self._stream = FskSsdvStream(sample_rate)
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=256)
        self._stop_event = threading.Event()
        self._diag_drop_count = 0

    def push_samples(self, iq: np.ndarray) -> None:
        """Receive one I/Q block from SDRPipeline.subscribe() (any thread)."""
        try:
            self._q.put_nowait(iq.astype(np.complex64))
        except queue.Full:
            self._diag_drop_count += 1
            if self._diag_drop_count == 1 or self._diag_drop_count % 50 == 0:
                from sdr.diag_log import get_sdr_diag_logger

                get_sdr_diag_logger().info(
                    "fsk_ssdv queue full, dropped block (total drops=%d)",
                    self._diag_drop_count,
                )

    def stop(self) -> None:
        """Stop the worker thread."""
        self._stop_event.set()
        self.wait(3000)

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                iq = self._q.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                packets = self._stream.feed(iq)
            except Exception:
                from sdr.diag_log import get_sdr_diag_logger

                get_sdr_diag_logger().exception("FskSsdvSdrDemod.run(): feed() raised")
                raise
            for packet in packets:
                self.packet_received.emit(packet.data, packet.verified)


class FskSsdvFileDecoder(QThread):
    """Decode a whole I/Q recording file with FskSsdvStream, much faster than real time.

    Usage
    -----
    job = FskSsdvFileDecoder(path)
    job.progress.connect(show)          # (float 0..1, int packets so far)
    job.packet_found.connect(consumer)  # (bytes: packet, bool: CRC valid, float: seconds in)
    job.decoded.connect(done)           # (float: recording seconds, float: elapsed, int packets)
    job.failed.connect(error)           # (str)
    job.start()
    ...
    job.cancel()                        # stops early; decoded is then not emitted
    """

    packet_found: Signal = Signal(bytes, bool, float)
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
        stream = FskSsdvStream(info.sample_rate)
        started = last_report = time.monotonic()
        packets = 0
        done = 0
        try:
            for block in iter_iq_blocks(self._path, info):
                if self._cancel.is_set():
                    return
                for packet in stream.feed(block):
                    packets += 1
                    self.packet_found.emit(packet.data, packet.verified, packet.time_s)
                done += len(block)
                now = time.monotonic()
                if now - last_report >= self._PROGRESS_INTERVAL_S:
                    last_report = now
                    self.progress.emit(done / max(info.frames, 1), packets)
            # Silence completes the last window, so a packet at the very end is not lost.
            silence = np.zeros(int(8 * info.sample_rate), dtype=np.complex64)
            for packet in stream.feed(silence):
                packets += 1
                self.packet_found.emit(packet.data, packet.verified, packet.time_s)
        except OSError as exc:
            self.failed.emit(str(exc))
            return
        self.progress.emit(1.0, packets)
        self.decoded.emit(info.duration_s, time.monotonic() - started, packets)
