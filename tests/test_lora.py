"""LoRa receiver (synthetic signal) and the Polytech Universe-3 beacon layout."""

from __future__ import annotations

import numpy as np
import pytest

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


# Real Kosar 1.5 packets of 2026-12-08 (the first, second and eleventh of the logged ones).
_KOSAR_QUATERNIONS = bytes.fromhex(
    "54494e594753f266062f185702c6580300060660134301c2ed673f06066013430234ebb3be06066013430326c86cbe06066013430477d3423d060660124301152fee3e060660124302979b173f0606601243038417073f0606601243042a2ec93e06066021430100000040"
)
_KOSAR_VOLTAGES = bytes.fromhex(
    "54494e594753f2010302780f700f760f3f010301730f750f750f40060660d943010000b442060660d943020000b4c2060660d9430300000000060660d94304660ab640060660d943050a00b4c2060660da43010000b442060660da43020000b4c2060660da430300000000"
)
_KOSAR_ORBIT = bytes.fromhex(
    "54494e594753f20606603343036e52054966062f1857019009000006062f185702025903000606602843017536a2c90606602843021dbc4bc8060660284303e229cd4a0606602943015b9c9545060660294302b6d4b8450606602943030f268c440606602e430100000000"
)


def _kosar_values(packet: bytes) -> dict[str, float]:
    frame = lora_fields.telemetry_frame(packet, 67264, "Kosar 1.5")
    assert frame is not None
    assert frame.telemetry_id == "KOSAR"
    return {f.name: f.scaled_value for f in frame.fields}


def test_kosar_quaternion_has_unit_length() -> None:
    values = _kosar_values(_KOSAR_QUATERNIONS)
    norm = sum(values[f"quat_b_{i}"] ** 2 for i in (1, 2, 3, 4)) ** 0.5
    assert abs(norm - 1.0) < 1e-4
    assert values["mode"] == 2.0


def test_kosar_voltages_and_orbit() -> None:
    voltages = _kosar_values(_KOSAR_VOLTAGES)
    assert voltages["bat_v_2_1"] == 3960  # 0x0F78
    assert 3900 < voltages["bat_v_1_2"] < 4100
    orbit = _kosar_values(_KOSAR_ORBIT)
    assert abs(orbit["altitude"] - 546_086.875) < 1  # altitude of the burst at 12:56:10
    assert orbit["pos_x"] == -1_328_846.625


def test_kosar_other_packets_are_not_decoded() -> None:
    assert lora_fields.telemetry_frame(b"TINYGS" + bytes(20), 67264) is None
    assert lora_fields.telemetry_frame(_KOSAR_ORBIT, 57191) is None
    tab = lora_fields.type_tabs(67264)["KOSAR"]["fields"]
    names = {f["name"] for f in tab}  # type: ignore[union-attr]
    assert {"latitude", "bat_v_1_1", "quat_a_1", "ch_43d9_1"} <= names


def test_live_demod_decodes_blocks_and_counts_input(qtbot) -> None:  # noqa: ANN001
    from comms.telemetry.lora_sdr import LoraSdrDemod

    params = lora_phy.LoraParams(31250, 8)
    packet = _packet(b"hello live")  # 4 samples per chip: 125 kHz for a 31.25 kHz signal
    iq = np.concatenate(
        [np.zeros(125000, np.complex64), packet, np.zeros(125000 * 21, np.complex64)]
    )
    demod = LoraSdrDemod(125000, params)
    got: list[tuple[bytes, float]] = []
    demod.frame_found.connect(lambda p, s: got.append((bytes(p), s)))
    demod.start()
    for i in range(0, len(iq), 4096):
        demod.push_samples(iq[i : i + 4096])
    assert demod.pushed_s == pytest.approx(len(iq) / 125000)
    qtbot.waitUntil(lambda: bool(got), timeout=60000)
    demod.stop()
    assert got[0][0] == b"hello live"


def test_packet_with_doppler_clock_drift_is_decoded() -> None:
    """A satellite's Doppler also stretches the chirp clock: the bins slide along the packet."""
    payload = bytes(range(60))
    clean = _packet(payload, sf=8, cr=1)
    stretch = 1 + 3.0e-4  # exaggerated, so the 4-fold oversampled test packet shows the effect
    t = np.arange(int(len(clean) / stretch)) * stretch
    drifted = np.interp(t, np.arange(len(clean)), clean.real) + 1j * np.interp(
        t, np.arange(len(clean)), clean.imag
    )
    rng = np.random.default_rng(3)
    quiet = rng.normal(size=4000) * 0.02 + 1j * rng.normal(size=4000) * 0.02
    iq = np.concatenate([quiet, drifted, quiet]).astype(np.complex64)
    params = lora_phy.LoraParams(31250, 8)
    frames = [f for found, _ in lora_phy.decode_stream([iq], 125000, params) for f in found]
    assert [f.payload for f in frames] == [payload]


