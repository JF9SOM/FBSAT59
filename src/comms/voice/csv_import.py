"""Voice packets from a CSV of frames downloaded from SatNOGS DB.

The CSV has one line per frame and station (see comms.sstv.csv_import). A voice packet is
37 bytes: type/address (``B3`` HADES-SA, ``FC`` UNNE-1B), packet number, 35 CODEC2 bytes
as sent (XOR-masked).

The satellite repeats a stored message for days and many stations receive it, each with
gaps and (HADES-SA packets have no CRC) bit errors. All receptions of a message in the file
are therefore combined: the packets are first gathered into single receptions, receptions
that share packets are merged, each packet is then the bitwise majority of its most common
version, and only messages with no packet missing are returned.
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
# A pause this long (in CSV time) ends one reception
_GAP_S = 30.0
# Two copies of a packet differing in more than this share of their bits are different packets
_MAX_COPY_DIFF = 0.2
# A message needs this many packets (1.2 s), and two receptions this many equal ones to merge
MIN_PACKETS = 3
# Share of the packet numbers two receptions have in common that must be equal to merge them
_MIN_MATCH = 0.6
# A packet number seen less than this share as often as the most received one is damaged
_MIN_SUPPORT = 0.1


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
    incomplete: int  # messages left out because packets are missing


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

    messages: list[CsvVoiceMessage] = []
    incomplete = 0
    for group in sorted(_combine(_receptions(voice)), key=lambda g: g.first):
        packets = _complete_packets(group)
        if packets is None:
            incomplete += 1
        else:
            messages.append(CsvVoiceMessage(group.first, group.header, packets))
    return CsvVoice(len(parsed), len(voice), messages, incomplete)


def _receptions(voice: list[tuple[datetime, bytes]]) -> list[_Group]:
    """Split the voice frames (oldest first) into single receptions of a message."""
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
    return done + open_groups


def _versions(copies: list[bytes]) -> list[list[bytes]]:
    """The copies of one packet number sorted into versions, the most common first."""
    versions: list[list[bytes]] = []
    for data in copies:
        for version in versions:
            if not _differ(version[0], data):
                version.append(data)
                break
        else:
            versions.append([data])
    return sorted(versions, key=len, reverse=True)


def _combine(receptions: list[_Group]) -> list[_Group]:
    """Merge the receptions of the same message, the longest reception first."""
    messages: list[_Group] = []
    for reception in sorted(receptions, key=lambda g: len(g.copies), reverse=True):
        if len(reception.copies) < MIN_PACKETS:
            continue
        best: _Group | None = None
        best_score = 0
        for message in messages:
            if message.header != reception.header:
                continue
            common = [n for n in reception.copies if n in message.copies]
            equal = sum(
                not _differ(_versions(message.copies[n])[0][0], reception.copies[n][0])
                for n in common
            )
            if equal >= MIN_PACKETS and equal >= _MIN_MATCH * len(common) and equal > best_score:
                best, best_score = message, equal
        if best is None:
            messages.append(reception)
            continue
        best.first = min(best.first, reception.first)
        for number, copies in reception.copies.items():
            best.copies.setdefault(number, []).extend(copies)
    return messages


def _complete_packets(message: _Group) -> dict[int, bytes] | None:
    """The message's packets from number 0 to its end, or None if any of them is missing."""
    versions = {n: _versions(c)[0] for n, c in message.copies.items()}
    needed = _MIN_SUPPORT * max(len(v) for v in versions.values())
    numbers = {n for n, v in versions.items() if len(v) >= needed}
    length = max(numbers) + 1
    if length < MIN_PACKETS or len(numbers) < length:
        return None
    return {n: _majority(versions[n]) for n in range(length)}
