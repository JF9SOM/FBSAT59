"""Shared classification rules for Communications tabs.

Determines which transmitters/satellites belong to which Communications tab
(FT4, APRS, SSTV, CW, ...). Both `RadioControlWidget`'s auto-open-on-select
logic and the "Comms Quick Panel" per-tab satellite filter call the same
functions here, so the two can never silently drift apart.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from data import norad_alias


def is_ft4_transmitter(xpdr: dict[str, Any]) -> bool:
    """Match FT4 only — not generic FT8.

    FT4 (6s slots) and FT8 (15s slots) are different WSJT-X protocols; the
    app's FT4 tab (Ft4Scheduler/Ft4Codec) only handles the 6s cadence, so a
    bare "FT8" transponder (e.g. a rocket upper-stage payload beacon) would
    never actually decode there. Broadening this to "FT8" also pulled in
    stray SATNOGS transmitters unrelated to the 3 known FT4-calling
    satellites (see get_norads_for_tab's callers).
    """
    desc = (xpdr.get("description") or "").upper()
    return "FT4" in desc


# 9600 baud G3RUH AX.25 packet digipeaters seen by JJ1WTK's satellite APRS monitor (2026-10).
# Their SATNOGS descriptions often omit the word "APRS" (KOSTKA "UHF Digipeater", MARINA
# "Mode V/V - GFSK9k6 AX.25 G3RUH"), so they are matched by NORAD id: KOSTKA 69935,
# GRBBeta 60237, MARINA 69920, CroCube 62394. (LASARsat's row already says "APRS digipeater".)
APRS_9K6_DIGIPEATER_NORADS = frozenset({69935, 60237, 69920, 62394})


def _is_9k6_aprs_digipeater(xpdr: dict[str, Any]) -> bool:
    """The cross-band/same-band digipeater row of a satellite in APRS_9K6_DIGIPEATER_NORADS.

    The telemetry-only rows of the same satellites ("... Telemetry", "... TLM", plain
    "AX.25" downlinks) are not digipeaters and stay out.
    """
    if xpdr.get("norad_cat_id") not in APRS_9K6_DIGIPEATER_NORADS or xpdr.get("baud") != 9600:
        return False
    desc = (xpdr.get("description") or "").upper()
    if "TELEMETRY" in desc or "TLM" in desc:
        return False
    return "DIGIPEATER" in desc or "V/V" in desc or "U/U" in desc


def is_aprs_transmitter(xpdr: dict[str, Any]) -> bool:
    """Match APRS / AFSK1k2 packet-digipeater downlinks the APRS tab
    (Direwolf, Bell 202) can actually decode.

    "APRS" in the description is the reliable signal. A bare
    ``mode == "AFSK"`` is deliberately NOT enough on its own: every
    AFSK1k2 AX.25 *telemetry* beacon carries that same tag (e.g. KOSEN-2R
    "Mode U - AFSK1k2 - AX.25"), and those belong to the Telemetry tab.
    Matching them here made selecting such a transmitter auto-open the
    APRS tab and dumped dozens of telemetry-only satellites into the APRS
    satellite filter.

    A "digipeater" description is accepted only in combination with
    ``mode == "AFSK"`` — this keeps real AFSK1k2 packet digipeaters whose
    description omits the literal "APRS" (CSS Tianhe, KOYO, SCION-X,
    UiTMSAT-2, PARUS-T1) while still excluding GMSK / FSK-AX.100
    digipeaters (MARMOTSat, BEESAT, ...) Direwolf cannot demodulate.
    """
    desc = (xpdr.get("description") or "").upper()
    mode = (xpdr.get("mode") or "").upper()
    return (
        "APRS" in desc or ("DIGIPEATER" in desc and mode == "AFSK") or _is_9k6_aprs_digipeater(xpdr)
    )


def is_sstv_transmitter(xpdr: dict[str, Any]) -> bool:
    desc = (xpdr.get("description") or "").upper()
    return "SSTV" in desc or "SSDV" in desc or "IMAGING" in desc


def is_sstv_tab_transmitter(xpdr: dict[str, Any]) -> bool:
    """The transmitters the SSTV / SSDV tab offers in its Quick Comms Input combo.

    ARICA-2 (NORAD 68796, SatNOGS 98329) sends pictures on a downlink SatNOGS
    describes as "Camera Downlink", without "SSDV". This is kept apart from
    is_sstv_transmitter() so that selecting that transmitter does not open the tab
    by itself.
    """
    if is_sstv_transmitter(xpdr):
        return True
    desc = (xpdr.get("description") or "").upper()
    return xpdr.get("norad_cat_id") in (68796, 98329) and "CAMERA" in desc


def is_digital_voice_transmitter(xpdr: dict[str, Any]) -> bool:
    """The transmitters the Digital Voice tab listens to: HADES-SA (NORAD 68446)'s 800 bps
    GENESIS FSK downlink (CODEC2 voice, SSDV and telemetry) and its 200 bps one (CODEC2 voice
    packets seen on it, at a quarter of the speed)."""
    mode = (xpdr.get("mode") or "").upper()
    return (
        xpdr.get("norad_cat_id") == 68446 and "GENESIS" in mode and xpdr.get("baud") in (200, 800)
    )


# Satellites whose 200 baud 2FSK downlink the Telemetry tab's "HADES FSK" mode decodes
# (comms.telemetry.hades_fsk). Only a satellite whose frames were actually decoded is listed:
# UNNE-1B (HADES-E2), CRC-verified on a real pass on 2026-10-18. Its NORAD ID was 98205 (a
# provisional ID) until SatNOGS moved it to 101101; both are accepted.
# HADES-SA (68446) joined on 2026-10-18: its 800 baud telemetry is decoded by
# comms.telemetry.hades_sa_fsk and was checked against the 5 SatNOGS frame sets and a real pass.
# HADES-L (98206) joined on 2026-10-20: 800 baud 2FSK bursts (comms.telemetry.hades_l_fsk), three
# packets decoded from a real pass.
HADES_FSK_NORADS = frozenset({98205, 101101, 68446, 98206})
HADES_SA_NORAD = 68446
UNNE1B_NORADS = frozenset({98205, 101101})
HADES_L_NORAD = 98206


def _bundled_norad(xpdr: dict[str, Any]) -> int | None:
    """The transmitter's satellite number as this module's constants know it."""
    norad = xpdr.get("norad_cat_id")
    return None if norad is None else norad_alias.original_norad(int(norad))


def is_hades_fsk_transmitter(xpdr: dict[str, Any]) -> bool:
    """The FSK telemetry transmitter of a satellite the HADES FSK mode decodes.

    UNNE-1B (98205 / 101101): 200 baud FSK. HADES-SA (68446): the 800 baud GENESIS FSK downlink (the
    same one the Digital Voice tab uses; it carries telemetry, SSDV and CODEC2 voice).
    HADES-L (98206): SatNOGS "Mode U - 800bps FSK TLM", 800 baud 2FSK bursts.
    """
    mode = (xpdr.get("mode") or "").upper()
    norad = _bundled_norad(xpdr)
    if norad == HADES_SA_NORAD:
        return "GENESIS" in mode and xpdr.get("baud") == 800
    if norad == HADES_L_NORAD:
        return "FSK" in mode and xpdr.get("baud") == 800
    if norad in UNNE1B_NORADS:
        # SatNOGS lists the 200 baud telemetry transmitter as "BPSK" although it is 2FSK.
        return ("FSK" in mode or mode == "BPSK") and xpdr.get("baud") == 200
    return norad in HADES_FSK_NORADS and "FSK" in mode and xpdr.get("baud") == 200


def is_cw_transmitter(xpdr: dict[str, Any]) -> bool:
    mode = (xpdr.get("mode") or "").upper()
    return mode in ("CW", "CW-R")


def is_cw_telemetry_transmitter(xpdr: dict[str, Any]) -> bool:
    """CW transmitters the Telemetry tab's "CW TLM" mode offers.

    A CW transmitter (mode CW / CW-R) whose SATNOGS description says it carries
    telemetry ("CW TLM", "TLM CW", "Mode U - CW Telemetry", ...), or that belongs
    to a satellite this app has a CW frame definition for (a ``cw_frames``
    schema in telemetry_formats/{norad}.json). The second rule is needed because
    SATNOGS does not always say so: ARICA-2's CW beacon is just "Mode U - CW".
    """
    if not is_cw_transmitter(xpdr):
        return False
    desc = (xpdr.get("description") or "").upper()
    if "TLM" in desc or "TELEMETRY" in desc:
        return True
    norad = xpdr.get("norad_cat_id")
    if norad is None:
        return False
    from comms.telemetry.cw_frames import load_cw_frames

    return load_cw_frames(int(norad)) is not None


# MARMOTSat appears under two NORAD ids: 69912 is the real catalogued id
# (visible, carries the SATNOGS "Mode V/V Digipeater" row), and 98272 is the
# provisional 9xxxx id it launched under. The provisional satellites row is
# now is_hidden=2, but community_transmitters.json's corrected SSB digipeater
# override is still keyed to it, so both ids must classify.
_MARMOTSAT_NORAD_IDS = frozenset({69912, 98272})


def is_ax100_digi_transmitter(xpdr: dict[str, Any]) -> bool:
    """MARMOTSat's VHF digipeater (145.875 MHz) only.

    Restricted by NORAD id (GreenCube (IO-117) uses the same AX100
    "ASM+Golay" GMSK framing and would otherwise also match, but its
    ground station is currently out of service, so it is intentionally
    excluded — 2026-07 user request) *and* by description text: MARMOTSat
    carries several other transmitters on the same NORAD id (HF CW beacon,
    HF DVB-S2, HF LFM sounder, all at 29.410 MHz; VHF CW telemetry at
    145.875 MHz) that a norad-only check would also match, and
    main_window._on_comms_satellite_requested() auto-selects the *first*
    transponder this matcher accepts — a description check is needed to
    land on the 145.875 MHz digipeater specifically instead of one of the
    29.410 MHz entries.

    "MODE V" is the confirmed live SATNOGS wording for this transmitter
    (user-verified 2026-07); "DIGIPEATER" is also accepted since that
    matched an earlier (possibly since-edited) SATNOGS description and is
    otherwise harmless to keep — SATNOGS descriptions are community-edited
    and can change wording over time. The real 69912 row reads
    "Mode V/V Digipeater", which satisfies both keywords.
    """
    if _bundled_norad(xpdr) not in _MARMOTSAT_NORAD_IDS:
        return False
    desc = (xpdr.get("description") or "").upper()
    return "MODE V" in desc or "DIGIPEATER" in desc


# Satellites whose SATNOGS transmitter does not say "AX.25" but which are confirmed (by
# decoding a recording with the Telemetry tab's AX.25 mode) to send G3RUH-style AX.25 at the
# given baud rate: NORAD id -> baud rates.
_CONFIRMED_AX25_BAUDS: dict[int, frozenset[int]] = {
    47945: frozenset({9600}),  # UNISAT-7, "TLM" (28 frames CRC-verified 2026-12-11)
    68418: frozenset({4800}),  # OPTISAT, "UHF 4k8 Telemetry" (decoded 2026-10-15)
    68635: frozenset({9600}),  # CANVAS, "AstroDev Li-2" (4 beacons CRC-verified 2026-10-22)
}


def is_ax25_telemetry_transmitter(xpdr: dict[str, Any]) -> bool:
    """AX.25-framed transmitters the Telemetry tab's Direwolf (AX.25) mode
    can decode: 1200 baud Bell 202 AFSK, or 4800/9600 baud G3RUH-style
    scrambled FSK/GMSK (see comms.aprs.direwolf / comms.aprs.g3ruh_demod).

    mode == "AFSK" is trusted on its own here — SATNOGS uses it
    specifically for 1200 baud AX.25, and unlike is_aprs_transmitter()
    this matcher *wants* every AFSK1k2 telemetry beacon.
    4800/9600 are NOT AFSK (a different modulation entirely: G3RUH
    scrambled FSK or GMSK), so baud rate alone isn't a reliable signal at
    those speeds either — some satellites run non-AX.25 protocols at the
    same rates — this also requires an explicit "AX.25" marker in the
    transmitter description (e.g. SATNOGS's own "GMSK4k8 - AX.25" for
    ARICA-2). Satellites confirmed by an actual decode but lacking that marker are listed in
    _CONFIRMED_AX25_BAUDS.
    """
    mode = (xpdr.get("mode") or "").upper()
    if mode == "AFSK":
        return True
    if xpdr.get("baud") not in (4800, 9600):
        return False
    if xpdr.get("baud") in _CONFIRMED_AX25_BAUDS.get(xpdr.get("norad_cat_id") or 0, ()):
        return True
    desc = (xpdr.get("description") or "").upper()
    return "AX.25" in desc or "AX25" in desc


@dataclass(frozen=True)
class CommsTabConfig:
    """Per-tab display configuration for the Comms Quick Panel (right-side panel).

    show_input_source: whether the satellite quick-select combo is shown.
        Off for tabs where a mode/description filter would not narrow the
        list usefully (CW: too many satellites carry it) or does not apply
        to the tab's model at all (Q65: not tied to a transponder; Telemetry
        and METEOR: already have their own dedicated in-tab selector).
    freq_source: where the mirrored DL/UL frequency readout comes from.
        "radio_control" mirrors RadioControlWidget's Doppler-corrected
        downlink/uplink labels. "satdump" reads the METEOR tab's own fixed
        receive frequency (SatDump does not follow the selected transponder).
        None hides the frequency readout entirely (Q65: the selected
        transponder, if any, has no relation to the EME band in use).
    matcher: identifies which transmitters belong to this tab, reused from
        RadioControlWidget._check_comms_auto_open(). None for tabs that do
        not use a mode/description filter (their satellite list, if any, is
        built some other way).
    show_rig_buttons: whether the Rig 1 / Rig 2 connect-proxy buttons are
        shown. Off for METEOR: that tab's only SDR connection point is its
        own in-tab "SDR接続" button (Rig 1/2 there would just connect an
        unrelated Hamlib/SDR slot and confuse users into thinking it drives
        SatDump). The Rotator button stays on regardless — antenna tracking
        still goes through the normal Rig 1/2 rotator plumbing.
    show_rot_button: whether the Rotator connect button is shown. Off for
        Iridium, which receives with a fixed antenna.
    split_by_band: a satellite whose matching transmitters span both the VHF
        (2 m) and UHF (70 cm) bands gets two Input Source entries, "X (V)"
        and "X (U)" (see band_input_value()). Off for every other tab.
    """

    show_input_source: bool
    freq_source: str | None
    matcher: Callable[[dict[str, Any]], bool] | None = None
    show_rig_buttons: bool = True
    split_by_band: bool = False
    show_rot_button: bool = True


# Input Source combo values are plain NORAD ids; the UHF entry of a band-split
# satellite adds this offset so the value stays an int (the saved per-tab
# choice and the combo's findData() both rely on that). A plain NORAD id keeps
# meaning "VHF / unsplit", which is also what older saved settings contain.
BAND_U_OFFSET: int = 10_000_000


def band_input_value(norad: int, band: str | None) -> int:
    """Input Source combo value for *norad* restricted to *band* ("V"/"U"/None)."""
    return norad + BAND_U_OFFSET if band == "U" else norad


def split_input_value(value: int) -> tuple[int, str | None]:
    """Inverse of band_input_value(): ``(norad, "U")`` for a UHF entry, else ``(value, None)``."""
    if value >= BAND_U_OFFSET:
        return value - BAND_U_OFFSET, "U"
    return value, None


def transponder_band(downlink_hz: int | None) -> str | None:
    """ "V" for a 144-148 MHz downlink, "U" for 420-450 MHz, else None."""
    if not downlink_hz:
        return None
    if 144_000_000 <= downlink_hz <= 148_000_000:
        return "V"
    if 420_000_000 <= downlink_hz <= 450_000_000:
        return "U"
    return None


def pick_transponder_for_band(
    transmitters: list[dict[str, Any]],
    matcher: Callable[[dict[str, Any]], bool],
    band: str | None,
) -> int | None:
    """Like pick_preferred_transponder_index(), but restricted to *band*.

    Alive entries are preferred over inactive ones. Within the band a "Robot"
    (Robot-36) entry is preferred, since that is the SSTV format the ISS event
    uses; otherwise the usual community-first rule.
    ``band=None`` (plain/VHF entry) restricts to VHF only when the satellite
    actually has a UHF match too, so unsplit satellites behave as before.
    """
    matches = [i for i, t in enumerate(transmitters) if matcher(t)]
    bands = {transponder_band(transmitters[i].get("downlink_low")) for i in matches}
    if band is None and "U" in bands and "V" in bands:
        band = "V"
    if band is not None:
        matches = [
            i for i in matches if transponder_band(transmitters[i].get("downlink_low")) == band
        ]
    if not matches:
        return None
    # Radio Control also lists inactive entries; prefer the alive ones.
    alive = [i for i in matches if transmitters[i].get("alive", True)]
    matches = alive or matches
    robot = [i for i in matches if "ROBOT" in (transmitters[i].get("description") or "").upper()]
    if robot:
        return robot[0]
    best = pick_preferred_transponder_index([transmitters[i] for i in matches], lambda _t: True)
    return matches[best or 0]


# ARICA-2 is catalogued as 68796 and (in SATNOGS DB) as 98329.
_ARICA2_NORAD_IDS = frozenset({68796, 98329})


def is_arica2_message_box_transmitter(xpdr: dict[str, Any]) -> bool:
    """ARICA-2's message-box link: SATNOGS "Mode U/U - Message Exchange + Camera
    Downlink" (4800 baud GMSK, 436.830 MHz up and down).

    ARICA-2 carries several transmitters on 436.830 MHz: a CW beacon and a
    separate "GMSK4k8 - AX.25" telemetry downlink with no uplink. Only the
    "Message Exchange" one is the message box, and the quick-select picks the
    first match, so the telemetry one must not match.
    """
    if _bundled_norad(xpdr) not in _ARICA2_NORAD_IDS:
        return False
    desc = (xpdr.get("description") or "").upper()
    mode = (xpdr.get("mode") or "").upper()
    return "MESSAGE" in desc and (mode == "GMSK" or xpdr.get("baud") == 4800)


# Foresail-1p is catalogued as 66778 and (in gr-satellites / SATNOGS provisional) as 98467.
_FORESAIL1P_NORAD_IDS = frozenset({66778, 98467})


def is_foresail1p_digipeater_transmitter(xpdr: dict[str, Any]) -> bool:
    """Foresail-1p's amateur packet repeater: SATNOGS "Mode U/U - GMSK9k6 - Digipeater -
    Skylink" (437.125 MHz up and down). Its other transmitter is the telemetry downlink."""
    if _bundled_norad(xpdr) not in _FORESAIL1P_NORAD_IDS:
        return False
    return "DIGIPEATER" in (xpdr.get("description") or "").upper()