_MULE_FRAME = bytes.fromhex(
    "8effffffff0a0601c5367c00000000f10f00006b228e10ac3242524b204d57205645523a31325f30314d0000"
    "0000002e00007a00000000021a000e350b89f627020000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000007461fd303d30300000feef6f7f300001afa00"
    "00cb360c0000000008c0ec"
)


def test_mule_4t_is_listed_under_its_current_number() -> None:
    xpdr = {"norad_cat_id": 67286, "mode": "LoRa"}
    assert lora_fields.is_lora_transmitter(xpdr)


def test_mule_4t_uses_the_norbi_radio_settings_and_layout() -> None:
    assert lora_fields.LORA_SATELLITES[98425] == lora_phy.LoraParams(250000, 10, ldro=True)
    assert 98425 in lora_fields.DECODED_NORADS
    frame = lora_fields.telemetry_frame(_MULE_FRAME, 67286, "Mule 4T")
    assert frame is not None
    values = {f.name: (f.unit if f.is_string else f.scaled_value) for f in frame.fields}
    assert values["brk_title"] == "BRK MW VER:12_01M"


def test_mule_4t_fields_carry_its_own_title() -> None:
    frame = lora_fields.telemetry_frame(_MULE_FRAME, 67286, "Mule 4T")
    assert frame is not None
    assert frame.telemetry_label == "Mule 4T telemetry"
    assert next(iter(lora_fields.type_tabs(67286).values()))["label"] == "Mule 4T telemetry"
    norbi = lora_fields.telemetry_frame(_NORBI_FRAME, 46494, "NORBI")
    assert norbi is not None and norbi.telemetry_label == "NORBI telemetry"


_NORBY_2_FRAME = bytes.fromhex(
    "8effffffff0a0601cb0b7900000000f10f00001910e7b6020042524b204d57205645523a30375f3031000000"
    "0000000e00005df4010000061000000b0b000070050002000000000000000000000000000000000000000000"
    "1a00fafffdff0d000000000000000c14040f0f0f0f000f000000000000000000000000000000000000000000"
    "000000000000000000cf21"
)


def test_norby_2_uses_the_norbi_radio_settings_and_layout() -> None:
    assert lora_fields.LORA_SATELLITES[57179] == lora_phy.LoraParams(250000, 10, ldro=True)
    frame = lora_fields.telemetry_frame(_NORBY_2_FRAME, 57179, "Norby-2")
    assert frame is not None and frame.telemetry_label == "Norby-2 telemetry"
    values = {f.name: (f.unit if f.is_string else f.scaled_value) for f in frame.fields}
    assert values["brk_title"] == "BRK MW VER:07_01"


def test_hucsat_is_listed_and_shown_as_bytes() -> None:
    assert lora_fields.is_lora_transmitter({"norad_cat_id": 69794, "mode": "LoRa"})
    assert lora_fields.LORA_SATELLITES[69794].bandwidth == 125000
    assert lora_fields.LORA_SATELLITES[69794].sf == 8
    assert 69794 not in lora_fields.DECODED_NORADS
    assert lora_fields.telemetry_frame(bytes(252), 69794, "HUCSat") is None


def test_proves_electra_is_listed_with_the_hucsat_radio_settings() -> None:
    assert lora_fields.is_lora_transmitter({"norad_cat_id": 69795, "mode": "LoRa"})
    assert lora_fields.LORA_SATELLITES[69795] == lora_fields.LORA_SATELLITES[69794]
    assert lora_fields.LORA_SATELLITES[69795].inner_crc


def _with_inner_crc(body: bytes) -> bytes:
    """*body* (at least 4 bytes) followed by its CRC-16/CCITT, as HUCSat and Electra send it."""
    crc = 0xFFFF
    for byte in body[4:]:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return body + crc.to_bytes(2, "big")


_INNER_PAYLOAD = _with_inner_crc(bytes([0, 0, 0, 0, 0, 0x32, 0xD1, 0xD1, 0x18]) + bytes(range(60)))


def _decode(signal: np.ndarray, params: lora_phy.LoraParams, rate: int = 250_000) -> list[bytes]:
    rng = np.random.default_rng(5)
    x = (rng.standard_normal(2 * rate) + 1j * rng.standard_normal(2 * rate)) * np.sqrt(0.5)
    x[50_000 : 50_000 + len(signal)] += 0.8 * signal
    frames = lora_phy.decode_stream([x.astype(np.complex64)], rate, params)
    return [f.payload for found, _ in frames for f in found]


def test_inner_crc_is_the_ccitt_of_bytes_4_to_minus_2() -> None:
    assert lora_phy.inner_crc_ok(_INNER_PAYLOAD)
    assert not lora_phy.inner_crc_ok(_INNER_PAYLOAD[:-1] + b"\x00")
    assert not lora_phy.inner_crc_ok(b"\x00" * 6)


def test_bins_to_nibbles_matches_the_block_decoder() -> None:
    rng = np.random.default_rng(7)
    for sf, cr, reduced in ((8, 1, False), (10, 1, True), (8, 4, True)):
        mags = rng.random((cr + 4, 1 << sf))
        expected = lora_phy._decode_block(mags, sf, cr, reduced)
        nibbles = lora_phy._bins_to_nibbles(mags.argmax(axis=1)[None, :], sf, cr, reduced)[0]
        valid = nibbles >= 0
        assert [int(v) for v in nibbles[valid]] == [
            e for e, ok in zip(expected, valid, strict=True) if ok
        ]


