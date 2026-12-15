"""LoRa physical layer receiver for I/Q recordings (numpy only, soft decision).

Chain: channel filter -> dechirp preamble search -> CFO / timing from the preamble and the
SFD -> FFT demodulation -> Gray demapping -> diagonal deinterleaver -> Hamming (soft) ->
explicit header -> dewhitening -> payload CRC. Only frames whose payload CRC matches are
reported. Verified on a real Polytech Universe-3 recording (62.5 kHz, SF8, 2026-12-08);
the low data rate optimisation is only used for the payload when the satellite's
parameters say so (NORBI, verified on a real 2026-12-09 recording).
"""

from __future__ import annotations

import heapq
import itertools
from collections.abc import Iterable, Iterator
from fractions import Fraction
from typing import NamedTuple

import numpy as np

_OVERSAMPLE = 4  # the receiver works at 4 x bandwidth (quarter-chip timing steps)
_PREAMBLE_WINDOWS = 5
_DETECT_THRESHOLD = 5.0  # noise alone stays below about 4
_CHUNK_S = 20.0
_OVERLAP_S = 3.0
# Timing (quarter chips) and carrier (bins) corrections tried around the preamble estimate, the
# nearest first. The wide range matters at 250 kHz / SF10 (NORBI), where the same packet
# decoded or not depending on where the 20 s chunk began.
_TIMING_STEPS = tuple(sorted(range(-8, 9), key=abs))
_CARRIER_STEPS = (0.0, -0.125, 0.125, -0.25, 0.25, -0.375, 0.375, -0.5, 0.5)
# Drift of the symbol bin along the packet (bins per symbol). A satellite's Doppler shift also
# scales the chirp clock (about 20 ppm at 7 km/s), so the demodulated bins slide by several
# bins over a long packet; a slope hypothesis removes that. Zero is tried first, with the full
# timing/carrier search; the others only with a narrow one.
_SLOPES = (0.0, *(v * s for v in (0.01, 0.02, 0.03, 0.04, 0.06, 0.08) for s in (1, -1)))
_SLOPE_TIMING_STEPS = tuple(sorted(range(-3, 4), key=abs))
_SLOPE_CARRIER_STEPS = (0.0, -0.25, 0.25)
_MAX_SYMBOLS = 550  # the longest SF8 packet (255 bytes, 4/8) and its preamble


class LoraParams(NamedTuple):
    """Radio settings of one transmitter."""

    bandwidth: int  # Hz
    sf: int  # spreading factor, 7..12
    # Low data rate optimisation for the payload (the header always has it). The standard
    # switches it on for symbols over 16 ms, but NORBI uses it at 4 ms (SF10, 250 kHz).
    ldro: bool = False
    # The payload ends with a CRC-16/CCITT (init 0xFFFF, over bytes 4 .. -2, big endian) of its
    # own, as HUCSat and PROVES - Electra send it. A frame is accepted when either that CRC or
    # the LoRa one matches, and a packet whose first symbols are weak is repaired by the
    # soft-decision list search (:func:`_list_decode`), which only the inner CRC can confirm
    # (Electra's LoRa CRC field does not follow the payload).
    inner_crc: bool = False
    # The first bytes of such a frame, which that CRC does not cover: a reading that differs is
    # refused (every HUCSat and Electra frame seen starts with four zero bytes).
    prefix: bytes = b""


class LoraFrame(NamedTuple):
    """One received packet whose payload CRC matched."""

    payload: bytes
    seconds: float  # start of the data symbols, from the start of the stream
    cfo_hz: float  # carrier offset from the centre of the recording
    coding_rate: int  # 1..4 for 4/5 .. 4/8


# --- bit level --------------------------------------------------------------------------- #


