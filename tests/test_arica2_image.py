"""ARICA-2 camera pictures: packet store, program runner and the SSDV tab bar.

A small stand-in script takes the place of the team's program (which is not part of
FBSAT59 and is downloaded by the user).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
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
    assert "No new image packets" in panel._status.text()
    panel.begin_batch()
    panel.add_frame(_frame(2))
    panel.end_batch()
    assert "1 new image packet(s) added" in panel._status.text()
    assert "No new image packets" not in panel._status.text()
    panel.shutdown()


def _at(minute: int, frame: bytes) -> tuple[datetime, bytes]:
    return datetime(2026, 12, 19, 6, 0, tzinfo=UTC) + timedelta(minutes=minute), frame


def test_import_keeps_two_pictures_apart_by_pass(conn: sqlite3.Connection) -> None:
    store = restore.ImagePacketStore(conn)
    old_a, old_b = _frame(30, fill=0x11), _frame(31, fill=0x11)
    new_first = _frame(1, fill=0x33)  # arrives before the first packet that contradicts
    new_30 = _frame(30, fill=0x22)  # same ID as old_a, other data
    padding = _frame(200, fill=0x00)  # all-zero padding fits any picture
    outcome = store.import_timed(
        [
            _at(0, old_a),
            _at(1, old_b),
            _at(100, new_first),  # a later pass: new picture
            _at(101, new_30),
            _at(102, padding),
            _at(300, old_a),  # the old picture again on another pass
        ]
    )
    assert outcome.packets == 4  # ID 30 is in both pictures; the padding packet is not counted
    assert outcome.new == 4
    assert outcome.image_sets == [1, 2]
    assert store.packets_of(1).keys() == {30, 31}
    assert store.packets_of(2).keys() == {1, 30, 200}
    assert store.image_set == 1  # the newest pass belongs to the old picture again
    assert store.packets_of(2)[30] == new_30


def test_import_puts_a_whole_pass_with_the_picture_it_agrees_with(
    conn: sqlite3.Connection,
) -> None:
    store = restore.ImagePacketStore(conn)
    outcome = store.import_timed(
        [
            _at(0, _frame(30, fill=0x11)),
            # One pass: the first packets are new IDs, the contradiction comes last
            _at(100, _frame(1, fill=0x33)),
            _at(101, _frame(2, fill=0x33)),
            _at(102, _frame(30, fill=0x22)),
        ]
    )
    assert outcome.image_sets == [1, 2]
    assert store.packets_of(1).keys() == {30}
    assert store.packets_of(2).keys() == {1, 2, 30}


def test_import_adds_a_repeated_picture_to_the_stored_one(conn: sqlite3.Connection) -> None:
    store = restore.ImagePacketStore(conn)
    store.add(_frame(30, fill=0x11))
    outcome = store.import_timed([_at(0, _frame(30, fill=0x11)), _at(1, _frame(31, fill=0x11))])
    assert outcome.image_sets == [1]
    assert outcome.new == 1
    assert store.ids() == [30, 31]


def test_panel_import_rebuilds_every_picture(
    qtbot: QtBot,
    conn: sqlite3.Connection,
    program: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ui.arica2_image_panel import Arica2ImagePanel

    built: list[int] = []

    def _restore(script: Path, text: str, result_dir: Path) -> restore.RestoreResult:
        built.append(int(result_dir.name.split("_")[-1]))
        picture = tmp_path / "picture.png"
        image = QImage(64, 48, QImage.Format.Format_RGB32)
        image.fill(QColor("#336699"))
        image.save(str(picture))
        return restore.RestoreResult(picture, "ok")

    monkeypatch.setattr(restore, "restore_image", _restore)
    monkeypatch.setattr(
        Arica2ImagePanel, "_result_dir", staticmethod(lambda n: tmp_path / f"image_{n}")
    )
    panel = Arica2ImagePanel(conn)
    qtbot.addWidget(panel)
    restore.install_program(conn, _FAKE_PROGRAM.encode())
    seen: list[int] = []
    panel.image_restored.connect(lambda _picture, number: seen.append(number))

    outcome = panel.import_frames([_at(0, _frame(30, fill=0x11)), _at(100, _frame(30, fill=0x22))])
    assert outcome.image_sets == [1, 2]
    qtbot.waitUntil(lambda: seen == [1, 2], timeout=10000)
    assert built == [1, 2]
    panel.shutdown()


def test_import_never_adds_to_an_older_picture(conn: sqlite3.Connection) -> None:
    store = restore.ImagePacketStore(conn)
    store.add(_frame(30, fill=0x22))  # picture 1 holds the new data (mixed up by an old import)
    store.select_image(2)  # "New image…"
    outcome = store.import_timed([_at(0, _frame(30, fill=0x11)), _at(100, _frame(30, fill=0x22))])
    assert outcome.image_sets == [2, 3]
    assert store.packets_of(1).keys() == {30}
    assert store.packets_of(2)[30] == _frame(30, fill=0x11)
    assert store.packets_of(3)[30] == _frame(30, fill=0x22)
    assert store.image_set == 3


def test_store_lists_and_deletes_pictures(conn: sqlite3.Connection) -> None:
    store = restore.ImagePacketStore(conn)
    store.add(_frame(30, fill=0x11))
    store.add(_frame(200, fill=0x00))  # padding: stored, but no picture data
    store.select_image(2)
    store.add(_frame(30, fill=0x22))
    pictures = store.pictures()
    assert [(p.image_set, p.packets, p.with_data) for p in pictures] == [(2, 1, 1), (1, 2, 1)]
    store.delete_image(2)
    assert store.image_sets() == [1]


def test_stored_images_dialog_lists_and_builds_arica2_pictures(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    from comms.sstv.packet_store import SsdvPacketStore
    from ui.ssdv_store_dialog import SsdvStoreDialog

    store = restore.ImagePacketStore(conn)
    store.add(_frame(30))
    store.select_image(2)
    store.add(_frame(31))
    dialog = SsdvStoreDialog(SsdvPacketStore(conn), lambda n: "ARICA-2", arica2_store=store)
    qtbot.addWidget(dialog)
    assert dialog._table.rowCount() == 2
    assert [dialog._table.item(r, 1).text() for r in range(2)] == ["ARICA-2 camera"] * 2
    dialog._table.sortItems(2, Qt.SortOrder.AscendingOrder)
    dialog._table.selectRow(1)
    with qtbot.waitSignal(dialog.arica2_build_requested) as blocker:
        dialog._on_build()
    assert blocker.args == [2]


def test_store_counts_only_packets_with_picture_data(conn: sqlite3.Connection) -> None:
    store = restore.ImagePacketStore(conn)
    store.add(_frame(30, fill=0x11))
    store.add(_frame(200, fill=0x00))
    assert store.ids() == [30, 200]
    assert store.data_ids() == [30]


def test_panel_shows_the_packet_count_of_an_opened_stored_picture(
    qtbot: QtBot,
    conn: sqlite3.Connection,
    program: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ui.arica2_image_panel import Arica2ImagePanel

    monkeypatch.setattr(restore, "restore_image", lambda *a: restore.RestoreResult(None, "ok"))
    panel = Arica2ImagePanel(conn)
    qtbot.addWidget(panel)
    restore.install_program(conn, _FAKE_PROGRAM.encode())
    panel.add_frame(_frame(30))
    panel.add_frame(_frame(31))
    panel.add_frame(_frame(200, fill=0x00))  # padding: not counted
    panel.start_new_image()
    assert "#2: Image packets 0/??" in panel._status.text()
    panel.build_picture(1)
    assert "#1: Image packets 2/??" in panel._status.text()
    assert "(stored)" in panel._status.text()
    panel.add_frame(_frame(5))  # a new packet: back to the picture being collected
    assert "#2: Image packets 1/??" in panel._status.text()
    panel.shutdown()


def test_collect_button_is_only_shown_for_arica2_pictures(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    from comms.sstv.packet_store import KIND_STANDARD, SsdvPacketStore
    from tests.test_ssdv_store import real_packet
    from ui.ssdv_store_dialog import SsdvStoreDialog

    ssdv = SsdvPacketStore(conn)
    ssdv.add(1, KIND_STANDARD, real_packet(image=9, pid=0))
    store = restore.ImagePacketStore(conn)
    store.add(_frame(30))
    dialog = SsdvStoreDialog(ssdv, lambda n: "sat", arica2_store=store)
    qtbot.addWidget(dialog)
    dialog.show()
    names = {dialog._table.item(r, 1).text(): r for r in range(2)}
    dialog._table.selectRow(names["Standard SSDV"])
    assert not dialog._collect_btn.isVisible()  # the satellite numbers these pictures itself
    dialog._table.selectRow(names["ARICA-2 camera"])
    assert dialog._collect_btn.isVisible()
    with qtbot.waitSignal(dialog.arica2_collect_requested) as blocker:
        dialog._collect_btn.click()
    assert blocker.args == [1]


def test_panel_collects_into_a_chosen_picture(qtbot: QtBot, conn: sqlite3.Connection) -> None:
    from ui.arica2_image_panel import Arica2ImagePanel

    panel = Arica2ImagePanel(conn)
    qtbot.addWidget(panel)
    panel.add_frame(_frame(30))
    panel.start_new_image()  # picture 2, empty
    panel.collect_into(1)
    panel.add_frame(_frame(31))
    assert panel.store.packets_of(1).keys() == {30, 31}
    assert "#1: Image packets 2/??" in panel._status.text()
    assert "(stored)" not in panel._status.text()
    assert "(collecting)" in panel._status.text()
    panel.shutdown()


def _marked(number: int, marker: bytes) -> bytes:
    return _frame(number)[:10] + marker + _frame(number)[12:]


def test_picture_total_comes_from_the_jpeg_start_and_end_markers() -> None:
    start, end = _marked(26, b"\xff\xd8"), _marked(153, b"\xff\xd9")
    assert restore.picture_total({26: start, 153: end, 60: _frame(60)}) == 128
    assert restore.picture_total({26: start, 60: _frame(60)}) is None  # no end yet
    assert restore.picture_total({153: end}) is None  # no start yet
    assert restore.picture_total({}) is None


def test_picture_total_counts_a_picture_that_wraps_past_the_last_id() -> None:
    start, end = _marked(285, b"\xff\xd8"), _marked(64, b"\xff\xd9")
    # IDs 285..325 and 1..64: 41 + 64 packets.
    assert restore.picture_total({285: start, 64: end, 300: _frame(300)}) == 105
    assert restore.picture_total({64: end, 300: _frame(300)}) is None  # no start yet
    assert restore.picture_total({285: start, 300: _frame(300)}) is None  # no end yet


def test_panel_and_list_show_the_size_once_start_and_end_are_held(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    from ui.arica2_image_panel import Arica2ImagePanel

    panel = Arica2ImagePanel(conn)
    qtbot.addWidget(panel)
    panel.add_frame(_marked(26, b"\xff\xd8"))
    assert "#1: Image packets 1/??" in panel._status.text()
    panel.add_frame(_marked(153, b"\xff\xd9"))
    assert "#1: Image packets 2/128" in panel._status.text()
    assert panel.store.pictures()[0].total == 128
    panel.shutdown()


def test_picture_total_finds_a_marker_split_between_two_packets() -> None:
    def ending(number: int, last: int) -> bytes:
        return _frame(number)[:-1] + bytes([last])

    def beginning(number: int, first: int) -> bytes:
        return _frame(number)[:3] + bytes([first]) + _frame(number)[4:]

    packets = {
        26: ending(26, 0xFF),  # FF D8 split: FF ends packet 26 ...
        27: beginning(27, 0xD8),  # ... and D8 begins packet 27
        152: ending(152, 0xFF),  # FF D9 split: FF ends packet 152 ...
        153: beginning(153, 0xD9),  # ... and D9 begins packet 153
    }
    assert restore.picture_total(packets) == 128
    del packets[153]  # the second half of the end marker is not held
    assert restore.picture_total(packets) is None
    # FF at the end of a packet with a gap in the numbering is not a split marker
    assert restore.picture_total({26: ending(26, 0xFF), 28: beginning(28, 0xD8)}) is None


def test_picking_a_thumbnail_makes_the_status_line_describe_that_picture(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    from ui.arica2_image_panel import Arica2ImagePanel

    panel = Arica2ImagePanel(conn)
    qtbot.addWidget(panel)
    panel.add_frame(_marked(26, b"\xff\xd8"))
    panel.add_frame(_marked(153, b"\xff\xd9"))
    panel.start_new_image()
    panel.add_frame(_frame(5))
    panel.show_picture(1)
    assert "#1: Image packets 2/128" in panel._status.text()
    panel.show_picture(2)
    assert "#2: Image packets 1/??" in panel._status.text()
    assert "(stored)" not in panel._status.text()
    assert "(collecting)" in panel._status.text()
    panel.shutdown()


def test_new_image_uses_a_number_past_every_stored_picture(conn: sqlite3.Connection) -> None:
    store = restore.ImagePacketStore(conn)
    store.add(_frame(30))
    store.start_new_image()
    store.add(_frame(31))
    store.start_new_image()
    store.add(_frame(32))
    store.select_image(1)  # an older picture chosen as the collecting target
    assert store.start_new_image() == 4  # not 2, which holds another picture
    assert store.image_set == 4
    assert store.start_new_image() == 4  # an empty picture is not skipped


def test_status_line_names_another_image_picked_in_the_history(
    qtbot: QtBot, conn: sqlite3.Connection
) -> None:
    from ui.arica2_image_panel import Arica2ImagePanel

    panel = Arica2ImagePanel(conn)
    qtbot.addWidget(panel)
    panel.add_frame(_frame(30))
    panel.show_other("HADES-SA (68446) 12:00 UTC")
    assert panel._status.text() == "Image: HADES-SA (68446) 12:00 UTC"
    panel.add_frame(_frame(31))  # new ARICA-2 packets bring the ARICA-2 line back
    assert "ARICA-2 image #1" in panel._status.text()
    panel.shutdown()
