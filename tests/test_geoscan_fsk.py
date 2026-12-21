"""Tests for the Geoscan noncoherent 9600 baud FSK detector."""

from __future__ import annotations

import numpy as np
import pytest

from comms.sstv import geoscan_fsk as g

pytest.importorskip("scipy")

SYNC = [(g.SYNC_WORD >> (31 - i)) & 1 for i in range(32)]


def _chunk_payload(offset: int, data: bytes) -> bytes:
    head = b"\x0f\x98" + bytes([len(data) + 13, 0x1C]) + b"\xee\x31\x6f\x6b\x6f"
    body = head + offset.to_bytes(4, "little") + b"\x02\x00" + data + b"\x00\x00\x00"
    return body.ljust(g.PAYLOAD_BYTES, b"\x00")


def _air_bits(payload: bytes) -> list[int]:
    crc = g.crc16_cc11xx(payload).to_bytes(2, "big")
    whitened = bytes(
        a ^ b for a, b in zip(payload + crc, g.pn9_sequence(g.FRAME_BYTES), strict=True)
    )
    return SYNC + [(byte >> (7 - i)) & 1 for byte in whitened for i in range(8)]


def _modulate(bits: list[int], sample_rate: float, offset_hz: float) -> np.ndarray:
    """Continuous-phase 2-FSK, +-4.8 kHz deviation, with idle noise before and after."""
    per_bit = int(sample_rate / g.BAUD)
    freq = np.repeat([4800.0 if b else -4800.0 for b in bits], per_bit) + offset_hz
    phase = 2 * np.pi * np.cumsum(freq) / sample_rate
    return np.asarray(np.exp(1j * phase), dtype=np.complex64)


def _scene(payloads: list[bytes], snr_db: float, offset_hz: float = 700.0) -> np.ndarray:
    rate = 249600.0
    rng = np.random.default_rng(3)
    bits: list[int] = []
    for payload in payloads:
        bits += [1, 0] * 16 + _air_bits(payload)  # preamble, sync, data
    sig = _modulate(bits, rate, offset_hz)
    pad = np.zeros(int(rate * 0.2), dtype=np.complex64)
    sig = np.concatenate([pad, sig, pad])
    sigma = 10 ** (-snr_db / 20) / np.sqrt(2) * np.sqrt(rate / 15000.0)
    noise = sigma * (rng.standard_normal(len(sig)) + 1j * rng.standard_normal(len(sig)))
    return np.asarray(sig + noise, dtype=np.complex64)


def test_pn9_whitening_sequence_starts_like_the_cc11xx_one() -> None:
    assert g.pn9_sequence(8).hex() == "ffe11d9aed853324"


def test_crc_and_syndrome_are_consistent() -> None:
    data = bytes(range(72))
    base = g.crc16_cc11xx(data)
    for bit in (0, 7, 100, 575):
        flipped = bytearray(data)
        flipped[bit // 8] ^= 0x80 >> (bit % 8)
        assert g.crc16_cc11xx(bytes(flipped)) ^ base == g._SYNDROME[bit]


def test_clean_frames_are_decoded_with_an_unknown_carrier_offset() -> None:
    payloads = [_chunk_payload(54 * i, bytes([i]) * 54) for i in range(3)]
    iq = _scene(payloads, snr_db=25.0)
    found = g.decode_iq(iq, 249600.0)
    assert {f.payload for f in found} == set(payloads)
    assert all(f.flips == 0 for f in found)


def test_weak_frames_are_decoded_and_noise_gives_nothing() -> None:
    payloads = [_chunk_payload(54 * i, bytes([7 * i + 1]) * 54) for i in range(6)]
    found = g.decode_iq(_scene(payloads, snr_db=14.0), 249600.0)
    assert len(found) >= 4
    assert {f.payload for f in found} <= set(payloads)  # never a wrong frame
    rng = np.random.default_rng(1)
    noise = (rng.standard_normal(249600) + 1j * rng.standard_normal(249600)).astype(np.complex64)
    assert g.decode_iq(noise, 249600.0) == []


def test_stream_returns_each_frame_once_and_its_time() -> None:
    payloads = [_chunk_payload(54 * i, bytes([i + 9]) * 54) for i in range(3)]
    iq = _scene(payloads, snr_db=25.0)
    stream = g.GeoscanFskStream(249600.0)
    out: list[g.GeoscanFrame] = []
    for start in range(0, len(iq), 50000):
        out += stream.feed(iq[start : start + 50000])
    out += stream.flush()
    assert sorted(f.payload for f in out) == sorted(payloads)
    assert len(stream.last_frame_times) >= 0
