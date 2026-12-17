"""Field series, grouping and default choice of the Telemetry tab's Graph page."""

from __future__ import annotations

import json
import sqlite3

import pytest

from comms.telemetry.graph_data import (
    CAT_COUNTER,
    CAT_POWER,
    CAT_TEMPERATURE,
    classify_field,
    default_selection,
    grouped,
    load_series,
    plottable,
)

NORAD = 68795


def _conn(
    frames: list[tuple[str, dict[str, object] | None]], norad: int = NORAD
) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE telemetry_log (id INTEGER PRIMARY KEY AUTOINCREMENT, received_at TEXT,"
        " norad_cat_id INTEGER, callsign TEXT, raw_hex TEXT, frame_hex TEXT, kind TEXT,"
        " parsed_json TEXT, signal_db REAL)"
    )
    for when, fields in frames:
        conn.execute(
            "INSERT INTO telemetry_log (received_at, norad_cat_id, callsign, raw_hex, parsed_json)"
            " VALUES (?, ?, 'X', '00', ?)",
            (when, norad, None if fields is None else json.dumps(fields)),
        )
    return conn


def _f(value: object, unit: str = "") -> dict[str, object]:
    return {"value": value, "unit": unit}


@pytest.mark.parametrize(
    ("name", "category"),
    [
        ("battery_voltage", "power"),
        ("psu_battery", "power"),
        ("eps_bat_charge", "power"),
        ("bcn_pwr_mntr1_all_pnl_curr", "power"),
        ("battery_temp", "temperature"),
        ("eps_temp_bat", "temperature"),
        ("psu_uptime", "counter"),
        ("bcn_cmd_recv_cnt", "counter"),
        ("sequence_count", "counter"),
        ("lod_mag_x", "attitude"),
        ("angvel_x", "attitude"),
        ("obc_free_heap", "system"),
        ("something_odd", "other"),
    ],
)
def test_classify_field(name: str, category: str) -> None:
    assert classify_field(name) == category


def test_load_series_reads_numbers_in_time_order() -> None:
    conn = _conn(
        [
            ("2026-10-02T00:00:00+00:00", {"battery_voltage": _f(7.8, "V")}),
            ("2026-10-01T00:00:00+00:00", {"battery_voltage": _f(7.6, "V")}),
        ]
    )
    series = load_series(conn, NORAD)
    assert [v for _t, v in series["battery_voltage"].points] == [7.6, 7.8]
    assert series["battery_voltage"].unit == "V"


def test_load_series_skips_text_bool_and_other_satellites() -> None:
    conn = _conn(
        [
            (
                "2026-10-01T00:00:00+00:00",
                {"callsign": _f("JA1", ""), "flag": _f(True), "v": _f(1)},
            ),
            ("2026-10-01T00:00:00+00:00", None),
        ]
    )
    conn.execute(
        "INSERT INTO telemetry_log (received_at, norad_cat_id, parsed_json)"
        " VALUES ('2026-10-01T00:00:00+00:00', 1, '{\"v\": {\"value\": 9}}')"
    )
    series = load_series(conn, NORAD)
    assert set(series) == {"v"}
    assert series["v"].points[0][1] == 1.0


def test_load_series_since_and_bad_input() -> None:
    conn = _conn([("2026-10-01T00:00:00+00:00", {"v": _f(1)}), ("bad time", {"v": _f(2)})])
    conn.execute(
        "INSERT INTO telemetry_log (received_at, norad_cat_id, parsed_json)"
        " VALUES ('2026-10-05T00:00:00+00:00', ?, 'not json')",
        (NORAD,),
    )
    assert len(load_series(conn, NORAD)["v"].points) == 1
    assert load_series(conn, NORAD, since=2e9) == {}
    assert load_series(object(), NORAD) == {}
    assert load_series(sqlite3.connect(":memory:"), NORAD) == {}


def test_mixed_units_are_listed_not_converted() -> None:
    conn = _conn(
        [
            ("2026-10-01T00:00:00+00:00", {"battery_current": _f(0.5, "A")}),
            ("2026-10-02T00:00:00+00:00", {"battery_current": _f(250, "mA")}),
        ]
    )
    item = load_series(conn, NORAD)["battery_current"]
    assert item.unit == "A, mA"
    assert [v for _t, v in item.points] == [0.5, 250.0]
    assert not item.is_state


