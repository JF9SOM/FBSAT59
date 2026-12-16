"""LoRa satellites the Telemetry tab decodes, and the Polytech status beacon layout.

The layout is not published. It was read from a public TinyGS packet page, which shows the
raw bytes next to the values TinyGS parsed (2026-12-07 packet), and applied to our own
2026-12-08 recording. Packets of another type share the same header; they are told apart by
the second time stamp and shown as bytes only. CSTP-1.2 sends the same beacon (2026-12-08).
Kosar 1.5 frames start with "TINYGS" and their layout is unknown: they are
shown as bytes (and in the ASCII View).

Polytech Universe-4 (61747) sends a beacon of the same size and header as Universe-3 but with
the values in other places (no second time stamp, one battery). It was read from three public
TinyGS packet pages of 2026-12-16, which show the bytes next to the parsed values. It is sent
on 437.785 MHz, not on the 435.250 MHz listed in SatNOGS.

NORBI (NORBY, Novosibirsk State University) sends 143-byte frames once a minute in LoRa
250 kHz / SF10 / 4/5 with the low data rate optimisation on the payload (the optimisation
was found by matching a recording with the public frames of DK3WN, 2026-12-09). The layout
is the Kaitai definition published by the operator (norby-specs, also proposed to SatNOGS
as norbi.ksy). Its units table is not available, so only temperatures and the RSSI / SNR
carry a unit; the other values are shown as raw numbers.

Mule 4T (67286) is the same bus: a 2026-12-09 recording gave two packets with the same header,
marker and "BRK MW VER" text, on the same radio settings. Its frames use the NORBI layout.
Norby-2 (57179) is the same bus too: a 2026-12-11 recording gave two such frames.

HUCSat (69794, Harvard Undergraduate CubeSat) sends 252-byte packets every 16 s in LoRa
125 kHz / SF8 / 4/5 (three decoded from a 2026-12-11 recording). No layout is published, so
they are shown as bytes (and in the ASCII View) only.

PROVES - Electra (69795) has the same radio settings (TinyGS newsletter, 2026-07) and sends
the same kind of packet (252 bytes every 16 s, the same first bytes as HUCSat). Its LoRa CRC
field does not follow the payload, so a frame is accepted by the CRC-16 at the end of the
payload instead (see lora_phy.LoraParams.inner_crc).

Kosar 1.5: the operator has not published the layout. It was worked out from 71 logged
packets of the 2026-12-08/09 receptions (2026-12-09). After "TINYGS" and 0xF2 a packet is
a series of 10-byte records (a packet never splits one). A float record is
06 06 60, a 16-bit channel number (0x43xx), a sub-index and a little-endian float32.
Quaternions (channels 0x4312 and 0x4313, norm exactly 1) and latitude / longitude / altitude
(0x4333, moving along the orbit) are certain; position and velocity (0x4328, 0x4329) are
plausible by size but never changed in the recordings. Records 01 03 NN carry three 16-bit
numbers; for NN 1-3, 5 and 6 they are about 3950-4040, taken to be battery voltages in mV.
Every other channel is shown under its number. A packet holds only some of the records,
so a frame carries only some of the fields.
"""

from __future__ import annotations

import datetime
import struct

from comms.telemetry.decoder import TelemetryField, TelemetryFrame
from comms.telemetry.lora_phy import LoraParams
from data import norad_alias
from i18n import _

POLYTECH_UNIVERSE_3 = 57191
POLYTECH_UNIVERSE_4 = 61747
CSTP_1_2 = 57186
KOSAR_1_5 = 67264
NORBI = 46494
NORBY_2 = 57179
HUCSAT = 69794
PROVES_ELECTRA = 69795  # was 98290 before SatNOGS used the official number
# Mule 4T (NORAD 67286, renumbered from 98425: the bundled data is keyed by the original
# number, see data.norad_alias). The same NORBY bus: same radio settings and frame layout.
MULE_4T = 98425
_NORBY_BUS = frozenset({NORBI, NORBY_2, MULE_4T})
KOSAR_MAGIC = b"TINYGS\xf2"
# Satellites whose status beacon has the layout below (both verified on real receptions).
STATUS_BEACON_NORADS = frozenset({POLYTECH_UNIVERSE_3, CSTP_1_2})

# HUCSat and PROVES - Electra: 125 kHz / SF8 and a CRC-16 of their own at the end of the payload
# (see LoraParams.inner_crc), which is what lets a weak Electra packet be repaired.
_INNER_CRC_PARAMS = LoraParams(125000, 8, inner_crc=True, prefix=bytes(4))