# ERMINAZ-2U / 2V / 2X (AMSAT-DL): the digipeater's transmitters (the CW beacon is excluded).
_ERMINAZ_NORAD_IDS = frozenset({98207, 98208, 98209})


def is_erminaz_digipeater_transmitter(xpdr: dict[str, Any]) -> bool:
    """ERMINAZ-2's 9k6 transmitters whose SATNOGS description names the digipeater."""
    if _bundled_norad(xpdr) not in _ERMINAZ_NORAD_IDS:
        return False
    return "DIGIPEATER" in (xpdr.get("description") or "").upper()


def is_message_box_transmitter(xpdr: dict[str, Any]) -> bool:
    """Satellites the Message Box/Digipeater tab serves (AX100, ARICA-2, Foresail-1p, ERMINAZ-2)."""
    return (
        is_ax100_digi_transmitter(xpdr)
        or is_arica2_message_box_transmitter(xpdr)
        or is_foresail1p_digipeater_transmitter(xpdr)
        or is_erminaz_digipeater_transmitter(xpdr)
    )


COMMS_TAB_CONFIG: dict[str, CommsTabConfig] = {
    "ft4": CommsTabConfig(
        show_input_source=True, freq_source="radio_control", matcher=is_ft4_transmitter
    ),
    "aprs": CommsTabConfig(
        show_input_source=True,
        freq_source="radio_control",
        matcher=is_aprs_transmitter,
        split_by_band=True,
    ),
    "sstv": CommsTabConfig(
        show_input_source=True,
        freq_source="radio_control",
        matcher=is_sstv_tab_transmitter,
        split_by_band=True,
    ),
    "cw": CommsTabConfig(show_input_source=False, freq_source="radio_control"),
    "voice": CommsTabConfig(
        show_input_source=True,
        freq_source="radio_control",
        matcher=is_digital_voice_transmitter,
    ),
    "q65": CommsTabConfig(show_input_source=False, freq_source=None),
    "meteor": CommsTabConfig(
        show_input_source=False, freq_source="satdump", show_rig_buttons=False
    ),
    # Fixed antenna and its own SDR controls: no rig or rotator buttons.
    "iridium": CommsTabConfig(
        show_input_source=False,
        freq_source=None,
        show_rig_buttons=False,
        show_rot_button=False,
    ),
    "inmarsat": CommsTabConfig(
        show_input_source=False,
        freq_source=None,
        show_rig_buttons=False,
        show_rot_button=False,
    ),
    "telemetry": CommsTabConfig(
        show_input_source=False,
        freq_source="radio_control",
        matcher=is_ax25_telemetry_transmitter,
    ),
    # SDR Control (a resident tab): same box as Telemetry, no satellite combo.
    "sdr": CommsTabConfig(show_input_source=False, freq_source="radio_control"),
    "ax100digi": CommsTabConfig(
        show_input_source=True, freq_source="radio_control", matcher=is_message_box_transmitter
    ),
}


