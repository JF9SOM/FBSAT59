"""ARICA-2 camera image: the official program, the received packets, and running it.

ARICA-2 downlinks a camera picture as numbered packets (ID 1..325) on request. The
university team publishes a Python script that rebuilds the JPEG from them. FBSAT59
does not ship that script (it carries no licence): the user downloads it from the
team's own link, and this module runs it on the packets stored from every pass.

Frame layout as the script (``ARICA-2IMG_Decode_v4.py``) reads it, FCS removed::

    bit 0       which on-board computer made the data (0 for the pictures)
    bits 1-7    command ID
    bits 8-18   packet ID (1..325 for a picture)
    byte 3 on   data

Real picture packets are 100 bytes (confirmed on the air, 2026-12-05); a small range
around that is accepted.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from comms.aprs.parser import decode_ax25
from comms.arica2 import script_runner
from comms.telemetry.frame_export import kiss_line

logger = logging.getLogger(__name__)

ARICA2_NORADS = (68796, 98329)
PAGE_URL = "https://sakamotolab.phys.aoyama.ac.jp/research/current_space/ARICA-2_en/amateur"
DOWNLOAD_URL = (
    "https://drive.usercontent.google.com/download"
    "?id=1mUgzSEyOINvmVEBeR8v4xpQOLUR8LPTB&export=download&confirm=t"
)
SCRIPT_NAME = "ARICA-2IMG_Decode.py"
# SHA-256 of the versions whose source was read before this feature used them
REVIEWED_SHA256 = frozenset({"4d4ca065935b2b532025428e928da82b0203e77981115b703034a02764ee8375"})

PACKETS_PER_IMAGE = 325
PACKETS_PER_GROUP = 25
_MIN_LEN = 99
_MAX_LEN = 104
_MAX_SCRIPT_BYTES = 2_000_000
_RUN_TIMEOUT_S = 120
PASS_GAP_S = 1200  # frames further apart than this belong to different passes
_IMAGE_SET_KEY = "arica2_image_set"
_APPROVED_KEY = "arica2_restore_program_sha256"
_CALLSIGN_RE = re.compile(r"[A-Z0-9]{1,6}(-\d{1,2})?")

IMAGE_NAME = "decode_result.jpg"
_OUTPUTS = (IMAGE_NAME, "img_analyzed.png", "decode_result.csv", "Arranged_JPEG.txt")
INPUT_NAME = "downlink_kiss.txt"
LOG_NAME = "decoder_log.txt"


class ProgramError(Exception):
    """The reconstruction program cannot be downloaded or installed."""


# ---------------------------------------------------------------- the program


def program_path() -> Path:
    """Where the user's copy of the official program is kept."""
    from platformdirs import user_data_dir

    return Path(user_data_dir("fbsat59", "fbsat59")) / "arica2" / SCRIPT_NAME


def sha256_of(data: bytes) -> str:
    """Hex SHA-256 of *data*."""
    return hashlib.sha256(data).hexdigest()


def check_program(data: bytes) -> str:
    """The SHA-256 of *data* if it looks like the program; ProgramError if not."""
    if len(data) > _MAX_SCRIPT_BYTES:
        raise ProgramError("the file is too large to be the program")
    try:
        text = data.decode("utf-8-sig")
        script_runner.set_paths(text, "data", "result")
        compile(text, SCRIPT_NAME, "exec")
    except (UnicodeDecodeError, SyntaxError, ValueError) as exc:
        raise ProgramError(f"this is not the reconstruction program ({exc})") from exc
    return sha256_of(data)