# Universe-5 is listed from the database only.
LORA_SATELLITES: dict[int, LoraParams] = {
    POLYTECH_UNIVERSE_3: LoraParams(62500, 8),
    POLYTECH_UNIVERSE_4: LoraParams(62500, 8),
    61745: LoraParams(62500, 8),  # Polytech Universe-5
    CSTP_1_2: LoraParams(62500, 8),
    KOSAR_1_5: LoraParams(125000, 8),
    NORBI: LoraParams(250000, 10, ldro=True),
    MULE_4T: LoraParams(250000, 10, ldro=True),
    NORBY_2: LoraParams(250000, 10, ldro=True),
    HUCSAT: _INNER_CRC_PARAMS,
    PROVES_ELECTRA: _INNER_CRC_PARAMS,
}
# Satellites the tab can show decoded fields for.
DECODED_NORADS = STATUS_BEACON_NORADS | _NORBY_BUS | {KOSAR_1_5, POLYTECH_UNIVERSE_4}

# The packets carry no readable callsign, so it is a registered value; only the ones
# found in public lists are filled in.
_CALLSIGNS = {POLYTECH_UNIVERSE_3: "RS46S", POLYTECH_UNIVERSE_4: "RS71S"}

_HEADER = bytes.fromhex("00027ec03e")
_LENGTH = 68
_STATUS_ID = "STATUS"
_PU4_ID = "PU4_STATUS"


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


def type_tabs(norad: int | None = None) -> dict[str, dict[str, object]]:
    """The "Decoded Fields" sub-tab skeleton (of NORBI, or else of the status beacon)."""
    if norad is not None and norad_alias.original_norad(norad) == KOSAR_1_5:
        return {
            _KOSAR_ID: {
                "label": _("Kosar 1.5 telemetry"),
                "fields": [{"name": name, "label": label} for name, label, _unit in _kosar_spec()],
            }
        }
    if norad is not None and norad_alias.original_norad(norad) in _NORBY_BUS:
        return {
            _NORBI_ID: {
                "label": _norby_label(norad),
                "fields": [{"name": name, "label": label} for name, label, *_rest in _norbi_spec()],
            }
        }
    if norad is not None and norad_alias.original_norad(norad) == POLYTECH_UNIVERSE_4:
        return {
            _PU4_ID: {
                "label": _("Status beacon"),
                "fields": [{"name": name, "label": label} for name, label in _pu4_labels()],
            }
        }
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


def _pu4_labels() -> list[tuple[str, str]]:
    """(name, label) of every field of the Universe-4 beacon, in display order."""
    return [
        ("packet_no", _("Packet number")),
        ("resets", _("Reset count")),
        ("uptime", _("Uptime")),
        ("sat_time", _("Satellite clock (UTC)")),
        ("v_bus", _("Bus voltage")),
        ("i_bus", _("Bus current")),
        ("bat_charge", _("Battery charge")),
        ("bat_v", _("Battery voltage")),
        ("bat_i", _("Battery current")),
        ("cell_v", _("Cell voltage")),
        ("psu_temp", _("Power board temperature")),
        ("bat_temp_min", _("Battery temperature (min)")),
        ("bat_temp_max", _("Battery temperature (max)")),
        ("solar1_i", _("Solar panel 1 current")),
        ("solar2_i", _("Solar panel 2 current")),
        ("solar3_i", _("Solar panel 3 current")),
        ("sat_rssi", _("RSSI heard by the satellite")),
        ("sat_rx_uptime", _("Uptime at that reception")),
    ]


def _pu4_frame(payload: bytes, norad: int, satellite_name: str) -> TelemetryFrame | None:
    """The Universe-4 status beacon, or None for any other packet."""
    if len(payload) != _LENGTH or not payload.startswith(_HEADER):
        return None
    # Offset 24 is the uptime here; a satellite clock there is another layout (Universe-3).
    if int.from_bytes(payload[24:28], "little") >= 1 << 30:
        return None

    def read(fmt: str, offset: int) -> int:
        return int(struct.unpack_from("<" + fmt, payload, offset)[0])

    clock = datetime.datetime.fromtimestamp(read("I", 6), datetime.UTC)
    values: dict[str, str | tuple[float, str]] = {
        "packet_no": (read("H", 10), ""),
        "resets": (read("B", 12), ""),
        "uptime": (read("I", 24), "s"),
        "sat_time": clock.strftime("%Y-%m-%d %H:%M:%S"),
        "v_bus": (read("H", 28), "mV"),
        "i_bus": (read("H", 30), "mA"),
        "bat_charge": (read("B", 67), "%"),
        "bat_v": (read("H", 61), "mV"),
        "bat_i": (read("h", 63), "mA"),
        "cell_v": (read("H", 65), "mV"),
        "psu_temp": (read("b", 43), "°C"),
        "bat_temp_min": (read("b", 44), "°C"),
        "bat_temp_max": (read("b", 45), "°C"),
        "solar1_i": (read("H", 36), "mA"),
        "solar2_i": (read("H", 38), "mA"),
        "solar3_i": (read("H", 40), "mA"),
        "sat_rssi": (read("h", 17), "dBm"),
        "sat_rx_uptime": (int.from_bytes(payload[14:17], "little"), "s"),
    }
    return _status_frame(payload, norad, satellite_name, values, _pu4_labels(), _PU4_ID)


