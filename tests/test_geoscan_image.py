"""Tests for the Geoscan JPEG-chunk picture assembler."""

from __future__ import annotations

from comms.sstv.geoscan_image import GeoscanPictureAssembler, parse_geoscan_chunk

# Real Geoscan-5 frames (2026-12-20 pass): a full chunk and the last one (JPEG end marker).
REAL_FULL = bytes.fromhex(
    "0f98431cee316f6b6ff60600000200514005140051400514005140051400514005140051400514005140051"
    "4005140051400514005140051400514005140051400514005140051400514000000"
)
REAL_LAST = bytes.fromhex(
    "0f98321cee316f6b6ff219000002000000000000000000000000000000000000000000000000040909000100"
    "010801020100ffd90000000000000000000000000000000000000000"
)


def _frame(offset: int, data: bytes, image_id: bytes = b"\x6f\x6b\x6f") -> bytes:
    body = (
        b"\x0f\x98"
        + bytes([len(data) + 13, 0x1C])
        + b"\xee\x31"
        + image_id
        + offset.to_bytes(4, "little")
        + b"\x02\x00"
        + data
    )
    return body + b"\x00\x00\x00"


def test_real_full_chunk_is_parsed() -> None:
    chunk = parse_geoscan_chunk(REAL_FULL)
    assert chunk is not None
    assert chunk.offset == 1782
    assert len(chunk.data) == 54
    assert chunk.data.startswith(b"\x51\x40\x05\x14\x00")


def test_real_last_chunk_ends_with_the_jpeg_end_marker() -> None:
    chunk = parse_geoscan_chunk(REAL_LAST)
    assert chunk is not None
    assert chunk.offset == 6642
    assert len(chunk.data) == 37
    assert chunk.data.endswith(b"\xff\xd9")


def test_other_frames_are_ignored() -> None:
    gnss = bytes.fromhex("0f984605bd43") + bytes(66)
    beacon = bytes.fromhex("848a82869e9c60a4a6") + bytes(63)
    assert parse_geoscan_chunk(gnss) is None
    assert parse_geoscan_chunk(beacon) is None
    assert parse_geoscan_chunk(b"") is None


def test_picture_is_rebuilt_by_offset_and_reports_completion() -> None:
    jpeg = b"\xff\xd8" + bytes(range(1, 200)) + b"\xff\xd9"
    asm = GeoscanPictureAssembler()
    chunks = [jpeg[i : i + 54] for i in range(0, len(jpeg), 54)]
    picture = None
    for i in reversed(range(len(chunks))):  # arrival order does not matter
        picture = asm.add_frame(_frame(i * 54, chunks[i]))
    assert picture is not None
    assert picture.is_complete
    assert picture.jpeg_bytes() == jpeg
    assert asm.add_frame(_frame(0, chunks[0])) is None  # duplicate


def test_missing_header_is_reported() -> None:
    asm = GeoscanPictureAssembler()
    picture = asm.add_frame(REAL_FULL)
    assert picture is not None
    assert not picture.has_header
    assert "header missing" in asm.status_text(picture)
    picture = asm.add_frame(REAL_LAST)
    assert picture is not None
    assert picture.expected_chunks == 124
    assert picture.end_offset == 6679
    assert "2/124" in asm.status_text(picture)