def test_plottable_drops_constants_and_states() -> None:
    conn = _conn(
        [
            ("2026-10-01T00:00:00+00:00", {"a": _f(1), "sap_x": _f(1, "generating"), "t": _f(5)}),
            (
                "2026-10-02T00:00:00+00:00",
                {"a": _f(1), "sap_x": _f(0, "not generating"), "t": _f(6)},
            ),
        ]
    )
    assert set(plottable(load_series(conn, NORAD))) == {"t"}


def test_default_selection_prefers_battery_fields_and_never_counters() -> None:
    frames = [
        (
            f"2026-10-0{i + 1}T00:00:00+00:00",
            {
                "battery_voltage": _f(7 + i * 0.1, "V"),
                "battery_temp": _f(20 + i, "°C"),
                "battery_current": _f(i * 0.1, "A"),
                "bus_temp": _f(30 + i),
                "uptime": _f(i * 100, "s"),
                "obc_temp": _f(40 + i),
            },
        )
        for i in range(5)
    ]
    series = plottable(load_series(_conn(frames), NORAD))
    chosen = default_selection(series)
    assert chosen == ["battery_voltage", "battery_temp", "battery_current"]
    assert "uptime" not in chosen


def test_default_selection_falls_back_to_power_and_temperature() -> None:
    frames = [
        (f"2026-10-0{i + 1}T00:00:00+00:00", {"zz_v": _f(i), "obc_temp": _f(i), "x_cnt": _f(i)})
        for i in range(3)
    ]
    series = plottable(load_series(_conn(frames), NORAD))
    assert default_selection(series) == ["obc_temp"]


def test_grouped_order_puts_counters_last() -> None:
    frames = [
        (f"2026-10-0{i + 1}T00:00:00+00:00", {"x_cnt": _f(i), "cell_temp": _f(i), "vbat_v": _f(i)})
        for i in range(3)
    ]
    order = [c for c, _m in grouped(plottable(load_series(_conn(frames), NORAD)))]
    assert order == [CAT_POWER, CAT_TEMPERATURE, CAT_COUNTER]


def _raw_conn(
    kind: str, norad: int, frames: list[tuple[str, str, dict[str, object]]]
) -> sqlite3.Connection:
    """Rows as the Telemetry tab logs gr-satellites / HADES frames: bytes and text, no fields."""
    conn = _conn([])
    for when, raw_hex, parsed in frames:
        conn.execute(
            "INSERT INTO telemetry_log (received_at, norad_cat_id, callsign, raw_hex, kind,"
            " parsed_json) VALUES (?, ?, 'X', ?, ?, ?)",
            (when, norad, raw_hex, kind, json.dumps(parsed)),
        )
    return conn


def test_hades_frames_are_decoded_again_from_their_bytes() -> None:
    from comms.telemetry.hades_fields import decode_payload

    payload = bytes.fromhex("45d73517009b80701ff03f3f3f6d0800fcc5687a70414241910c0002220000147e")
    decoded = decode_payload(payload)
    assert decoded is not None
    numeric = [f.name for f in decoded[1] if isinstance(f.value, int | float)]
    assert numeric
    conn = _raw_conn(
        "hades",
        68446,
        [
            ("2026-11-01T00:00:00+00:00", payload.hex(), {"text": "x", "type": 3}),
            ("2026-11-01T00:01:00+00:00", payload.hex(), {"text": "x", "repaired": True}),
        ],
    )
    series = load_series(conn, 68446)
    assert numeric[0] in series
    # the bit-corrected (repaired) frame is not trusted for a graph
    assert len(series[numeric[0]].points) == 1


def test_an_undecodable_raw_frame_adds_nothing() -> None:
    conn = _raw_conn("gr", 57172, [("2026-11-01T00:00:00+00:00", "zz", {"text": "x"})])
    assert load_series(conn, 57172) == {}


# A real UmKA-1 frame (2026-10-12 pass): AX.25 header with control 0x00 (not a UI frame), then
# the Sputnix records.
_UMKA1_FRAME = bytes.fromhex(
    "a46688888c4060a4a66860a6406300f0"
    "46420200010019000504ff6d2113250e22cccc6a7a2d0000802500002c002c1f0021de04"
    "0001002e00070004000400000000000000dbff000024000000000038021f02fa013f0200"
    "200000201f852d0000622a955aea04"
)


