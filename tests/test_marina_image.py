"""Tests for the Marina IMG-packet picture assembler."""

from __future__ import annotations

import base64

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QColor, QImage

from comms.sstv.marina_image import MarinaPictureAssembler, parse_marina_packet

JPEG_HEAD = b"\xff\xd8\xff\xe0"


def _frame(uid: str, number: int, total: int, chunk: bytes) -> bytes:
    """An AX.25 UI frame as a TNC hands it over: shifted addresses, control/PID, info."""
    info = f"IMG,130103,{uid},{number},{total},".encode() + base64.b64encode(chunk)
    return b"\x9a\x92\x60\x86\x82\x98\x60\x9e\x8a\xa6\x40\x40\x40\x61\x03\xf0" + info


def _split(data: bytes, size: int = 128) -> list[bytes]:
    return [data[i : i + size] for i in range(0, len(data), size)]


def test_packet_is_parsed_from_a_raw_frame() -> None:
    chunk = JPEG_HEAD + bytes(range(124))
    packet = parse_marina_packet(_frame("23385", 1, 45, chunk))
    assert packet is not None
    assert (packet.uid, packet.number, packet.total) == ("23385", 1, 45)
    assert packet.data == chunk


def test_other_frames_are_ignored() -> None:
    assert parse_marina_packet(b"\x9a\x92\x60\x86\x82\x98\x60\x03\xf0OBC,1234,987654") is None
    assert parse_marina_packet(_frame("1", 5, 4, b"abc")) is None  # number beyond the total
    assert parse_marina_packet(b"IMG,1,2,3,4,!!!!") is None


def test_picture_is_rebuilt_in_packet_order_with_a_short_last_packet() -> None:
    data = JPEG_HEAD + bytes(range(256)) * 2
    chunks = _split(data)
    assembler = MarinaPictureAssembler()
    for number in (3, 1, 2, 4, 5)[: len(chunks)]:
        picture = assembler.add_frame(_frame("77", number, len(chunks), chunks[number - 1]))
    assert picture is not None and picture.is_complete
    assert picture.format == "JPEG"
    assert picture.file_bytes() == data


def test_missing_packet_is_filled_with_zeros_and_duplicates_are_ignored() -> None:
    data = JPEG_HEAD + bytes([7]) * 400
    chunks = _split(data)
    assembler = MarinaPictureAssembler()
    assert assembler.add_frame(_frame("9", 1, len(chunks), chunks[0])) is not None
    assert assembler.add_frame(_frame("9", 1, len(chunks), chunks[0])) is None
    picture = assembler.add_frame(_frame("9", 4, len(chunks), chunks[3]))
    assert picture is not None and not picture.is_complete
    out = picture.file_bytes()
    assert len(out) == len(data)
    assert out[128:384] == bytes(256)
    assert out[:128] == chunks[0] and out[384:] == chunks[3]
    assert "2/4 packets" in MarinaPictureAssembler.status_text(picture)


def test_same_uid_with_another_total_is_another_picture() -> None:
    assembler = MarinaPictureAssembler()
    assembler.add_frame(_frame("5", 1, 2, JPEG_HEAD))
    assembler.add_frame(_frame("5", 1, 3, JPEG_HEAD))
    assert len(assembler.pictures) == 2


def test_a_real_jpeg_round_trips_through_the_packets() -> None:
    image = QImage(64, 48, QImage.Format.Format_RGB32)
    image.fill(QColor(200, 30, 30))
    raw = QByteArray()
    buffer = QBuffer(raw)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "JPEG")
    data = bytes(raw.data())
    chunks = _split(data)
    assembler = MarinaPictureAssembler()
    picture = None
    for number, chunk in enumerate(chunks, 1):
        picture = assembler.add_frame(_frame("1", number, len(chunks), chunk))
    assert picture is not None and picture.is_complete
    decoded = QImage.fromData(picture.file_bytes())
    assert not decoded.isNull() and decoded.width() == 64 and decoded.height() == 48
