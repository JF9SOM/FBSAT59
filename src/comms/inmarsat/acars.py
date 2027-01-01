"""ACARS message model for the Inmarsat tab.

inmarsat-sniffer's ``--feed`` option prints one JSON object per line.  Only
objects that carry an ``isu.acars`` member are kept; that is the privacy gate of
this feature (voice and data C channels are not demodulated at all).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


@dataclass(frozen=True)
class InmarsatAcarsMessage:
    """One decoded ACARS message received over Inmarsat Aero."""

    timestamp: str  # ISO 8601 UTC
    # Radio link direction as shown by the Iridium tab: "downlink" is satellite
    # to aircraft, "uplink" aircraft to satellite.
    direction: str
    registration: str
    flight: str
    label: str
    text: str
    icao: str = ""  # aircraft's 24-bit address (hex)


def _clean(value: object) -> str:
    """Return *value* as a string with ACARS padding dots and NULs removed."""
    if value is None:
        return ""
    return str(value).replace("\x00", "").strip().strip(".")


def _timestamp(t: Any) -> str:
    """Format the decoder's ``t`` object ({sec, usec}) as ISO 8601 UTC."""
    try:
        return datetime.fromtimestamp(int(t["sec"]), UTC).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return ""


def _direction(isu: dict[str, Any]) -> str:
    """Return "downlink", "uplink" or "" from the ISU source address type."""
    src = isu.get("src")
    kind = str(src.get("type", "")) if isinstance(src, dict) else ""
    if kind.startswith("Ground"):
        return "downlink"
    if kind.startswith("Aircraft"):
        return "uplink"
    return ""


def _aircraft_address(isu: dict[str, Any]) -> str:
    """Return the address of whichever end of the ISU is the aircraft."""
    for end in ("dst", "src"):
        node = isu.get(end)
        if isinstance(node, dict) and str(node.get("type", "")).startswith("Aircraft"):
            return str(node.get("addr", ""))
    return ""


def parse_sniffer_json_line(line: str) -> InmarsatAcarsMessage | None:
    """Parse one line of decoder output; None for anything that is not ACARS."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    isu = obj.get("isu") if isinstance(obj, dict) else None
    if not isinstance(isu, dict):
        return None
    acars = isu.get("acars")
    if not isinstance(acars, dict):
        return None
    return InmarsatAcarsMessage(
        timestamp=_timestamp(obj.get("t")),
        direction=_direction(isu),
        registration=_clean(acars.get("reg")),
        flight=_clean(acars.get("flight")),
        label=_clean(acars.get("label")),
        text=str(acars.get("msg_text", "")),
        icao=_aircraft_address(isu),
    )
