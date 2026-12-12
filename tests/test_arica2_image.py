"""ARICA-2 camera pictures: packet store, program runner and the SSDV tab bar.

A small stand-in script takes the place of the team's program (which is not part of
FBSAT59 and is downloaded by the user).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from PySide6.QtGui import QColor, QImage
from pytestqt.qtbot import QtBot

from comms.aprs.parser import decode_ax25
from comms.arica2 import image_restore as restore
from comms.arica2 import script_runner
from comms.telemetry.frame_export import kiss_line

# Written like the real one: paths assigned at the top, work done at import
_FAKE_PROGRAM = """\
import os
downlink_data_path = r"" # Path to the downlink data
result_save_dir = fr"" # Save directory
with open(downlink_data_path, encoding="utf-8") as f:
    lines = f.read().splitlines()
print("packets:", len(lines))
if len(lines) < 2:
    print("No image data")
    raise SystemExit
with open(os.path.join(result_save_dir, "decode_result.jpg"), "wb") as f:
    f.write(b"picture")
"""


def _frame(number: int, fill: int = 0x11, command: int = 20, spr: int = 0) -> bytes:
    bits = (spr << 23) | (command << 16) | (number << 5)
    return bits.to_bytes(3, "big") + bytes([fill]) * 97


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    return c


@pytest.fixture
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "program" / restore.SCRIPT_NAME
    monkeypatch.setattr(restore, "program_path", lambda: path)
    return path


def test_packet_id_accepts_only_picture_packets() -> None:
    assert restore.packet_id(_frame(1)) == 1
    assert restore.packet_id(_frame(325)) == 325
    assert restore.packet_id(_frame(0)) is None
    assert restore.packet_id(_frame(1020)) is None  # the other numbered downlink
    assert restore.packet_id(_frame(5, spr=1)) is None
    assert restore.packet_id(_frame(5)[:40]) is None


def test_picture_bytes_that_parse_as_ax25_are_kept() -> None:
    # Data chosen so that the AX.25 parser accepts the frame (UI control byte at the
    # place it looks), while the "callsigns" are not callsigns
    frame = bytearray(_frame(91, fill=0x00))
    frame[13] = 0x01  # end of the address field
    frame[14] = 0x03  # UI control
    assert decode_ax25(bytes(frame)) is not None
    assert restore.packet_id(bytes(frame)) == 91


def test_real_ax25_frames_are_not_picture_packets() -> None:
    def address(call: str, last: int) -> bytes:
        return bytes(ord(c) << 1 for c in call.ljust(6)) + bytes([0x60 | last])

    # A digit-first callsign leaves the first bit clear, like a picture packet
    header = address("7J1AAA", 0) + address("JS1YSD", 1) + b"\x03\xf0"
    frame = header.ljust(100, b"A")
    assert not frame[0] & 0x80
    assert restore.packet_id(frame) is None


def test_store_keeps_one_copy_per_id_and_separates_pictures(conn: sqlite3.Connection) -> None:
    store = restore.ImagePacketStore(conn)
    assert store.add(_frame(7)) == "new"
    assert store.add(_frame(7, command=44)) == "same"  # asked for again
    assert store.add(_frame(7, fill=0x22)) == "changed"
    assert store.add(_frame(2)) == "new"
    assert store.ids() == [2, 7]
    assert store.kiss_text() == kiss_line(_frame(2)) + "\n" + kiss_line(_frame(7, 0x22)) + "\n"
    assert store.start_new_image() == 2
    assert store.ids() == []
    assert store.start_new_image() == 2  # an empty picture is not skipped over


def test_group_counts() -> None:
    groups = restore.group_counts([1, 2, 26, 325])
    assert len(groups) == 13
    assert groups[0] == (1, 25, 2)
    assert groups[1] == (26, 50, 1)
    assert groups[-1] == (301, 325, 1)


def test_set_paths_replaces_both_lines_and_keeps_backslashes() -> None:
    source = script_runner.set_paths(_FAKE_PROGRAM, r"C:\new\data.txt", r"C:\new\out")
    scope: dict[str, str] = {}
    exec("\n".join(source.splitlines()[1:3]), scope)
    assert scope["downlink_data_path"] == r"C:\new\data.txt"
    assert scope["result_save_dir"] == r"C:\new\out"
    with pytest.raises(ValueError):
        script_runner.set_paths("print(1)\n", "a", "b")


def test_install_checks_content_and_detects_changes(
    conn: sqlite3.Connection, program: Path
) -> None:
    restore.ImagePacketStore(conn)
    with pytest.raises(restore.ProgramError):
        restore.install_program(conn, b"<!DOCTYPE html><html></html>")
    assert not restore.is_ready(conn)
    restore.install_program(conn, _FAKE_PROGRAM.encode())
    assert restore.is_ready(conn)
    program.write_text(_FAKE_PROGRAM + "print('edited')\n", encoding="utf-8")
    assert not restore.is_ready(conn)


def test_restore_runs_the_program_in_its_own_process(tmp_path: Path) -> None:
    script = tmp_path / "fake.py"
    script.write_text(_FAKE_PROGRAM, encoding="utf-8")
    original = script.read_bytes()
    out = tmp_path / "out"

    made = restore.restore_image(script, "C0 00 01 C0\nC0 00 02 C0\n", out)
    assert made.image == out / restore.IMAGE_NAME
    assert "packets: 2" in made.log
    assert script.read_bytes() == original  # the downloaded file is never rewritten

    # Ends quietly without a picture: reported as such, and the old picture is gone
    none = restore.restore_image(script, "C0 00 01 C0\n", out)
    assert none.image is None
    assert "No image data" in none.log


def test_restore_reports_a_failing_program(tmp_path: Path) -> None:
    script = tmp_path / "broken.py"
    script.write_text('downlink_data_path = ""\nresult_save_dir = ""\nimport nope_x\n')
    result = restore.restore_image(script, "", tmp_path / "out")
    assert result.image is None
    assert "nope_x" in result.log


def test_panel_collects_packets_and_shows_the_picture(
    qtbot: QtBot,
    conn: sqlite3.Connection,
    program: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ui.arica2_image_panel import Arica2ImagePanel

    def _restore(script: Path, text: str, result_dir: Path) -> restore.RestoreResult:
        picture = tmp_path / "picture.png"
        image = QImage(64, 48, QImage.Format.Format_RGB32)
        image.fill(QColor("#336699"))
        image.save(str(picture))
        return restore.RestoreResult(picture, "ok")

    monkeypatch.setattr(restore, "restore_image", _restore)
    panel = Arica2ImagePanel(conn)
    qtbot.addWidget(panel)
    restore.install_program(conn, _FAKE_PROGRAM.encode())

    panel.add_frame(_frame(1))
    panel.add_frame(b"\x00" * 10)
    assert panel.store.ids() == [1]
    assert panel._timer.isActive()
    with qtbot.waitSignal(panel.image_restored, timeout=5000) as blocker:
        panel.restore_now()
    assert blocker.args is not None
    assert blocker.args[1] == 1
    panel.shutdown()


def test_panel_says_when_a_recording_added_no_new_packets(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    from ui.arica2_image_panel import Arica2ImagePanel

    panel = Arica2ImagePanel(conn)
    qtbot.addWidget(panel)
    panel.add_frame(_frame(1))
    panel.begin_batch()
    panel.add_frame(_frame(1))  # already stored
    panel.end_batch()
    assert "No new picture packets" in panel._status.text()
    panel.begin_batch()
    panel.add_frame(_frame(2))
    panel.end_batch()
    assert "1 new picture packet(s) added" in panel._status.text()
    assert "No new picture packets" not in panel._status.text()
    panel.shutdown()
