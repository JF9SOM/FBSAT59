"""Unit tests for comms/mode_detection.py.

is_ax25_telemetry_transmitter() is a pure function (no DB). get_norads_for_tab()
needs a satellites/transmitters schema — built directly here since
database.py's full schema setup isn't needed for this narrow join.
"""

from __future__ import annotations

import sqlite3

import pytest

from comms.mode_detection import (
    get_norads_for_tab,
    get_norads_matching,
    is_aprs_transmitter,
    is_ax25_telemetry_transmitter,
    is_ax100_digi_transmitter,
    is_cw_telemetry_transmitter,
    pick_preferred_transponder_index,
)

# ---------------------------------------------------------------------------
# is_ax25_telemetry_transmitter()
# ---------------------------------------------------------------------------


def test_afsk_mode_matches_regardless_of_baud_or_description() -> None:
    assert is_ax25_telemetry_transmitter({"mode": "AFSK", "baud": None, "description": ""})
    assert is_ax25_telemetry_transmitter({"mode": "afsk", "baud": 1200, "description": "Beacon"})


def test_4800_with_ax25_in_description_matches() -> None:
    xpdr = {"mode": "GMSK", "baud": 4800, "description": "Mode U - GMSK4k8 - AX.25"}
    assert is_ax25_telemetry_transmitter(xpdr)


def test_9600_with_ax25_no_dot_matches() -> None:
    xpdr = {"mode": "FSK", "baud": 9600, "description": "9k6 AX25 Telemetry"}
    assert is_ax25_telemetry_transmitter(xpdr)


def test_4800_without_ax25_mention_does_not_match() -> None:
    """Baud rate alone isn't a reliable signal — some satellites run
    non-AX.25 protocols at the same rates (unlike 1200, which SATNOGS's
    "AFSK" mode tag reliably identifies as AX.25 on its own)."""
    xpdr = {"mode": "GMSK", "baud": 4800, "description": "Mode U - GMSK Telemetry"}
    assert not is_ax25_telemetry_transmitter(xpdr)


def test_confirmed_satellite_matches_at_its_confirmed_baud_only() -> None:
    """OPTISAT's SATNOGS entry has no "AX.25" in it, but a recording decoded as AX.25 at 4800."""
    xpdr = {"mode": "GMSK", "baud": 4800, "description": "UHF 4k8 Telemetry", "norad_cat_id": 68418}
    assert is_ax25_telemetry_transmitter(xpdr)
    assert not is_ax25_telemetry_transmitter({**xpdr, "baud": 9600})
    assert not is_ax25_telemetry_transmitter({**xpdr, "norad_cat_id": 12345})


def test_canvas_li2_matches_at_9600_only() -> None:
    li2 = {"mode": "GMSK", "baud": 9600, "description": "AstroDev Li-2", "norad_cat_id": 68635}
    assert is_ax25_telemetry_transmitter(li2)
    assert not is_ax25_telemetry_transmitter({**li2, "baud": 5000000, "mode": "OQPSK"})


def test_unisat7_tlm_matches_at_9600_only() -> None:
    tlm = {"mode": "FSK", "baud": 9600, "description": "TLM", "norad_cat_id": 47945}
    assert is_ax25_telemetry_transmitter(tlm)
    assert not is_ax25_telemetry_transmitter({**tlm, "baud": 4800})


def test_1200_baud_without_afsk_mode_does_not_match() -> None:
    xpdr = {"mode": "FM", "baud": 1200, "description": "Some AX.25 beacon"}
    assert not is_ax25_telemetry_transmitter(xpdr)


def test_unrelated_transmitter_does_not_match() -> None:
    xpdr = {"mode": "USB", "baud": None, "description": "Linear transponder"}
    assert not is_ax25_telemetry_transmitter(xpdr)


# ---------------------------------------------------------------------------
# is_aprs_transmitter()
# ---------------------------------------------------------------------------


