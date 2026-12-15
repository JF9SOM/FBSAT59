"""Tests for comms.telemetry.baud_detect."""

import pytest

from comms.telemetry.baud_detect import (
    bauds_from_transmitters,
    detect_baud_from_satyaml,
    detect_baud_from_text,
    detect_baud_from_transmitter,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("9k6 FSK AX25", "9600"),
        ("FSK9K6 TLM", "9600"),
        ("Mode V - R2 Backup APRS 1K2", "1200"),
        ("FSK  9600 AX.25", "9600"),
        ("4k8 GMSK", "4800"),
        ("Mode 4800bps FSK CW", "4800"),
        ("AFSK1k2", "1200"),
        ("19200 FSK", None),
        ("CW beacon", None),
        (None, None),
    ],
)
def test_detect_baud_from_text(text: str | None, expected: str | None) -> None:
    assert detect_baud_from_text(text) == expected


def test_transmitter_prefers_description_then_baud_column() -> None:
    assert detect_baud_from_transmitter({"description": "9k6 FSK", "baud": 1200}) == "9600"
    assert detect_baud_from_transmitter({"description": "TLM", "baud": 4800}) == "4800"
    assert detect_baud_from_transmitter({"description": "TLM", "baud": 2400}) is None
    assert detect_baud_from_transmitter(None) is None


def test_satyaml_names_then_baudrates() -> None:
    assert detect_baud_from_satyaml(["1k2 AFSK AX.25"], [9600]) == "1200"
    assert detect_baud_from_satyaml(["FSK AX.25"], [9600]) == "9600"
    assert detect_baud_from_satyaml(["BPSK"], [2400]) is None


def test_satyaml_picks_fastest_of_several_rates() -> None:
    names = ["1k2 FSK USP downlink", "2k4 FSK USP downlink", "4k8 FSK downlink", "9k6 FSK downlink"]
    assert detect_baud_from_satyaml(names, [1200, 2400, 4800, 9600]) == "9600"
    assert detect_baud_from_satyaml(["FSK"], [1200, 4800]) == "4800"


def test_bauds_from_transmitters_ignores_transmitters_without_a_baud_marker() -> None:
    xpdrs = [
        {"description": "Mode U - AFSK1k2 TLM", "baud": 1200},
        {"description": "Mode U - CW", "baud": 24},
        {"description": "C-Band(High Speed Data)", "baud": None},
    ]
    assert bauds_from_transmitters(xpdrs) == {"1200"}


def test_bauds_from_transmitters_is_empty_when_nothing_is_known() -> None:
    assert bauds_from_transmitters([{"description": "Mode U - CW", "baud": None}]) == set()
    assert bauds_from_transmitters([]) == set()


def test_bauds_from_transmitters_keeps_every_rate_of_a_multi_rate_satellite() -> None:
    xpdrs = [{"description": "GMSK 4k8 TLM", "baud": 4800}, {"description": "x", "baud": 9600}]
    assert bauds_from_transmitters(xpdrs) == {"4800", "9600"}
