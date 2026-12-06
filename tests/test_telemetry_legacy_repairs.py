"""One-time repair of OrigamiSat-2 rows saved before the units/temperature fix."""

from __future__ import annotations

import json
import sqlite3

from comms.telemetry.legacy_repairs import repair_origamisat2_json, repair_origamisat2_rows


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.execute(
        "CREATE TABLE telemetry_log (id INTEGER PRIMARY KEY AUTOINCREMENT, received_at TEXT,"
        " norad_cat_id INTEGER, callsign TEXT, raw_hex TEXT, parsed_json TEXT)"
    )
    c.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    return c


def _add(c: sqlite3.Connection, norad: int, fields: dict[str, object]) -> int:
    cur = c.execute(
        "INSERT INTO telemetry_log (received_at, norad_cat_id, callsign, raw_hex, parsed_json)"
        " VALUES ('2026-11-02T00:00:00+00:00', ?, 'X', '00', ?)",
        (norad, json.dumps(fields)),
    )
    return int(cur.lastrowid or 0)


def _field(value: float, unit: str) -> dict[str, object]:
    return {"value": value, "unit": unit}


def test_raw_id01_temperature_becomes_celsius() -> None:
    old = json.dumps({"temp_battery": _field(134.0, ""), "battery_voltage": _field(7.9, "V")})
    new = json.loads(repair_origamisat2_json(old) or "")
    assert new["temp_battery"] == {"value": 6.0, "unit": "°C"}
    assert new["battery_voltage"] == {"value": 7.9, "unit": "V"}


def test_cw_battery_current_unit_becomes_ma_with_the_same_value() -> None:
    new = json.loads(
        repair_origamisat2_json(json.dumps({"battery_current": _field(158.75, "A")})) or ""
    )
    assert new["battery_current"] == {"value": 158.75, "unit": "mA"}


def test_rows_already_in_the_new_format_are_left_alone() -> None:
    done = json.dumps({"temp_battery": _field(6.0, "°C"), "battery_current": _field(-97.0, "mA")})
    assert repair_origamisat2_json(done) is None
    assert repair_origamisat2_json("not json") is None
    assert repair_origamisat2_json("[1, 2]") is None


def test_repair_runs_once_and_only_on_origamisat2_rows() -> None:
    c = _conn()
    sat = _add(c, 68795, {"temp_battery": _field(134.0, "")})
    other = _add(c, 69920, {"temp_battery": _field(134.0, "")})
    assert repair_origamisat2_rows(c) == 1
    got = json.loads(
        c.execute("SELECT parsed_json FROM telemetry_log WHERE id=?", (sat,)).fetchone()[0]
    )
    assert got["temp_battery"] == {"value": 6.0, "unit": "°C"}
    kept = json.loads(
        c.execute("SELECT parsed_json FROM telemetry_log WHERE id=?", (other,)).fetchone()[0]
    )
    assert kept["temp_battery"] == {"value": 134.0, "unit": ""}
    # a second run (e.g. after merging old rows in) does nothing: the marker is set
    late = _add(c, 68795, {"temp_battery": _field(130.0, "")})
    assert repair_origamisat2_rows(c) == 0
    left = json.loads(
        c.execute("SELECT parsed_json FROM telemetry_log WHERE id=?", (late,)).fetchone()[0]
    )
    assert left["temp_battery"]["value"] == 130.0


def test_a_database_without_the_tables_is_left_for_next_time() -> None:
    assert repair_origamisat2_rows(sqlite3.connect(":memory:")) == 0