def test_aprs_matches_description_keyword() -> None:
    assert is_aprs_transmitter({"description": "Mode V APRS", "mode": "AFSK"})
    assert is_aprs_transmitter({"description": "U/V APRS Digipeater", "mode": "AFSK"})
    # "APRS" in the description is enough on its own even without mode=AFSK
    # (e.g. SATNOGS "APRS,BBS 9K6 FSK").
    assert is_aprs_transmitter({"description": "Mode V/U APRS 9K6 FSK", "mode": "FSK"})


def test_aprs_matches_afsk_digipeater_without_literal_aprs() -> None:
    """Real AFSK1k2 packet digipeaters whose SATNOGS description omits the
    word "APRS" (CSS Tianhe, KOYO, SCION-X, UiTMSAT-2, PARUS-T1)."""
    assert is_aprs_transmitter({"description": "3A V/V digipeater AFSK-FM 1200", "mode": "AFSK"})
    assert is_aprs_transmitter(
        {"description": "Mode V/V - AFSK1k2 - Digipeater - AX.25", "mode": "AFSK"}
    )


def test_aprs_excludes_afsk_ax25_telemetry_beacon() -> None:
    """A bare mode=AFSK AX.25 telemetry downlink (KOSEN-2R) must NOT count
    as APRS — it belongs to the Telemetry tab. This is the regression the
    C2 rule fixes: it previously auto-opened the APRS tab."""
    kosen_2r = {"description": "Mode U - AFSK1k2 - AX.25", "mode": "AFSK"}
    assert not is_aprs_transmitter(kosen_2r)
    # ...but the Telemetry matcher still wants it.
    assert is_ax25_telemetry_transmitter({**kosen_2r, "baud": 1200})


def test_aprs_excludes_non_afsk_digipeater() -> None:
    """ "Digipeater" only counts together with mode=AFSK, so GMSK / FSK-AX.100
    digipeaters Direwolf cannot demodulate stay out (MARMOTSat, BEESAT)."""
    assert not is_aprs_transmitter(
        {"description": "Mode V/V Digipeater", "mode": "FSK AX.100 Mode 5"}
    )
    assert not is_aprs_transmitter(
        {"description": "Digipeater (Mobitex, idle mode)", "mode": "GMSK"}
    )


def test_aprs_handles_missing_fields() -> None:
    assert not is_aprs_transmitter({})
    assert not is_aprs_transmitter({"description": None, "mode": None})


# ---------------------------------------------------------------------------
# get_norads_for_tab("telemetry")
# ---------------------------------------------------------------------------


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute(
        "CREATE TABLE satellites (norad_cat_id INTEGER PRIMARY KEY, name TEXT, is_hidden INTEGER)"
    )
    c.execute(
        """CREATE TABLE transmitters (
            uuid TEXT PRIMARY KEY, norad_cat_id INTEGER, description TEXT,
            mode TEXT, baud INTEGER, alive INTEGER
        )"""
    )
    return c


def _add_sat(conn: sqlite3.Connection, norad: int, name: str, hidden: int = 0) -> None:
    conn.execute(
        "INSERT INTO satellites (norad_cat_id, name, is_hidden) VALUES (?, ?, ?)",
        (norad, name, hidden),
    )


def _add_xmit(
    conn: sqlite3.Connection,
    uuid: str,
    norad: int,
    *,
    description: str = "",
    mode: str = "",
    baud: int | None = None,
    alive: int = 1,
) -> None:
    conn.execute(
        "INSERT INTO transmitters (uuid, norad_cat_id, description, mode, baud, alive) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (uuid, norad, description, mode, baud, alive),
    )


def test_get_norads_includes_afsk_transmitter(conn: sqlite3.Connection) -> None:
    _add_sat(conn, 25544, "ISS")
    _add_xmit(conn, "u1", 25544, mode="AFSK", baud=1200)
    assert get_norads_for_tab(conn, "telemetry") == [25544]


def test_get_norads_includes_gmsk_4800_with_ax25_description(conn: sqlite3.Connection) -> None:
    _add_sat(conn, 68796, "ARICA-2")
    _add_xmit(conn, "u1", 68796, mode="GMSK", baud=4800, description="GMSK4k8 - AX.25")
    assert get_norads_for_tab(conn, "telemetry") == [68796]


