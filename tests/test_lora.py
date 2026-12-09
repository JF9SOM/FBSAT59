"""LoRa receiver (synthetic signal) and the Polytech Universe-3 beacon layout."""

from __future__ import annotations

import numpy as np

from comms.telemetry import lora_fields, lora_phy

# Received 2026-12-08 11:50:16 UTC (payload CRC verified).
_BEACON = bytes.fromhex(
    "00027ec03e5674777064d7040208072b00a3ff004c2d00007d77706403000da13800320b0c050f00"
    "04000000030000000002a1c2ff3812037afbff030000000000000000"
)


def _chirp(n: int, os_: int, symbol: int, down: bool = False) -> np.ndarray:
    """One chirp of *n* chips at *os_* samples per chip, cyclically shifted by *symbol*."""
    k = np.arange(n * os_) / os_
    freq = ((k + symbol) % n) / n - 0.5  # cycles per chip
    phase = 2 * np.pi * np.cumsum(freq) / os_
    wave = np.exp(1j * phase)
    return np.conj(wave) if down else wave


def _symbols(payload: bytes, sf: int, cr: int, ldro: bool = False) -> list[int]:
    """Transmitter side of the bit chain: payload -> chirp shifts."""
    n0, n1, n2 = len(payload) >> 4, len(payload) & 15, cr << 1 | 1
    chk = lora_phy.header_checksum(n0, n1, n2)
    nibbles = [n0, n1, n2, chk >> 4, chk & 15]
    for byte, white in zip(payload, lora_phy.whitening(len(payload)), strict=True):
        nibbles += [(byte ^ white) & 15, (byte ^ white) >> 4]
    crc = lora_phy.payload_crc(payload)
    nibbles += [crc & 15, (crc >> 4) & 15, (crc >> 8) & 15, crc >> 12]

    def block(data: list[int], rate: int, reduced: bool) -> list[int]:
        app = sf - 2 if reduced else sf
        words = [lora_phy.codeword(d, rate) for d in data + [0] * (app - len(data))]
        out = []
        for i in range(rate + 4):
            gray = 0
            for j in range(app):
                gray = gray << 1 | words[(i - j - 1) % app][i]
            value = gray
            shift = gray >> 1
            while shift:
                value ^= shift
                shift >>= 1
            out.append((value * (4 if reduced else 1) + 1) % (1 << sf))
        return out

    out = block(nibbles[: sf - 2], 4, True)
    step = sf - 2 if ldro else sf
    for a in range(sf - 2, len(nibbles), step):
        out += block(nibbles[a : a + step], cr, ldro)
    return out