def _status_frame(
    payload: bytes,
    norad: int,
    satellite_name: str,
    values: dict[str, str | tuple[float, str]],
    labels: list[tuple[str, str]],
    telemetry_id: str,
) -> TelemetryFrame:
    """A TelemetryFrame of a status beacon from the values of its labelled fields."""
    fields = []
    for name, label in labels:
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
        telemetry_id=telemetry_id,
        telemetry_label=_("Status beacon"),
    )


_NORBI_ID = "NORBI"
_NORBI_LENGTH = 143
_NORBI_HEADER = 15  # length, two addresses, transaction number, reserved, message type
_NORBI_MARK = bytes.fromhex("f10f")


def _norby_label(norad: int) -> str:
    """The sub-tab title: the satellite's own name, as the layout is shared by the NORBY bus."""
    if norad_alias.original_norad(norad) == MULE_4T:
        return _("Mule 4T telemetry")
    if norad_alias.original_norad(norad) == NORBY_2:
        return _("Norby-2 telemetry")
    return _("NORBI telemetry")


def _norbi_spec() -> list[tuple[str, str, str, int, str]]:
    """(name, label, kind, size, unit) of the NORBI frame after its header, in order.

    kind: "u" / "s" little-endian integer, "text" (windows-1251) or "hex" (a state word).
    """
    return [
        ("frame_id", _("Frame identifier"), "u", 2, ""),
        ("frame_no", _("Frame number"), "u", 2, ""),
        ("frame_time", _("Frame generation time (raw)"), "u", 4, ""),
        ("brk_title", _("Radio module title"), "text", 24, ""),
        ("brk_no", _("Active radio module"), "u", 1, ""),
        ("brk_restarts", _("Radio restarts"), "u", 4, ""),
        ("brk_mode", _("Radio mode"), "u", 1, ""),
        ("brk_power", _("Radio transmit power"), "s", 1, ""),
        ("brk_temp", _("Radio temperature"), "s", 1, "°C"),
        ("brk_state", _("Radio module state"), "hex", 2, ""),
        ("brk_amp", _("Amplifier voltage offset"), "u", 2, ""),
        ("brk_rssi", _("Last received packet RSSI"), "s", 1, "dBm"),
        ("brk_snr", _("Last received packet SNR"), "s", 1, "dB"),
        ("brk_archive", _("Archive record pointer"), "u", 2, ""),
        ("brk_snr_inactive", _("Last packet SNR (inactive radio)"), "s", 1, "dB"),
        ("ms_state", _("Mission module state"), "hex", 2, ""),
        ("ms_payload_state", _("Payload state"), "hex", 2, ""),
        ("ms_temp", _("Mission module temperature"), "s", 1, "°C"),
        ("ms_payload_power", _("Payload power state"), "u", 1, ""),
        ("sop_altitude", _("GLONASS altitude (raw)"), "s", 4, ""),
        ("sop_latitude", _("GLONASS latitude (raw)"), "s", 4, ""),
        ("sop_longitude", _("GLONASS longitude (raw)"), "s", 4, ""),
        ("sop_time", _("GLONASS date and time (raw)"), "u", 4, ""),
        ("sop_magnetic", _("Magnetic induction module"), "u", 2, ""),
        ("sop_gyro", _("Angular velocity vector"), "hex", 6, ""),
        ("sop_angle1", _("Angle (priority 1)"), "u", 2, ""),
        ("sop_angle2", _("Angle (priority 2)"), "u", 2, ""),
        ("sop_temp1", _("Median temperature 1"), "s", 1, "°C"),
        ("sop_temp6", _("Median temperature 6"), "s", 1, "°C"),
        ("sop_board_temp", _("Orientation board temperature"), "s", 1, "°C"),
        ("sop_state", _("Orientation state"), "hex", 2, ""),
        ("sop_state_dsg", _("Orientation DSG state"), "hex", 6, ""),
        ("sop_orientation", _("Orientation number"), "u", 1, ""),
        ("ses_panel_pos", _("Solar panel X+ temperature"), "s", 1, "°C"),
        ("ses_panel_neg", _("Solar panel X- temperature"), "s", 1, "°C"),
        ("ses_panels_state", _("Solar panels state"), "hex", 5, ""),
        ("ses_charge", _("Battery charge level"), "u", 2, ""),
        ("ses_battery_state", _("Battery state"), "hex", 3, ""),
        ("ses_keys_state", _("Charging keys state"), "hex", 2, ""),
        ("ses_line_state", _("Power line state"), "u", 1, ""),
        ("ses_charging_power", _("Total charging power"), "s", 2, ""),
        ("ses_generated_power", _("Total generated power"), "u", 2, ""),
        ("ses_load_power", _("Total power load"), "u", 2, ""),
        ("ses_pmm_temp", _("Power module PMM temperature"), "s", 1, "°C"),
        ("ses_pam_temp", _("Power module PAM temperature"), "s", 1, "°C"),
        ("ses_pdm_temp", _("Power module PDM temperature"), "s", 1, "°C"),
        ("ses_state", _("Power system module state"), "hex", 5, ""),
        ("crc16", _("Frame CRC"), "hex", 2, ""),
    ]