def test_get_norads_excludes_hidden_satellite(conn: sqlite3.Connection) -> None:
    """A satellite whose transmitter still says alive=1 but the satellite
    itself was hidden (e.g. decayed, auto-cleaned) must not appear —
    matches the rationale already established for the other tabs."""
    _add_sat(conn, 47311, "Maya-2", hidden=2)
    _add_xmit(conn, "u1", 47311, mode="AFSK", baud=1200)
    assert get_norads_for_tab(conn, "telemetry") == []


def test_get_norads_excludes_dead_transmitter(conn: sqlite3.Connection) -> None:
    _add_sat(conn, 40908, "LilacSat-2")
    _add_xmit(conn, "u1", 40908, mode="AFSK", baud=1200, alive=0)
    assert get_norads_for_tab(conn, "telemetry") == []


def test_get_norads_excludes_non_matching_transmitter(conn: sqlite3.Connection) -> None:
    _add_sat(conn, 99999, "Linear Sat")
    _add_xmit(conn, "u1", 99999, mode="USB", baud=None)
    assert get_norads_for_tab(conn, "telemetry") == []


def test_get_norads_empty_for_unconfigured_tab_key(conn: sqlite3.Connection) -> None:
    assert get_norads_for_tab(conn, "cw") == []
    assert get_norads_for_tab(conn, "no-such-tab") == []


# ---------------------------------------------------------------------------
# is_ax100_digi_transmitter() / get_norads_for_tab("ax100digi")
# ---------------------------------------------------------------------------


def test_ax100_digi_matches_only_marmotsat_vhf_digipeater() -> None:
    marmotsat_digi = {
        "norad_cat_id": 98272,
        "description": "Mode V - AFSK1k2 - APRS Digipeater",
    }
    assert is_ax100_digi_transmitter(marmotsat_digi)

    greencube_digi = {"norad_cat_id": 53106, "description": "Digipeater"}
    assert not is_ax100_digi_transmitter(greencube_digi)  # GreenCube — excluded

    assert not is_ax100_digi_transmitter({"norad_cat_id": None})


def test_ax100_digi_matches_mode_v_wording_without_digipeater_text() -> None:
    """User-confirmed live SATNOGS wording (2026-07): "Mode V" alone must
    match even without the literal word "Digipeater" (SATNOGS descriptions
    are community-edited and had since diverged from the "...APRS
    Digipeater" wording this matcher originally assumed)."""
    xpdr = {"norad_cat_id": 98272, "description": "Mode V - AFSK1k2"}
    assert is_ax100_digi_transmitter(xpdr)


def test_ax100_digi_matches_real_norad_69912() -> None:
    """MARMOTSat's real catalogued id (69912) carries the SATNOGS
    "Mode V/V Digipeater" row; the provisional id 98272 it launched under
    is now hidden but still keys the community SSB override, so both ids
    must classify (2026-09-06)."""
    assert is_ax100_digi_transmitter({"norad_cat_id": 69912, "description": "Mode V/V Digipeater"})
    assert is_ax100_digi_transmitter(
        {
            "norad_cat_id": 69912,
            "description": "AX100 Digipeater (GreenCube-compatible, SSB) — community",
        }
    )
    # 69912's non-digipeater transmitters still don't match.
    for description in ("Mode U - Transmitter", "HF DVB-S2", "VHF CW TLM"):
        assert not is_ax100_digi_transmitter({"norad_cat_id": 69912, "description": description}), (
            description
        )


def test_ax100_digi_rejects_unrelated_norad() -> None:
    assert not is_ax100_digi_transmitter({"norad_cat_id": 12345, "description": "Digipeater"})