def _packet(
    payload: bytes, sf: int = 8, os_: int = 4, cr: int = 1, ldro: bool = False
) -> np.ndarray:
    n = 1 << sf
    parts = [_chirp(n, os_, 0) for _ in range(8)]
    parts += [_chirp(n, os_, 8), _chirp(n, os_, 16)]  # sync word 0x12
    parts += [_chirp(n, os_, 0, down=True)] * 2
    parts.append(_chirp(n, os_, 0, down=True)[: n * os_ // 4])
    parts += [_chirp(n, os_, s) for s in _symbols(payload, sf, cr, ldro)]
    return np.concatenate(parts)


def test_synthetic_packet_with_offset_and_noise_is_decoded() -> None:
    rate = 250_000
    signal = _packet(_BEACON)
    rng = np.random.default_rng(1)
    x = (rng.standard_normal(2 * rate) + 1j * rng.standard_normal(2 * rate)) * np.sqrt(0.5)
    start = 60_123
    t = np.arange(len(signal)) / rate
    x[start : start + len(signal)] += 0.8 * signal * np.exp(2j * np.pi * 1100 * t)
    params = lora_phy.LoraParams(62500, 8)

    frames = [
        frame
        for found, _used in lora_phy.decode_stream([x.astype(np.complex64)], rate, params)
        for frame in found
    ]

    assert [f.payload for f in frames] == [_BEACON]
    assert abs(frames[0].cfo_hz - 1100) < 200
    data_start = (start + 12.25 * 1024) / rate  # preamble, sync word and SFD
    assert abs(frames[0].seconds - data_start) < 0.001


def test_noise_alone_gives_nothing() -> None:
    rng = np.random.default_rng(2)
    x = (rng.standard_normal(500_000) + 1j * rng.standard_normal(500_000)).astype(np.complex64)
    params = lora_phy.LoraParams(62500, 8)
    assert all(not found for found, _ in lora_phy.decode_stream([x], 250_000, params))


def test_universe3_status_beacon_fields() -> None:
    frame = lora_fields.telemetry_frame(_BEACON, 57191)
    assert frame is not None
    values = {f.name: (f.unit if f.is_string else f.scaled_value) for f in frame.fields}
    assert values["packet_no"] == 1239
    assert values["uptime"] == 11596
    assert values["v_bus"] == 8050
    assert values["i_bus"] == 56
    assert values["bat_charge"] == 50
    assert values["bat1_i"] == -62
    assert values["bat1_cap"] == 4664
    assert values["bat_temp_max"] == 12
    assert values["sat_rssi"] == -93
    assert values["solar2_v"] == "0.0 V"


def test_other_satellite_and_other_packet_type_are_not_decoded() -> None:
    assert lora_fields.callsign(57191) == "RS46S"
    assert lora_fields.callsign(67264) == "—"
    assert lora_fields.telemetry_frame(_BEACON, 61747) is None
    assert lora_fields.telemetry_frame(_BEACON, 57186) is not None  # CSTP-1.2, same layout
    assert lora_fields.telemetry_frame(_BEACON, 67264) is None  # Kosar 1.5: layout unknown
    other = bytearray(_BEACON)
    other[24:28] = (169439).to_bytes(4, "little")  # a counter where the beacon has a time
    assert lora_fields.telemetry_frame(bytes(other), 57191) is None


def test_burst_is_located_with_its_length() -> None:
    rate = 250_000
    signal = _packet(_BEACON)
    rng = np.random.default_rng(3)
    x = (rng.standard_normal(2 * rate) + 1j * rng.standard_normal(2 * rate)) * np.sqrt(0.5)
    start = 100_000
    x[start : start + len(signal)] += 0.8 * signal
    params = lora_phy.LoraParams(62500, 8)

    bursts = [
        burst
        for found, _used in lora_phy.detect_stream([x.astype(np.complex64)], rate, params)
        for burst in found
    ]

    assert len(bursts) == 1
    assert abs(bursts[0].seconds - start / rate) < 0.03
    assert abs(bursts[0].duration_s - len(signal) / rate) < 0.06


# A real NORBI frame (CRC matched), received 2026-12-09 at 382.58 s of a GPD recording.
_NORBI_FRAME = bytes.fromhex(
    "8effffffff0a0601c9de4f00000000f10f0000125e8e07c8c742524b204d57205645523a3035615f30310000"
    "000000140100cd0b00000002180008cd0a93fb59050000000000000000000000000000000000000000000000"
    "2a002300f9fffcff0000000000000f04040f0f0f0f0f0f000000b76c926000fd360200000c00006dffd405d0"
    "040d0d0a00201073207520"
)


def test_low_data_rate_payload_is_decoded() -> None:
    rate = 250_000
    payload = bytes(range(40, 100))
    signal = _packet(payload, ldro=True)
    rng = np.random.default_rng(3)
    x = (rng.standard_normal(2 * rate) + 1j * rng.standard_normal(2 * rate)) * np.sqrt(0.5)
    x[50_000 : 50_000 + len(signal)] += 0.8 * signal

    def decode(params: lora_phy.LoraParams) -> list[bytes]:
        return [
            f.payload
            for found, _used in lora_phy.decode_stream([x.astype(np.complex64)], rate, params)
            for f in found
        ]

    assert decode(lora_phy.LoraParams(62500, 8, ldro=True)) == [payload]
    assert decode(lora_phy.LoraParams(62500, 8)) == []


def test_norbi_is_registered_and_its_frame_is_decoded() -> None:
    params = lora_fields.LORA_SATELLITES[46494]
    assert (params.bandwidth, params.sf, params.ldro) == (250000, 10, True)
    frame = lora_fields.telemetry_frame(_NORBI_FRAME, 46494, "NORBI")
    assert frame is not None
    assert frame.telemetry_id == "NORBI"
    values = {f.name: (f.unit if f.is_string else f.scaled_value) for f in frame.fields}
    assert values["frame_no"] == 24082
    assert values["brk_title"] == "BRK MW VER:05a_01"
    assert values["brk_temp"] == 24
    assert values["brk_restarts"] == 3021
    assert len(frame.fields) == len(lora_fields.type_tabs(46494)["NORBI"]["fields"])  # type: ignore[arg-type]
    assert lora_fields.telemetry_frame(_NORBI_FRAME[:-1], 46494) is None
    assert lora_fields.telemetry_frame(_NORBI_FRAME, 57191) is None