def _norbi_frame(payload: bytes, norad: int, satellite_name: str) -> TelemetryFrame | None:
    """Decoded fields of a NORBI frame, or None if it is not one."""
    if len(payload) != _NORBI_LENGTH or payload[0] != _NORBI_LENGTH - 1:
        return None
    if payload[_NORBI_HEADER : _NORBI_HEADER + 2] != _NORBI_MARK:
        return None
    fields = []
    offset = _NORBI_HEADER + len(_NORBI_MARK)
    for name, label, kind, size, unit in _norbi_spec():
        raw = payload[offset : offset + size]
        offset += size
        if kind == "text":
            text = raw.split(b"\0", 1)[0].decode("cp1251", "replace")
            fields.append(TelemetryField(name, label, 0, 0.0, text, is_string=True))
        elif kind == "hex":
            fields.append(TelemetryField(name, label, 0, 0.0, raw.hex(), is_string=True))
        else:
            number = int.from_bytes(raw, "little", signed=kind == "s")
            fields.append(TelemetryField(name, label, number, float(number), unit, is_integer=True))
    return TelemetryFrame(
        norad=norad,
        callsign=callsign(norad),
        satellite_name=satellite_name,
        raw_hex=payload.hex(),
        fields=fields,
        telemetry_id=_NORBI_ID,
        telemetry_label=_norby_label(norad),
    )


_KOSAR_ID = "KOSAR"
_KOSAR_RECORD = 10
_KOSAR_FLOAT_MARK = bytes.fromhex("060660")
_KOSAR_VOLTAGE_BLOCKS = frozenset({1, 2, 3, 5, 6})
_KOSAR_BLOCKS = range(1, 10)


def _kosar_known() -> dict[int, tuple[int, str, str, str]]:
    """channel -> (number of values, name stem, label, unit); translated when asked."""
    return {
        0x4311: (1, "time", _("Time (raw)"), "s"),
        0x4321: (1, "mode", _("Mode (raw)"), ""),
        0x4333: (3, "geo", "", ""),
        0x4328: (3, "pos", _("Position"), "m"),
        0x4329: (3, "vel", _("Velocity"), "m/s"),
        0x4312: (4, "quat_a", _("Quaternion A"), ""),
        0x4313: (4, "quat_b", _("Quaternion B"), ""),
        0x4315: (3, "att_vec", _("Attitude vector"), ""),
    }


_KOSAR_OTHER = {
    0x432E: 4,
    0x4330: 2,
    0x4331: 1,
    0x4351: 3,
    0x43D9: 5,
    0x43DA: 5,
    0x43DB: 5,
    0x43DC: 5,
    0x43DD: 5,
    0x43DE: 3,
}
_KOSAR_AXES = "xyz"


def _kosar_geo() -> tuple[tuple[str, str, str], ...]:
    return (
        ("latitude", _("Latitude"), "°"),
        ("longitude", _("Longitude"), "°"),
        ("altitude", _("Altitude"), "m"),
    )