def test_ax100_digi_auto_select_picks_mode_v_not_first_by_frequency() -> None:
    """Reproduces main_window._on_comms_satellite_requested()'s selection
    logic (`next((i for i, t in enumerate(transmitters) if
    matcher(t)), 0)`) against MARMOTSat's real 6 transmitters in the exact
    downlink-ascending order Radio Control's combo lists them in (2026-07
    screenshot bug report: this used to fall through to index 0 — the
    29.410 MHz HF LFM Sounder — because _refresh_radio_control()'s SQL
    query didn't select norad_cat_id at all, so every transmitter dict's
    norad_cat_id was missing and the matcher rejected all of them)."""
    transmitters = [
        {"norad_cat_id": 98272, "description": "HF Ionospheric LFM Sounder"},
        {"norad_cat_id": 98272, "description": "HF DVB-S2"},
        {"norad_cat_id": 98272, "description": "HF CW Telemetry Beacon"},
        {"norad_cat_id": 98272, "description": "Mode V - AFSK1k2 - APRS Digipeater"},
        {"norad_cat_id": 98272, "description": "VHF CW TLM"},
        {"norad_cat_id": 98272, "description": "Mode U - Transmitter"},
    ]
    best_idx = next((i for i, t in enumerate(transmitters) if is_ax100_digi_transmitter(t)), 0)
    assert best_idx == 3
    assert transmitters[best_idx]["description"] == "Mode V - AFSK1k2 - APRS Digipeater"


# ---------------------------------------------------------------------------
# pick_preferred_transponder_index()
# ---------------------------------------------------------------------------


def test_pick_preferred_transponder_index_prefers_community_over_satnogs() -> None:
    """MARMOTSat has both a stale SATNOGS "Mode V" entry (mode=AFSK, no
    uplink) and a corrected community_transmitters.json entry (source=
    'community', USB, up=down=145.875 MHz). Both match
    is_ax100_digi_transmitter() (norad + "Digipeater"/"Mode V" in
    description), so the community one must win regardless of which one
    the DB query happens to list first."""
    transmitters_satnogs_first = [
        {
            "norad_cat_id": 98272,
            "description": "Mode V - AFSK1k2 - APRS Digipeater",
            "source": "satnogs",
        },
        {
            "norad_cat_id": 98272,
            "description": "AX100 Digipeater (GreenCube-compatible, SSB) — community",
            "source": "community",
        },
    ]
    idx = pick_preferred_transponder_index(transmitters_satnogs_first, is_ax100_digi_transmitter)
    assert idx == 1

    transmitters_community_first = list(reversed(transmitters_satnogs_first))
    idx2 = pick_preferred_transponder_index(transmitters_community_first, is_ax100_digi_transmitter)
    assert idx2 == 0


def test_pick_preferred_transponder_index_falls_back_when_no_community_match() -> None:
    transmitters = [
        {"norad_cat_id": 98272, "description": "HF DVB-S2", "source": "satnogs"},
        {
            "norad_cat_id": 98272,
            "description": "Mode V - AFSK1k2 - APRS Digipeater",
            "source": "satnogs",
        },
    ]
    idx = pick_preferred_transponder_index(transmitters, is_ax100_digi_transmitter)
    assert idx == 1


def test_pick_preferred_transponder_index_returns_none_when_nothing_matches() -> None:
    transmitters = [{"norad_cat_id": 98272, "description": "HF DVB-S2", "source": "satnogs"}]
    assert pick_preferred_transponder_index(transmitters, is_ax100_digi_transmitter) is None


def test_ax100_digi_excludes_marmotsats_other_transmitters() -> None:
    """MARMOTSat carries several transmitters under the same NORAD id (HF
    CW beacon/DVB-S2/LFM sounder at 29.410 MHz, VHF CW telemetry at
    145.875 MHz) — only the VHF digipeater one should match, since
    _on_comms_satellite_requested() auto-selects the first match."""
    for description in (
        "HF CW Telemetry Beacon",
        "HF DVB-S2",
        "HF Ionospheric LFM Sounder",
        "VHF CW TLM",
    ):
        xpdr = {"norad_cat_id": 98272, "description": description}
        assert not is_ax100_digi_transmitter(xpdr), description


def test_get_norads_ax100_digi_includes_marmotsat(conn: sqlite3.Connection) -> None:
    _add_sat(conn, 98272, "MARMOTSat")
    _add_xmit(
        conn, "u1", 98272, mode="AFSK", baud=1200, description="Mode V - AFSK1k2 - APRS Digipeater"
    )
    assert get_norads_for_tab(conn, "ax100digi") == [98272]