def codeword(nibble: int, cr: int) -> list[int]:
    """Bits of the Hamming codeword of *nibble* in transmission order."""
    d0, d1, d2, d3 = ((nibble >> i) & 1 for i in range(4))
    if cr == 1:
        return [d0, d1, d2, d3, d0 ^ d1 ^ d2 ^ d3]
    parity = [d0 ^ d1 ^ d2, d1 ^ d2 ^ d3, d0 ^ d1 ^ d3, d0 ^ d2 ^ d3]
    return [d0, d1, d2, d3, *parity[:cr]]


_BOOKS = {
    cr: np.array([codeword(d, cr) for d in range(16)], dtype=np.float64) * 2 - 1
    for cr in range(1, 5)
}


def header_checksum(n0: int, n1: int, n2: int) -> int:
    """The 5-bit checksum of the explicit header's three nibbles."""

    def bit(value: int, index: int) -> int:
        return (value >> index) & 1

    c4 = bit(n0, 3) ^ bit(n0, 2) ^ bit(n0, 1) ^ bit(n0, 0)
    c3 = bit(n0, 3) ^ bit(n1, 3) ^ bit(n1, 2) ^ bit(n1, 1) ^ bit(n2, 0)
    c2 = bit(n0, 2) ^ bit(n1, 3) ^ bit(n1, 0) ^ bit(n2, 3) ^ bit(n2, 1)
    c1 = bit(n0, 1) ^ bit(n1, 2) ^ bit(n1, 0) ^ bit(n2, 2) ^ bit(n2, 1) ^ bit(n2, 0)
    c0 = bit(n0, 0) ^ bit(n1, 1) ^ bit(n2, 3) ^ bit(n2, 2) ^ bit(n2, 1) ^ bit(n2, 0)
    return c4 << 4 | c3 << 3 | c2 << 2 | c1 << 1 | c0


def whitening(length: int) -> bytes:
    """The whitening sequence XORed onto the payload."""
    state, out = 0xFF, bytearray()
    for _ in range(length):
        out.append(state)
        state = ((state << 1) | (bin(state & 0xB8).count("1") & 1)) & 0xFF
    return bytes(out)


def payload_crc(data: bytes) -> int:
    """The 16-bit CRC LoRa appends to a payload of two bytes or more."""
    crc = 0
    for byte in data[:-2]:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc ^ data[-1] ^ (data[-2] << 8)