def _kosar_float_field(channel: int, sub: int) -> tuple[str, str, str] | None:
    """(name, label, unit) of float value *sub* (1..) of *channel*, or None if out of range."""
    known = _kosar_known()
    if channel in known:
        count, stem, label, unit = known[channel]
        if not 1 <= sub <= count:
            return None
        if channel == 0x4333:
            return _kosar_geo()[sub - 1]
        if count == 1:
            return stem, label, unit
        suffix = _KOSAR_AXES[sub - 1] if count == 3 else str(sub)
        text = suffix.upper() if count == 3 else suffix
        return f"{stem}_{suffix}", f"{label} {text}", unit
    count = _KOSAR_OTHER.get(channel, 0)
    if not 1 <= sub <= count:
        return None
    return (
        f"ch_{channel:04x}_{sub}",
        _("Channel {channel} value {n}").format(channel=f"0x{channel:04X}", n=sub),
        "",
    )


def _kosar_block_field(block: int, index: int) -> tuple[str, str, str] | None:
    """(name, label, unit) of 16-bit value *index* (1..3) of block *block* (1..9)."""
    if block not in _KOSAR_BLOCKS or not 1 <= index <= 3:
        return None
    if block in _KOSAR_VOLTAGE_BLOCKS:
        label = _("Battery voltage (block {block}, {n})")
        return f"bat_v_{block}_{index}", label.format(block=block, n=index), "mV"
    label = _("Register block {block} value {n}")
    return f"reg_{block}_{index}", label.format(block=block, n=index), ""


def _kosar_spec() -> list[tuple[str, str, str]]:
    """(name, label, unit) of every Kosar 1.5 field, in display order."""
    out: list[tuple[str, str, str]] = []
    known = _kosar_known()
    for channel in sorted([*known, *_KOSAR_OTHER]):
        count = known[channel][0] if channel in known else _KOSAR_OTHER[channel]
        for sub in range(1, count + 1):
            field_ = _kosar_float_field(channel, sub)
            if field_ is not None:
                out.append(field_)
    for block in _KOSAR_BLOCKS:
        for index in (1, 2, 3):
            field_ = _kosar_block_field(block, index)
            if field_ is not None:
                out.append(field_)
    return out


def _kosar_frame(payload: bytes, norad: int, satellite_name: str) -> TelemetryFrame | None:
    """The fields of the records a Kosar 1.5 packet holds, or None if it has none."""
    if not payload.startswith(KOSAR_MAGIC):
        return None
    body = payload[len(KOSAR_MAGIC) :]
    values: dict[str, tuple[str, str, float]] = {}
    for start in range(0, len(body) - _KOSAR_RECORD + 1, _KOSAR_RECORD):
        record = body[start : start + _KOSAR_RECORD]
        found: tuple[str, str, str] | None = None
        number = 0.0
        if record[:3] == _KOSAR_FLOAT_MARK:
            number = float(struct.unpack_from("<f", record, 6)[0])
            found = _kosar_float_field(int.from_bytes(record[3:5], "little"), record[5])
            if not -1e12 < number < 1e12:  # a few slots hold garbage
                found = None
        elif record[:2] == b"\x01\x03":
            for index in (1, 2, 3):
                block_field = _kosar_block_field(record[2], index)
                if block_field is None:
                    break
                offset = 3 + 2 * (index - 1)
                raw = int.from_bytes(record[offset : offset + 2], "little", signed=True)
                values[block_field[0]] = (block_field[1], block_field[2], float(raw))
        if found is not None:
            values[found[0]] = (found[1], found[2], number)
    if not values:
        return None
    order = [name for name, _label, _unit in _kosar_spec() if name in values]
    fields = []
    for name in order:
        label, unit, number = values[name]
        fields.append(TelemetryField(name, label, number, number, unit))
    return TelemetryFrame(
        norad=norad,
        callsign=callsign(norad),
        satellite_name=satellite_name,
        raw_hex=payload.hex(),
        fields=fields,
        telemetry_id=_KOSAR_ID,
        telemetry_label=_("Kosar 1.5 telemetry"),
    )


def telemetry_frame(payload: bytes, norad: int, satellite_name: str = "") -> TelemetryFrame | None:
    """Decoded fields of a status beacon, a NORBI or a Kosar 1.5 packet, else None."""
    bundled = norad_alias.original_norad(norad)
    if bundled == KOSAR_1_5:
        return _kosar_frame(payload, norad, satellite_name)
    if bundled in _NORBY_BUS:
        return _norbi_frame(payload, norad, satellite_name)
    if bundled == POLYTECH_UNIVERSE_4:
        return _pu4_frame(payload, norad, satellite_name)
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
    return _status_frame(payload, norad, satellite_name, values, _labels(), _STATUS_ID)