def test_get_norads_ax100_digi_includes_marmotsat_real_id(conn: sqlite3.Connection) -> None:
    """After the provisional-id migration MARMOTSat's digipeater lives on
    the real id 69912 as "Mode V/V Digipeater" (mode "FSK AX.100 Mode 5");
    the old check hardcoded 98272 (now hidden) and returned []."""
    _add_sat(conn, 69912, "MARMOTSat")
    _add_xmit(
        conn, "u1", 69912, mode="FSK AX.100 Mode 5", baud=1200, description="Mode V/V Digipeater"
    )
    _add_xmit(conn, "u2", 69912, mode="CW", description="VHF CW TLM")
    assert get_norads_for_tab(conn, "ax100digi") == [69912]


def test_get_norads_ax100_digi_excludes_marmotsats_hf_transmitters(
    conn: sqlite3.Connection,
) -> None:
    _add_sat(conn, 98272, "MARMOTSat")
    _add_xmit(conn, "u1", 98272, mode="CW", description="HF CW Telemetry Beacon")
    _add_xmit(conn, "u2", 98272, mode="DVB-S2", baud=33000, description="HF DVB-S2")
    assert get_norads_for_tab(conn, "ax100digi") == []


def test_get_norads_ax100_digi_excludes_greencube(conn: sqlite3.Connection) -> None:
    """GreenCube (IO-117) uses the same AX100 framing but is out of service
    and intentionally excluded (2026-07 user request)."""
    _add_sat(conn, 53106, "GreenCube")
    _add_xmit(conn, "u1", 53106, mode="GMSK", baud=1200, description="Digipeater")
    assert get_norads_for_tab(conn, "ax100digi") == []


# ---------------------------------------------------------------------------
# is_cw_telemetry_transmitter() / get_norads_matching() -- the Telemetry tab's CW TLM mode
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "description",
    ["CW TLM", "TLM CW", "Mode U - CW Telemetry", "Mode S - CW - Telemetry Beacon 22wpm", "cw tlm"],
)
def test_cw_transmitter_described_as_telemetry_matches(description: str) -> None:
    assert is_cw_telemetry_transmitter({"mode": "CW", "description": description})


def test_cw_r_mode_also_counts_as_cw() -> None:
    assert is_cw_telemetry_transmitter({"mode": "CW-R", "description": "CW TLM"})


@pytest.mark.parametrize(
    "xpdr",
    [
        {"mode": "CW", "description": "Beacon"},  # plain CW beacon: no telemetry claim
        {"mode": "CW", "description": "Mode U - CW", "norad_cat_id": 25544},  # no cw_frames format
        {"mode": "AFSK", "description": "AFSK1k2 TLM"},  # telemetry but not CW
        {"mode": "FM", "description": "CW TLM"},  # description alone is not enough
        {"mode": None, "description": None},
    ],
)
def test_other_transmitters_do_not_match(xpdr: dict[str, object]) -> None:
    assert not is_cw_telemetry_transmitter(xpdr)


def test_satellite_with_a_cw_frame_definition_matches_even_without_tlm_in_the_text() -> None:
    """ARICA-2's SATNOGS entry is just "Mode U - CW", but its cw_frames format exists."""
    xpdr = {"mode": "CW", "description": "Mode U - CW", "norad_cat_id": 68796}
    assert is_cw_telemetry_transmitter(xpdr)
    # ... and only its CW transmitter, not the GMSK one.
    assert not is_cw_telemetry_transmitter(
        {"mode": "GMSK", "description": "Mode U - GMSK4k8 - AX.25", "norad_cat_id": 68796}
    )