def pick_preferred_transponder_index(
    transmitters: list[dict[str, Any]], matcher: Callable[[dict[str, Any]], bool]
) -> int | None:
    """Return the index of the best transponder in *transmitters* matching
    *matcher*, preferring a manually-curated source='community' entry over
    any other matching source (typically SATNOGS).

    Some satellites have both a corrected community entry and a stale/
    incomplete SATNOGS one for the same protocol — e.g. MARMOTSat's SATNOGS
    transmitter lists its AX100 digipeater as mode=AFSK with no uplink
    (satellite too newly launched for SATNOGS to have it right yet), while
    community_transmitters.json has the corrected SSB mode + up/down
    frequencies. Both match is_ax100_digi_transmitter(), so a plain
    first-match search would non-deterministically land on whichever sorts
    first in the DB query. Returns None if nothing matches.
    """
    matches = [i for i, t in enumerate(transmitters) if matcher(t)]
    if not matches:
        return None
    community_matches = [i for i in matches if transmitters[i].get("source") == "community"]
    return community_matches[0] if community_matches else matches[0]


def get_norads_for_tab(conn: sqlite3.Connection, tab_key: str) -> list[int]:
    """Return NORAD ids of satellites carrying a transmitter matching *tab_key*.

    Returns an empty list for tab keys with no matcher configured (or unknown
    tab keys) — those tabs do not offer a quick-select satellite filter.

    Joins against satellites.is_hidden = 0 so a satellite that was hidden by
    the TLE cleanup / provisional-ID migration pipelines (e.g. a decayed
    object whose stale transmitter row is still marked alive=1) can never
    appear in the combo — the satellite list has nothing to select there anyway.

    telemetry's show_input_source is False (its Quick Panel doesn't show a
    satellite combo — the tab has its own), but its matcher is still set so
    TelemetryTab._populate_afsk_combo() can call this function directly to
    find AX.25-capable satellites beyond its 10 hand-written format
    definitions, e.g. 4800/9600 baud ones without field-level decode.
    """
    config = COMMS_TAB_CONFIG.get(tab_key)
    if config is None or config.matcher is None:
        return []
    return get_norads_matching(conn, config.matcher)