def download_program() -> bytes:
    """Fetch the program from the link on the team's page (blocking)."""
    import httpx

    from data.http_client import DEFAULT_HEADERS

    try:
        response = httpx.get(
            DOWNLOAD_URL, headers=DEFAULT_HEADERS, follow_redirects=True, timeout=30.0
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise ProgramError(str(exc)) from exc
    return response.content


def install_program(conn: sqlite3.Connection, data: bytes) -> str:
    """Save *data* as the program and remember that the user accepted this content."""
    digest = check_program(data)
    path = program_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as exc:
        raise ProgramError(str(exc)) from exc
    _set_setting(conn, _APPROVED_KEY, digest)
    return digest


def installed_sha256() -> str | None:
    """SHA-256 of the installed program, or None."""
    try:
        return sha256_of(program_path().read_bytes())
    except OSError:
        return None


def is_ready(conn: sqlite3.Connection) -> bool:
    """True if the program is installed and unchanged since the user accepted it."""
    digest = installed_sha256()
    return digest is not None and digest == _get_setting(conn, _APPROVED_KEY)


# ---------------------------------------------------------------- packets


def packet_id(frame: bytes) -> int | None:
    """The picture packet ID of *frame*, or None if it is not a picture packet."""
    if not _MIN_LEN <= len(frame) <= _MAX_LEN or frame[0] & 0x80:
        return None
    number = (frame[1] << 3) | (frame[2] >> 5)
    if not 1 <= number <= PACKETS_PER_IMAGE or _is_ax25(frame):
        return None
    return number


def _is_ax25(frame: bytes) -> bool:
    """True if *frame* carries a real AX.25 header, with callsigns in both addresses.

    The AX.25 parser alone accepts random picture bytes now and then (a real packet was
    lost that way on 2026-12-05), so the addresses must read as callsigns too.
    """
    parsed = decode_ax25(frame)
    return parsed is not None and all(
        _CALLSIGN_RE.fullmatch(address) for address in (parsed.dest, parsed.src)
    )


_JPEG_START = b"\xff\xd8"
_JPEG_END = b"\xff\xd9"


def _marker_packets(packets: dict[int, bytes], marker: bytes) -> tuple[list[int], list[int]]:
    """The packet IDs where *marker* begins and where it ends.

    The two marker bytes can be split between neighbouring packets (FF last in one, the
    second byte first in the next), so the seam between consecutive IDs is checked too.
    """
    begins: list[int] = []
    ends: list[int] = []
    for number, frame in packets.items():
        if marker in frame[3:]:
            begins.append(number)
            ends.append(number)
        following = packets.get(number + 1)
        if following is not None and frame[-1:] == marker[:1] and following[3:4] == marker[1:]:
            begins.append(number)
            ends.append(number + 1)
    return begins, ends


def picture_total(packets: dict[int, bytes]) -> int | None:
    """How many packets make the picture, if its first and last packet are both held.

    The satellite sends no picture size, so it is read from the JPEG itself: the packet
    where the start marker (FF D8) begins and the one where the end marker (FF D9) ends.
    The markers cannot occur inside the data (an FF there is stuffed as FF 00). A marker
    split over two packets is found at the seam. None while either is missing. A picture
    whose start ID is above its end ID wraps from the last ID to 1 (the size counts both).
    """
    starts, _ = _marker_packets(packets, _JPEG_START)
    _, ends = _marker_packets(packets, _JPEG_END)
    if not starts or not ends:
        return None
    first, last = min(starts), max(ends)
    if first <= last:
        return last - first + 1
    # The picture starts late in the ID range and wraps from the last ID back to 1.
    return PACKETS_PER_IMAGE - first + 1 + last


@dataclass(frozen=True)
class PictureInfo:
    """One stored picture (image set) of the ARICA-2 store."""

    image_set: int
    packets: int  # packets stored (the satellite also sends all-zero padding packets)
    with_data: int  # ... of which carry picture data
    updated_at: str  # ISO time of the newest packet
    total: int | None  # packets the picture is made of (see picture_total()), None: not known


@dataclass(frozen=True)
class ImportOutcome:
    """What :meth:`ImagePacketStore.import_timed` did with a file's frames."""

    packets: int  # packets with picture data found (once per picture the ID is in)
    new: int  # ... of which were not stored yet (all-zero padding packets are not counted)
    image_sets: list[int]  # the pictures the packets went to, oldest pass first


def carries_data(frame: bytes) -> bool:
    """True if the packet has picture data (the satellite also sends all-zero padding)."""
    return any(frame[3:])


def _contradicts(stored: dict[int, bytes], packets: dict[int, bytes]) -> bool:
    """True if a packet with data differs from the stored packet of the same ID.

    The satellite repeats a picture unchanged on every pass, so a different packet with
    data under the same ID can only come from another picture. All-zero padding fits any
    picture. The command ID byte is not compared (as in :meth:`ImagePacketStore.add`).
    """
    return any(
        number in stored
        and carries_data(stored[number])
        and carries_data(frame)
        and stored[number][1:] != frame[1:]
        for number, frame in packets.items()
    )


class ImagePacketStore:
    """Picture packets of every pass, kept per picture ("image set")."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        conn.execute(
            "CREATE TABLE IF NOT EXISTS arica2_image_packets ("
            " image_set INTEGER NOT NULL, packet_id INTEGER NOT NULL,"
            " frame_hex TEXT NOT NULL, received_at TEXT NOT NULL,"
            " PRIMARY KEY (image_set, packet_id))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_settings"
            " (key TEXT PRIMARY KEY, value TEXT, updated_at DATETIME)"
        )
        conn.commit()

    @property
    def image_set(self) -> int:
        """Number of the picture being collected (starts at 1)."""
        value = _get_setting(self._conn, _IMAGE_SET_KEY)
        return int(value) if value and value.isdigit() else 1

    def start_new_image(self) -> int:
        """Collect the next picture from now on; earlier packets are kept."""
        # One past the highest stored picture: the current one may be an older picture that
        # was chosen as the collecting target.
        number = max([self.image_set, *self.image_sets()]) + 1 if self.ids() else self.image_set
        _set_setting(self._conn, _IMAGE_SET_KEY, str(number))
        return number

    def add(self, frame: bytes) -> str | None:
        """Store *frame*: "new", "same", "changed" (other data) or None (not a picture packet).

        The newest copy of a packet ID wins. The command ID byte is not compared: the
        same data requested again is still the same data.
        """
        number = packet_id(frame)
        if number is None:
            return None
        image_set = self.image_set
        row = self._conn.execute(
            "SELECT frame_hex FROM arica2_image_packets WHERE image_set = ? AND packet_id = ?",
            (image_set, number),
        ).fetchone()
        if row is not None and bytes.fromhex(str(row[0]))[1:] == frame[1:]:
            return "same"
        self._conn.execute(
            "INSERT OR REPLACE INTO arica2_image_packets VALUES (?, ?, ?, ?)",
            (image_set, number, frame.hex(), datetime.now(UTC).isoformat()),
        )
        self._conn.commit()
        return "new" if row is None else "changed"

    def image_sets(self) -> list[int]:
        """Numbers of the pictures that hold packets, ascending."""
        rows = self._conn.execute(
            "SELECT DISTINCT image_set FROM arica2_image_packets ORDER BY image_set"
        ).fetchall()
        return [int(r[0]) for r in rows]

    def packets_of(self, image_set: int) -> dict[int, bytes]:
        """The packets of picture *image_set* by packet ID."""
        rows = self._conn.execute(
            "SELECT packet_id, frame_hex FROM arica2_image_packets WHERE image_set = ?",
            (image_set,),
        ).fetchall()
        return {int(r[0]): bytes.fromhex(str(r[1])) for r in rows}

    def pictures(self) -> list[PictureInfo]:
        """The stored pictures, newest first."""
        result = []
        for number in self.image_sets():
            rows = self._conn.execute(
                "SELECT frame_hex, received_at FROM arica2_image_packets WHERE image_set = ?",
                (number,),
            ).fetchall()
            with_data = sum(1 for r in rows if any(bytes.fromhex(str(r[0]))[3:]))
            total = picture_total(self.packets_of(number))
            result.append(
                PictureInfo(number, len(rows), with_data, max(str(r[1]) for r in rows), total)
            )
        return sorted(result, key=lambda p: p.updated_at, reverse=True)

    def delete_image(self, image_set: int) -> None:
        """Forget the packets of picture *image_set*."""
        self._conn.execute("DELETE FROM arica2_image_packets WHERE image_set = ?", (image_set,))
        self._conn.commit()

    def select_image(self, image_set: int) -> None:
        """Make *image_set* the picture that new packets are added to."""
        _set_setting(self._conn, _IMAGE_SET_KEY, str(image_set))

    def import_timed(self, frames: list[tuple[datetime, bytes]]) -> ImportOutcome:
        """Store the picture packets of a whole file, telling the pictures in it apart.

        *frames* are ``(time, frame)``, any order. The frames are grouped into passes (a
        gap of :data:`PASS_GAP_S` starts a new one). Each pass goes, as a whole, to the
        picture being collected (or one this import made) if it does not contradict it
        (see :func:`_contradicts`), otherwise to a new picture. Pictures stored earlier
        are never added to, so one that an earlier import mixed up cannot take a pass.
        Treating the pass as the unit keeps the packets of a new picture that arrive
        before the first one that contradicts the old picture. Afterwards the picture of
        the newest pass is the current one.
        """
        passes: list[list[tuple[datetime, bytes]]] = []
        for when, frame in sorted(
            ((w, f) for w, f in frames if packet_id(f) is not None), key=lambda x: x[0]
        ):
            if not passes or (when - passes[-1][-1][0]).total_seconds() > PASS_GAP_S:
                passes.append([])
            passes[-1].append((when, frame))

        # Only the picture being collected and the ones made by this import can take a pass:
        # older pictures may hold a mix of pictures from an earlier import
        current = self.image_set
        held: dict[int, dict[int, bytes]] = {current: self.packets_of(current)}
        usable = [current]
        next_number = max([current, *self.image_sets()]) + 1
        found: set[tuple[int, int]] = set()
        new = 0
        used: list[int] = []
        for one_pass in passes:
            packets: dict[int, bytes] = {}
            for _when, frame in one_pass:
                number = packet_id(frame) or 0
                if number not in packets or carries_data(frame):
                    packets[number] = frame
            # The picture the previous pass went to first, then the others, newest first
            candidates = [current, *(n for n in reversed(usable) if n != current)]
            target = next((n for n in candidates if not _contradicts(held[n], packets)), None)
            if target is None:
                target = next_number
                next_number += 1
                held[target] = {}
                usable.append(target)
            found.update((target, n) for n, f in packets.items() if carries_data(f))
            for number, frame in packets.items():
                row = held[target].get(number)
                if row is not None and (row[1:] == frame[1:] or not carries_data(frame)):
                    continue
                self._store(target, number, frame)
                held[target][number] = frame
                new += int(row is None and carries_data(frame))
            if target not in used:
                used.append(target)
            current = target
        if passes:
            self.select_image(current)
        return ImportOutcome(len(found), new, used)

    def _store(self, image_set: int, number: int, frame: bytes) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO arica2_image_packets VALUES (?, ?, ?, ?)",
            (image_set, number, frame.hex(), datetime.now(UTC).isoformat()),
        )
        self._conn.commit()

    def ids(self) -> list[int]:
        """Packet IDs held for the current picture, ascending."""
        rows = self._conn.execute(
            "SELECT packet_id FROM arica2_image_packets WHERE image_set = ? ORDER BY packet_id",
            (self.image_set,),
        ).fetchall()
        return [int(r[0]) for r in rows]

    def total_of(self, image_set: int | None = None) -> int | None:
        """Packets that picture *image_set* (the current one by default) is made of, if known."""
        return picture_total(self.packets_of(self.image_set if image_set is None else image_set))

    def data_ids(self, image_set: int | None = None) -> list[int]:
        """Packet IDs of a picture (the current one by default) that carry picture data."""
        rows = self._conn.execute(
            "SELECT packet_id, frame_hex FROM arica2_image_packets WHERE image_set = ? "
            "ORDER BY packet_id",
            (self.image_set if image_set is None else image_set,),
        ).fetchall()
        return [int(r[0]) for r in rows if carries_data(bytes.fromhex(str(r[1])))]

    def kiss_text(self, image_set: int | None = None) -> str:
        """A picture's packets (the current one by default) as KISS lines, the program's input."""
        rows = self._conn.execute(
            "SELECT frame_hex FROM arica2_image_packets WHERE image_set = ? ORDER BY packet_id",
            (self.image_set if image_set is None else image_set,),
        ).fetchall()
        return "".join(kiss_line(bytes.fromhex(str(r[0]))) + "\n" for r in rows)


def group_counts(ids: list[int]) -> list[tuple[int, int, int]]:
    """``(first ID, last ID, packets held)`` for each group of 25 an uplink asks for."""
    held = set(ids)
    result = []
    for first in range(1, PACKETS_PER_IMAGE + 1, PACKETS_PER_GROUP):
        last = first + PACKETS_PER_GROUP - 1
        result.append((first, last, sum(1 for i in range(first, last + 1) if i in held)))
    return result


# ---------------------------------------------------------------- running it


@dataclass(frozen=True)
class RestoreResult:
    """Outcome of one run of the program."""

    image: Path | None  # None: no picture could be made
    log: str


def runner_command(script: Path, data: Path, result_dir: Path, log: Path) -> list[str]:
    """The command that starts :mod:`comms.arica2.script_runner` in its own process."""
    args = [str(script), str(data), str(result_dir), str(log)]
    if getattr(sys, "frozen", False):
        return [sys.executable, script_runner.FLAG, *args]
    return [sys.executable, str(Path(script_runner.__file__)), *args]


def restore_image(script: Path, kiss_text: str, result_dir: Path) -> RestoreResult:
    """Run the program on *kiss_text*; its files are written into *result_dir* (blocking).

    The program exits normally even when it makes nothing, so success means the
    picture file is there.
    """
    try:
        result_dir.mkdir(parents=True, exist_ok=True)
        for name in (*_OUTPUTS, LOG_NAME):
            (result_dir / name).unlink(missing_ok=True)
        data = result_dir / INPUT_NAME
        data.write_text(kiss_text, encoding="utf-8")
        log = result_dir / LOG_NAME
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        done = subprocess.run(
            runner_command(script, data, result_dir, log),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_RUN_TIMEOUT_S,
            creationflags=creation,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return RestoreResult(None, str(exc))
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    if done.returncode != 0:
        text += f"\n(exit code {done.returncode})"
    image = result_dir / IMAGE_NAME
    made = image.exists() and image.stat().st_size > 0
    # The program prints its own errors; shorten the very long hex lines it may show
    return RestoreResult(image if made else None, re.sub(r"(?<=.{300}).+", " …", text))


# ---------------------------------------------------------------- settings


def _get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row[0])


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
        "VALUES (?, ?, CURRENT_TIMESTAMP)",
        (key, value),
    )
    conn.commit()