def test_get_norads_matching_searches_the_db(conn: sqlite3.Connection) -> None:
    _add_sat(conn, 68796, "ARICA-2")
    _add_xmit(conn, "a", 68796, description="Mode U - CW", mode="CW", baud=20)
    _add_xmit(conn, "b", 68796, description="Mode U - GMSK4k8 - AX.25", mode="GMSK", baud=4800)
    _add_sat(conn, 41847, "CAS-2T")
    _add_xmit(conn, "c", 41847, description="CW Telemetry", mode="CW", baud=14)
    _add_sat(conn, 40021, "DUCHIFAT-1")
    _add_xmit(conn, "d", 40021, description="CW TLM beacon callsign 4X4HSL", mode="CW", alive=0)
    _add_sat(conn, 42775, "AALTO-1", hidden=2)
    _add_xmit(conn, "e", 42775, description="TLM CW", mode="CW")
    _add_sat(conn, 99999, "OTHER")
    _add_xmit(conn, "f", 99999, description="Linear transponder", mode="USB")

    # dead transmitter (alive=0), hidden satellite and non-CW-telemetry ones are excluded
    assert get_norads_matching(conn, is_cw_telemetry_transmitter) == [41847, 68796]


def test_message_box_matcher_covers_ax100_and_arica2_message_exchange() -> None:
    from comms.mode_detection import (
        is_arica2_message_box_transmitter,
        is_message_box_transmitter,
        pick_preferred_transponder_index,
    )

    telemetry = {
        "norad_cat_id": 68796,
        "description": "Mode U - GMSK4k8 - AX.25",
        "mode": "GMSK",
        "baud": 4800,
    }
    message = {
        "norad_cat_id": 68796,
        "description": "Mode U/U - Message Exchange + Camera Downlink",
        "mode": "GMSK",
        "baud": 4800,
    }
    cw = {"norad_cat_id": 68796, "description": "Mode U - CW", "mode": "CW", "baud": 20}
    assert is_arica2_message_box_transmitter(message)
    assert is_arica2_message_box_transmitter({**message, "norad_cat_id": 98329})
    assert not is_arica2_message_box_transmitter(telemetry)  # no uplink: not the message box
    assert not is_arica2_message_box_transmitter(cw)
    assert not is_arica2_message_box_transmitter({**message, "norad_cat_id": 12345})
    assert is_message_box_transmitter(message)
    assert is_message_box_transmitter({"norad_cat_id": 69912, "description": "Mode V/V Digipeater"})
    assert not is_message_box_transmitter(telemetry)

    # The DB lists the telemetry transmitter first; the message box must still win.
    assert (
        pick_preferred_transponder_index([cw, telemetry, message], is_message_box_transmitter) == 2
    )


# ---------------------------------------------------------------------------
# SSTV band split (ISS (V) / ISS (U))
# ---------------------------------------------------------------------------

from comms.mode_detection import (  # noqa: E402
    BAND_U_OFFSET,
    COMMS_TAB_CONFIG,
    band_input_value,
    get_norad_bands_matching,
    is_sstv_tab_transmitter,
    is_sstv_transmitter,
    pick_transponder_for_band,
    split_input_value,
    transponder_band,
)

_ISS_SSTV = [
    {"description": "Mode V Imaging", "downlink_low": 145_800_000, "source": "satnogs"},
    {"description": "Mode U - SSTV", "downlink_low": 437_800_000, "source": "satnogs"},
    {"description": "Mode U - SSTV - Robot-36", "downlink_low": 437_550_000, "source": "satnogs"},
]


def test_band_input_value_round_trip() -> None:
    assert split_input_value(band_input_value(25544, "U")) == (25544, "U")
    assert band_input_value(25544, "V") == 25544
    assert split_input_value(25544) == (25544, None)
    assert band_input_value(25544, "U") == 25544 + BAND_U_OFFSET


def test_transponder_band() -> None:
    assert transponder_band(145_800_000) == "V"
    assert transponder_band(437_550_000) == "U"
    assert transponder_band(29_410_000) is None
    assert transponder_band(None) is None


def test_only_sstv_and_aprs_tabs_split_by_band() -> None:
    assert [k for k, c in COMMS_TAB_CONFIG.items() if c.split_by_band] == ["aprs", "sstv"]


_ISS_APRS = [
    {"description": "Mode V APRS", "downlink_low": 145_825_000, "alive": True},
    {"description": "Mode U APRS Digi", "downlink_low": 437_550_000, "alive": False},
    {"description": "Mode U APRS test", "downlink_low": 437_825_000, "alive": True},
]


