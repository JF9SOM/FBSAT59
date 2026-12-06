"""One-time repairs of ``telemetry_log`` rows saved before a format file was corrected.

``telemetry_log.parsed_json`` keeps the *decoded* value of every field as it was shown when the
frame arrived.  When a format file is corrected afterwards (a unit, a conversion), the frames
received earlier keep the old, wrong values.  The repairs here bring those rows in line with the
current format file.  Each runs once per database (marked in ``app_settings``) and is idempotent,
so running it again, or on rows already saved with the corrected format, changes nothing.
"""

from __future__ import annotations

import json
import sqlite3

# OrigamiSat-2 (NORAD 68795).
ORIGAMISAT2_NORAD = 68795
_ORIGAMISAT2_MARKER = "telemetry_origamisat2_units_v1"

# ID01 temperatures (bytes 68-80).  Until 2026-12-06 they were saved as the raw byte with no unit;
# the format file now converts them as raw - 128 degC (see docs/telemetry.md, "Graph" section).
_ID01_TEMPERATURE_FIELDS = frozenset(
    {
        "temp_structure_ym",
        "temp_tfsc1",
        "temp_tfsc2",
        "temp_battery",
        "temp_adcs",
        "temp_ctx",
        "temp_raspi",
        "temp_msn",
        "temp_mast_motor",
        "temp_uhf_tx",
        "temp_mobc1",
        "temp_mobc2",
        "temp_mobc_imu",
    }
)
_TEMPERATURE_OFFSET = 128.0


def repair_origamisat2_json(parsed_json: str) -> str | None:
    """Return the corrected *parsed_json* of one OrigamiSat-2 row, or None if nothing changes.

    * An ID01 temperature saved raw (unit empty) becomes ``value - 128`` in ``°C``.
    * The CW frame's ``battery_current`` saved with the unit ``A`` becomes ``mA`` (the value is
      the same; the CW specification's unit is a misprint, see ``68795.json``).
    """
    try:
        data = json.loads(parsed_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    changed = False
    for name, entry in data.items():
        if not isinstance(entry, dict):
            continue
        value = entry.get("value")
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        unit = entry.get("unit")
        if name in _ID01_TEMPERATURE_FIELDS and unit == "":
            entry["value"] = value - _TEMPERATURE_OFFSET
            entry["unit"] = "°C"
            changed = True
        elif name == "battery_current" and unit == "A":
            entry["unit"] = "mA"
            changed = True
    return json.dumps(data, ensure_ascii=False) if changed else None


def repair_origamisat2_rows(conn: sqlite3.Connection) -> int:
    """Correct the OrigamiSat-2 rows saved with the old units; return how many were changed.

    Runs once per database.  A database without ``telemetry_log`` or ``app_settings`` yet is left
    alone and tried again next time.
    """
    try:
        if conn.execute(
            "SELECT 1 FROM app_settings WHERE key = ?", (_ORIGAMISAT2_MARKER,)
        ).fetchone():
            return 0
        rows = conn.execute(
            "SELECT id, parsed_json FROM telemetry_log "
            "WHERE norad_cat_id = ? AND parsed_json IS NOT NULL",
            (ORIGAMISAT2_NORAD,),
        ).fetchall()
        fixed = 0
        for row_id, parsed in rows:
            new = repair_origamisat2_json(parsed)
            if new is not None:
                conn.execute("UPDATE telemetry_log SET parsed_json = ? WHERE id = ?", (new, row_id))
                fixed += 1
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, '1')",
            (_ORIGAMISAT2_MARKER,),
        )
        conn.commit()
        return fixed
    except sqlite3.OperationalError:
        return 0
