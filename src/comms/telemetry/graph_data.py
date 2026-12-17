"""Time series of decoded telemetry fields, for the Telemetry tab's "Graph" page.

The decoded value of every field of every received frame is stored as JSON in the
``telemetry_log.parsed_json`` column (``{name: {"value": ..., "unit": ...}}``).  This module
turns those rows into one series per field and decides which fields are worth plotting:

* a field that never changes (a constant, an unused slot) is not offered;
* counters, uptimes and sequence numbers are offered, but under their own heading and
  never selected by default;
* a field whose "unit" is really a state label (``"generating"``, a date, ...) is a state,
  not a measurement, and is left out;
* gr-satellites and HADES FSK frames are logged as raw bytes and text, not as field values, so
  their fields are decoded again from the saved bytes (:func:`_decode_saved_frame`);
* values are plotted as stored.  A field whose frames carry different units (OrigamiSat-2's
  battery current is labelled "A" in one beacon format and "mA" in another) is not converted:
  the units are listed together ("A, mA") so the mismatch is visible instead of hidden.

Most fields carry no unit at all, so the fields are grouped by what their *name* says
(temperature, battery/power, attitude/sensor, ...) and not by unit.

The module does no I/O besides reading ``telemetry_log``, and imports no Qt.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime

# Group keys, in the order the Graph page lists them.
CAT_TEMPERATURE = "temperature"
CAT_POWER = "power"
CAT_ATTITUDE = "attitude"
CAT_SYSTEM = "system"
CAT_RADIO = "radio"
CAT_OTHER = "other"
CAT_COUNTER = "counter"

CATEGORY_ORDER: tuple[str, ...] = (
    CAT_POWER,
    CAT_TEMPERATURE,
    CAT_ATTITUDE,
    CAT_RADIO,
    CAT_SYSTEM,
    CAT_OTHER,
    CAT_COUNTER,
)

# The order matters: a name is put in the first group whose pattern it matches.  Counters are
# tested right after temperature, so that "psu_uptime" is a counter and not a "psu_" power field.
_CATEGORY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (CAT_TEMPERATURE, re.compile(r"temp|therm|(^|_)t\d$", re.I)),
    (
        CAT_COUNTER,
        re.compile(
            r"cnt|count|uptime|time|seq|cycle|reset|boot|length|packet|week|"
            r"(^|_)id$|(^|_)no$|stamp|seconds|_met_",
            re.I,
        ),
    ),
    (
        CAT_POWER,
        re.compile(
            r"batt|vbat|(^|_)bat(_|$)|volt|(^|_)vol$|(^|_)cur(r|$|_)|current|power|pwr|solar|"
            r"(^|_)sap|panel|(^|_)eps|(^|_)psu|charge|watt|(^|_)ch\d|(^|_)ps_[ui]",
            re.I,
        ),
    ),
    (
        CAT_ATTITUDE,
        re.compile(r"mag|gyr|imu|accel|angvel|quat|(^|_)sun|adcs|(^|_)att|(^|_)ang", re.I),
    ),
    (CAT_RADIO, re.compile(r"rssi|snr|(^|_)[tr]x|radio|uhf|vhf|freq|(^|_)rf", re.I)),
    (CAT_SYSTEM, re.compile(r"cpu|heap|mem|load|disk|stor", re.I)),
)

# Names that make a field a good first choice: the battery, in volts and in degrees.
_DEFAULT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"batt?(ery)?_?(volt|vol|v$)|vbat|(^|_)battery$|bat_charge|bus_vol|ps_uab", re.I),
    re.compile(r"batt?(ery)?.*temp|temp.*batt?(ery)?|temp_bat|ps_t1$", re.I),
    re.compile(r"batt?(ery)?_?cur|(^|_)bat_(in|out)|bus_cur|cur_in|cur_out|ps_iab", re.I),
)
MAX_DEFAULT_ITEMS = 4
MIN_DEFAULT_ITEMS = 3

# A unit that really is a physical unit.  Anything else that varies from frame to frame
# ("generating" / "not generating", a date, "START UP") marks a state.
_PHYSICAL_UNITS = frozenset(
    {
        "",
        "V",
        "mV",
        "A",
        "mA",
        "W",
        "mW",
        "Wh",
        "mAh",
        "Ah",
        "°C",
        "℃",
        "C",
        "K",
        "%",
        "s",
        "ms",
        "bps",
        "Hz",
        "kHz",
        "MHz",
        "dB",
        "dBm",
        "deg",
        "°",
        "deg/s",
        "°/s",
        "rad/s",
        "rpm",
        "G",
        "mG",
        "nT",
        "uT",
        "µT",
        "T",
        "m/s²",
        "g",
        "mg",
        "m",
        "km",
        "B",
        "kB",
    }
)


def classify_field(name: str) -> str:
    """Return the group key (``CAT_*``) a field name belongs to."""
    for category, pattern in _CATEGORY_PATTERNS:
        if pattern.search(name):
            return category
    return CAT_OTHER


@dataclass
class FieldSeries:
    """Every received value of one telemetry field, oldest first."""

    name: str
    category: str
    points: list[tuple[float, float]] = field(default_factory=list)  # (epoch seconds, value)
    units_seen: set[str] = field(default_factory=set)

    @property
    def unit(self) -> str:
        """The unit(s) the frames gave, e.g. ``"V"`` or ``"A, mA"``; empty if none."""
        return ", ".join(sorted(u for u in self.units_seen if u))

    @property
    def distinct_values(self) -> int:
        return len({value for _t, value in self.points})

    @property
    def varies(self) -> bool:
        """True if the value is not the same in every frame."""
        return self.distinct_values > 1

    @property
    def is_state(self) -> bool:
        """True if the "unit" is a state label that changes, not a unit of measurement."""
        return any(unit not in _PHYSICAL_UNITS for unit in self.units_seen)


def _parse_time(text: str) -> float | None:
    """Return the epoch seconds of an ISO 8601 ``received_at`` (naive means UTC), or None."""
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.timestamp()


def related_norads(conn: sqlite3.Connection | object, norad: int) -> list[int]:
    """*norad* and the other catalogue numbers of the same satellite, *norad* first.

    A satellite that first had a provisional or old number (``satnogs_source_id``,
    ``former_norad_id``) keeps its older frames under that number in ``telemetry_log``.
    """
    found: list[int] = [norad]
    if not hasattr(conn, "execute"):
        return found
    try:
        for _ in range(2):  # a second pass reaches the numbers that point at a found one
            marks = ",".join("?" * len(found))
            rows = conn.execute(
                "SELECT norad_cat_id, satnogs_source_id, former_norad_id FROM satellites "
                f"WHERE norad_cat_id IN ({marks}) OR satnogs_source_id IN ({marks}) "
                f"OR former_norad_id IN ({marks})",
                (*found, *found, *found),
            ).fetchall()
            for row in rows:
                for value in row:
                    if isinstance(value, int) and value not in found:
                        found.append(value)
    except sqlite3.Error:
        return found
    return found


def load_series(
    conn: sqlite3.Connection | object, norad: int | list[int], since: float | None = None
) -> dict[str, FieldSeries]:
    """Read every numeric field of the frames logged for *norad* as one series per field name.

    *since* is an epoch-seconds limit: older frames are left out.  A field that is not a
    number (a callsign, a text), or a frame whose JSON does not hold ``{"value": ...}``
    entries, is skipped.  Returns an empty dict if the table cannot be read.
    """
    series: dict[str, FieldSeries] = {}
    if not hasattr(conn, "execute"):
        return series
    norads = [norad] if isinstance(norad, int) else list(norad)
    try:
        rows = conn.execute(
            "SELECT received_at, parsed_json, kind, raw_hex, frame_hex, norad_cat_id "
            "FROM telemetry_log "
            f"WHERE norad_cat_id IN ({','.join('?' * len(norads))}) ORDER BY received_at, id",
            tuple(norads),
        ).fetchall()
    except sqlite3.Error:
        return series
    for received_at, parsed, kind, raw_hex, frame_hex, row_norad in rows:
        when = _parse_time(str(received_at))
        if when is None or (since is not None and when < since):
            continue
        try:
            data = json.loads(parsed) if parsed else {}
        except (TypeError, ValueError):
            data = {}
        if not isinstance(data, dict):
            continue
        entries: list[tuple[str, float, str]] = []
        for name, entry in data.items():
            if not isinstance(entry, dict):
                continue
            value = entry.get("value")
            if isinstance(value, bool) or not isinstance(value, int | float):
                continue
            unit = entry.get("unit")
            entries.append((name, float(value), unit if isinstance(unit, str) else ""))
        if not entries and kind in ("gr", "hades", "lora") and not data.get("repaired"):
            entries = _decode_saved_frame(int(row_norad), str(kind), raw_hex, frame_hex)
        for name, scaled, unit in entries:
            item = series.get(name)
            if item is None:
                item = FieldSeries(name, classify_field(name))
                series[name] = item
            item.units_seen.add(unit)
            item.points.append((when, scaled))
    return series


def _decode_saved_frame(
    norad: int, kind: str, raw_hex: object, frame_hex: object
) -> list[tuple[str, float, str]]:
    """Decode the numeric fields of a logged gr-satellites or HADES FSK frame again.

    These rows keep only the bytes (and a text line), so the fields come from the same decoders
    the tab uses on reception: ``hades_fields`` for HADES, the satellite's format file for
    gr-satellites (tried on the whole AX.25 frame's payload, then on the bytes as they are).
    Returns ``(name, value, unit)``; text fields are left out.  A frame no decoder knows gives [].
    """
    text = str(frame_hex or raw_hex or "")
    try:
        data = bytes.fromhex(text)
    except ValueError:
        return []
    if not data:
        return []
    try:
        if kind == "lora":
            from comms.telemetry.lora_fields import telemetry_frame

            beacon = telemetry_frame(data, norad)
            return [
                (f.name, float(f.scaled_value), f.unit)
                for f in (beacon.fields if beacon else [])
                if not f.is_string
            ]
        if kind == "hades":
            from comms.telemetry.hades_fields import decode_payload

            decoded = decode_payload(data)
            if decoded is None:
                return []
            return [
                (f.name, float(f.value), f.unit)
                for f in decoded[1]
                if isinstance(f.value, int | float) and not isinstance(f.value, bool)
            ]
        from comms.aprs.parser import decode_ax25
        from comms.telemetry.decoder import decode_telemetry

        candidates: list[tuple[str, bytes, object]] = []
        frame = decode_ax25(data)
        if frame is not None:
            candidates.append((frame.src, frame.payload, frame))
        elif (headless := _strip_ax25_header(data)) is not None:
            # not a UI frame (e.g. UmKA-1's control byte is 0x00): decode_ax25() refuses it,
            # but the telemetry follows the same address / control / PID header
            candidates.append(headless)
        candidates.append(("", data, None))
        for callsign, payload, ax25 in candidates:
            result = decode_telemetry(callsign, payload, norad, ax25=ax25)
            numbers = [
                (f.name, float(f.scaled_value), f.unit) for f in result.fields if not f.is_string
            ]
            if numbers:
                return numbers
    except Exception:  # a frame a decoder chokes on is skipped, never fatal to the page
        return []
    return []


def _strip_ax25_header(data: bytes) -> tuple[str, bytes, object] | None:
    """Split an AX.25 frame of any control type into ``(source callsign, info, None)``.

    Walks the address fields up to the one with the end bit, skips control and PID.
    Returns None if the bytes do not look like a header.
    """
    pos = 0
    count = 0
    while pos + 7 <= len(data) and count < 10:
        last = bool(data[pos + 6] & 0x01)
        pos += 7
        count += 1
        if last:
            break
    else:
        return None
    if count < 2 or pos + 2 > len(data):
        return None
    src = "".join(chr(b >> 1) for b in data[7:13]).strip()
    return src, data[pos + 2 :], None


def plottable(series: dict[str, FieldSeries]) -> dict[str, FieldSeries]:
    """The fields worth offering: they change, and are measurements rather than states."""
    return {name: item for name, item in series.items() if item.varies and not item.is_state}


def grouped(series: dict[str, FieldSeries]) -> list[tuple[str, list[FieldSeries]]]:
    """The *series* as ``(category, [fields])`` in :data:`CATEGORY_ORDER`, names sorted."""
    result: list[tuple[str, list[FieldSeries]]] = []
    for category in CATEGORY_ORDER:
        members = sorted(
            (item for item in series.values() if item.category == category),
            key=lambda item: item.name,
        )
        if members:
            result.append((category, members))
    return result


def default_selection(series: dict[str, FieldSeries]) -> list[str]:
    """Names to draw before the user has chosen: the battery voltage, temperature, current.

    One field per pattern at most (the one with the most points), up to
    :data:`MAX_DEFAULT_ITEMS`.  Counters are never chosen.  If fewer than
    :data:`MIN_DEFAULT_ITEMS` match, the busiest temperature and power fields fill up, so a
    satellite none of whose names match still gets a page that is not empty.
    """
    candidates = [item for item in series.values() if item.category != CAT_COUNTER]
    chosen: list[str] = []
    for pattern in _DEFAULT_PATTERNS:
        matches = [item for item in candidates if pattern.search(item.name)]
        matches = [item for item in matches if item.name not in chosen]
        if matches:
            best = max(matches, key=lambda item: (len(item.points), item.name))
            chosen.append(best.name)
    # Fewer than three: add a temperature and a power field so the page shows a useful overview.
    for category in (CAT_TEMPERATURE, CAT_POWER):
        if len(chosen) >= MIN_DEFAULT_ITEMS:
            break
        members = sorted(
            (item for item in candidates if item.category == category and item.name not in chosen),
            key=lambda item: (-len(item.points), item.name),
        )
        chosen.extend(item.name for item in members[: MIN_DEFAULT_ITEMS - len(chosen)])
    return chosen[:MAX_DEFAULT_ITEMS]
