"""Tests for the built-in coherent USP decoder."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from comms.ax100digi import rs_ccsds
from comms.telemetry import gr_satellites_backend as backend
from comms.telemetry import usp


def _ax25_frame() -> bytes:
    def address(call: str, last: bool) -> bytes:
        return bytes(ord(c) << 1 for c in call.ljust(6)) + bytes([0x60 | int(last)])

    return address("R2ANF", False) + address("RS90S", True) + b"\x03\xf0" + bytes(range(60))


def _encode(bits: np.ndarray) -> np.ndarray:
    state = 0
    out: list[float] = []
    for bit in bits:
        register = ((state << 1) | int(bit)) & 127
        out += list(usp._OUTPUT[register])
        state = register & 63
    return np.array(out, dtype=np.float32)


def _symbols(frame: bytes) -> np.ndarray:
    """The +-1 data symbols of one long (223 byte) USP frame: sync, PLS, coded block."""
    message = (b"\x00\x00" + len(frame).to_bytes(2, "little") + frame).ljust(223, b"\x00")
    codeword = np.frombuffer(rs_ccsds.encode_shortened(message), dtype=np.uint8)
    scrambled = codeword ^ usp._SCRAMBLE
    return np.concatenate([usp._SYNC, usp._PLS[1], _encode(np.unpackbits(scrambled))])


def test_scrambler_sequence_is_the_ccsds_one() -> None:
    assert bytes(usp._SCRAMBLE[:6]).hex() == "ff480ec09a0d"


def test_viterbi_decodes_accumulated_decisions_with_noise() -> None:
    rng = np.random.default_rng(1)
    bits = rng.integers(0, 2, 2040).astype(np.uint8)
    wave = np.cumprod(_encode(bits)) + 0.6 * rng.standard_normal(4080)
    assert np.array_equal(usp.viterbi(wave[None].astype(np.float32))[0], bits)


def test_viterbi_survives_a_phase_slip() -> None:
    rng = np.random.default_rng(2)
    bits = rng.integers(0, 2, 2040).astype(np.uint8)
    wave = np.cumprod(_encode(bits))
    wave[1700:] *= -1
    decoded = usp.viterbi(wave[None].astype(np.float32))[0]
    assert np.count_nonzero(decoded != bits) <= 2


def test_frame_round_trip_through_the_usp_layers() -> None:
    if not rs_ccsds.is_available():
        pytest.skip("reed-solomon-ccsds is not installed")
    frame = _ax25_frame()
    coded = _symbols(frame)[128:]
    wave = np.cumprod(coded).astype(np.float32)
    assert usp.frame_from_bits(usp.viterbi(wave[None])[0]) == frame


def test_noise_block_gives_no_frame() -> None:
    bits = np.random.default_rng(3).integers(0, 2, 2040).astype(np.uint8)
    assert usp.frame_from_bits(bits) is None


def test_decoder_finds_a_frame_in_iq() -> None:
    pytest.importorskip("scipy", exc_type=ImportError)
    rate, baud, per_symbol = 76800, 9600, 8
    frame = _ax25_frame()
    rng = np.random.default_rng(4)
    preamble = rng.choice([-1.0, 1.0], 400)
    data = np.concatenate([preamble, _symbols(frame), preamble])
    phase = np.cumsum(np.repeat(data, per_symbol)) * (np.pi / 2 / per_symbol)
    iq = np.exp(1j * phase)
    iq += 0.5 * (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq)))
    found = usp.UspDecoder(rate, baud).decode(iq.astype(np.complex64))
    assert [f for f, _ in found] == [frame]
    assert found[0][1] == pytest.approx(400 / baud, abs=0.01)


def test_gr_block_reads_like_a_gr_satellites_packet() -> None:
    from ui.telemetry_tab import gr_packet_is_bogus, parse_gr_packet, parse_gr_pdu_dump

    frame = _ax25_frame()
    text = usp.gr_block(frame, 9600)
    assert parse_gr_packet(text) == (["R2ANF", "RS90S"], frame[16:])
    assert not gr_packet_is_bogus(text)
    other = usp.gr_block(b"\x01\x02\x03" * 9, 9600)
    assert parse_gr_pdu_dump(other) == b"\x01\x02\x03" * 9


def test_usp_bauds_lists_only_4800_and_9600(tmp_path: Path) -> None:
    (tmp_path / "a.yml").write_text(
        "name: A\nnorad: 1\ntransmitters:\n"
        "  a: {baudrate: 2400, framing: USP, modulation: FSK}\n"
        "  b: {baudrate: 9600, framing: USP, modulation: FSK}\n"
        "  c: {baudrate: 4800, framing: AX.25 G3RUH, modulation: FSK}\n"
    )
    empty = tmp_path / "none"
    with (
        patch.object(backend, "_satyaml_dir", return_value=tmp_path),
        patch.object(backend, "_EXTRA_SATYAML_DIR", empty),
        patch.object(backend, "_OVERRIDE_SATYAML_DIR", empty),
    ):
        assert backend.usp_bauds(1) == [9600]
        assert backend.usp_bauds(2) == []


def test_backend_drops_a_frame_gr_satellites_already_reported() -> None:
    worker = backend.GrSatellitesBackend()
    worker._usp_demods = [object()]  # type: ignore[list-item]
    raws: list[bytes] = []
    worker.raw_frame_received.connect(raws.append)
    worker._on_kiss_frame(b"same")
    worker._deliver_usp(b"same", 9600)
    worker._deliver_usp(b"other", 9600)
    assert raws == [b"same", b"other"]


def test_gr_block_names_the_sender_of_a_sputnix_frame() -> None:
    from ui.telemetry_tab import parse_gr_packet

    # header of a real Luca frame (control byte 0x00)
    frame = bytes.fromhex("a464829c8c4060a4a67260a6406300f046420200")
    assert parse_gr_packet(usp.gr_block(frame, 9600)) == (["R2ANF", "RS90S-1"], frame[16:])