def test_pick_aprs_u_skips_inactive_entry() -> None:
    assert pick_transponder_for_band(_ISS_APRS, is_aprs_transmitter, "U") == 2
    assert pick_transponder_for_band(_ISS_APRS, is_aprs_transmitter, "V") == 0


def test_pick_u_prefers_robot36() -> None:
    assert pick_transponder_for_band(_ISS_SSTV, is_sstv_transmitter, "U") == 2


def test_pick_v_and_plain_choose_the_vhf_entry() -> None:
    assert pick_transponder_for_band(_ISS_SSTV, is_sstv_transmitter, "V") == 0
    assert pick_transponder_for_band(_ISS_SSTV, is_sstv_transmitter, None) == 0


def test_pick_unsplit_satellite_unchanged() -> None:
    only_u = _ISS_SSTV[1:]
    assert pick_transponder_for_band(only_u, is_sstv_transmitter, None) == 1


def test_get_norad_bands_matching() -> None:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE satellites (norad_cat_id INTEGER PRIMARY KEY, is_hidden INTEGER)")
    c.execute(
        """CREATE TABLE transmitters (uuid TEXT, norad_cat_id INTEGER, description TEXT,
        mode TEXT, baud INTEGER, alive INTEGER, downlink_low INTEGER)"""
    )
    c.execute("INSERT INTO satellites VALUES (25544, 0)")
    c.execute("INSERT INTO satellites VALUES (99999, 0)")
    for i, (n, d, f) in enumerate(
        [
            (25544, "Mode V Imaging", 145_800_000),
            (25544, "Mode U - SSTV", 437_800_000),
            (99999, "SSTV", 145_500_000),
        ]
    ):
        c.execute(
            "INSERT INTO transmitters VALUES (?, ?, ?, 'SSTV', NULL, 1, ?)", (str(i), n, d, f)
        )
    assert get_norad_bands_matching(c, is_sstv_transmitter) == {
        25544: {"V", "U"},
        99999: {"V"},
    }


@pytest.mark.parametrize(
    ("norad", "desc", "expected"),
    [
        (69935, "KOSTKA UHF Digipeater", True),
        (69935, "KOSTKA UHF AX.25", False),
        (60237, "Mode U/U - GFSK9k6 - Digipeater - AX.25", True),
        (60237, "Mode V - GFSK9k6 - AX.25", False),
        (69920, "Mode V/V - GFSK9k6 AX.25 G3RUH", True),
        (69920, "Move V - GFSK9k6 - Telemetry - AX.25", False),
        (62394, "Mode U/U - GFSK9k6 - Digipeater - AX.25", True),
        (62394, "Mode U - GFSK9k6 - AX.25 G3RUH", False),
        (12345, "Mode U/U - GFSK9k6 - Digipeater - AX.25", False),  # other satellites stay out
    ],
)
def test_9k6_aprs_digipeaters_join_the_aprs_list(norad: int, desc: str, expected: bool) -> None:
    xpdr = {"norad_cat_id": norad, "description": desc, "mode": "GFSK", "baud": 9600}
    assert is_aprs_transmitter(xpdr) is expected


def test_arica2_camera_downlink_is_offered_by_the_sstv_tab() -> None:
    camera = {
        "norad_cat_id": 68796,
        "description": "Mode U/U - Message Exchange + Camera Downlink",
    }
    assert is_sstv_tab_transmitter(camera)
    assert not is_sstv_transmitter(camera)  # Radio Control does not open the tab by itself
    assert not is_sstv_tab_transmitter({"norad_cat_id": 68796, "description": "Mode U - CW"})
    assert not is_sstv_tab_transmitter({**camera, "norad_cat_id": 25544})


def test_iridium_quick_panel_has_no_rig_or_rotator_buttons() -> None:
    config = COMMS_TAB_CONFIG["iridium"]
    assert not config.show_rig_buttons and not config.show_rot_button
    assert COMMS_TAB_CONFIG["meteor"].show_rot_button