def test_packet_with_a_wrong_lora_crc_is_accepted_by_its_inner_crc() -> None:
    # A transmitter whose LoRa CRC field does not follow the payload (PROVES - Electra).
    symbols = lora_phy.payload_crc

    def wrong(data: bytes) -> int:
        return 0x8FA1

    try:
        lora_phy.payload_crc = wrong  # the transmitter side of the helper uses the same function
        signal = _packet(_INNER_PAYLOAD)
    finally:
        lora_phy.payload_crc = symbols
    assert _decode(signal, lora_phy.LoraParams(62500, 8), rate=250_000) == []
    assert _decode(signal, lora_phy.LoraParams(62500, 8, inner_crc=True, prefix=bytes(4))) == [
        _INNER_PAYLOAD
    ]


def test_list_search_repairs_weak_early_symbols() -> None:
    # Two of the first payload symbols are drowned (the strongest bin moves, the right one stays
    # second), which a hard decision cannot survive but the parity-clean list search can.
    signal = _packet(_INNER_PAYLOAD).copy()
    os_, n = 4, 256
    start = (8 + 2 + 2) * n * os_ + n * os_ // 4 + 8 * n * os_  # first payload block
    for index, shift in ((1, 40), (3, 90)):
        a = start + index * n * os_
        wrong = _chirp(n, os_, shift)
        signal[a : a + n * os_] = signal[a : a + n * os_] * 0.8 + wrong * 1.0
    params = lora_phy.LoraParams(62500, 8, inner_crc=True, prefix=bytes(4))
    assert _decode(signal, params) == [_INNER_PAYLOAD]


def _retry_params() -> lora_phy.LoraParams:
    return lora_fields.LORA_SATELLITES[lora_fields.PROVES_ELECTRA]


def test_demodulate_retries_from_shifted_starts_only_after_a_valid_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    n = 1 << _retry_params().sf
    seen: list[int] = []
    good = (b"x", 1, 0.0, 5)

    def fake(_f: np.ndarray, _p: lora_phy.LoraParams, start: int):  # type: ignore[no-untyped-def]
        seen.append(start)
        return (good if start == 1000 + 3 * n // 16 else None), True

    monkeypatch.setattr(lora_phy, "_demodulate_once", fake)
    assert lora_phy._demodulate(np.zeros(1), _retry_params(), 1000) == good
    assert seen == [1000, 1000 + 2 * n // 16, 1000 - 4 * n // 16, 1000 + 3 * n // 16]

    seen.clear()
    monkeypatch.setattr(
        lora_phy, "_demodulate_once", lambda _f, _p, s: (seen.append(s), (None, False))[1]
    )
    assert lora_phy._demodulate(np.zeros(1), _retry_params(), 1000) is None
    assert seen == [1000]  # no valid header: no retries


# Public TinyGS packets of Polytech Universe-4, 2026-12-16 (bytes next to the parsed values).
_PU4_BEACONS = {
    "00027ec03e8f9563226bf6040200eedc00a8ff009badf803efdc0000631fb500024007000000"
    "0f0000000010121207060900000000000000 00f3228302531f3fff550f5e": {
        "uptime": 56559, "v_bus": 8035, "i_bus": 181, "bat_charge": 94, "bat_v": 8019,
        "bat_i": -193, "cell_v": 3925, "psu_temp": 16, "bat_temp_min": 18,
        "bat_temp_max": 18, "solar1_i": 0, "solar2_i": 15, "solar3_i": 0,
        "sat_rssi": -88, "sat_rx_uptime": 56558, "resets": 2,
    },
    "00027ec03e20f569226b160502004ee300a1ff00efb3f80343e30000cd1fb4000240070003 00"
    "22013a00001711120806090000000000000000f548844cad1f15027a0f5f": {
        "uptime": 58179, "v_bus": 8141, "i_bus": 180, "bat_charge": 95, "bat_v": 8109,
        "bat_i": 533, "cell_v": 3962, "psu_temp": 23, "bat_temp_min": 17,
        "bat_temp_max": 18, "solar1_i": 3, "solar2_i": 290, "solar3_i": 58,
        "sat_rssi": -95, "sat_rx_uptime": 58190, "resets": 2,
    },
}  # fmt: skip


def test_universe4_status_beacon_matches_tinygs_values() -> None:
    norad = lora_fields.POLYTECH_UNIVERSE_4
    assert norad in lora_fields.DECODED_NORADS
    for hex_text, expected in _PU4_BEACONS.items():
        frame = lora_fields.telemetry_frame(bytes.fromhex(hex_text.replace(" ", "")), norad)
        assert frame is not None and frame.callsign == "RS71S"
        got = {f.name: f.raw_value for f in frame.fields if f.name in expected}
        assert got == expected
    assert lora_fields.telemetry_frame(bytes(68), norad) is None
