"""Marina (OM9MAR) camera pictures: JPEG or PNG data in numbered base64 AX.25 packets.

Marina (Spacemanic, NORAD 69920) sends a picture as AX.25 UI frames whose information field
is a CSV record (format from the satellite team's ``sm-ham-image-reconstruct`` tool)::

    IMG,<datetime>,<uid>,<packet number, 1-based>,<total packets>,<base64 chunk>

All packets of one picture share ``uid`` and ``total`` (the same uid with another total is
another picture). Every chunk is base64 of a slice of the file; the slice is 128 bytes by
default (172 base64 characters) and only the last packet is shorter. The file is the chunks
joined in packet order; a missing chunk is filled with zeros so a partial picture can still
be shown. The format (JPEG ``FF D8 FF`` / PNG signature) is told from the first bytes.

Not verified on a real reception (no Marina picture has been received here yet).
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field

_PACKET_RE = re.compile(
    rb"IMG,(?P<datetime>\d+),(?P<uid>[\dA-Fa-f]+),(?P<num>\d+),(?P<total>\d+),"
    rb"(?P<b64>[A-Za-z0-9+/]+={0,2})"
)
_DEFAULT_CHUNK = 128
_MAX_PACKETS = 20000  # a picture is a few hundred packets; larger numbers are noise
_JPEG_SOI = b"\xff\xd8\xff"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class MarinaPacket:
    """One picture packet."""

    uid: str
    number: int
    total: int
    data: bytes


def parse_marina_packet(raw: bytes) -> MarinaPacket | None:
    """Return the picture packet in the frame *raw*, or None if it is some other frame."""
    match = _PACKET_RE.search(raw)
    if match is None:
        return None
    number = int(match["num"])
    total = int(match["total"])
    if not 1 <= number <= total <= _MAX_PACKETS:
        return None
    b64 = match["b64"]
    try:
        data = base64.b64decode(b64 + b"=" * (-len(b64) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None
    if not data:
        return None
    return MarinaPacket(match["uid"].decode("ascii"), number, total, data)


@dataclass
class MarinaPicture:
    """The packets received so far of one picture."""

    uid: str
    total: int
    chunks: dict[int, bytes] = field(default_factory=dict)

    @property
    def chunk_size(self) -> int:
        """Bytes per packet, told from any packet but the last (128 if none has arrived)."""
        for number, data in self.chunks.items():
            if number != self.total:
                return len(data)
        return _DEFAULT_CHUNK

    @property
    def has_header(self) -> bool:
        """True once packet 1 (the start of the file) is in."""
        return 1 in self.chunks

    @property
    def is_complete(self) -> bool:
        """True when every packet has arrived."""
        return len(self.chunks) == self.total

    @property
    def format(self) -> str | None:
        """``"JPEG"`` or ``"PNG"`` from the first bytes, None if packet 1 is missing."""
        first = self.chunks.get(1)
        if first is None:
            return None
        if first.startswith(_JPEG_SOI):
            return "JPEG"
        if first.startswith(_PNG_SIGNATURE):
            return "PNG"
        return None

    def file_bytes(self) -> bytes:
        """The file so far, missing packets filled with zeros."""
        size = self.chunk_size
        parts = []
        for number in range(1, self.total + 1):
            data = self.chunks.get(number)
            if data is None:
                data = b"" if number == self.total else bytes(size)
            parts.append(data)
        return b"".join(parts)


class MarinaPictureAssembler:
    """Collects the packets of every picture."""

    def __init__(self) -> None:
        self.pictures: dict[tuple[str, int], MarinaPicture] = {}

    def reset(self) -> None:
        """Forget everything."""
        self.pictures.clear()

    def add_frame(self, raw: bytes) -> MarinaPicture | None:
        """Add the packet in *raw*; return its picture if the packet was new, else None."""
        packet = parse_marina_packet(raw)
        if packet is None:
            return None
        key = (packet.uid, packet.total)
        picture = self.pictures.setdefault(key, MarinaPicture(packet.uid, packet.total))
        if picture.chunks.get(packet.number) == packet.data:
            return None
        picture.chunks[packet.number] = packet.data
        return picture

    @staticmethod
    def status_text(picture: MarinaPicture) -> str:
        """Short progress line, e.g. ``Marina picture 23385: 12/45 packets``."""
        note = "" if picture.has_header else ", first packet missing"
        return f"Marina picture {picture.uid}: {len(picture.chunks)}/{picture.total} packets{note}"
