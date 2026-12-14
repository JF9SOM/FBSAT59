"""Coherent decoder for 4800/9600 baud USP (Unified SPUTNIX Protocol) downlinks.

gr-satellites demodulates these with an FM discriminator, which needs a stronger signal than a
satellite pass often delivers. The signal is GMSK with modulation index 0.5, so this module runs
the coherent MSK detector of :mod:`comms.aprs.coherent_msk` instead and keeps its soft decisions
for the error correction. The USP layers follow gr-satellites' ``usp_deframer``:

    64 bit sync word | 64 symbol PLS | r=1/2 K=7 convolutional code | CCSDS scrambler |
    shortened dual-basis RS(255,223) | 4 byte header | AX.25 frame

Only frames that pass the Reed-Solomon decoder are returned.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from comms.aprs import coherent_msk as msk
from comms.ax100digi import rs_ccsds

try:
    from scipy import signal as sp_signal
except ImportError:
    sp_signal = None

SYNCWORD = "0101000001110010111101100100101100101101100100001011000111110101"
# The PLS code word of the short (48 data byte) frame; the long (223 byte) one is its
# exclusive-or with alternating bits.
_PLS_SHORT = "0111000110011101100000111100100101010011010000100010110111111010"
_PLS_BITS = 64
_DATA_SHORT, _DATA_LONG = 48, 223

# The demodulator settings: low-pass cutoff as a fraction of the baud rate, and the
# carrier-phase averaging window in symbols each side. A few of them find the sync words; all of
# them are then tried on each frame found, cut out of the chunk so that the result does not
# depend on where the chunk happens to begin.
_SEARCH_SETTINGS = ((0.52, 0.66), (6,))
_FRAME_SETTINGS = ((0.47, 0.52, 0.6, 0.66), (3, 4, 5, 6, 8))
# Normalised sync word correlation (1.0 = clean) above which a position is noted.
_SYNC_THRESHOLD = 0.65
# A real sync word shows up in several settings; a noise hit mostly in one or two.
_MIN_SEARCH_HITS = 2
_MIN_FRAME_HITS = 24
# Candidates decoded per frame, best correlation first, in batches.
_MAX_CANDIDATES = 160
_BATCH = 16
# Two hits closer than this (symbols) are the same frame.
_SAME_FRAME_SYMBOLS = 64
# Symbols kept before and after a long frame when it is cut out of the chunk.
_FRAME_MARGIN = 64
_LONG_FRAME_SYMBOLS = 64 + 64 + 16 * (223 + 32)
# Cost of a phase slip in viterbi(), in units of the mean decision magnitude.
_SLIP_PENALTY = 8.0
# Impulse noise weighting: the noise is measured above this fraction of the baud rate (outside
# the signal) over this many seconds.
_NOISE_EDGE_FACTOR = 1.1
_NOISE_SMOOTH_S = 0.003


def _bipolar(bits: str) -> np.ndarray:
    return np.array([1.0 if b == "1" else -1.0 for b in bits], dtype=np.float32)


_SYNC = _bipolar(SYNCWORD)
_PLS = np.stack([_bipolar(_PLS_SHORT), _bipolar(_PLS_SHORT) * -_bipolar("01" * 32)])


def _ccsds_sequence(n_bytes: int) -> np.ndarray:
    """The CCSDS pseudo-random sequence (x^8 + x^7 + x^5 + x^3 + 1, all ones), as bytes."""
    reg = 0xFF
    bits = np.zeros(n_bytes * 8, dtype=np.uint8)
    for i in range(len(bits)):
        bits[i] = reg & 1
        new = bin(reg & 0xA9).count("1") & 1
        reg = (reg >> 1) | (new << 7)
    return np.packbits(bits)


_SCRAMBLE = _ccsds_sequence(255)


def _parity(value: int) -> int:
    return bin(value).count("1") & 1


# Convolutional code [79, -109] (CCSDS, second output inverted).
_OUTPUT = np.array(
    [[2 * _parity(r & 0x4F) - 1, 2 * (_parity(r & 0x6D) ^ 1) - 1] for r in range(128)],
    dtype=np.float32,
)
_PREV = np.array([[ns >> 1, (ns >> 1) | 32] for ns in range(64)])
_REG = np.array([[((s << 1) | (ns & 1)) & 127 for s in _PREV[ns]] for ns in range(64)])
_BRANCH = _OUTPUT[_REG].reshape(128, 2)  # (state*2 + choice, output)


# For every (next state, predecessor choice): the two coded bits as +-1.
_OUT0 = _OUTPUT[_REG][:, :, 0]
_OUT1 = _OUTPUT[_REG][:, :, 1]


def viterbi(wave: np.ndarray) -> np.ndarray:
    """Jointly decode a batch of coherent MSK decision rows into rows of 0/1 bits.

    The detector's decisions are not the coded bits themselves: a coded 1 keeps the sign of the
    previous decision, a 0 flips it. Decoding that accumulation together with the convolutional
    code (states: 64 code states x the sign) avoids the error doubling of slicing it first.
    A carrier phase slip inverts every later decision, so the sign may also flip at a cost.
    """
    batch, n_bits = wave.shape[0], wave.shape[1] // 2
    pairs = wave[:, : 2 * n_bits].reshape(batch, n_bits, 2).astype(np.float32)
    metric = np.full((batch, 2, 64), -1e9, dtype=np.float32)  # sign index 0: +1, 1: -1
    metric[:, :, 0] = 0.0  # the encoder starts in state 0, the sign is unknown
    choice = np.zeros((n_bits, batch, 2, 64), dtype=np.uint8)
    # The predecessor has the other sign when the two coded bits differ.
    flips = (_OUT0 * _OUT1 < 0).astype(np.intp)
    sign_from = np.stack([flips, 1 - flips])  # (next sign, state, choice)
    penalty = (_SLIP_PENALTY * np.abs(pairs).mean(axis=(1, 2)))[:, None, None]
    slipped = np.zeros((n_bits, batch, 2, 64), dtype=bool)
    state_from = np.broadcast_to(_PREV, (2, 64, 2))
    for t in range(n_bits):
        gain = pairs[:, t, 0, None, None] * _OUT1 + pairs[:, t, 1, None, None]  # (batch, 64, 2)
        cand = metric[:, sign_from, state_from] + np.stack([gain, -gain], axis=1)
        second = cand[..., 1] > cand[..., 0]
        choice[t] = second
        metric = np.where(second, cand[..., 1], cand[..., 0])
        other = metric[:, ::-1] - penalty
        slipped[t] = other > metric
        metric = np.maximum(metric, other)
    best = metric.reshape(batch, 128).argmax(axis=1)
    sign, state = best // 64, best % 64
    rows = np.arange(batch)
    bits = np.zeros((batch, n_bits), dtype=np.uint8)
    for t in range(n_bits - 1, -1, -1):
        bits[:, t] = state & 1
        sign = np.where(slipped[t, rows, sign, state], 1 - sign, sign)
        picked = choice[t, rows, sign, state]
        sign, state = sign_from[sign, state, picked], _PREV[state, picked]
    return bits


def frame_from_bits(bits: np.ndarray) -> bytes | None:
    """Descramble, Reed-Solomon decode and crop one Viterbi output row."""
    block = np.packbits(bits)
    codeword = bytes(block ^ _SCRAMBLE[: len(block)])
    try:
        _, message = rs_ccsds.decode_shortened(codeword)
    except (rs_ccsds.RsUncorrectableError, rs_ccsds.RsUnavailableError):
        return None
    length = int.from_bytes(message[2:4], "little")
    if not 0 < length <= len(message) - 4:
        return None
    return message[4 : 4 + length]


def _payload(soft: np.ndarray, wave: np.ndarray, start: int) -> np.ndarray | None:
    """The coded part of the frame whose sync word starts at *start*, if all of it is there.

    The PLS is read from the differential *soft* values, the coded symbols are returned as the
    coherent decisions (*wave*) for viterbi().
    """
    pls_at = start + len(_SYNC)
    pls = soft[pls_at : pls_at + _PLS_BITS]
    if len(pls) < _PLS_BITS:
        return None
    data_len = _DATA_LONG if int(np.argmax(_PLS @ pls)) else _DATA_SHORT
    n = 16 * (data_len + 32)
    coded = wave[pls_at + _PLS_BITS : pls_at + _PLS_BITS + n]
    return coded if len(coded) == n else None


def sync_positions(soft: np.ndarray) -> list[tuple[float, int]]:
    """``(correlation, start)`` of sync words in a soft symbol stream (sign = polarity)."""
    if len(soft) < len(_SYNC):
        return []
    corr = np.correlate(soft, _SYNC, mode="valid")
    norm = np.convolve(np.abs(soft), np.ones(len(_SYNC), dtype=np.float32), mode="valid")
    score = corr / (norm + 1e-9)
    return [(float(score[i]), int(i)) for i in np.flatnonzero(np.abs(score) >= _SYNC_THRESHOLD)]


def suppress_impulses(iq: np.ndarray, sample_rate: float, baud: int) -> np.ndarray:
    """Scale down the moments in which broadband noise rises above its usual level.

    Local impulse noise covers the whole band for tens of milliseconds, so it shows outside the
    signal too. Weighting each moment by the inverse of that noise power keeps the decoder from
    trusting it (and from losing the carrier phase there).
    """
    taps = sp_signal.firwin(101, _NOISE_EDGE_FACTOR * baud, fs=sample_rate, pass_zero=False)
    outside = sp_signal.fftconvolve(iq, taps, mode="same")
    n = max(1, int(_NOISE_SMOOTH_S * sample_rate))
    power = sp_signal.fftconvolve(np.abs(outside) ** 2, np.ones(n) / n, mode="same")
    floor = float(np.median(power))
    return np.asarray(iq * (floor / np.maximum(power, floor + 1e-30)), dtype=np.complex64)


class UspDecoder(msk.CoherentMskDecoder):
    """Chunk decoder: complex I/Q at *sample_rate* -> USP (AX.25) frames."""

    def _soft_streams(
        self, resampled: np.ndarray, settings: tuple[tuple[float, ...], tuple[int, ...]]
    ) -> list[tuple[float, np.ndarray, np.ndarray]]:
        """Decisions of every timing phase under each of *settings*.

        Returns ``(symbol offset of the first decision, soft, coherent decisions)``: *soft* is the
        differential decision (for the sync word and PLS), the other what viterbi() takes.
        """
        spb = msk.SAMPLES_PER_SYMBOL
        window = np.cos(np.pi * np.arange(-spb, spb + 1) / (2 * spb))
        streams: list[tuple[float, np.ndarray, np.ndarray]] = []
        for factor in settings[0]:
            taps = sp_signal.firwin(101, factor * self.baud, fs=self.symbol_rate_hz)
            y = np.asarray(sp_signal.lfilter(taps, 1.0, resampled), dtype=np.complex64)
            for phase_window in settings[1]:
                for phase in range(spb):
                    theta = msk._track_carrier_phase(y, phase, phase_window)
                    yd = y * np.exp(-1j * theta)
                    idx = np.arange(phase, phase + spb * ((len(y) - phase) // spb), spb)
                    k = np.arange(len(idx))
                    i_arm = np.convolve(yd.real, window, mode="same")[idx]
                    q_arm = np.convolve(yd.imag, window, mode="same")[idx]
                    wave = np.where(k % 2 == 0, i_arm, q_arm) * np.where((k // 2) % 2 == 0, 1, -1)
                    soft = np.zeros(len(wave), dtype=np.float32)
                    soft[1:] = np.sign(wave[1:] * wave[:-1]) * np.minimum(
                        np.abs(wave[1:]), np.abs(wave[:-1])
                    )
                    streams.append((phase / spb, soft, wave.astype(np.float32)))
        return streams

    @staticmethod
    def _frame_groups(
        streams: list[tuple[float, np.ndarray, np.ndarray]],
    ) -> list[tuple[float, list[tuple[float, float, int, float]]]]:
        """Sync hits ``(score, position, stream, polarity)`` grouped by frame position."""
        hits: list[tuple[float, float, int, float]] = []
        for n, (offset, soft, _) in enumerate(streams):
            for score, start in sync_positions(soft):
                hits.append((abs(score), start + offset, n, 1.0 if score > 0 else -1.0))
        hits.sort(key=lambda h: -h[0])
        groups: list[tuple[float, list[tuple[float, float, int, float]]]] = []
        for hit in hits:
            for position, members in groups:
                if abs(hit[1] - position) < _SAME_FRAME_SYMBOLS:
                    members.append(hit)
                    break
            else:
                groups.append((hit[1], [hit]))
        return sorted(groups)

    def decode(self, iq: np.ndarray) -> list[tuple[bytes, float]]:
        """Decode one chunk. Returns ``(frame, seconds_from_chunk_start)`` tuples."""
        if sp_signal is None or len(iq) < 2048 or not rs_ccsds.is_available():
            return []
        resampled = sp_signal.resample_poly(iq, self._up, self._down)
        resampled = suppress_impulses(resampled, self.symbol_rate_hz, self.baud)
        found: list[tuple[bytes, float]] = []
        for position, members in self._frame_groups(
            self._soft_streams(resampled, _SEARCH_SETTINGS)
        ):
            if len(members) < _MIN_SEARCH_HITS:
                continue
            frame = self._decode_frame_at(resampled, position)
            if frame is not None:
                found.append((frame, position / self.baud))
        return found

    def _decode_frame_at(self, resampled: np.ndarray, position: float) -> bytes | None:
        """Demodulate the frame whose sync word is at *position* (symbols) with every setting."""
        spb = msk.SAMPLES_PER_SYMBOL
        first = max(0, int(position) - _FRAME_MARGIN)
        end = int(position) + _LONG_FRAME_SYMBOLS + _FRAME_MARGIN
        streams = self._soft_streams(resampled[first * spb : end * spb], _FRAME_SETTINGS)
        for found_at, members in self._frame_groups(streams):
            if abs(found_at + first - position) >= _SAME_FRAME_SYMBOLS:
                continue
            if len(members) >= _MIN_FRAME_HITS:
                return self._decode_position(streams, members[:_MAX_CANDIDATES])
        return None

    @staticmethod
    def _decode_position(
        streams: list[tuple[float, np.ndarray, np.ndarray]],
        members: list[tuple[float, float, int, float]],
    ) -> bytes | None:
        """Try the candidates of one frame position until one passes Reed-Solomon."""
        for at in range(0, len(members), _BATCH):
            rows: dict[int, list[np.ndarray]] = {}
            for _, position, n, polarity in members[at : at + _BATCH]:
                offset, soft, wave = streams[n]
                coded = _payload(soft * polarity, wave, int(round(position - offset)))
                if coded is not None:
                    rows.setdefault(len(coded), []).append(coded)
            for batch in rows.values():
                for bits in viterbi(np.stack(batch)):
                    frame = frame_from_bits(bits)
                    if frame is not None:
                        return frame
        return None


class UspStream(msk.CoherentMskStream):
    """CoherentMskStream (chunking and de-duplication) running a UspDecoder."""

    def __init__(self, sample_rate: float, baud: int) -> None:
        super().__init__(sample_rate, baud)
        self.decoder = UspDecoder(sample_rate, baud)


class UspSdrDemod(msk.CoherentMskSdrDemod):
    """A UspStream on an SDR pipeline's I/Q in a worker thread (see CoherentMskSdrDemod)."""

    def __init__(self, sample_rate: int, baud: int, parent: Any = None) -> None:
        super().__init__(sample_rate, baud, parent)
        self._stream = UspStream(sample_rate, baud)