def _decode_block(mags: np.ndarray, sf: int, cr: int, reduced: bool) -> list[int]:
    """Nibbles of one interleaver block from the FFT magnitudes of its cr+4 symbols."""
    n = 1 << sf
    app = sf - 2 if reduced else sf
    values = (np.arange(n) - 1) % n
    if reduced:
        values = ((values + 2) // 4) % (n // 4)
    gray = values ^ (values >> 1)
    bits = ((gray[:, None] >> np.arange(app - 1, -1, -1)) & 1).astype(bool)
    power = mags**2
    llr = np.stack(
        [power[:, bits[:, j]].max(axis=1) - power[:, ~bits[:, j]].max(axis=1) for j in range(app)],
        axis=1,
    )  # (symbols, bits)
    length = cr + 4
    deinterleaved = np.zeros((app, length))
    for i in range(length):
        for j in range(app):
            deinterleaved[(i - j - 1) % app, i] = llr[i, j]
    return [int(np.argmax(_BOOKS[cr] @ row)) for row in deinterleaved]


# --- signal level ------------------------------------------------------------------------ #


def _chirp(n: int) -> np.ndarray:
    k = np.arange(n)
    wave: np.ndarray = np.exp(2j * np.pi * (k * k / (2 * n) - k / 2)).astype(np.complex64)
    return wave


def _wrap(value: float, n: int) -> float:
    return (value + n / 2) % n - n / 2


def _next_fast_len(n: int) -> int:
    return 1 << int(np.ceil(np.log2(max(n, 2))))


def _channel(x: np.ndarray, rate_in: float, rate_out: int, half_width: float) -> np.ndarray:
    """Low-pass *x* to +-*half_width* Hz and resample it to *rate_out* (FFT method)."""
    ratio = Fraction(rate_out / rate_in).limit_denominator(4000)
    up, down = ratio.numerator, ratio.denominator
    blocks = _next_fast_len(len(x) // down + 1)
    size_in, size_out = down * blocks, up * blocks
    spectrum = np.fft.fft(x, size_in)
    freqs = np.fft.fftfreq(size_out, 1 / rate_out)
    index = np.rint(freqs * size_in / rate_in).astype(np.int64)
    keep = (np.abs(freqs) <= half_width) & (np.abs(index) < size_in // 2)
    out = np.zeros(size_out, dtype=np.complex128)
    out[keep] = spectrum[index[keep] % size_in]
    resampled = np.fft.ifft(out) * (size_out / size_in)
    return resampled[: int(len(x) * up / down)].astype(np.complex64)


def _find_preambles(y: np.ndarray, sf: int) -> list[int]:
    """Start indexes (at one sample per chip) of preamble candidates."""
    n = 1 << sf
    k = _PREAMBLE_WINDOWS
    reference = np.conj(_chirp(n))
    hits: list[tuple[float, int]] = []
    for phase in (0, n // 2):
        windows = (len(y) - phase) // n
        if windows < k:
            continue
        power = np.empty((windows, n), np.float32)
        for a in range(0, windows, 512):
            b = min(windows, a + 512)
            block = y[phase + a * n : phase + b * n].reshape(-1, n)
            power[a:b] = np.abs(np.fft.fft(block * reference, axis=1)) ** 2
        power /= power.mean(axis=1, keepdims=True) + 1e-20
        total = np.array(power[: windows - k + 1])
        for i in range(1, k):
            total += power[i : windows - k + 1 + i]
        score = (total + np.roll(total, 1, axis=1)).max(axis=1) / (2 * k)
        hits += [
            (float(score[i]), phase + int(i) * n) for i in np.nonzero(score > _DETECT_THRESHOLD)[0]
        ]
    found: list[int] = []
    for _score, position in sorted(hits, reverse=True):
        if all(abs(position - other) > 40 * n for other in found):
            found.append(position)
    return sorted(found)


class _Symbols:
    """Data symbols of one timing / carrier hypothesis, demodulated when asked for."""

    def __init__(self, chips: np.ndarray, start: int, n: int, reference: np.ndarray) -> None:
        self._chips, self._start, self._n, self._reference = chips, start, n, reference
        # Set by _decode_symbols when the header was valid but the packet did not check out.
        self.pending: _Pending | None = None

    def take(self, first: int, count: int) -> np.ndarray | None:
        a = self._start + first * self._n
        b = a + count * self._n
        if a < 0 or b > len(self._chips):
            return None
        block = self._chips[a:b].reshape(count, self._n)
        return np.abs(np.fft.fft(block * self._reference, axis=1))


def _ccitt_table() -> list[int]:
    table = []
    for byte in range(256):
        crc = byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
        table.append(crc)
    return table


_CCITT = _ccitt_table()


def inner_crc_ok(payload: bytes) -> bool:
    """Whether the payload's last two bytes are the CRC-16/CCITT of its bytes 4 .. -2."""
    if len(payload) < 8:
        return False
    crc = 0xFFFF
    for byte in payload[4:-2]:
        crc = ((crc << 8) & 0xFFFF) ^ _CCITT[(crc >> 8) ^ byte]
    return crc == int.from_bytes(payload[-2:], "big")


class _Pending(NamedTuple):
    """A hypothesis with a valid header whose packet failed its checks (for the list search)."""

    invalid_rows: int  # codewords that are not valid after hard decisions
    header: list[int]  # nibbles of the header block (the first five are the header itself)
    cr: int
    length: int
    ldro: bool
    sf: int
    blocks: list[np.ndarray]  # FFT magnitudes of every payload block, (cr + 4, n) each
    prefix: bytes  # what the repaired payload must start with


_LUTS: dict[int, np.ndarray] = {}
_BIN_BITS: dict[tuple[int, bool], np.ndarray] = {}


def _nibble_lut(cr: int) -> np.ndarray:
    """Codeword bits packed as a number (bit i = column i) -> nibble, or -1 if no codeword."""
    if cr not in _LUTS:
        lut = np.full(1 << (cr + 4), -1, dtype=np.int16)
        for nibble in range(16):
            lut[sum(bit << i for i, bit in enumerate(codeword(nibble, cr)))] = nibble
        _LUTS[cr] = lut
    return _LUTS[cr]


def _bin_bits(sf: int, reduced: bool) -> np.ndarray:
    """Bits (n, app) a symbol bin stands for, most significant first (as _decode_block)."""
    key = (sf, reduced)
    if key not in _BIN_BITS:
        n = 1 << sf
        app = sf - 2 if reduced else sf
        values = (np.arange(n) - 1) % n
        if reduced:
            values = ((values + 2) // 4) % (n // 4)
        gray = values ^ (values >> 1)
        _BIN_BITS[key] = ((gray[:, None] >> np.arange(app - 1, -1, -1)) & 1).astype(np.int64)
    return _BIN_BITS[key]


def _bins_to_nibbles(bins: np.ndarray, sf: int, cr: int, reduced: bool) -> np.ndarray:
    """Nibbles (C, app) of C candidate symbol sets (C, cr + 4); -1 where a row is no codeword."""
    table = _bin_bits(sf, reduced)
    app = table.shape[1]
    length = cr + 4
    bits = table[bins]  # (C, length, app)
    i_idx, j_idx = np.meshgrid(np.arange(length), np.arange(app), indexing="ij")
    rows = np.zeros((bins.shape[0], app, length), dtype=np.int64)
    rows[:, (i_idx - j_idx - 1) % app, i_idx] = bits[:, i_idx, j_idx]
    pattern = (rows << np.arange(length)).sum(axis=2)
    return np.asarray(_nibble_lut(cr)[pattern], dtype=np.int64)


# Number of packets-worth of alternatives tried by the list search before it gives up. Each
# try that passes the parity test costs one CRC-16 check, so this also sets the false-accept
# rate (about this / 65536 per hypothesis).
_LIST_EVALS = 600
_LIST_HYPOTHESES = 30
_LIST_MISALIGN_COST = 400.0
_LIST_BLOCK_KEEP = 6
_LIST_COST_WINDOW = 60.0
_LIST_MAX_INVALID = 200
# Shifted preamble starts (in sixteenths of a symbol) tried after a valid-header failure.
_RETRY_SHIFTS = (2, -4, 3)


def _block_candidates(
    mags: np.ndarray, sf: int, cr: int, reduced: bool
) -> list[tuple[float, list[int]]]:
    """Every valid reading of one block from each symbol's strongest bins, cheapest first.

    The cost of a reading is how much weaker its bins are than each symbol's strongest one
    (log scale); a reading is valid when all its codewords pass the parity test.
    """
    length = cr + 4
    per_symbol = 3 if 3**length <= 2200 else 2
    top = np.argsort(mags, axis=1)[:, -per_symbol:][:, ::-1]  # (length, per_symbol)
    best = mags.max(axis=1)
    combos = np.array(list(itertools.product(range(per_symbol), repeat=length)))  # (C, length)
    bins = top[np.arange(length), combos]
    # Squared-magnitude shortfall against the strongest bin, in units of the noise power (the
    # mean over the symbol's bins, which a single peak barely changes).
    noise = (mags**2).mean(axis=1) + 1e-30
    shortfall = (best**2 - mags[np.arange(length), bins] ** 2) / noise
    cost = shortfall.sum(axis=1)
    nibbles = _bins_to_nibbles(bins, sf, cr, reduced)
    keep = np.nonzero((nibbles >= 0).all(axis=1))[0]
    ordered = sorted(keep.tolist(), key=lambda k: float(cost[k]))
    if not ordered:
        return []
    floor = float(cost[ordered[0]])
    return [
        (float(cost[k]), [int(v) for v in nibbles[k]])
        for k in ordered[:_LIST_BLOCK_KEEP]
        if float(cost[k]) <= floor + _LIST_COST_WINDOW
    ]


def _assemble(header: list[int], picks: list[list[int]], length: int) -> bytes:
    data = list(header[5:])
    for nibbles in picks:
        data += nibbles
    raw = bytes(data[2 * i] | data[2 * i + 1] << 4 for i in range(length + 2))
    return bytes(b ^ w for b, w in zip(raw[:length], whitening(length), strict=True))


def _merged_candidates(hypotheses: list[_Pending]) -> list[list[tuple[float, list[int]]]]:
    """Per block, the valid readings from every hypothesis, cheapest first.

    The timing and carrier of a packet drift during the packet (a satellite's oscillator and its
    Doppler), so one hypothesis reads some blocks cleanly and the rest as noise, another the
    opposite. A reading from a hypothesis whose symbols are weaker for that block than the best
    hypothesis's is made dearer, so the readings of the aligned hypothesis come first.
    """
    first = hypotheses[0]
    merged: list[list[tuple[float, list[int]]]] = []
    for b in range(len(first.blocks)):
        quality = [
            float(np.mean(h.blocks[b].max(axis=1) / (h.blocks[b].mean(axis=1) + 1e-30)))
            for h in hypotheses
        ]
        top = max(quality)
        found: dict[tuple[int, ...], float] = {}
        for h, q in zip(hypotheses, quality, strict=True):
            penalty = _LIST_MISALIGN_COST * (1 - q / top)
            for cost, nibbles in _block_candidates(h.blocks[b], h.sf, h.cr, h.ldro):
                key = tuple(nibbles)
                found[key] = min(found.get(key, 1e9), cost + penalty)
        ordered = sorted(found.items(), key=lambda item: item[1])
        if not ordered:
            return []
        floor = ordered[0][1]
        merged.append(
            [
                (cost, list(key))
                for key, cost in ordered[:_LIST_BLOCK_KEEP]
                if cost <= floor + _LIST_COST_WINDOW
            ]
        )
    return merged


def _list_decode(hypotheses: list[_Pending]) -> bytes | None:
    """Soft-decision list search: the likeliest parity-clean reading whose inner CRC matches."""
    candidates = _merged_candidates(hypotheses)
    if not candidates:
        return None
    pending = hypotheses[0]
    ranks = [0] * len(candidates)
    start = sum(c[0][0] for c in candidates)
    heap: list[tuple[float, int, tuple[int, ...]]] = [(start, 0, tuple(ranks))]
    seen = {tuple(ranks)}
    for _ in range(_LIST_EVALS):
        if not heap:
            break
        total, last, state = heapq.heappop(heap)
        payload = _assemble(
            pending.header, [candidates[b][r][1] for b, r in enumerate(state)], pending.length
        )
        if inner_crc_ok(payload) and payload.startswith(pending.prefix):
            return payload
        for b in range(last, len(state)):
            if state[b] + 1 >= len(candidates[b]):
                continue
            nxt = state[:b] + (state[b] + 1,) + state[b + 1 :]
            if nxt in seen:
                continue
            seen.add(nxt)
            delta = candidates[b][state[b] + 1][0] - candidates[b][state[b]][0]
            heapq.heappush(heap, (total + delta, b, nxt))
    return None


def _decode_symbols(
    symbols: _Symbols, sf: int, ldro: bool = False, inner: bool = False, prefix: bytes = b""
) -> tuple[bytes, int] | None:
    """(payload, coding rate) if the header and a payload CRC are valid.

    The CRC is the LoRa one, or the inner one when *inner* is set. A valid header with a failed
    packet is left in ``symbols.pending`` for the list search.
    """
    head = symbols.take(0, 8)
    if head is None:
        return None
    nibbles = _decode_block(head, sf, 4, True)
    n0, n1, n2, n3, n4 = nibbles[:5]
    length, has_crc, cr = n0 << 4 | n1, n2 & 1, n2 >> 1
    if header_checksum(n0, n1, n2) != ((n3 & 1) << 4 | n4):
        return None
    if not (1 <= cr <= 4 and has_crc and length >= 2):
        return None
    data = nibbles[5:]
    need = 2 * (length + 2)
    position = 8
    blocks: list[np.ndarray] = []
    while len(data) < need:
        mags = symbols.take(position, cr + 4)
        if mags is None:
            return None
        blocks.append(mags)
        data += _decode_block(mags, sf, cr, ldro)
        position += cr + 4
    raw = bytes(data[2 * i] | data[2 * i + 1] << 4 for i in range(length + 2))
    payload = bytes(b ^ w for b, w in zip(raw[:length], whitening(length), strict=True))
    if payload_crc(payload) == raw[length] | raw[length + 1] << 8:
        return payload, cr
    if inner:
        if inner_crc_ok(payload) and payload.startswith(prefix):
            return payload, cr
        invalid = sum(
            int((_bins_to_nibbles(m.argmax(axis=1)[None, :], sf, cr, ldro) < 0).sum())
            for m in blocks
        )
        symbols.pending = _Pending(invalid, nibbles, cr, length, ldro, sf, blocks, prefix)
    return None


def _search(
    span: np.ndarray,
    params: LoraParams,
    p0: int,
    boundary: int,
    n: int,
    cfo: float,
    slope: float,
    timing: tuple[int, ...],
    carrier: tuple[float, ...],
    down: np.ndarray,
    up: np.ndarray,
    first: int,
    pending: list[tuple[int, _Pending, float, int]] | None = None,
) -> tuple[bytes, int, float, int] | None:
    """Try the timing and carrier steps for one symbol-bin *slope*; the first CRC match wins."""
    os_ = _OVERSAMPLE
    for dt in timing:
        offset = boundary + dt
        sub = span[offset % os_ :: os_]
        start = offset // os_
        index = np.arange(len(sub)) - start
        for df in carrier:
            phase = (cfo + df) / n * index
            if slope:
                phase = phase + slope / (2 * n * n) * index.astype(np.float64) ** 2
            rotation = np.exp(-2j * np.pi * phase)
            signal = sub * rotation.astype(np.complex64)
            lo = max(0, (p0 - start) // n - 2)
            scores = []
            for k in range(lo, lo + 26):  # preamble 0, 0 then (sync) then SFD down, down
                if start + (k + 6) * n > len(signal) or start + k * n < 0:
                    continue
                w = signal[start + k * n : start + (k + 6) * n].reshape(6, n)
                score = (
                    abs(np.sum(w[0] * down))
                    + abs(np.sum(w[1] * down))
                    + abs(np.sum(w[4] * up))
                    + abs(np.sum(w[5] * up))
                )
                scores.append((score, k))
            if not scores:
                continue
            k = max(scores)[1]
            data_start = start + k * n + 6 * n + n // 4
            candidate = _Symbols(signal, data_start, n, down)
            result = _decode_symbols(
                candidate, params.sf, params.ldro, params.inner_crc, params.prefix
            )
            cfo_hz = (cfo + df) * params.bandwidth / n
            sample_index = first + data_start * os_ + offset % os_
            if result is not None:
                payload, cr = result
                return payload, cr, cfo_hz, sample_index
            if pending is not None and candidate.pending is not None:
                pending.append(
                    (candidate.pending.invalid_rows, candidate.pending, cfo_hz, sample_index)
                )
                pending.sort(key=lambda item: item[0])
                del pending[_LIST_HYPOTHESES:]
    return None


def _demodulate(
    filtered: np.ndarray, params: LoraParams, preamble: int
) -> tuple[bytes, int, float, int] | None:
    """Decode the packet whose preamble starts near chip index *preamble*.

    *filtered* is the channel at ``_OVERSAMPLE`` samples per chip. Returns
    (payload, coding rate, CFO in Hz, sample index of the first data symbol).

    A packet near the limit decodes only when the carrier estimate taken from the preamble
    happens to land on a lucky grid point, and that estimate shifts with the start position
    the preamble search handed over. So when the packet has a valid header but did not check
    out, it is tried again from a few shifted starts (the extra work only happens then).
    """
    n = 1 << params.sf
    result, has_header = _demodulate_once(filtered, params, preamble)
    if result is not None or not has_header:
        return result
    for shift in _RETRY_SHIFTS:
        start = preamble + shift * n // 16
        if start < 0:
            continue
        result, _ = _demodulate_once(filtered, params, start)
        if result is not None:
            return result
    return None


def _demodulate_once(
    filtered: np.ndarray, params: LoraParams, preamble: int
) -> tuple[tuple[bytes, int, float, int] | None, bool]:
    """One attempt of _demodulate: (result, whether a valid header was read)."""
    n = 1 << params.sf
    os_ = _OVERSAMPLE
    first = max(0, preamble - 20 * n) * os_
    segment = filtered[first:]
    chips = segment[::os_]
    p0 = preamble - first // os_
    up, down = _chirp(n), np.conj(_chirp(n))
    zoom = 8

    def spectrum(index: int, reference: np.ndarray) -> np.ndarray:
        window = chips[p0 + index * n : p0 + (index + 1) * n]
        if len(window) < n:
            return np.zeros(zoom * n)
        return np.abs(np.fft.fft(window * reference, zoom * n)) ** 2

    preamble_power = spectrum(0, down)
    for i in range(1, _PREAMBLE_WINDOWS):
        preamble_power = preamble_power + spectrum(i, down)
    u = int(np.argmax(preamble_power)) / zoom
    best_ratio, d = -1.0, 0.0
    for i in range(3, 20):  # the SFD: two consecutive down-chirps
        pair = spectrum(i, up) + spectrum(i + 1, up)
        ratio = float(pair.max() / (pair.mean() + 1e-20))
        if ratio > best_ratio:
            best_ratio, d = ratio, int(np.argmax(pair)) / zoom

    pending: list[tuple[int, _Pending, float, int]] | None = [] if params.inner_crc else None
    centre = _wrap(u + d, n) / 2
    for alternative in (centre, centre + n / 2):  # u + d is ambiguous by n / 2
        cfo = _wrap(alternative, n)
        if abs(cfo) > n / 4 + 8:
            continue
        boundary = int(round((p0 + n - (u - cfo) % n) * os_))
        span = segment[: (p0 + _MAX_SYMBOLS * n) * os_]
        for slope in _SLOPES:
            timing = _TIMING_STEPS if slope == 0 else _SLOPE_TIMING_STEPS
            carrier = _CARRIER_STEPS if slope == 0 else _SLOPE_CARRIER_STEPS
            result = _search(
                span, params, p0, boundary, n, cfo, slope, timing, carrier, down, up, first, pending
            )
            if result is not None:
                return result, True
    usable = [item for invalid, item, _cfo, _idx in pending or [] if invalid <= _LIST_MAX_INVALID]
    if usable:
        usable = [
            item
            for item in usable
            if (item.length, item.cr, len(item.blocks))
            == (usable[0].length, usable[0].cr, len(usable[0].blocks))
        ]
    if usable and pending:
        repaired = _list_decode(usable)
        if repaired is not None:
            return (repaired, usable[0].cr, pending[0][2], pending[0][3]), True
    return None, bool(usable)


class LoraBurst(NamedTuple):
    """A detected transmission (preamble found), whether or not it can be decoded."""

    seconds: float  # start of the preamble from the start of the input
    duration_s: float
    bandwidth: int
    sf: int


# Peak / mean of one dechirped symbol that still counts as "the packet goes on", and how
# many windows in a row may miss it (the start-of-frame down-chirps always do).
_EXTENT_THRESHOLD = 9.0
_EXTENT_GAP = 6
# Even an empty packet is about 20 symbols: anything shorter is a false preamble.
_MIN_SYMBOLS = 16


def _burst_symbols(chips: np.ndarray, start: int, n: int) -> int:
    """Length, in symbols, of the transmission whose preamble starts at *start*."""
    reference = np.conj(_chirp(n))
    last = _PREAMBLE_WINDOWS
    for k in range(_PREAMBLE_WINDOWS, _MAX_SYMBOLS):
        ratio = 0.0
        for a in (start + k * n, start + k * n + n // 2):
            window = chips[a : a + n]
            if len(window) < n:
                continue
            power = np.abs(np.fft.fft(window * reference)) ** 2
            ratio = max(ratio, float(power.max() / (power.mean() + 1e-20)))
        if ratio > _EXTENT_THRESHOLD:
            last = k + 1
        elif k - last >= _EXTENT_GAP:
            break
    return last


def detect_stream(
    blocks: Iterable[np.ndarray], sample_rate: float, params: LoraParams
) -> Iterator[tuple[list[LoraBurst], int]]:
    """Like :func:`decode_stream`, but only locate the transmissions (much cheaper)."""
    n = 1 << params.sf
    symbol_s = n / params.bandwidth
    end_s = 0.0  # end of the last reported burst
    for x, origin, consumed in _chunks(blocks, sample_rate):
        chips = _channel(x, sample_rate, params.bandwidth, 0.5 * params.bandwidth)
        found = []
        for preamble in _find_preambles(chips, params.sf):
            seconds = origin / sample_rate + preamble / params.bandwidth
            if seconds < end_s:
                continue
            symbols = _burst_symbols(chips, preamble, n)
            if symbols < _MIN_SYMBOLS:
                continue
            duration = symbols * symbol_s
            end_s = seconds + duration
            found.append(LoraBurst(seconds, duration, params.bandwidth, params.sf))
        yield found, consumed


def _chunks(
    blocks: Iterable[np.ndarray], sample_rate: float
) -> Iterator[tuple[np.ndarray, int, int]]:
    """Cut *blocks* into overlapping chunks: (samples, index of the first one, consumed)."""
    chunk = int(_CHUNK_S * sample_rate)
    step = chunk - int(_OVERLAP_S * sample_rate)
    buffer: list[np.ndarray] = []
    held = 0
    origin = 0  # input index of the first held sample
    for block in blocks:
        buffer.append(block)
        held += len(block)
        while held >= chunk:
            x = np.concatenate(buffer)
            yield x[:chunk], origin, origin + step
            buffer = [x[step:]]
            held = len(buffer[0])
            origin += step
    if held:
        yield np.concatenate(buffer), origin, origin + held


def decode_stream(
    blocks: Iterable[np.ndarray], sample_rate: float, params: LoraParams
) -> Iterator[tuple[list[LoraFrame], int]]:
    """Decode complex baseband *blocks*; yield (new frames, input samples consumed) in steps."""
    reported: list[LoraFrame] = []

    def process(x: np.ndarray, origin: int) -> list[LoraFrame]:
        rate = params.bandwidth * _OVERSAMPLE
        filtered = _channel(x, sample_rate, rate, 0.55 * params.bandwidth)
        fresh = []
        for preamble in _find_preambles(filtered[::_OVERSAMPLE], params.sf):
            result = _demodulate(filtered, params, preamble)
            if result is None:
                continue
            payload, cr, cfo_hz, index = result
            seconds = origin / sample_rate + index / rate
            if any(f.payload == payload and abs(f.seconds - seconds) < 0.3 for f in reported):
                continue
            frame = LoraFrame(payload, seconds, cfo_hz, cr)
            reported.append(frame)
            fresh.append(frame)
        return fresh

    for x, origin, consumed in _chunks(blocks, sample_rate):
        yield process(x, origin), consumed
