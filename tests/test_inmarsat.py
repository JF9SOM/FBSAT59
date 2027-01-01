"""Tests for the Inmarsat ACARS tab and its decoder wrapper (no radio needed)."""

from __future__ import annotations

import json
from pathlib import Path

from pytestqt.qtbot import QtBot

from comms.inmarsat.acars import parse_sniffer_json_line
from comms.inmarsat.receiver import (
    build_command,
    child_environment,
    hackrf_gains,
    parse_status,
    soapy_device_string,
)
from comms.inmarsat.tools import find_sniffer
from sdr.device import SdrDeviceInfo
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
    info = SdrDeviceInfo(
        driver="remote",
        label="remote",
        serial="",
        hardware="",
        args={"driver": "remote", "remote": "tcp://10.0.0.1:1", "remote:driver": "hackrf"},
    )
    cmd = build_command(Path("sniffer"), info, gain_db=76, bias_tee=True)
    assert "soapy:driver=remote,remote=tcp://10.0.0.1:1,remote:driver=hackrf" in cmd
    assert "--skip-c-channel" in cmd
    assert "--soapy-setting=bias_tx:true" in cmd
    assert "--web" not in " ".join(cmd)  # the decoder's web page listens on the LAN
    assert "--soapy-setting=bias_tx:true" not in build_command(
        Path("sniffer"), info, gain_db=76, bias_tee=False
    )
    assert soapy_device_string({}) == "soapy:driver=hackrf"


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


def test_missing_radio_message_without_reopening(qtbot: QtBot, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    calls: list[object] = []
    monkeypatch.setattr("ui.inmarsat_tab.switch_bias_off", calls.append)

    class Failed:
        last_line = "inmarsat-sniffer: Unable to open SoapySDR device with args 'x'"

        def stop(self) -> None:
            pass

    tab = InmarsatTab()
    qtbot.addWidget(tab)
    tab._receiver = Failed()  # type: ignore[assignment]
    tab._bias_on = True
    tab._on_decoder_exited()
    assert tab._lbl_status.text() == "Could not connect to the HackRF. Check the connection."
    assert not calls