def get_norads_matching(
    conn: sqlite3.Connection, matcher: Callable[[dict[str, Any]], bool]
) -> list[int]:
    """NORAD ids of visible satellites with an alive transmitter accepted by *matcher*.

    The transmitter dict handed to *matcher* has ``description``, ``mode``,
    ``baud`` and ``norad_cat_id``. Satellites hidden by the TLE cleanup /
    provisional-ID migration (``is_hidden``) never appear -- see
    get_norads_for_tab().
    """
    rows = conn.execute(
        """
        SELECT DISTINCT t.norad_cat_id, t.description, t.mode, t.baud
        FROM transmitters t
        JOIN satellites s ON s.norad_cat_id = t.norad_cat_id
        WHERE t.alive = 1 AND s.is_hidden = 0
        """
    ).fetchall()
    norads: set[int] = set()
    for row in rows:
        xpdr = {
            "description": row["description"],
            "mode": row["mode"],
            "baud": row["baud"],
            "norad_cat_id": row["norad_cat_id"],
        }
        if matcher(xpdr):
            norads.add(int(row["norad_cat_id"]))
    return sorted(norads)


def get_norad_bands_matching(
    conn: sqlite3.Connection, matcher: Callable[[dict[str, Any]], bool]
) -> dict[int, set[str]]:
    """Bands ("V"/"U") of the matching alive transmitters, per visible satellite.

    Same selection as get_norads_matching(); a matching transmitter whose
    downlink is in neither band is ignored here (the satellite still appears
    in get_norads_matching()).
    """
    rows = conn.execute(
        """
        SELECT t.norad_cat_id, t.description, t.mode, t.baud, t.downlink_low
        FROM transmitters t
        JOIN satellites s ON s.norad_cat_id = t.norad_cat_id
        WHERE t.alive = 1 AND s.is_hidden = 0
        """
    ).fetchall()
    bands: dict[int, set[str]] = {}
    for row in rows:
        xpdr = {
            "description": row["description"],
            "mode": row["mode"],
            "baud": row["baud"],
            "norad_cat_id": row["norad_cat_id"],
        }
        if not matcher(xpdr):
            continue
        band = transponder_band(row["downlink_low"])
        if band is not None:
            bands.setdefault(int(row["norad_cat_id"]), set()).add(band)
    return bands
