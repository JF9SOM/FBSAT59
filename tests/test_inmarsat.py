"""Tests for the Inmarsat ACARS tab and its decoder wrapper (no radio needed)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from pytestqt.qtbot import QtBot

from comms.inmarsat.acars import parse_sniffer_json_line
from comms.inmarsat.receiver import (
    CENTER_HZ,
    InmarsatReceiver,
    build_command,
    child_environment,
    hackrf_gains,
    parse_status,
)
from comms.inmarsat.tools import find_sniffer
from core.geostationary import INMARSAT_SATELLITES
from ui.inmarsat_tab import InmarsatTab


def _line(**acars: str) -> str:
    return json.dumps(
        {
            "t": {"sec": 1700000000, "usec": 0},
            "isu": {"src": {"type": "Ground Earth Station"}, "acars": acars},
        }
    )


def test_parse_acars_line() -> None:
    msg = parse_sniffer_json_line(_line(reg=".JA123A", label="H1", msg_text="TEST"))
    assert msg is not None
    assert msg.registration == "JA123A"
    assert msg.direction == "downlink"
    assert msg.timestamp == "2023-11-14T22:13:20+00:00"
    assert msg.text == "TEST"


def test_parse_ignores_non_acars() -> None:
    assert parse_sniffer_json_line("not json") is None
    assert parse_sniffer_json_line('{"isu": {"src": {}}}') is None
    assert parse_sniffer_json_line('{"app": {}}') is None


def test_status_line() -> None:
    assert parse_status("[Aero: 48.4K bursts 13 msgs CRC:13 | drop:2]   ") == (13, 2)
    assert parse_status("SoapySDR: sample rate") is None


def test_command_line() -> None:
    cmd = build_command(Path("sniffer"), satellite="F1")
    assert cmd[1:3] == ["-f", "-"]
    assert "--format=ci8" in cmd and "--skip-c-channel" in cmd
    assert cmd[cmd.index("-c") + 1] == str(CENTER_HZ["F1"])
    assert "--web" not in " ".join(cmd)  # the decoder's web page listens on the LAN
    assert "--iq-zmq" not in " ".join(cmd)  # neither does its I/Q publisher
    assert set(CENTER_HZ) == {s.designator for s in INMARSAT_SATELLITES}


def test_gain_split() -> None:
    assert hackrf_gains(76) == (40, 36)
    assert hackrf_gains(0) == (0, 0)
    assert hackrf_gains(200) == (40, 62)


def test_child_environment(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("SOAPY_SDR_PLUGIN_PATH", "/x")
    assert "SOAPY_SDR_PLUGIN_PATH" not in child_environment()


def test_find_sniffer_override(monkeypatch, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    exe = tmp_path / "inmarsat-sniffer"
    monkeypatch.setenv("FBSAT59_INMARSAT_SNIFFER", str(exe))
    assert find_sniffer() is None
    exe.write_text("")
    assert find_sniffer() == exe


def test_tab_lists_messages(qtbot: QtBot) -> None:
    tab = InmarsatTab()
    qtbot.addWidget(tab)
    msg = parse_sniffer_json_line(_line(reg="JA123A", label="H1", msg_text="A\r\nB"))
    assert msg is not None
    tab._add_message(msg)
    assert tab._table.rowCount() == 1
    item = tab._table.item(0, 5)
    assert item is not None and item.text() == "A  B"


def test_hide_acknowledgements(qtbot: QtBot) -> None:
    tab = InmarsatTab()
    qtbot.addWidget(tab)
    table = tab._table
    table.add_message("t", "downlink", "JA1", "", "_d", "")
    table.add_message("t", "downlink", "JA1", "", "H1", "TEXT")
    table.chk_hide_acks.setChecked(True)
    assert table.isRowHidden(0) and not table.isRowHidden(1)
    table.add_message("t", "downlink", "JA1", "", "_d", "")
    assert table.isRowHidden(2)
    table.chk_hide_acks.setChecked(False)
    assert not table.isRowHidden(0) and not table.isRowHidden(2)


def test_decoder_takes_iq_on_stdin(qtbot: QtBot) -> None:
    script = "import sys; sys.exit(0 if sys.stdin.buffer.read() == bytes(8) else 1)"
    receiver = InmarsatReceiver([sys.executable, "-c", script], lambda _m: None, lambda: None)
    assert receiver.write_iq(b"") is False  # not started
    receiver.start()
    proc = receiver._proc
    assert proc is not None and proc.stdin is not None
    assert receiver.write_iq(bytes(8))
    proc.stdin.close()
    assert proc.wait(timeout=10) == 0
    receiver.stop()
