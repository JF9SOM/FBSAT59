"""Geoscan camera pictures: JPEG data split into offset-addressed chunks.

The Geoscan platform (Geoscan-2 ... -6, Lobachevsky) downlinks its camera pictures at 9k6
GFSK as plain JPEG data, not as SSDV. Seen on real Geoscan-5 (NORAD 64891) frames
(2026-12-20 pass), 72 bytes each after gr-satellites' GEOSCAN deframer::

    0f 98 <size> <info> ee 31 <3-byte picture id> <u32 LE byte offset> 02 00 <data> 00 00 00

``size`` is the length counted from byte 3 (so the data is ``size - 13`` bytes: 54 in a full
frame, less in the last one). The offset is always a multiple of 54 except for nothing, and
the last frame of a picture ends with the JPEG end marker ``FF D9``. The offset is the
position of the data inside the JPEG file, so the file is rebuilt by putting every chunk at
its offset; the picture repeats several times per pass, which fills the gaps.

The command word ``ee 31`` is what the real frames carry; the GNSS telemetry frames of the
same platform (``0f 98 46 05 bd 42/43``, see the SatNOGS ``geoscan.ksy``) use other words
and are not touched here.

Unverified: whether the first chunk (offset 0, ``FF D8`` plus the JPEG tables) is sent like
the others. Every real pass so far lost the first chunks, so no complete picture exists yet.
"""

from __future__ import annotations

from dataclasses import dataclass, field

_HEADER_LEN = 15  # bytes before the data
_MAGIC = b"\x0f\x98"
_IMAGE_CMD = b"\xee\x31"
_DATA_PAD = 13  # size byte = data length + 13
_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"
_FULL_CHUNK = 54


@dataclass(frozen=True)
class GeoscanChunk:
    """One picture chunk: where it belongs and its data."""

    image_id: bytes
    offset: int
    data: bytes


def parse_geoscan_chunk(raw: bytes) -> GeoscanChunk | None:
    """Return the picture chunk in *raw*, or None if it is some other frame."""
    if len(raw) < _HEADER_LEN + 1 or raw[:2] != _MAGIC or raw[4:6] != _IMAGE_CMD:
        return None
    length = raw[2] - _DATA_PAD
    if not 0 < length <= _FULL_CHUNK or _HEADER_LEN + length > len(raw):
        return None
    offset = int.from_bytes(raw[9:13], "little")
    return GeoscanChunk(bytes(raw[6:9]), offset, bytes(raw[_HEADER_LEN : _HEADER_LEN + length]))


@dataclass
class GeoscanPicture:
    """The chunks received so far of one picture."""

    image_id: bytes
    chunks: dict[int, bytes] = field(default_factory=dict)
    # Weak bits the demodulator corrected to make each chunk's CRC pass (0 = received cleanly).
    # When two copies of a chunk disagree the one needing fewer corrections wins.
    repairs: dict[int, int] = field(default_factory=dict)

    @property
    def end_offset(self) -> int | None:
        """File length once the chunk holding the JPEG end marker has arrived, else None."""
        for offset, data in self.chunks.items():
            pos = data.find(_JPEG_EOI)
            if pos >= 0 and len(data) < _FULL_CHUNK:
                return offset + pos + 2
        return None

    @property
    def expected_chunks(self) -> int | None:
        """How many chunks the whole picture has, if its end has been seen."""
        end = self.end_offset
        return None if end is None else -(-end // _FULL_CHUNK)

    @property
    def has_header(self) -> bool:
        """True once the first chunk (JPEG start of image) is in."""
        first = self.chunks.get(0)
        return first is not None and first.startswith(_JPEG_SOI)

    @property
    def is_complete(self) -> bool:
        """True when the header and every chunk up to the end marker are in."""
        expected = self.expected_chunks
        return (
            expected is not None
            and self.has_header
            and all(i * _FULL_CHUNK in self.chunks for i in range(expected))
        )

    def jpeg_bytes(self) -> bytes:
        """The file so far, missing chunks filled with zeros."""
        size = self.end_offset
        if size is None:
            size = max((o + len(d) for o, d in self.chunks.items()), default=0)
        buf = bytearray(size)
        for offset, data in self.chunks.items():
            buf[offset : offset + len(data)] = data[: max(0, size - offset)]
        return bytes(buf)


class GeoscanPictureAssembler:
    """Collects the chunks of every picture and rebuilds the JPEG files."""

    def __init__(self) -> None:
        self.pictures: dict[bytes, GeoscanPicture] = {}

    def reset(self) -> None:
        """Forget everything."""
        self.pictures.clear()

    def add_frame(self, raw: bytes, repairs: int = 0) -> GeoscanPicture | None:
        """Add the chunk in *raw*; return its picture if it changed, else None.

        *repairs* is how many bits the demodulator had to correct (0 for clean frames).
        """
        chunk = parse_geoscan_chunk(raw)
        if chunk is None:
            return None
        picture = self.pictures.setdefault(chunk.image_id, GeoscanPicture(chunk.image_id))
        old = picture.chunks.get(chunk.offset)
        if old == chunk.data:
            picture.repairs[chunk.offset] = min(picture.repairs.get(chunk.offset, repairs), repairs)
            return None
        if old is not None and picture.repairs.get(chunk.offset, 0) <= repairs:
            return None  # keep the copy that needed fewer corrections (the first on a tie)
        picture.chunks[chunk.offset] = chunk.data
        picture.repairs[chunk.offset] = repairs
        return picture

    @staticmethod
    def status_text(picture: GeoscanPicture) -> str:
        """Short progress line, e.g. ``26/124 chunks, JPEG header missing``."""
        expected = picture.expected_chunks
        got = len(picture.chunks)
        count = f"{got}/{expected}" if expected is not None else str(got)
        note = "" if picture.has_header else ", JPEG header missing"
        return f"Geoscan picture: {count} chunks{note}"
