"""LoRa satellites the Telemetry tab decodes, and the Polytech status beacon layout.

The layout is not published. It was read from a public TinyGS packet page, which shows the
raw bytes next to the values TinyGS parsed (2026-12-07 packet), and applied to our own
2026-12-08 recording. Packets of another type share the same header; they are told apart by
the second time stamp and shown as bytes only. CSTP-1.2 sends the same beacon (2026-12-08).
Kosar 1.5 frames start with "TINYGS" and their layout is unknown: they are
shown as bytes (and in the ASCII View).
"""

from __future__ import annotations

import datetime
import struct

from comms.telemetry.decoder import TelemetryField, TelemetryFrame
from comms.telemetry.lora_phy import LoraParams
from data import norad_alias
from i18n import _

POLYTECH_UNIVERSE_3 = 57191
CSTP_1_2 = 57186
KOSAR_1_5 = 67264
# Satellites whose status beacon has the layout below (both verified on real receptions).
STATUS_BEACON_NORADS = frozenset({POLYTECH_UNIVERSE_3, CSTP_1_2})

# Universe-4 and -5 are listed from the database only; the others have been received.
LORA_SATELLITES: dict[int, LoraParams] = {
    POLYTECH_UNIVERSE_3: LoraParams(62500, 8),
    61747: LoraParams(62500, 8),  # Polytech Universe-4
    61745: LoraParams(62500, 8),  # Polytech Universe-5
    CSTP_1_2: LoraParams(62500, 8),
    KOSAR_1_5: LoraParams(125000, 8),
}

# The packets carry no readable callsign, so it is a registered value; only the ones
# found in public lists are filled in.
_CALLSIGNS = {POLYTECH_UNIVERSE_3: "RS46S"}

_HEADER = bytes.fromhex("00027ec03e")
_LENGTH = 68
_STATUS_ID = "STATUS"


def is_lora_transmitter(xpdr: dict[str, object]) -> bool:
    """A LoRa transmitter of a satellite this mode lists."""
    norad = xpdr.get("norad_cat_id")
    return (
        isinstance(norad, int)
        and norad_alias.original_norad(norad) in LORA_SATELLITES
        and str(xpdr.get("mode") or "").upper() == "LORA"
    )


def callsign(norad: int) -> str:
    """The satellite's registered callsign, or a dash if none is known."""
    return _CALLSIGNS.get(norad_alias.original_norad(norad), "—")


def _labels() -> list[tuple[str, str]]:
    """(name, label) of every field of the status beacon, in display order."""
    return [
        ("packet_no", _("Packet number")),
        ("resets", _("Reset count")),
        ("uptime", _("Uptime")),
        ("sat_time", _("Satellite clock (UTC)")),
        ("v_bus", _("Bus voltage")),
        ("i_bus", _("Bus current")),
        ("bat_charge", _("Battery charge")),
        ("bat1_v", _("Battery 1 voltage")),
        ("bat1_i", _("Battery 1 current")),
        ("bat1_cap", _("Battery 1 capacity")),
        ("bat2_v", _("Battery 2 voltage")),
        ("bat2_i", _("Battery 2 current")),
        ("bat2_cap", _("Battery 2 capacity")),
        ("psu_temp", _("Power board temperature")),
        ("bat_temp_min", _("Battery temperature (min)")),
        ("bat_temp_max", _("Battery temperature (max)")),
        ("solar1_v", _("Solar panel 1 voltage")),
        ("solar1_i", _("Solar panel 1 current")),
        ("solar2_v", _("Solar panel 2 voltage")),
        ("solar2_i", _("Solar panel 2 current")),
        ("solar3_v", _("Solar panel 3 voltage")),
        ("solar3_i", _("Solar panel 3 current")),
        ("sat_rssi", _("RSSI heard by the satellite")),
        ("sat_rx_uptime", _("Uptime at that reception")),
    ]


def type_tabs() -> dict[str, dict[str, object]]:
    """The "Decoded Fields" sub-tab skeleton."""
    return {
        _STATUS_ID: {
            "label": _("Status beacon"),
            "fields": [{"name": name, "label": label} for name, label in _labels()],
        }
    }


def _is_status_beacon(payload: bytes) -> bool:
    if len(payload) != _LENGTH or not payload.startswith(_HEADER):
        return False
    # The status beacon carries two satellite times a few seconds apart; the other packet
    # type has a counter in the second place.
    first = int.from_bytes(payload[6:10], "little")
    second = int.from_bytes(payload[24:28], "little")
    return abs(second - first) < 86400


def telemetry_frame(payload: bytes, norad: int, satellite_name: str = "") -> TelemetryFrame | None:
    """Decoded fields of a status beacon, or None for anything else."""
    bundled = norad_alias.original_norad(norad)
    if bundled not in STATUS_BEACON_NORADS:
        return None
    if not _is_status_beacon(payload):
        return None

    def read(fmt: str, offset: int) -> int:
        return int(struct.unpack_from("<" + fmt, payload, offset)[0])

    clock = datetime.datetime.fromtimestamp(read("I", 24), datetime.UTC)
    values: dict[str, str | tuple[float, str]] = {
        "packet_no": (read("H", 10), ""),
        "resets": (read("B", 12), ""),
        "uptime": (read("I", 20), "s"),
        "sat_time": clock.strftime("%Y-%m-%d %H:%M:%S"),
        "v_bus": (read("B", 31) * 50, "mV"),
        "i_bus": (read("H", 32), "mA"),
        "bat_charge": (read("B", 34), "%"),
        "bat1_v": (read("B", 50) * 50, "mV"),
        "bat1_i": (read("h", 51), "mA"),
        "bat1_cap": (read("H", 53), "mAh"),
        "bat2_v": (read("B", 56) * 50, "mV"),
        "bat2_i": (read("h", 57), "mA"),
        "bat2_cap": (read("H", 59), "mAh"),
        "psu_temp": (read("b", 30), "°C"),
        "bat_temp_min": (read("b", 35), "°C"),
        "bat_temp_max": (read("b", 36), "°C"),
        "solar1_v": f"{read('B', 61) / 10:.1f} V",
        "solar1_i": (read("B", 62) * 5, "mA"),
        "solar2_v": f"{read('B', 63) / 10:.1f} V",
        "solar2_i": (read("B", 64) * 5, "mA"),
        "solar3_v": f"{read('B', 65) / 10:.1f} V",
        "solar3_i": (read("B", 66) * 5, "mA"),
        "sat_rssi": (read("h", 17), "dBm"),
        "sat_rx_uptime": (int.from_bytes(payload[14:17], "little"), "s"),
    }
    fields = []
    for name, label in _labels():
        value = values[name]
        if isinstance(value, str):
            fields.append(TelemetryField(name, label, 0, 0.0, value, is_string=True))
        else:
            number, unit = value
            fields.append(TelemetryField(name, label, number, float(number), unit, is_integer=True))
    return TelemetryFrame(
        norad=norad,
        callsign=callsign(norad),
        satellite_name=satellite_name,
        raw_hex=payload.hex(),
        fields=fields,
        telemetry_id=_STATUS_ID,
        telemetry_label=_("Status beacon"),
    )