def test_a_non_ui_ax25_frame_is_decoded_again_without_its_header() -> None:
    other = bytearray(_UMKA1_FRAME)
    other[16 + 8] = 9  # uhf_t_amp differs, so the field varies
    conn = _raw_conn(
        "gr",
        57172,
        [
            ("2026-11-01T00:00:00+00:00", _UMKA1_FRAME.hex(), {"text": "x"}),
            ("2026-11-01T00:01:00+00:00", bytes(other).hex(), {"text": "x"}),
        ],
    )
    series = plottable(load_series(conn, 57172))
    assert "uhf_t_amp" in series  # unit "℃" is a measurement, not a state
    assert len(series["uhf_t_amp"].points) == 2
    assert classify_field("ps_t1") == CAT_TEMPERATURE
    assert classify_field("ps_uab") == CAT_POWER


def test_luca_has_a_sputnix_format_that_decodes_its_records() -> None:
    from comms.telemetry.decoder import decode_telemetry, get_telemetry_id_defs

    assert get_telemetry_id_defs(67287) is not None
    # a real Luca frame (2026-12-13): UHF beacon record, then the 5-channel power record
    frame = bytes.fromhex(
        "a464829c8c4060a4a67260a6406300f046420200010019000500ff702119571e2f8b1e6bd9db0000802500002c00b01e0021ed040001003000090007000500000002000000ceff0000340000000000000096fef4ffd4fe1fff00400000cc1e7fe20000d5dd955a4a04"
    )
    tf = decode_telemetry("RS90S", frame[16:], 67287)
    assert "beacon_uhf" in tf.record_ids


def test_sakhacube_cholbon_records_are_decoded_with_the_ksy_layout() -> None:
    from comms.telemetry.decoder import decode_telemetry

    # real frames of 2026-11-26 (supervisor beacons) and 2026-11-29 (gamma spectrometer)
    beacon = bytes.fromhex(
        "a460a2848e4060a4a66270a6406300f01c1c1c00010040008b8c076bc5c0066b1480078080edd2060036a84d00828c076b9f026101000023002300a6adcabfa32486bf6acce5bfc64de846a5c2b2c27399ef4603000000001d1c1c0001003c006c8c076be354066b14000000000000000000000000000000000100ff0300002100230003000000000000000000000000000000000000000000000000"
    )
    sbc = bytes.fromhex(
        "a460a2848e4060a4a66270a6406300f033101c000100950001ee2600001e000027000005000000150000020000040000030000000000000000000000e3ffe0ffe9fff6ff1466f764c8d5500410000000000000000000440e28094f190800d550250e000000000000e02600002e6ff900e93f2a000000000000000000452fcf001d71c002470c0000d8370000b8ef0000c62d0200297a03006d8f010057dd00000000000049b5000009e73f2a00"
    )
    tf = decode_telemetry("RS18S", beacon[16:], 67290)
    assert tf.record_ids == ["pl_main_beacon", "pl_alt_beacon"]
    by_name = {f.name: f for f in tf.fields}
    assert by_name["main_bus_current"].scaled_value == 35
    tf = decode_telemetry("RS18S", sbc[16:], 67290)
    assert tf.record_ids == ["sbc_beacon"]
    by_name = {f.name: f for f in tf.fields}
    assert by_name["sbc_hv_temp"].scaled_value == pytest.approx(-2.9)
    assert by_name["sbc_counts"].raw_value == 30  # a 24-bit counter


def test_frames_logged_under_a_provisional_number_join_the_satellites_graph() -> None:
    from comms.telemetry.graph_data import related_norads

    conn = _conn(
        [
            ("2026-11-01T00:00:00+00:00", {"batt_v": {"value": 3.7, "unit": "V"}}),
            ("2026-11-02T00:00:00+00:00", {"batt_v": {"value": 3.8, "unit": "V"}}),
        ],
        norad=98205,
    )
    conn.execute(
        "CREATE TABLE satellites (norad_cat_id INTEGER, satnogs_source_id INTEGER,"
        " former_norad_id INTEGER)"
    )
    conn.execute("INSERT INTO satellites VALUES (98205, NULL, NULL)")
    conn.execute("INSERT INTO satellites VALUES (101101, 98205, NULL)")
    conn.execute(
        "INSERT INTO telemetry_log (received_at, norad_cat_id, callsign, raw_hex, parsed_json)"
        " VALUES ('2026-11-03T00:00:00+00:00', 101101, 'X', '00', ?)",
        (json.dumps({"batt_v": {"value": 3.9, "unit": "V"}}),),
    )
    assert related_norads(conn, 101101) == [101101, 98205]
    assert related_norads(conn, 98205) == [98205, 101101]
    assert related_norads(conn, 12345) == [12345]
    series = load_series(conn, related_norads(conn, 101101))
    assert len(series["batt_v"].points) == 3