def _ax25_address(field: bytes) -> tuple[str, int]:
    return "".join(chr(b >> 1) for b in field[:6]).strip(), (field[6] >> 1) & 0x0F


def gr_block(frame: bytes, baud: int) -> str:
    """*frame* as the text gr_satellites prints for a packet, so it is shown the same way.

    A frame with an AX.25 address field and PID 0xF0 gives the address and info lines; anything
    else is a hex dump. The control byte is not checked: Sputnix satellites send 0x00, not the
    0x03 of a UI frame.
    """
    title = f"-> Packet from {baud} baud USP (built-in decoder)"
    end = next((i for i in range(6, min(len(frame), 70), 7) if frame[i] & 1), None)
    if end is not None and end >= 13 and frame[end + 2 : end + 3] == b"\xf0":
        lines = [title, "Container:"]
        for at in range(0, end + 1, 7):
            callsign, ssid = _ax25_address(frame[at : at + 7])
            lines += [f"    callsign = u{callsign!r}", f"    ssid = {ssid}"]
        info = frame[end + 3 :]
        lines.append(f"    info = {info!r} (total {len(info)})")
        return "\n".join(lines)
    dump = [f"{i:04x}: {frame[i : i + 16].hex(' ')}" for i in range(0, len(frame), 16)]
    return "\n".join([title, *dump])
