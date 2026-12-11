"""Voice packets from a CSV of frames downloaded from SatNOGS DB.

The CSV has one line per frame and station (see comms.sstv.csv_import). A voice packet is
37 bytes: type/address (``B3`` HADES-SA, ``FC`` UNNE-1B), packet number, 35 CODEC2 bytes
as sent (XOR-masked).

The same transmission is usually received by several stations, so the packets are grouped
into messages and the copies of one packet are merged bit by bit (HADES-SA packets have no
CRC, and a majority vote removes most of the bit errors). The timestamps have one-second
steps and differ between stations, so a message is told apart from the next one by a pause
or by a packet number that comes back with different data.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from comms.sstv.csv_import import parse_line
from comms.voice.hades_voice import unmask

HADES_SA_HEADER = 0xB3
UNNE1B_HEADER = 0xFC
_FRAME_LEN = 37
_MAX_NUMBER = 200
# A pause this long (in CSV time) ends a message
_GAP_S = 30.0
# Two copies of a packet differing in more than this share of their bits are different packets
_MAX_COPY_DIFF = 0.2
# Shorter messages are less than 1.2 s of audio, mostly packets with a damaged number
MIN_PACKETS = 3


@dataclass(frozen=True)
class CsvVoiceMessage:
    """One voice message: its first reception, header byte and un-masked data by number."""

    when: datetime
    header: int
    packets: dict[int, bytes]


@dataclass(frozen=True)
class CsvVoice:
    """What was found in a CSV file."""

    frames: int  # lines with a usable timestamp and hex frame
    voice_frames: int  # of them, voice packets
    messages: list[CsvVoiceMessage]  # oldest first
    dropped: int  # messages left out because they have fewer than MIN_PACKETS packets


class _Group:
    def __init__(self, when: datetime, header: int) -> None:
        self.first = self.last = when
        self.header = header
        self.copies: dict[int, list[bytes]] = {}


def _differ(a: bytes, b: bytes) -> bool:
    bits = bin(int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).count("1")
    return bits > _MAX_COPY_DIFF * 8 * len(a)


def _majority(copies: list[bytes]) -> bytes:
    """Bitwise majority of the copies of one packet (the first copy wins a tie)."""
    bits = np.array([np.unpackbits(np.frombuffer(c, dtype=np.uint8)) for c in copies])
    votes = 2 * bits.sum(axis=0, dtype=np.int32)
    merged = np.where(votes == len(copies), bits[0], votes > len(copies))
    return np.packbits(merged.astype(np.uint8)).tobytes()


def extract_voice_from_csv(path: str | Path) -> CsvVoice:
    """Read a SatNOGS frames CSV and return its voice messages."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        parsed = [p for p in map(parse_line, handle) if p is not None]
    voice = [
        (when, frame)
        for when, frame in parsed
        if len(frame) == _FRAME_LEN
        and frame[0] in (HADES_SA_HEADER, UNNE1B_HEADER)
        and frame[1] <= _MAX_NUMBER
    ]
    voice.sort(key=lambda p: p[0])

    done: list[_Group] = []
    open_groups: list[_Group] = []
    for when, frame in voice:
        header, number, data = frame[0], frame[1], unmask(frame[2:])
        done += [g for g in open_groups if (when - g.last).total_seconds() > _GAP_S]
        open_groups = [g for g in open_groups if (when - g.last).total_seconds() <= _GAP_S]
        same = [g for g in open_groups if g.header == header]
        fits = [g for g in same if number in g.copies and not _differ(g.copies[number][0], data)]
        fits = fits or [g for g in same if number not in g.copies]
        if fits:
            group = fits[-1]
        else:
            group = _Group(when, header)
            open_groups.append(group)
        group.copies.setdefault(number, []).append(data)
        group.last = when
    done += open_groups

    messages = [
        CsvVoiceMessage(g.first, g.header, {n: _majority(c) for n, c in sorted(g.copies.items())})
        for g in sorted(done, key=lambda g: g.first)
        if len(g.copies) >= MIN_PACKETS
    ]
    return CsvVoice(len(parsed), len(voice), messages, len(done) - len(messages))
