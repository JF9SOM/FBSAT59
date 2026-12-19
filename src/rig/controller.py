"""
Hamlib transceiver and rotator control module

RigController          — Abstract base class for transceiver control
HamlibDirectController — Direct serial port connection via python-hamlib
HamlibNetController    — TCP connection to rigctld (compatible with GPredict NET Control)
RotatorController      — Abstract base class for rotator control
HamlibRotatorController — Hamlib rotator control
HamlibVersionChecker   — Check the installed Hamlib version

Automatically falls back to a mock when Hamlib is not installed,
so tests pass even in CI environments without python-hamlib.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sdr.device import SdrDevice, SdrDeviceInfo
    from sdr.file_device import SdrFileDevice
    from sdr.pipeline import SDRPipeline

import httpx

from rig.ptt import (
    PTT_CAT,
    PTT_LINE_METHODS,
    PTT_RTS,
    PTT_VOX,
    SerialPttLine,
    busy_port_hint,
    normalize_ptt_method,
)
from rig.rot_record_log import get_rotor_record_logger

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Ensure only Hamlib 4.7.x is loaded — loading 4.5.5 and 4.7.x simultaneously
# causes a "Hash collision" fatal error in Hamlib's internal rig registry.
# Remove the system dist-packages entry so Python cannot find the old _Hamlib.so,
# then prepend the 4.7 path. LD_LIBRARY_PATH is not touched; _Hamlib.so's
# RUNPATH already resolves libhamlib.so to /opt/hamlib/4.7/lib.
# ---------------------------------------------------------------------------
_HAMLIB_47_PY = "/opt/hamlib/4.7/lib/python3.12/site-packages"
_HAMLIB_SYS_PY = "/usr/lib/python3/dist-packages"
if _HAMLIB_SYS_PY in sys.path:
    sys.path.remove(_HAMLIB_SYS_PY)
if os.path.exists(_HAMLIB_47_PY) and _HAMLIB_47_PY not in sys.path:
    sys.path.insert(0, _HAMLIB_47_PY)

# ---------------------------------------------------------------------------
# Hamlib availability check — import is deferred to connect() to avoid loading
# the shared library at startup, which collides with Qt's thread-local storage.
# ---------------------------------------------------------------------------

HAMLIB_AVAILABLE: bool = importlib.util.find_spec("Hamlib") is not None
if not HAMLIB_AVAILABLE:
    logger.warning(
        "python-hamlib not found — running in mock mode. "
        "Install libhamlib-dev and python3-hamlib to enable real rig control."
    )


# ---------------------------------------------------------------------------
# Mode mapping (SATNOGS mode string → Hamlib constant)
# ---------------------------------------------------------------------------


def _build_mode_map() -> dict[str, int]:
    """SATNOGS mode string → Hamlib RIG_MODE_* integer constant.

    Values are the stable public Hamlib bitmask constants (unchanged across
    versions), so no Hamlib import is needed at module load time.
    USB appears before SSB so SSB wins in the reverse map (last-wins dict
    comprehension), matching the canonical SATNOGS name.
    """
    return {
        "DIGITALVOICE": 32,  # RIG_MODE_FM
        "USB": 4,  # RIG_MODE_USB  (alias; SSB wins in reverse map)
        "FM": 32,  # RIG_MODE_FM
        "SSB": 4,  # RIG_MODE_USB  (canonical SATNOGS name; wins in reverse map)
        "LSB": 8,  # RIG_MODE_LSB
        "CW": 2,  # RIG_MODE_CW
        "CW-R": 128,  # RIG_MODE_CWR
        "BPSK": 2048,  # RIG_MODE_PKTUSB
        "AFSK": 4096,  # RIG_MODE_PKTFM
        "AM": 1,  # RIG_MODE_AM
        "USB-D": 2048,  # RIG_MODE_PKTUSB (data mode, e.g. FT4 calling freqs)
        "LSB-D": 1024,  # RIG_MODE_PKTLSB
        "FM-D": 4096,  # RIG_MODE_PKTFM (data FM, e.g. terrestrial APRS)
    }


MODE_MAP: dict[str, int] = _build_mode_map()


# Direct-mode rigs whose Hamlib backend ignores RIG_MODE_PKTFM (the rig stays in its previous
# mode): IC-9100 (confirmed), and the older IC-910 / IC-821H, which have no data FM. They keep
# plain FM for data-FM transmitters.
_NO_PKTFM_MODEL_IDS: frozenset[int] = frozenset({3068, 3044, 3034})


def _build_live_hamlib_mode_map(_H: Any, model_id: int | None = None) -> dict[str, int]:
    """SATNOGS mode string → live Hamlib RIG_MODE_* constant.

    Unlike MODE_MAP (built from stable public bitmask values so it can exist
    at module load time), this reads the constants off an imported Hamlib
    module. Shared by every call site that opens a fresh Hamlib session to
    set mode (send_mode_only, _apply_mode_and_ctcss_hamlib,
    _resend_mode_ctcss_via_rig) so a mode added in one path can't silently
    stay missing in another — the exact gap that let FT4 fall back to FM.

    Data-FM transmitters (SATNOGS AFSK / GMSK / FSK / GFSK, and FM-D) map to
    RIG_MODE_PKTFM, except on the rigs in _NO_PKTFM_MODEL_IDS, which get plain FM.
    """
    data_fm = _H.RIG_MODE_FM if model_id in _NO_PKTFM_MODEL_IDS else _H.RIG_MODE_PKTFM
    return {
        "FM": _H.RIG_MODE_FM,
        "DIGITALVOICE": _H.RIG_MODE_FM,
        # AFSK (e.g. APRS) and 9k6 data signals are data FM (PKTFM); PKTFM is not
        # universally supported (IC-9100 ignores it and leaves the rig in the previous
        # mode), so those rigs get plain FM (see _NO_PKTFM_MODEL_IDS).
        "AFSK": data_fm,
        "GMSK": data_fm,
        "FSK": data_fm,
        "GFSK": data_fm,
        "USB": _H.RIG_MODE_USB,
        "SSB": _H.RIG_MODE_USB,
        "LSB": _H.RIG_MODE_LSB,
        "CW": _H.RIG_MODE_CW,
        "CW-R": _H.RIG_MODE_CWR,
        "AM": _H.RIG_MODE_AM,
        "BPSK": _H.RIG_MODE_PKTUSB,
        "USB-D": _H.RIG_MODE_PKTUSB,  # data mode, e.g. FT4 calling freqs
        "LSB-D": _H.RIG_MODE_PKTLSB,
        "FM-D": data_fm,  # data FM, e.g. terrestrial APRS
        # SSTV audio goes through the rig's USB audio codec, which needs data mode.
        "SSTV": data_fm,
    }


# Preset CAT command templates for known rigs that need custom CTCSS commands.
# Keyed by ctcss_method value; value is (cat_on_template, cat_off_template).
# {tone:03d} is replaced at send time with the 3-digit CTCSS_TABLE index.
# Defined here so both the dialog (rig_dialog.py) and the loader
# (_load_rig_settings in main_window.py) always use the same authoritative values,
# avoiding stale DB entries after a preset correction.
CTCSS_PRESET_TEMPLATES: dict[str, tuple[str, str]] = {
    # FTX-1: CN P1 P2 P3P3P3; — P1=1 (Sub), P2=0 (CTCSS), P3=tone index 000-049
    "ftx1": ("CN10{tone:03d};CT11;", "CT10;"),
    # FT-991/FT-991A: CN P1 P2 P3P3P3; — P1=0 (fixed), P2=0 (CTCSS), P3=tone index 000-049
    # CT P1 P2; — P1=0 (fixed), P2=2 (CTCSS ENC only); CT00; to disable
    "ft991": ("CN00{tone:03d};CT02;", "CT00;"),
}

# CTCSS tone frequency (Hz) → rig index used in custom CAT commands.
# Covers the standard 50-tone table; gaps are intentional (some tone numbers
# are omitted from the FTX-1F documentation).
CTCSS_TABLE: dict[float, int] = {
    67.0: 0,
    69.3: 1,
    71.9: 2,
    74.4: 3,
    77.0: 4,
    79.7: 5,
    82.5: 6,
    85.4: 7,
    88.5: 8,
    91.5: 9,
    94.8: 10,
    97.4: 11,
    100.0: 12,
    103.5: 13,
    107.2: 14,
    110.9: 15,
    114.8: 16,
    118.8: 17,
    123.0: 18,
    127.3: 19,
    131.8: 20,
    136.5: 21,
    141.3: 22,
    146.2: 23,
    151.4: 24,
    156.7: 25,
    159.8: 26,
    162.2: 27,
    165.5: 28,
    167.9: 29,
    171.3: 30,
    173.8: 31,
    177.3: 32,
    183.5: 34,
    186.2: 35,
    189.9: 36,
    192.8: 37,
    196.6: 38,
    199.5: 39,
    203.5: 40,
    206.5: 41,
    210.7: 42,
    218.1: 43,
    225.7: 44,
    229.1: 45,
    233.6: 46,
    241.8: 47,
    250.3: 48,
    254.1: 49,
}


# ---------------------------------------------------------------------------
# Icom satmode rig identifiers
# ---------------------------------------------------------------------------
# Direct mode: model IDs used by HamlibDirectController._satmode
_SATMODE_RIG_IDS: frozenset[int] = frozenset(
    [
        3081,  # IC-9700  (rigctl -l verified 2026-06-15)
        3068,  # IC-9100  (rigctl -l verified 2026-06-15)
        3044,  # IC-910   (rigctl -l verified 2026-06-15)
        3034,  # IC-821H  (rigctl -l verified 2026-06-15)
    ]
)

# IC-9700 requires RIG_VFO_SUB for UL writes in satmode.
# IC-9100/IC-910H/IC-821H require RIG_VFO_TX (confirmed 2026-06-21).
# Background: IC-9700's Hamlib backend does not correctly route RIG_VFO_TX
# to Sub in satmode; RIG_VFO_SUB addresses Sub directly and works reliably.
# IC-9100 exhibits the opposite behaviour: RIG_VFO_SUB fails on the 2nd
# consecutive call, while RIG_VFO_TX works across multiple calls.
_SATMODE_USE_VFO_SUB: frozenset[int] = frozenset(
    [
        3081,  # IC-9700
    ]
)

# IC-910H: set_freq(RIG_VFO_TX) fails with Hamlib error -1 (RIG_EINVAL) on every
# UL write in satmode (GitHub Issue #33, real IC-910H, Hamlib 4.7.2). Reading
# the 4.7.2 source: every Sub write is resolved to RIG_VFO_SUB_A while the
# satmode cache is 1, and ic9700_set_vfo() rejects SUB_A in satmode. For these
# models the UL write falls back to "select Sub, write the current VFO, select
# Main", which never asks Hamlib to resolve a Sub VFO. See
# HamlibDirectController._write_satmode_ul_freq().
_SATMODE_UL_SUB_SELECT_FALLBACK: frozenset[int] = frozenset(
    [
        3044,  # IC-910H
    ]
)


def _set_ul_freq_via_sub_select(rig: Any, hamlib: Any, ul_hz: int) -> None:
    """Write the Sub (UL) frequency without letting Hamlib resolve a Sub VFO.

    set_vfo(SUB) is allowed to report an error (Hamlib's follow-up read-back
    can fail while the rig has already switched band); only the frequency
    write itself is checked. The Main band is always selected again at the
    end so the DL write that follows finds the rig where it expects it.
    """
    rig.set_vfo(hamlib.RIG_VFO_SUB)
    sub_status = rig.error_status
    rig.set_freq(hamlib.RIG_VFO_CURR, ul_hz)
    write_status = rig.error_status
    rig.set_vfo(hamlib.RIG_VFO_MAIN)
    if sub_status != 0:
        logger.info("RigDirect: UL via Sub select: set_vfo(SUB) status %s (ignored)", sub_status)
    if write_status != 0:
        raise RigControlError(
            f"UL set_freq(CURR) after set_vfo(SUB) failed (Hamlib error {write_status})"
        )


def normalize_civ_addr(text: str) -> str:
    """Normalise a user-entered CI-V address into a Hamlib-parseable "0xNN" string.

    Accepts plain hex ("A2"), "0x"-prefixed hex ("0xA2"), and the trailing
    "h"/"H" hex suffix shown on Icom rig CI-V Address menus (e.g. "A2h") --
    users tend to copy what the rig itself displays rather than prepend
    "0x". Without stripping the trailing h, "A2h" is not a valid input to
    Hamlib's strtol()-based config parser or Python's int(x, 16), so the
    address would silently fail to apply (or, worse, silently fall back to
    the wrong default).
    """
    addr = text.strip()
    if addr.lower().endswith("h"):
        addr = addr[:-1].strip()
    if addr and not addr.lower().startswith("0x"):
        addr = "0x" + addr
    return addr


# NET mode: rigctld reports the connected rig name via the _ command.

# ---------------------------------------------------------------------------
# FTX-1F model identifiers (Direct mode raw CAT path)
# ---------------------------------------------------------------------------
_FTX1_MODEL_IDS: frozenset[int] = frozenset({1051})  # FTX-1F (Hamlib model 1051)

# GitHub Issue #26: minimum time between satmode crossband UL (Sub VFO)
# writes while _tracking_through_tx() is True. Replaces a tight 1 Hz
# delta threshold, which on this rig class crossed almost every
# DopplerWorker cycle (~3 writes/second measured on IC-9700) -- each one
# taking ~200-260ms (Hamlib's SWIG binding lacks -threads, so the call
# holds the GIL for that whole blocking CAT round-trip; this rig's Sub
# VFO write is unusually expensive to begin with), which was starving
# _TxWorker's audio callback thread badly enough to stretch a ~5s FT4/Q65
# transmission out to 10-30+s. A flat 1s floor cuts that CAT traffic to
# roughly a quarter of the transmission's duration. Confirmed with the
# user this trades away in-burst tracking accuracy only right at TCA on
# a fast high-elevation UHF pass (~170 Hz/s there vs. a few Hz/s
# typically), which is an acceptable trade for not stalling the audio.
_TX_UL_MIN_INTERVAL_S = 1.0

# GitHub Issue #26: same idea as _TX_UL_MIN_INTERVAL_S but for the satmode
# crossband DL (Main VFO) write while _tracking_through_tx() is True. DL's
# own 1 Hz delta threshold is unthrottled during TX, and on a slow-Doppler
# pass it can cross that threshold about once a second on its own -- roughly
# doubling total CAT occupancy on top of the throttled UL writes. Unlike UL
# (the live transmitted tone), DL corrections have no functional benefit
# during our own TX: Ft4Tab already discards audio captured during its own
# TX window instead of decoding it, so a several-second-stale DL only
# affects RX accuracy in the *next* RX period, not anything happening right
# now. A longer floor is fine here.
_TX_DL_MIN_INTERVAL_S = 3.0

# FT-991 / FT-991A / FT-991AM (Hamlib model 1035) Direct mode raw CAT path.
_FT991_DIRECT_MODEL_IDS: frozenset[int] = frozenset({1035})

# FT-991/FT-991A do not answer CAT while transmitting, and not for a short
# while after PTT is released either: in the 2026-10-05 RS-44 pass the first
# F sent 0.13 s after PTT off hung for 10 s (rigctld waited out Hamlib's
# 4 x 2 s retries), while writes resumed 0.5-0.6 s after PTT off went through.
# Doppler writes to these rigs therefore stay suspended this long after PTT off.
_FT991_POST_TX_SETTLE_S = 1.0

# IC-705 (Hamlib model 3085): Hamlib's set_split_vfo() intermittently rejects
# the call with "unsupported split" for this backend (confirmed live —
# same class of SWIG/binding flakiness as send_raw() and get_func()
# readbacks elsewhere in this file), so split ON/OFF is sent as a raw CI-V
# frame instead (C_CTL_SPLT=0x0F, S_SPLT_ON=0x01/S_SPLT_OFF=0x00), the same
# approach already used for FTX-1F/FT-991 above.
_IC705_MODEL_IDS: frozenset[int] = frozenset({3085})
_IC705_DEFAULT_CIV_ADDR = 0xA4

# IC-9700 factory-default CI-V address (Hamlib's own IC9700_priv_caps in
# rigs/icom/ic7300.c hard-codes 0xA2 as "default address"). _civ_addr_int()'s
# fallback (0x65) is documented as the IC-9100's default -- reusing it for an
# unconfigured IC-9700 civ_addr makes _send_sub_mode_civ_pyserial() send raw
# CI-V to the wrong address, which the rig never ACKs (confirmed live,
# GitHub Issue #16: Hamlib itself still succeeded because it resolves its
# own correct per-model default internally when civaddr is left unset, but
# our raw pyserial code has no equivalent per-model table and blindly used
# the shared IC-9100 fallback instead).
_IC9700_DEFAULT_CIV_ADDR = 0xA2

# FTX-1F CAT mode codes: MD P1 P2; where P1=0=MAIN, P1=1=SUB
_FTX1_MODE_CODES: dict[str, str] = {
    "FM": "4",
    "DIGITALVOICE": "4",
    "USB": "2",
    "SSB": "2",
    "BPSK": "2",
    "LSB": "1",
    "CW": "3",  # CW-U
    "CW-R": "7",  # CW-L
    "AM": "5",
    "USB-D": "C",  # DATA-USB (data mode, e.g. FT4 calling freqs)
    "LSB-D": "8",  # DATA-LSB
    # DATA-FM is "A" in the FTX-1 CAT manual (MD P2: A = DATA-FM, F = DATA-FM-N), like the
    # FT-991: terrestrial APRS, 1200 baud APRS digipeaters (AFSK) and 9k6/4k8 data signals.
    "FM-D": "A",
    "AFSK": "A",
    "GMSK": "A",
    "FSK": "A",
    "GFSK": "A",
}

# Icom CI-V C_SET_MODE (0x06) mode bytes, and whether the mode implies the
# separate DATA-mode flag (C_CTL_MEM/S_MEM_DATA_MODE, "1A 06") should be set.
# Used by HamlibDirectController._send_sub_mode_civ_pyserial() (GitHub Issue
# #16 — see that method's docstring).
_ICOM_CIV_MODE_CODES: dict[str, tuple[int, bool]] = {
    "FM": (0x05, False),
    "DIGITALVOICE": (0x05, False),
    "AFSK": (0x05, True),  # DATA-FM: 1200 baud APRS digipeaters (IC-9700 Sub only)
    "GMSK": (0x05, True),
    "FSK": (0x05, True),
    "GFSK": (0x05, True),
    "USB": (0x01, False),
    "SSB": (0x01, False),
    "BPSK": (0x01, False),
    "LSB": (0x00, False),
    "CW": (0x03, False),
    "CW-R": (0x07, False),
    "AM": (0x02, False),
    "USB-D": (0x01, True),  # DATA-USB (data mode, e.g. FT4 calling freqs)
    "LSB-D": (0x00, True),  # DATA-LSB
    "FM-D": (0x05, True),  # DATA-FM (e.g. terrestrial APRS)
}

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


class RigState(Enum):
    """Transceiver connection state."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    ERROR = "error"
    # Rotator only: the device could not be reached (adapter unplugged,
    # unpowered, rotctld down) or stopped answering mid-session. Distinct
    # from ERROR so the UI can show a plain "Not connected" instead of an
    # error — Autotrack runs with an omnidirectional antenna and no rotator
    # attached are routine, not faults.
    UNREACHABLE = "unreachable"


@dataclass
class RigInfo:
    """Information about the connected transceiver."""

    model_id: int
    model_name: str
    port: str
    baud_rate: int
    state: RigState = RigState.DISCONNECTED


@dataclass
class FrequencyState:
    """Current frequency and mode state."""

    freq_hz: float = 0.0
    mode: str = "FM"
    passband_hz: int = 0
    ctcss_tone: float = 0.0  # Hz (0.0 = off)
    dcs_code: int = 0  # 0 = off


@dataclass
class RotatorState:
    """Rotator state."""

    azimuth_deg: float = 0.0
    elevation_deg: float = 0.0
    is_moving: bool = False
    # True when the antenna is in the flipped pose (elevation > 90 deg on the
    # wire, see RotatorController.set_flip()). azimuth_deg is then expressed
    # in the controller's own frame, not the real-world bearing.
    flipped: bool = False


@dataclass
class VersionInfo:
    """Hamlib version information and update check result."""

    installed: str
    latest: str
    is_outdated: bool
    release_url: str = ""
    warning_message: str = field(default="", init=False)

    def __post_init__(self) -> None:
        if self.is_outdated:
            self.warning_message = (
                f"Hamlib {self.installed} is installed, "
                f"but {self.latest} is available. "
                f"Consider upgrading: {self.release_url}"
            )


class RigControlError(Exception):
    """Transceiver control error (raised on rigctld command failure or communication error)."""


def _check_rig_ok(rig: Any, what: str) -> None:
    """Raise RigControlError if the rig's last Hamlib call failed.

    IMPORTANT: Hamlib's Python (SWIG) binding does NOT return the C API's
    int status code from Rig methods -- open()/close()/set_freq()/
    set_mode()/set_func()/set_split_vfo() etc. all return None regardless
    of outcome (confirmed empirically against the bundled 4.7.1 build: a
    deliberately-failing open() that the C layer reports as
    "rig_open returning2(-2)" still yields `None` in Python). The actual
    result is written to the rig's `error_status` attribute (the Python
    exposure of the C API's per-Rig last-error field) and must be read
    from there immediately after each call instead of from the call's own
    return value.

    Call immediately after the Hamlib call whose outcome is being checked
    (error_status reflects only the most recent operation).
    """
    status = rig.error_status
    if status != 0:  # RIG_OK == 0
        raise RigControlError(f"{what} failed (Hamlib error {status})")


# GitHub Issue #26 diagnostic (temporary — remove once the FT4/Q65 TX
# "stretched transmission" root cause is confirmed or ruled out). See the
# comment on the satmode DL/UL set_freq() calls in
# HamlibDirectController._set_vfo_frequencies_locked() for the full
# rationale: the Hamlib Python (SWIG) binding is built without -threads,
# so these calls hold the GIL for their whole blocking CAT round-trip.
# Anything at or above this threshold is logged as a warning so a slow
# call stands out at a glance against the surrounding INFO-level noise;
# below it, INFO is enough to let the normal per-cycle cadence be seen.
_CAT_CALL_SLOW_MS = 80.0


def _log_cat_call_diag(duration_ms: float, msg: str, *args: object) -> None:
    """logger.info()/warning() a CAT call's own measured duration.

    `duration_ms` picks the log level only; the caller still passes it a
    second time inside `args` (for the message's own `%.0fms` formatting)
    exactly like a normal logger.info() call.
    """
    if duration_ms >= _CAT_CALL_SLOW_MS:
        logger.warning(msg, *args)
    else:
        logger.info(msg, *args)


# Diagnostics for 2026-10-12's "rig stops answering after a settings reload": every
# Direct controller that holds a Hamlib handle is listed here by port, so a second
# handle on the same serial port shows up in the log the moment it is opened.
_direct_handles_lock = threading.Lock()
_direct_handles: dict[int, str] = {}
_direct_next_id = 0


def _next_direct_id() -> int:
    global _direct_next_id
    with _direct_handles_lock:
        _direct_next_id += 1
        return _direct_next_id


_hamlib_trace_lock = threading.Lock()
_hamlib_file_trace_enabled = False
# FILE* handed to Hamlib by _open_trace_file_via_crt(); never closed, because
# Hamlib keeps writing to it for the lifetime of the process.
_hamlib_trace_crt_file: int | None = None


def _open_trace_file_via_crt(lib: Any, trace_path: str) -> bool:
    """Redirect Hamlib's debug stream to a file on builds without
    rig_set_debug_filename().

    The Windows Hamlib 4.7.2 DLL exports rig_set_debug_file(FILE*) but NOT
    rig_set_debug_filename() (confirmed on the shipped libhamlib-4.dll,
    GitHub Issue #33: no trace file was ever produced on Windows). The DLL is
    linked against msvcrt.dll, so a FILE* opened with that same CRT's
    _wfopen() is valid inside the DLL. The stream is made unbuffered so the
    trace survives a crash and can be copied while the app is still running.

    Returns True when the redirect is active.
    """
    global _hamlib_trace_crt_file
    if sys.platform != "win32" or not hasattr(lib, "rig_set_debug_file"):
        return False
    import ctypes

    crt = ctypes.CDLL("msvcrt")
    crt._wfopen.restype = ctypes.c_void_p
    crt._wfopen.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    crt.setvbuf.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_size_t]
    fp = crt._wfopen(trace_path, "w")
    if not fp:
        return False
    crt.setvbuf(fp, None, 4, 0)  # _IONBF
    lib.rig_set_debug_file.restype = ctypes.c_void_p
    lib.rig_set_debug_file.argtypes = [ctypes.c_void_p]
    lib.rig_set_debug_file(fp)
    _hamlib_trace_crt_file = fp
    return True


def _hamlib_trace_log_path() -> str | None:
    """Path to a TEMPORARY Hamlib CI-V trace log, next to fbsat59.log.

    Diagnostic for the still-unsolved Windows IC-9100 issue: rig.open()
    times out (Hamlib error -5) on every attempt even with a
    friend-verified-correct, matching-on-both-ends CI-V address (2026-07-20
    controlled test: same failure with A2/A2 and with A3/A3), and even
    with _open_rig_with_retry()'s 3 attempts -- so this is not the
    transient Windows COM-port timing glitch that function's docstring
    was written for; the real cause is still unknown.

    Remove this function, _hamlib_trace_lock, _hamlib_file_trace_enabled,
    and _hamlib_ensure_file_trace() once root-caused.
    """
    try:
        from platformdirs import user_log_dir

        log_dir = user_log_dir("fbsat59", "fbsat59")
        os.makedirs(log_dir, exist_ok=True)
        return os.path.join(log_dir, "hamlib_trace.log")
    except Exception:
        return None


def _find_hamlib_library_path() -> str | None:
    """Locate the actual bundled Hamlib shared library file on disk.

    Used only by _hamlib_ensure_file_trace() to get a full path for
    ctypes.CDLL(), instead of guessing a bare filename and relying on
    the OS's DLL/shared-library search path to resolve it -- confirmed
    live (2026-07-21) that neither "libhamlib-4.dll" nor "libhamlib.dll"
    matched this project's actual Windows bundle. fbsat59.spec collects
    every *.dll matched from the official Hamlib Windows release zip
    (the CI build script itself only pattern-matches "*hamlib*.dll"
    rather than hardcoding an exact name) into the PyInstaller bundle
    root, which for this project's onedir build may be nested under
    _internal/ next to the .exe (PyInstaller 6+ default) rather than
    directly beside it.

    Searches near wherever the already-imported Hamlib Python module
    itself was loaded from first (most reliable: DLL dependencies are
    normally co-located with the extension module that needs them, and
    main.py's os.add_dll_directory() calls assume exactly this), then
    falls back to a recursive search from the running executable's own
    directory.
    """
    import glob

    search_roots: list[str] = []
    with contextlib.suppress(Exception):
        import Hamlib as _H

        mod_file = getattr(_H, "__file__", None)
        if mod_file:
            search_roots.append(os.path.dirname(os.path.abspath(mod_file)))
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        search_roots.append(meipass)
    with contextlib.suppress(Exception):
        search_roots.append(os.path.dirname(os.path.abspath(sys.executable)))

    seen: set[str] = set()
    patterns = ("*hamlib*.dll", "*hamlib*.dylib", "libhamlib*.so*")
    for root in search_roots:
        if not root or root in seen or not os.path.isdir(root):
            continue
        seen.add(root)
        for pattern in patterns:
            for path in glob.glob(os.path.join(root, pattern)):
                return path
            for path in glob.glob(os.path.join(root, "**", pattern), recursive=True):
                return path
    return None


def _hamlib_ensure_file_trace() -> None:
    """Idempotently redirect Hamlib's own debug stream to
    hamlib_trace.log for the rest of the process's lifetime.

    First attempt (os.dup2() on the process's real stderr fd, around each
    open() call) confirmed live (2026-07-21, real IC-9100 on the
    developer's own Windows 11 PC) to create the file but capture zero
    actual Hamlib output -- only the empty header lines this code used to
    write. Root cause: the bundled Hamlib is built with MinGW GCC (see
    CLAUDE.md's Hamlib bundling notes) while the frozen app's Python
    interpreter uses MSVC's C runtime; on Windows each CRT keeps its own
    separate stdio/fd table, so Python's os.dup2() on "fd 2" only affects
    the MSVC CRT's own table and never reaches whatever the MinGW-built
    Hamlib DLL's C library considers its own `stderr` FILE*.

    Sidesteps this entirely via rig_set_debug_filename(const char*), a
    real exported Hamlib C API function (src/debug.c, HAMLIB_API) that
    Hamlib itself resolves with its own fopen() -- so the FILE* it uses
    is guaranteed to belong to the same CRT as the rig_debug() calls that
    write to it, no cross-CRT fd trickery needed. Not exposed by this
    build's SWIG Python binding (only rig_set_debug(level),
    rig_get_debug(), rig_set_debug_time_stamp(), add2debugmsgsave() are --
    confirmed by introspecting the actual bundled module), so called here
    via ctypes directly against the already-loaded Hamlib library instead.

    rig_debug_stream is a single process-wide global in Hamlib's C code
    (shared by every Rig object/thread), and rig_set_debug_filename()
    opens its target in "w" (truncate) mode -- so this must be called at
    most once per process, not once per open() attempt, or later calls
    would each wipe out the previous attempts' trace.
    """
    global _hamlib_file_trace_enabled
    if _hamlib_file_trace_enabled:
        return
    with _hamlib_trace_lock:
        if _hamlib_file_trace_enabled:  # re-check inside the lock
            return
        trace_path = _hamlib_trace_log_path()
        if trace_path is None:
            return
        # Hamlib truncates the file when it opens it: keep the previous run's trace
        # (2026-10-12: the trace of a 26 s CAT stall was lost to the next start).
        with contextlib.suppress(OSError):
            if os.path.getsize(trace_path) > 0:
                os.replace(trace_path, trace_path + ".prev")
        try:
            import ctypes

            with contextlib.suppress(Exception):
                import Hamlib as _H

                _H.rig_set_debug(_H.RIG_DEBUG_TRACE)
                # time stamps let the trace be lined up with fbsat59.log
                _H.rig_set_debug_time_stamp(1)

            # Bare guessed names ("libhamlib-4.dll", "libhamlib.dll")
            # confirmed live (2026-07-21) to NOT match this project's
            # actual Windows bundle -- fbsat59.spec places every
            # *.dll matched from the official Hamlib Windows release zip
            # (whatever its exact name turns out to be; the CI build
            # script itself only pattern-matches "*hamlib*.dll" rather
            # than hardcoding it) into the PyInstaller bundle root, which
            # for this project's onedir build is not necessarily right
            # next to the running .exe (PyInstaller 6+ defaults to a
            # nested _internal/ subdirectory). Search the filesystem for
            # the real file instead of guessing a bare name for ctypes'
            # DLL-search-path resolution.
            found_path = _find_hamlib_library_path()
            candidates = [found_path] if found_path else []
            if sys.platform == "win32":
                candidates += ["libhamlib-4.dll", "libhamlib.dll"]
            elif sys.platform == "darwin":
                candidates += ["libhamlib.4.dylib", "libhamlib.dylib"]
            else:
                candidates += ["libhamlib.so.4", "libhamlib.so"]

            # Python 3.8+ on Windows no longer searches PATH/CWD for a
            # loaded DLL's own dependencies unless the directory is
            # explicitly registered first -- confirmed live (2026-07-21):
            # _find_hamlib_library_path() correctly located the real file
            # (...\_internal\libhamlib-4.dll) yet ctypes.CDLL() on that
            # exact full path still failed, which "file not found" alone
            # cannot explain; a missing MinGW-runtime/libusb dependency
            # DLL sitting right next to it (in the same _internal/
            # directory, so not itself a location problem) is the likely
            # cause. main.py already does this for the normal `import
            # Hamlib` path elsewhere in the app, but that doesn't cover
            # this separate ctypes.CDLL() call.
            if sys.platform == "win32" and found_path:
                with contextlib.suppress(Exception):
                    os.add_dll_directory(os.path.dirname(found_path))  # type: ignore[attr-defined]

            lib = None
            last_load_error: Exception | None = None
            for name in candidates:
                try:
                    lib = ctypes.CDLL(name)
                    break
                except OSError as exc:
                    last_load_error = exc
            if lib is None:
                # POSIX only: None searches every already-loaded global
                # symbol table, a last-resort fallback if none of the
                # names above matched what's actually loaded.
                with contextlib.suppress(OSError):
                    lib = ctypes.CDLL(None)

            if lib is None:
                logger.warning(
                    "RigDirect: could not load Hamlib library via ctypes "
                    "(tried %s, last error: %s)",
                    candidates,
                    last_load_error,
                )
                return
            if not hasattr(lib, "rig_set_debug_filename"):
                if _open_trace_file_via_crt(lib, trace_path):
                    _hamlib_file_trace_enabled = True
                    logger.info(
                        "RigDirect: Hamlib debug trace redirected to %s (via CRT FILE*)",
                        trace_path,
                    )
                    return
                logger.warning(
                    "RigDirect: rig_set_debug_filename not found in Hamlib library (tried %s)",
                    candidates,
                )
                return

            lib.rig_set_debug_filename.restype = ctypes.c_void_p
            lib.rig_set_debug_filename.argtypes = [ctypes.c_char_p]
            lib.rig_set_debug_filename(trace_path.encode("utf-8", "replace"))
            _hamlib_file_trace_enabled = True
            logger.info("RigDirect: Hamlib debug trace redirected to %s", trace_path)
        except Exception as exc:
            logger.warning("RigDirect: _hamlib_ensure_file_trace failed: %s", exc)


def _open_rig_with_retry(
    rig: Any,
    what: str,
    attempts: int = 3,
    retry_delay: float = 1.0,
) -> None:
    """Open a freshly constructed Hamlib *rig* session, retrying on failure.

    Originally written for a Windows-specific timing quirk (see git log for
    the full account), but a 2026-07-20 controlled test (same rig.open()
    failure with a verified-matching CI-V address on both PC and rig, and
    with either A2/A2 or A3/A3) shows the address is not the issue and the
    retries alone do not resolve it either -- root cause still open. Kept
    as a real improvement regardless (Hamlib itself has zero retry for
    this specific failure -- see below). Also ensures Hamlib's own debug
    trace is being captured to hamlib_trace.log (see
    _hamlib_ensure_file_trace()) so a failure here can be diagnosed from
    what Hamlib actually sent/received on the wire.

      - For Icom rigs, rig.open() is not a bare port open -- it performs
        its own internal CI-V "echo status" probe (rigs/icom/icom.c
        icom_get_usb_echo_off(), sent as part of icom_rig_open()) and
        fails the *entire* open() immediately if that first probe times
        out, with NO retry inside Hamlib for this specific case (the one
        retry Hamlib does have only covers a later step, a follow-up
        get_freq call, not this initial echo probe).
      - On Windows specifically, src/serial.c's serial_open() does an
        extra CreateFile-based "is this port already in use" check
        immediately before the real open, so the real open is preceded by
        an extra open/close handle churn on the same port that a plain
        pyserial-based probe never goes through.
    """
    _hamlib_ensure_file_trace()
    last_status = 0
    for attempt in range(1, attempts + 1):
        rig.open()
        last_status = rig.error_status
        if last_status == 0:
            return
        logger.warning(
            "%s: open() attempt %d/%d failed (Hamlib error %d)%s",
            what,
            attempt,
            attempts,
            last_status,
            "" if attempt == attempts else ", retrying...",
        )
        if attempt < attempts:
            with contextlib.suppress(Exception):
                rig.close()
            time.sleep(retry_delay)
    # Release whatever the failed open() left behind so the caller can probe the ports.
    with contextlib.suppress(Exception):
        rig.close()
    raise RigControlError(f"{what} failed after {attempts} attempts (Hamlib error {last_status})")


# ---------------------------------------------------------------------------
# Abstract base class — RigController
# ---------------------------------------------------------------------------


def select_tx_rig(rig1: Any, rig2: Any) -> Any:
    """Return the rig that transmits (PTT, CTCSS).

    In a split setup the rig configured ``tx_only`` is the TX rig; otherwise
    (single rig, full duplex, or an RX-only Rig 2) it is Rig 1. SDR adapters
    carry no radio_type and are never chosen, as they cannot transmit.
    """
    for rig in (rig1, rig2):
        if rig is not None and getattr(rig, "_radio_type", "full_duplex") == "tx_only":
            return rig
    return rig1


class RigController(ABC):
    """
    Abstract base class for transceiver control.

    All public methods are thread-safe (protected by an internal lock).
    Called from both the Qt UI thread and the tracking background thread.
    """

    # Class-level default so subclasses that skip super().__init__() still work.
    _hold_ul: bool = False

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = RigState.DISCONNECTED
        self._freq_state = FrequencyState()
        self._ptt_active: bool = False  # set by set_ptt(); True for the whole TX window
        # Subset of _ptt_active: True only while a caller that asked for
        # freeze_doppler=True (the default) is transmitting. Tone modes
        # (FT4/Q65) pass False and keep tracking during TX -- see set_ptt().
        self._doppler_frozen: bool = False
        # time.monotonic() of the last set_ptt(False); see _ft991_cat_blocked().
        self._ptt_off_at: float = float("-inf")
        self._cat_probe_due: bool = False
        # FT4 ADC TX: leave the uplink alone (see set_hold_ul()).
        self._hold_ul: bool = False
        # How this rig is keyed (see rig.ptt): CAT (default), RTS, DTR or VOX.
        self._ptt_method: str = PTT_CAT
        self._ptt_port: str = ""
        # Why the last connect() failed, in words for the operator ("" when
        # unknown or connected). Set by HamlibDirectController (busy serial port).
        self.connect_hint: str = ""
        # UL frequency (Hz) most recently actually written via CAT. Redeclared
        # (same type) in each subclass's own __init__, which is where it is
        # actually maintained -- see the last_ul_hz property below.
        self._last_ul_hz: float | None = None

    def set_ptt_config(self, method: str, port: str = "") -> None:
        """Choose the PTT method (and serial port for RTS/DTR). Applies on the next connect()."""
        self._ptt_method = normalize_ptt_method(method)
        self._ptt_port = port.strip()

    @property
    def ptt_method(self) -> str:
        """The configured PTT method: "cat", "rts", "dtr" or "vox"."""
        return self._ptt_method

    @property
    def last_dl_hz(self) -> float | None:
        """The DL (downlink) frequency last written to the rig, or None before any write."""
        return getattr(self, "_last_dl_hz", None)

    @property
    def last_ul_hz(self) -> float | None:
        """The UL (uplink) frequency actually written to the rig via CAT.

        None until the first write after connect. Some rigs (FT-991, both
        NET and Direct mode) ignore CAT frequency writes while transmitting,
        so set_vfo_frequencies() deliberately skips the write -- and this
        value stays frozen -- for the whole TX window on those rigs. Used by
        FT4's TX-time residual Doppler correction (audio-tone based, see
        docs/hamlib.md) as the baseline the rig's VFO is actually sitting at.
        """
        return self._last_ul_hz

    @property
    def hold_ul(self) -> bool:
        """True while the uplink is deliberately left where it is (FT4 "ADC TX")."""
        return self._hold_ul

    def set_hold_ul(self, enabled: bool) -> None:
        """Stop (or resume) writing the uplink frequency from the Doppler loop.

        FT4's ADC TX corrects the Doppler drift over a burst in the audio tone,
        relative to ``last_ul_hz`` as it was when the burst was built. A rig that
        keeps tracking through TX (Icom, FTX-1F) would correct the same drift a
        second time, so the FT4 tab holds the uplink from the start of a
        transmission until the PTT is released. The downlink keeps tracking.
        """
        if enabled != self._hold_ul:
            logger.info("Rig: uplink hold %s", "ON" if enabled else "OFF")
        self._hold_ul = enabled

    def _held_ul(self, vfob_hz: float | None) -> float | None:
        """The uplink to write: the frozen last-written one while held, else *vfob_hz*.

        Substituting the frozen value (instead of dropping the uplink) keeps
        the caller's same-band / cross-band logic intact; the write thresholds
        then see no change and skip it.
        """
        last_ul = getattr(self, "_last_ul_hz", None)
        if self._hold_ul and vfob_hz is not None and last_ul is not None:
            return float(last_ul)
        return vfob_hz

    # -- Connection management --

    @abstractmethod
    def connect(self) -> bool:
        """Establish a connection. Returns True on success."""

    @abstractmethod
    def disconnect(self) -> None:
        """Disconnect."""

    @property
    def state(self) -> RigState:
        """Current connection state."""
        with self._lock:
            return self._state

    @property
    def is_connected(self) -> bool:
        """Whether currently connected."""
        return self.state == RigState.CONNECTED

    @property
    def is_satmode(self) -> bool:
        """True when the rig uses satmode (IC-9700/IC-9100 etc.). Overridden in subclasses."""
        return False

    @staticmethod
    def _freq_band(hz: float) -> str:
        """Return a coarse band label used for same-band detection."""
        if hz < 30e6:
            return "HF"
        if hz < 300e6:
            return "VHF"
        if hz < 3000e6:
            return "UHF"
        return "SHF"

    # -- Frequency and mode --

    @abstractmethod
    def set_frequency(self, freq_hz: float, vfo: str = "VFOA") -> bool:
        """Set the frequency in Hz."""

    @abstractmethod
    def get_frequency(self, vfo: str = "VFOA") -> float:
        """Return the current frequency in Hz. Returns -1.0 on error."""

    @abstractmethod
    def set_mode(self, mode: str, passband_hz: int = 0, vfo: str = "VFOA") -> bool:
        """Set the mode. mode is a SATNOGS format string ("FM", "SSB", etc.)."""

    @abstractmethod
    def get_mode(self, vfo: str = "VFOA") -> str:
        """Return the current mode as a SATNOGS format string."""

    # -- CTCSS / DCS tone --

    @abstractmethod
    def set_ctcss_tone(self, tone_hz: float) -> bool:
        """Set the CTCSS tone (0.0 to disable)."""

    @abstractmethod
    def set_dcs_code(self, code: int) -> bool:
        """Set the DCS code (0 to disable)."""

    # -- Custom CAT CTCSS --

    def send_ctcss_cat(  # noqa: B027
        self,
        tone_hz: float,
        cat_on_template: str,
        cat_off_template: str,
    ) -> None:
        """Send a custom CAT CTCSS command bypassing Hamlib's CTCSS API.

        Looks up tone_hz in CTCSS_TABLE to get the rig index, then formats
        cat_on_template with {tone=index} and splits on ';' to send each
        sub-command individually.  Sends cat_off_template when tone_hz <= 0
        or the tone is not in CTCSS_TABLE.  Default implementation is a no-op;
        subclasses override to send via their transport layer.
        """

    # -- VFO --

    @abstractmethod
    def set_vfo(self, vfo: str) -> bool:
        """Switch the active VFO ("VFOA" / "VFOB" / "Main" / "Sub")."""

    def set_vfo_frequencies(
        self,
        vfoa_hz: float | None,
        vfob_hz: float | None,
    ) -> bool:
        """Safely set the VFOA and VFOB frequencies.

        Can be overridden in subclasses. Default calls set_frequency sequentially.
        Returns False when not connected. Raises RigControlError on failure.
        """
        ok = True
        if vfoa_hz is not None:
            ok = self.set_frequency(vfoa_hz, "VFOA") and ok
        if vfob_hz is not None:
            ok = self.set_frequency(vfob_hz, "VFOB") and ok
        return ok

    def send_mode_only(self, dl_mode: str, ul_mode: str) -> None:
        """Set mode on both VFOs without affecting split state.

        Default implementation calls set_mode() for the downlink mode.
        Override in subclasses that support independent per-VFO mode setting.
        """
        self.set_mode(dl_mode)

    def apply_transponder_state(self, dl_mode: str, ul_mode: str, ctcss_hz: float) -> None:
        """Apply mode and CTCSS tone atomically on transponder selection.

        Default implementation calls send_mode_only then set_ctcss_tone
        sequentially in the calling thread.  Satmode subclasses (IC-9100,
        IC-9700 etc.) override this to avoid race conditions between the
        two operations.

        Called from a single background thread by main_window so that mode
        and CTCSS never interleave with each other or with Doppler updates.
        """
        self.send_mode_only(dl_mode, ul_mode)
        self.set_ctcss_tone(ctcss_hz)

    # -- PTT --

    def set_ptt(self, enabled: bool, *, freeze_doppler: bool = True) -> bool:
        """Key or un-key the transmitter via CAT.

        Returns True on success, False when not connected or not supported.
        Default implementation is a no-op that returns False.
        Subclasses that support CAT PTT must override this method.

        The base class manages ``_ptt_active`` / ``_doppler_frozen`` so that
        ``set_vfo_frequencies`` can decide whether to keep tracking during the
        TX window without each subclass needing to handle it separately.

        Args:
            enabled: True to key, False to un-key.
            freeze_doppler: When True (default), Doppler updates are suspended
                for the whole TX window. Right for short packet bursts (APRS,
                AX100 Digi, <2 s) where a mid-packet carrier jump would corrupt
                bits and the drift over the burst is negligible anyway.
                Long tone modes (FT4 ~5 s, Q65 up to 60 s) must pass False:
                their receivers track frequency, so continuous correction is
                strictly better, and freezing leaves the transmission smeared
                across hundreds of Hz near TCA (GitHub Issue #16).
        """
        self._ptt_active = enabled
        self._doppler_frozen = enabled and freeze_doppler
        if not enabled:
            self._ptt_off_at = time.monotonic()
            # The rig may stay deaf to CAT for seconds after a transmission (seen
            # 2026-10-10: rigctld timed out 3 s after PTT-off): the next slot-sync
            # CAT access must first see it answer again.
            self._cat_probe_due = True
        return False

    def _tracking_through_tx(self) -> bool:
        """True while we are transmitting *and* still Doppler-tracking.

        Only tone modes (FT4/Q65) get here, via set_ptt(freeze_doppler=False).
        Used to tighten the uplink write threshold for the duration of the
        transmission, when the uplink is genuinely on the air.
        """
        return self._ptt_active and not self._doppler_frozen

    def _ft991_cat_blocked(self) -> bool:
        """True while an FT-991/FT-991A cannot be sent CAT writes.

        Only the FT-991 branches call this (NET ``ctcss_method == "ft991"``,
        Direct model 1035); every other rig keeps its own behaviour. Blocked
        while transmitting with tracking, and for _FT991_POST_TX_SETTLE_S after
        PTT is released.
        """
        return (
            self._tracking_through_tx()
            or time.monotonic() - self._ptt_off_at < _FT991_POST_TX_SETTLE_S
        )

    def _slot_cat_blocked(self) -> bool:
        """True while slot-synchronous CAT must not be sent to this rig.

        The FT-991 ignores CAT while keyed and for a moment afterwards, and the same
        is assumed for the other rigs (IC-705 ...). Only the FTX-1 is known to keep
        answering CAT through a transmission (confirmed 2026-09-30), so for it
        nothing is blocked here -- the FT4 tab still leaves transmit periods alone.
        Subclasses answer for the rigs they drive.
        """
        return False

    # -- Utilities --

    @abstractmethod
    def get_rig_info(self) -> RigInfo | None:
        """Return connected rig info, or None when not connected."""

    def _mode_to_hamlib(self, mode: str) -> int:
        """Convert a SATNOGS mode string to a Hamlib constant. Unknown modes fall back to FM."""
        return MODE_MAP.get(mode, MODE_MAP["FM"])

    def _hamlib_to_mode(self, hamlib_mode: int) -> str:
        """Convert a Hamlib mode constant to a SATNOGS mode string."""
        reverse = {v: k for k, v in MODE_MAP.items()}
        return reverse.get(hamlib_mode, "FM")


# ---------------------------------------------------------------------------
# HamlibDirectController
# ---------------------------------------------------------------------------


def release_superseded_direct(old: object, new: object) -> bool:
    """Close a Hamlib Direct controller that a settings reload has replaced.

    Rig Settings > OK builds a brand-new controller and reconnects it; the old one
    used to be dropped still open. Python freed it later, and Hamlib's close then
    wrote the serial port's ORIGINAL settings back onto the port the new controller
    had just opened ("ser_close: restoring options"), so the new handle got no
    answers and every CAT call blocked all threads for 26 s (2026-10-12). Closing the
    old one first, before the new one connects, restores the port in the right order.

    Returns True if *old* was closed here.
    """
    if old is None or old is new or not isinstance(old, HamlibDirectController):
        return False
    if not old.is_connected:
        return False
    logger.info("Closing the superseded Hamlib controller first: %s", old.diag_state())
    try:
        old.disconnect()
    except Exception as exc:
        logger.warning("Closing the superseded Hamlib controller failed: %s", exc)
        return False
    return True


class HamlibDirectController(RigController):
    """
    Transceiver controller that connects directly to a serial port via python-hamlib.

    Falls back to mock mode when Hamlib is not installed.
    """

    def __init__(
        self,
        model_id: int,
        port: str,
        baud_rate: int = 9600,
        data_bits: int = 8,
        stop_bits: int = 1,
        handshake: str = "None",
        civ_addr: str = "",
        radio_type: str = "full_duplex",
    ) -> None:
        """
        Args:
            model_id:  Hamlib rig model ID (e.g. IC-9700 = 3081)
            port:      Serial port ("/dev/ttyUSB0", "COM3", etc.)
            baud_rate: Baud rate
            data_bits: Data bits
            stop_bits: Stop bits
            handshake: Flow control ("None", "XONXOFF", "Hardware")
            civ_addr:  CI-V address override for Icom rigs (e.g. "0x65").
                       Empty string uses Hamlib's default for the model.
            radio_type: "full_duplex" (default) / "rx_only" (DL only) /
                       "tx_only" (UL only), same meaning as HamlibNetController.
        """
        super().__init__()
        self._radio_type = radio_type
        self._model_id = model_id
        self._port = port
        self._baud_rate = baud_rate
        self._data_bits = data_bits
        self._stop_bits = stop_bits
        self._handshake = handshake
        self._civ_addr = civ_addr.strip()
        self._rig: Any = None  # Hamlib.Rig instance or _MockRig
        self._hamlib: Any = None  # Hamlib module, set lazily in connect()
        self._last_dl_hz: float | None = None
        self._last_dl_update_time: float = 0.0
        self._last_ul_hz: float | None = None
        self._last_ul_update_time: float = 0.0
        # IC-910H only (_SATMODE_UL_SUB_SELECT_FALLBACK): which UL write method
        # worked on this rig -- "tx" (set_freq(VFO_TX)) or "sub_select".
        # None until the first UL write has been probed.
        self._ul_write_method: str | None = None
        # Which VFO our own last cross-band satmode write attempt (DL or UL)
        # left the rig's Hamlib-tracked "current VFO" on -- see
        # last_written_vfo_is_main(). Not maintained for same-band/non-satmode
        # writes (those don't feed the Lock read-skip logic).
        self._last_written_vfo: str | None = None
        # _ptt_active / _doppler_frozen are initialised by RigController.__init__().
        # Newest DL/UL pair handed to set_vfo_frequencies(), written or not --
        # replayed by _flush_pending_frequencies() just before a tone mode keys up.
        self._pending_dl_hz: float | None = None
        self._pending_ul_hz: float | None = None
        # A TX-only rig is treated as plain simplex even when the model has a
        # satmode (e.g. IC-9700 as the UL rig in a Rig 1 / Rig 2 split).
        self._satmode: bool = model_id in _SATMODE_RIG_IDS and radio_type != "tx_only"
        # RTS/DTR keyed by the app's own pyserial line instead of Hamlib (see
        # _uses_pyserial_ptt()); held open from connect() until disconnect().
        self._ptt_line: SerialPttLine | None = None
        # True while IC-9100/9700 satmode is actually active on the rig.
        # Dynamically toggled: same-band pairs (V/V, U/U) use normal split
        # because IC-9100 satmode always assigns Main/Sub to different bands.
        self._satmode_active: bool = False
        self._current_dl_mode: str = ""  # updated by apply_transponder_state
        self._current_ul_mode: str = ""  # updated by apply_transponder_state
        self._current_ctcss_hz: float = 0.0  # updated by apply_transponder_state
        # Serialises multi-step rig command sequences (VFO switch + CTCSS etc.)
        # so they never interleave with the Doppler cycle's set_vfo_frequencies.
        #
        # GitHub Issue #26: an RLock (not a plain Lock), because internal call
        # chains re-enter it on the *same* thread -- e.g. _set_vfo_frequencies_
        # locked() (lock held) -> _satmode_exit() -> self.set_mode(), and
        # set_mode() now also takes this lock (see below). A plain Lock would
        # deadlock there; RLock lets the owning thread re-acquire it while
        # still fully excluding other threads, which is the property that
        # actually matters once Hamlib's Python binding is built with SWIG's
        # -threads (releases the GIL for the duration of a blocking CAT call,
        # so two threads could otherwise race on the same rig handle/serial
        # port -- see the public CAT-call methods below, all of which now
        # take this lock for that reason).
        self._rig_cmd_lock = threading.RLock()
        # FT4 ADC RX: the per-second Doppler loop is replaced by writes made once
        # per period (see set_slot_sync()). FT-991/FT-991A only.
        self._slot_sync: bool = False
        self._diag_id = _next_direct_id()
        # Prevents _apply_ctcss_civ (pyserial) and connect() (Hamlib rig.open())
        # from opening the serial port simultaneously.
        self._port_lock = threading.Lock()
        # Last CTCSS tone set for satmode rigs (Hz). Re-applied in _satmode_enter.
        self._ctcss_tone_hz: float = 0.0
        # Transponder DL/UL frequencies stored at selection time for Stage-1 freq
        # pre-write in _apply_mode_and_ctcss_hamlib (IC-9100/9700 SAT mode anchor).
        self._transponder_dl_hz: float | None = None
        self._transponder_ul_hz: float | None = None
        # Stage-2 flag: after first UL write post-connect, re-send mode/CTCSS to
        # confirm correct VFO assignment once SAT mode band anchor is locked.
        self._pending_mode_ctcss: bool = False
        # True while the Stage-2 resend runs (see _set_vfo_frequencies_locked()).
        self._stage2_running: bool = False
        # Specific reason the last _apply_mode_and_ctcss_hamlib() call failed
        # (set on exception, read by apply_transponder_state() so the
        # RigControlError it raises carries a useful message instead of a
        # generic "apply failed").
        self._last_hamlib_error: str | None = None

    # -- Connection management --

    @property
    def is_satmode(self) -> bool:
        """True when this rig uses satmode (model_id in _SATMODE_RIG_IDS)."""
        return self._satmode

    def last_written_vfo_is_main(self) -> bool:
        """True if our own last cross-band satmode write (DL or UL) left the
        rig's Hamlib-tracked "current VFO" on Main -- False if it was Sub, or
        if nothing has been written yet (unknown, treated as unsafe).

        Used by the Lock (dial feedback) read for satmode Direct mode to
        decide whether it's safe to call get_frequency("Main") this cycle
        without risking an internal Hamlib VFO switch: for a rig with
        targetable_vfo == 0 (e.g. IC-9100), Hamlib's generic rig_get_freq()/
        rig_set_freq() each independently fall back to switching the active
        VFO whenever the requested VFO doesn't already match the current
        one -- and the cross-band satmode write path never restores Main
        after writing UL (confirmed live, 2026-07-22: this is exactly where
        a "Python not responding" hang was reproduced). Skipping the read
        for the one cycle right after a UL write avoids ever exercising that
        switch from the Lock read side, without touching the write path at
        all -- DL gets rewritten almost every cycle anyway, so this flips
        back to Main within about one Doppler cycle.
        """
        return self._last_written_vfo == "Main"

    def connect(self) -> bool:
        """Connect to the serial port."""
        with self._lock:
            if self._state == RigState.CONNECTED:
                return True
            self._state = RigState.CONNECTING
        self.connect_hint = ""

        try:
            if HAMLIB_AVAILABLE:
                import Hamlib as _H  # lazy — avoids Qt TLS collision at startup

                self._hamlib = _H
                rig = _H.Rig(self._model_id)
                # Hamlib 4.x: rigport is a SwigPyObject with no Python attributes;
                # use set_conf() instead of the old rig.state.rigport.pathname API.
                rig.set_conf("rig_pathname", self._port)
                rig.set_conf("serial_speed", str(self._baud_rate))
                rig.set_conf("data_bits", str(self._data_bits))
                rig.set_conf("stop_bits", str(self._stop_bits))
                if self._ptt_method in PTT_LINE_METHODS:
                    if not self._ptt_port:
                        logger.error(
                            "RigDirect: PTT method %s needs a PTT port (Rig Settings > PTT)",
                            self._ptt_method.upper(),
                        )
                        with self._lock:
                            self._state = RigState.ERROR
                        return False
                    if self._uses_pyserial_ptt():
                        # The app drives the line itself (opened after connect).
                        logger.info(
                            "RigDirect: PTT via %s on %s (pyserial)",
                            self._ptt_method.upper(),
                            self._ptt_port,
                        )
                    else:
                        # Hamlib drives the line itself. The port may be the CAT
                        # port (typical for Icom USB) -- Hamlib shares it.
                        rig.set_conf("ptt_type", "RTS" if self._ptt_method == PTT_RTS else "DTR")
                        rig.set_conf("ptt_pathname", self._ptt_port)
                        logger.info(
                            "RigDirect: PTT via %s on %s", self._ptt_method.upper(), self._ptt_port
                        )
                if self._civ_addr:
                    addr = normalize_civ_addr(self._civ_addr)
                    rig.set_conf("civaddr", addr)
                    logger.info("RigDirect: CI-V address set to %s", addr)
                if self._satmode and hasattr(_H, "RIG_FUNC_SATMODE"):
                    # Satmode rigs: open once, send set_func(SATMODE, 1) so Hamlib
                    # uses the correct CI-V per model (16 5A for IC-9100/9700,
                    # 1A 07 for IC-910H), then close and reopen.  On the second
                    # open Hamlib reads satmode=1 and sets cache->satmode=1,
                    # which allows set_freq(VFO_TX) for UL writes.
                    #
                    # Delays here are deliberately more generous than the
                    # ~0.1-0.3s that sufficed in Linux testing: reopening a
                    # COM port too soon after closing it is a known source of
                    # silent failures on Windows USB-serial drivers, and
                    # unlike the per-second Doppler write loop this sequence
                    # only runs once per Connect click, so extra settling
                    # time is cheap. Each step's outcome (rig.error_status,
                    # NOT the call's own return value -- see _check_rig_ok())
                    # is also checked now (raises RigControlError on failure)
                    # so a failure here surfaces to the status bar instead of
                    # leaving the rig silently un-configured.
                    #
                    # Receive-only transponder (downlink, no uplink: e.g. the
                    # ISS SSTV downlink): leave SAT mode instead of entering it
                    # (the rig keeps the previous SAT state otherwise) and turn
                    # split off. GitHub Issue #36.
                    rx_only = self._transponder_is_rx_only()
                    # A same-band pair (V/V, U/U) also never uses SAT mode, so do not
                    # enter it just to leave it again (visible SAT flicker).
                    leave_sat = rx_only or self._transponder_is_same_band()
                    # Wait for any in-flight disconnected-state mode/CTCSS write
                    # (it holds _port_lock while it has COM open); opening the
                    # port concurrently made Connect fail with "COM is in use"
                    # (Issue #37).
                    with self._port_lock:
                        _open_rig_with_retry(rig, "RigDirect satmode entry: open()")
                    time.sleep(0.5)
                    rig.set_func(_H.RIG_FUNC_SATMODE, 0 if leave_sat else 1)
                    _check_rig_ok(rig, "RigDirect satmode entry: set_func(SATMODE)")
                    time.sleep(0.2)
                    rig.close()
                    time.sleep(0.3)
                    if rx_only and self._model_id in _SATMODE_USE_VFO_SUB:
                        # IC-9700: Hamlib's set_split_vfo() is unreliable (Issue #35),
                        # so turn split off with a raw CI-V frame while the port is free.
                        with self._port_lock:
                            self._send_split_off_civ_pyserial()
                        time.sleep(0.3)
                with self._port_lock:
                    _open_rig_with_retry(rig, "RigDirect: reopen after satmode entry")
                    # IC-9700 does not correctly read back satmode=1 during open(),
                    # leaving cache->satmode=0.  A second set_func call after open()
                    # forces cache->satmode=1 so that VFO_MAIN/VFO_SUB are routed
                    # correctly for subsequent set_freq / set_mode calls.
                    # IC-9100/IC-910H/IC-821H must NOT receive this extra call —
                    # sending set_func(SATMODE,1) twice breaks those rigs (confirmed).
                    if (
                        self._satmode
                        and self._model_id in _SATMODE_USE_VFO_SUB
                        and not self._transponder_is_rx_only()
                        and not self._transponder_is_same_band()
                    ):
                        time.sleep(0.2)
                        rig.set_func(_H.RIG_FUNC_SATMODE, 1)
                        _check_rig_ok(rig, "RigDirect: IC-9700 extra set_func(SATMODE,1)")
                        time.sleep(0.2)
                        logger.info("RigDirect: IC-9700 extra set_func(SATMODE,1) to fix cache")
                self._rig = rig
            else:
                self._rig = _MockRig(self._model_id)

            self._last_dl_hz = None
            self._last_dl_update_time = 0.0
            self._last_ul_hz = None
            self._last_ul_update_time = 0.0
            self._last_written_vfo = None
            self._init_split()

            with self._lock:
                self._state = RigState.CONNECTED
            logger.info("RigDirect: connected to %s (model %d)", self._port, self._model_id)
            self._diag_register_handle()
            self._open_ptt_line()
            return True

        except Exception as exc:
            with self._lock:
                self._state = RigState.ERROR
            logger.error("RigDirect: connect failed — %s", exc)
            # Hamlib reports every open failure as the same I/O error; find out
            # whether another program holds the CAT or the RTS/DTR PTT port.
            ports = [self._port]
            if self._ptt_method in PTT_LINE_METHODS:
                ports.append(self._ptt_port)
            try:
                self.connect_hint = busy_port_hint(ports)
            except Exception:
                logger.exception("RigDirect: serial port probe failed")
            if self.connect_hint:
                logger.warning("RigDirect: %s", self.connect_hint)
            return False

    def _uses_pyserial_ptt(self) -> bool:
        """True when RTS/DTR PTT is keyed by our own pyserial line, not by Hamlib.

        Only for Icom SAT-mode rigs (IC-9100/9700/910H/821H) whose PTT port is a
        different port from CAT. On Windows an IC-9700 with PTT=RTS on its second
        USB COM port never finished Hamlib's open() (error -5, GitHub report
        2026-10) although the app's own Test PTT opened and keyed that same port
        through pyserial. A PTT port equal to the CAT port cannot be opened
        twice, so that case stays with Hamlib.
        """
        return (
            self._ptt_method in PTT_LINE_METHODS
            and self._satmode
            and bool(self._ptt_port)
            and self._ptt_port.strip().upper() != self._port.strip().upper()
        )

    def _open_ptt_line(self) -> None:
        """Open the pyserial PTT port (no-op unless _uses_pyserial_ptt()).

        A failure does not drop the rig connection (Doppler/RX keep working);
        set_ptt(True) then fails, which aborts a transmission with a clear
        "PTT command failed" message instead of transmitting unkeyed.
        """
        self._close_ptt_line()
        if not self._uses_pyserial_ptt():
            return
        line = SerialPttLine(self._ptt_port, self._ptt_method)
        if line.open(count_holders=False):
            self._ptt_line = line
        else:
            self.connect_hint = busy_port_hint([self._ptt_port]) or self.connect_hint
            if self.connect_hint:
                logger.warning("RigDirect: %s", self.connect_hint)

    def _close_ptt_line(self) -> None:
        line, self._ptt_line = self._ptt_line, None
        if line is not None:
            line.close()

    def disconnect(self) -> None:
        """Disconnect from the serial port."""
        with self._lock:
            if self._state == RigState.DISCONNECTED:
                self._close_ptt_line()
                return
        self._close_ptt_line()
        try:
            if self._rig is not None:
                self._rig.close()
        except Exception as exc:
            logger.warning("RigDirect: disconnect error — %s", exc)
        finally:
            self._rig = None
            self._hamlib = None
            self._last_dl_hz = None
            self._last_dl_update_time = 0.0
            self._last_ul_hz = None
            self._last_written_vfo = None
            with self._lock:
                self._state = RigState.DISCONNECTED
            self._diag_unregister_handle()

    # -- Diagnostics: who holds a Hamlib handle on the serial port --

    def _diag_register_handle(self) -> None:
        with _direct_handles_lock:
            others = sorted(i for i, p in _direct_handles.items() if p == self._port)
            _direct_handles[self._diag_id] = self._port
        msg = "RigDirect#%d: Hamlib handle OPEN on %s; other handles open on the same port: %s"
        (logger.warning if others else logger.info)(
            msg, self._diag_id, self._port, [f"#{i}" for i in others] or "none"
        )

    def _diag_unregister_handle(self) -> None:
        with _direct_handles_lock:
            had = _direct_handles.pop(self._diag_id, None)
        if had is not None:
            logger.info("RigDirect#%d: Hamlib handle CLOSED on %s", self._diag_id, self._port)

    def diag_state(self) -> str:
        """One line describing this controller for the logs (identity, port, state)."""
        with self._lock:
            state = self._state.name
        with _direct_handles_lock:
            listed = self._diag_id in _direct_handles
        return (
            f"RigDirect#{self._diag_id} port={self._port} state={state} "
            f"hamlib_handle_open={self._rig is not None} listed={listed} "
            f"slot_sync={self._slot_sync}"
        )

    # -- Frequency and mode --

    def set_frequency(self, freq_hz: float, vfo: str = "VFOA") -> bool:
        """Set the frequency in Hz."""
        if not self.is_connected or self._rig is None:
            return False
        try:
            # GitHub Issue #26: serialised through _rig_cmd_lock (an RLock)
            # so this can never race with a concurrent Doppler-cycle write on
            # the same rig handle now that Hamlib's SWIG binding releases the
            # GIL during a blocking CAT call (-threads).
            with self._rig_cmd_lock:
                hamlib_vfo = self._vfo_str_to_const(vfo)
                self._rig.set_freq(hamlib_vfo, freq_hz)
            with self._lock:
                self._freq_state.freq_hz = freq_hz
            return True
        except Exception as exc:
            logger.error("RigDirect.set_frequency: %s", exc)
            return False

    # -- Slot-synchronous CAT (FT4 ADC RX) --

    @property
    def supports_slot_sync(self) -> bool:
        """True for an FT-991/FT-991A, FTX-1F, IC-705 or an Icom SAT-mode rig (full duplex)."""
        if self._radio_type != "full_duplex":
            return False
        if self._model_id in (_FT991_DIRECT_MODEL_IDS | _FTX1_MODEL_IDS | _IC705_MODEL_IDS):
            return True
        if self._model_id in _SATMODE_RIG_IDS:
            # IC-9100 / IC-910H / IC-821H / IC-9700: cross-band SAT mode only (FT4 is
            # not used on same-band pairs, which make the rig leave SAT mode -- a
            # different path), and only once the Stage-2 mode/CTCSS resend that the
            # per-second loop runs after the first uplink write has completed.
            return (
                self._satmode
                and self._satmode_active
                and not self._transponder_is_same_band()
                and not self._stage2_pending()
            )
        return False

    def _transponder_is_same_band(self) -> bool:
        """True when the selected transponder's DL and UL are in the same band."""
        return (
            self._transponder_dl_hz is not None
            and self._transponder_ul_hz is not None
            and self._freq_band(self._transponder_dl_hz) == self._freq_band(self._transponder_ul_hz)
        )

    def _transponder_is_rx_only(self) -> bool:
        """True for a satmode rig when the selected transponder has a downlink but no uplink.

        A receive-only transmitter (e.g. the ISS SSTV downlink) needs neither SAT mode nor
        split: the rig is put on a plain VFO-A receive channel instead.
        """
        return (
            self._satmode
            and self._transponder_dl_hz is not None
            and self._transponder_ul_hz is None
        )

    def _stage2_pending(self) -> bool:
        """True from transponder selection until the Stage-2 resend has completed."""
        return self._pending_mode_ctcss or self._stage2_running

    @property
    def slot_ul_before_dl(self) -> bool:
        """SAT-mode rigs: write the uplink first so the last write leaves the rig on Main.

        Reading Main right after a Sub write makes the Icom backend switch VFOs
        internally, which hung the app once (see last_written_vfo_is_main()).
        """
        return self._satmode

    @property
    def slot_sync(self) -> bool:
        """Whether the per-second Doppler writes are suspended for slot-synchronous writes.

        Also False as soon as the rig no longer qualifies (a SAT-mode rig switched to a
        same-band pair or reselected, so Stage 2 is due again): tracking is never left silent.
        """
        return self._slot_sync and self.supports_slot_sync

    def set_slot_sync(self, enabled: bool) -> None:
        """Turn slot-synchronous mode on/off (ignored on rigs that do not support it)."""
        enabled = enabled and self.supports_slot_sync
        if enabled != self._slot_sync:
            logger.info("RigDirect: slot-synchronous CAT %s", "ON" if enabled else "OFF")
        self._slot_sync = enabled

    def _slot_cat_blocked(self) -> bool:
        # FT-991 ignores CAT while keyed; for every other rig except the FTX-1 the same
        # is assumed (IC-705 included), as nothing says otherwise.
        return self._model_id not in _FTX1_MODEL_IDS and self._ft991_cat_blocked()

    @property
    def cat_blocked(self) -> bool:
        """True while the rig would not answer CAT (an FT-991 that is keyed or just was)."""
        return self._slot_cat_blocked()

    def _write_once(
        self, which: str, hz: float, still_ok: Callable[[], bool] | None = None
    ) -> bool:
        """One DL ("F", Hamlib set_freq on VFO-A) or UL ("I") write.

        False when blocked, disconnected, late (*still_ok* is evaluated under the
        command lock right before sending) or rejected. The FT-991 uplink goes out
        as the raw CAT FB command, as in the per-second loop (Hamlib's
        set_split_freq is not implemented for it and a raw write has no
        acknowledgement); the FTX-1 uplink is a Hamlib set_freq on VFO-B.
        """
        if not self.is_connected or self._rig is None or self._slot_cat_blocked():
            return False
        t0 = time.monotonic()
        try:
            with self._rig_cmd_lock:
                if self._slot_cat_blocked():
                    return False
                if still_ok is not None and not still_ok():
                    logger.info(
                        "RigDirect: slot write %s %d skipped (window closed)", which, int(hz)
                    )
                    return False
                t0 = time.monotonic()
                if which == "F" and self._satmode:
                    # Icom SAT mode, as in the per-second loop's cross-band branch.
                    self._rig.set_freq(self._vfo_str_to_const("Main"), int(hz))
                    _check_rig_ok(self._rig, "slot DL set_freq(MAIN)")
                    self._last_written_vfo = "Main"
                elif which == "F":
                    self._rig.set_freq(self._vfo_str_to_const("VFOA"), int(hz))
                    _check_rig_ok(self._rig, "slot DL set_freq(VFOA)")
                elif self._satmode:
                    # IC-9700 needs RIG_VFO_SUB, the others RIG_VFO_TX (see
                    # _SATMODE_USE_VFO_SUB).
                    vfo_name = "Sub" if self._model_id in _SATMODE_USE_VFO_SUB else "TX"
                    self._rig.set_freq(self._vfo_str_to_const(vfo_name), int(hz))
                    _check_rig_ok(self._rig, "slot UL set_freq(VFO_TX/SUB)")
                    self._last_written_vfo = "Sub"
                elif self._model_id in _FTX1_MODEL_IDS:
                    # Plain Hamlib write to VFO-B, as in the per-second loop; no
                    # VFO select is ever sent (it would move TX back to Main).
                    self._rig.set_freq(self._vfo_str_to_const("VFOB"), int(hz))
                    _check_rig_ok(self._rig, "slot UL set_freq(VFOB)")
                elif self._model_id in _IC705_MODEL_IDS:
                    # Same sequence as the per-second loop's generic branch: the Icom
                    # backend leaves its current VFO on VFO-B after this write, which
                    # would move reception to the uplink (or swap TX/RX), so VFO-A is
                    # selected again. The 0.05 s gap is there because Icom rigs drop
                    # closely spaced CI-V frames.
                    self._rig.set_freq(self._vfo_str_to_const("VFOB"), int(hz))
                    _check_rig_ok(self._rig, "slot UL set_freq(VFOB)")
                    time.sleep(0.05)
                    self._rig.set_vfo(self._vfo_str_to_const("VFOA"))
                else:
                    import os as _os

                    fd = _os.open(self._port, _os.O_WRONLY | _os.O_NOCTTY | _os.O_NONBLOCK)
                    try:
                        _os.write(fd, f"FB{int(hz):09d};".encode())
                    finally:
                        _os.close(fd)
        except Exception as exc:
            ms = (time.monotonic() - t0) * 1000.0
            logger.warning(
                "RigDirect#%d: slot write %s %d failed after %.0f ms: %s%s",
                self._diag_id,
                which,
                int(hz),
                ms,
                exc,
                " (every Python thread was blocked meanwhile)" if ms > 500 else "",
            )
            return False
        ms = (time.monotonic() - t0) * 1000.0
        (logger.warning if ms >= 300 else logger.info)(
            "RigDirect#%d: slot write %s %d -> ok (%.0f ms)", self._diag_id, which, int(hz), ms
        )
        return True

    def write_dl_hz(self, hz: float, still_ok: Callable[[], bool] | None = None) -> bool:
        """Write the downlink (VFO-A) once. Returns True when Hamlib accepted it."""
        ok = self._write_once("F", hz, still_ok)
        if ok:
            self._last_dl_hz = hz
            with self._lock:
                self._freq_state.freq_hz = hz
        return ok

    def write_ul_hz(self, hz: float, still_ok: Callable[[], bool] | None = None) -> bool:
        """Write the uplink (VFO-B) once. Returns True when the command was sent."""
        ok = self._write_once("I", hz, still_ok)
        if ok:
            self._last_ul_hz = hz
            self._last_ul_update_time = time.monotonic()
        return ok

    def read_dial_hz(
        self, still_ok: Callable[[], bool] | None = None
    ) -> tuple[float | None, float | None]:
        """(downlink, None): the dial as the radio reports it; the uplink is not read back."""
        if not self.is_connected or self._slot_cat_blocked():
            return None, None
        if still_ok is not None and not still_ok():
            return None, None
        if self._satmode and not self.last_written_vfo_is_main():
            # The Icom backend switches VFOs itself when asked for Main right after a
            # Sub write -- the one place a hang was reproduced; skip this read.
            return None, None
        t0 = time.monotonic()
        dl = self.get_frequency("Main" if self._satmode else "VFOA")
        ms = (time.monotonic() - t0) * 1000.0
        if ms >= 300 or dl <= 0:
            logger.warning(
                "RigDirect#%d: dial read-back took %.0f ms, result %.0f", self._diag_id, ms, dl
            )
        return (dl if dl > 0 else None), None

    def read_mode_name(self, still_ok: Callable[[], bool] | None = None) -> str | None:
        """The receive VFO's mode as a Hamlib name (e.g. "PKTUSB"), or None.

        *still_ok* is the caller's window: nothing is sent once it has closed.
        """
        if not self.is_connected or self._rig is None or self._slot_cat_blocked():
            return None
        if still_ok is not None and not still_ok():
            return None
        if self._satmode and not self.last_written_vfo_is_main():
            return None  # see read_dial_hz()
        try:
            with self._rig_cmd_lock:
                if still_ok is not None and not still_ok():
                    return None
                t0 = time.monotonic()
                rx_vfo = "Main" if self._satmode else "VFOA"
                mode, _width = self._rig.get_mode(self._vfo_str_to_const(rx_vfo))
                ms = (time.monotonic() - t0) * 1000.0
                if ms >= 300:
                    logger.warning("RigDirect#%d: mode read took %.0f ms", self._diag_id, ms)
            hamlib = self._hamlib
            name = hamlib.rig_strrmode(mode) if hamlib is not None else None
            return str(name).strip() or None if name is not None else None
        except Exception as exc:
            logger.info("RigDirect: mode read-back failed: %s", exc)
            return None

    def get_frequency(self, vfo: str = "VFOA") -> float:
        """Return the current frequency in Hz.

        Serialised through _rig_cmd_lock, the same lock set_vfo_frequencies()
        holds, so a Lock (dial feedback) read never interleaves on the wire
        with a concurrent write (e.g. a user-triggered mode/CTCSS change).
        """
        if not self.is_connected or self._rig is None:
            return -1.0
        try:
            with self._rig_cmd_lock:
                hamlib_vfo = self._vfo_str_to_const(vfo)
                return float(self._rig.get_freq(hamlib_vfo))
        except Exception as exc:
            logger.error("RigDirect.get_frequency: %s", exc)
            return -1.0

    def set_mode(self, mode: str, passband_hz: int = 0, vfo: str = "VFOA") -> bool:
        """Set the mode and passband."""
        if not self.is_connected or self._rig is None:
            return False
        try:
            # GitHub Issue #26: see set_frequency() above. _rig_cmd_lock is an
            # RLock, so this is safe to call from _satmode_exit() while it is
            # already held by the same thread (via _set_vfo_frequencies_locked).
            with self._rig_cmd_lock:
                hamlib_mode = self._mode_to_hamlib(mode)
                hamlib_vfo = self._vfo_str_to_const(vfo)
                # Python Hamlib binding: set_mode(mode, passband[, vfo]) — vfo is last
                self._rig.set_mode(hamlib_mode, passband_hz, hamlib_vfo)
            with self._lock:
                self._freq_state.mode = mode
                self._freq_state.passband_hz = passband_hz
            return True
        except Exception as exc:
            logger.error("RigDirect.set_mode: %s", exc)
            return False

    def get_mode(self, vfo: str = "VFOA") -> str:
        """Return the current mode as a SATNOGS format string."""
        if not self.is_connected or self._rig is None:
            return "FM"
        try:
            # GitHub Issue #26: see set_frequency() above.
            with self._rig_cmd_lock:
                hamlib_vfo = self._vfo_str_to_const(vfo)
                mode, _ = self._rig.get_mode(hamlib_vfo)
            return self._hamlib_to_mode(mode)
        except Exception as exc:
            logger.error("RigDirect.get_mode: %s", exc)
            return "FM"

    def set_ctcss_tone(self, tone_hz: float) -> bool:
        """Set CTCSS tone for satmode rigs via Hamlib (cross-platform).

        When the rig is NOT connected (before Doppler), opens a fresh Hamlib
        rig session to send VFO-Sub CTCSS commands.  When the rig IS connected
        (Doppler running), the port is held by Hamlib; _satmode_enter
        re-applies CTCSS after satmode is activated so no extra action is
        needed here.

        For non-satmode rigs, the standard Hamlib set_ctcss_tone / set_func
        path is used (works for FTX-1F, FT-991A etc.).
        """
        logger.info(
            "RigDirect.set_ctcss_tone: %.1fHz satmode=%s connected=%s",
            tone_hz,
            self._satmode,
            self.is_connected,
        )
        self._ctcss_tone_hz = tone_hz
        with self._lock:
            self._freq_state.ctcss_tone = tone_hz

        if self._satmode:
            if not self.is_connected:
                # Port is free: apply via Hamlib (cross-platform).
                return self._apply_mode_and_ctcss_hamlib(
                    self._current_dl_mode, self._current_ul_mode, tone_hz
                )
            # Port held by Hamlib; _satmode_enter will apply CTCSS after connect.
            logger.info("RigDirect.set_ctcss_tone: connected — deferred to _satmode_enter")
            return True

        # Non-satmode rig: use Hamlib binding on current VFO.
        if self._rig is None:
            # Port is free (e.g. transponder selected before Connect is
            # pressed) — open a short-lived session, same pattern as
            # send_mode_only(), instead of silently doing nothing.
            return self._apply_ctcss_hamlib_standalone(tone_hz)
        if self._hamlib is None:
            return True
        try:
            _H = self._hamlib
            tone_int = int(round(abs(tone_hz) * 10))
            # GitHub Issue #26: the whole tone-write + enable-write pair is
            # held under _rig_cmd_lock as a single unit (see set_frequency()
            # above for why) -- this also protects the required 0.15s gap
            # between the two CAT transactions from being interleaved by a
            # concurrent Doppler-cycle write once other Hamlib calls can run
            # during it (-threads releases the GIL for that whole window).
            #
            # Icom CI-V over USB-serial needs a short gap between back-to-back
            # transactions (same reason _apply_ctcss_civ_via_send_raw() sleeps
            # 0.15s between raw frames) — firing set_ctcss_tone and set_func
            # with no delay let the tone-frequency write land but silently
            # dropped the TONE-enable write on an IC-705 (confirmed live).
            with self._rig_cmd_lock:
                self._rig.set_ctcss_tone(_H.RIG_VFO_CURR, tone_int)
                time.sleep(0.15)
                self._rig.set_func(_H.RIG_VFO_CURR, _H.RIG_FUNC_TONE, 1 if tone_hz > 0 else 0)
            return True
        except Exception as exc:
            logger.error("RigDirect.set_ctcss_tone (non-satmode): %s", exc)
            return False

    def _apply_ctcss_hamlib_standalone(self, tone_hz: float) -> bool:
        """Set CTCSS via a short-lived Hamlib session for a disconnected generic rig.

        Mirrors send_mode_only(): opens its own Hamlib session (independent of
        self._rig), applies the tone to VFO-B (the UL/TX vfo in the generic
        split convention), then reselects VFO-A so the rig's main display
        doesn't stay on the tone-setting VFO. Best-effort; errors are logged
        and swallowed, matching the rest of the transponder-selection path.

        Delays between each Hamlib call are required — confirmed live on an
        IC-705: firing set_vfo/set_ctcss_tone/set_func back-to-back with no
        gap let the tone frequency land (readback matched) but silently
        dropped the TONE-enable command. Same reasoning as the 0.15s sleeps
        in _apply_ctcss_civ_via_send_raw().
        """
        if not HAMLIB_AVAILABLE:
            return True
        rig: Any = None
        with self._port_lock:
            try:
                import Hamlib as _H

                rig = _H.Rig(self._model_id)
                rig.set_conf("rig_pathname", self._port)
                rig.set_conf("serial_speed", str(self._baud_rate))
                if self._civ_addr:
                    rig.set_conf("civaddr", normalize_civ_addr(self._civ_addr))
                tone_int = int(round(abs(tone_hz) * 10))
                enable = tone_hz > 0
                _open_rig_with_retry(rig, "CTCSS standalone: open()")
                vfo_b = int(_H.RIG_VFO_B)
                vfo_a = int(_H.RIG_VFO_A)
                rig.set_vfo(vfo_b)
                time.sleep(0.15)
                rig.set_ctcss_tone(vfo_b, tone_int)
                time.sleep(0.15)
                rig.set_func(vfo_b, _H.RIG_FUNC_TONE, 1 if enable else 0)
                time.sleep(0.15)
                rig.set_vfo(vfo_a)
                time.sleep(0.15)
                rig.set_func(vfo_a, _H.RIG_FUNC_TONE, 0)
                logger.info("RigDirect: CTCSS standalone applied %.1fHz", tone_hz)
                return True
            except Exception as exc:
                logger.error("RigDirect._apply_ctcss_hamlib_standalone: %s", exc)
                return False
            finally:
                if rig is not None:
                    with contextlib.suppress(Exception):
                        rig.close()

    def _write_satmode_ul_freq(self, rig: Any, ul_hz: int, what: str) -> None:
        """Write the cross-band satmode UL frequency on an IC-910H.

        First write: try set_freq(VFO_TX) as for the IC-9100; if Hamlib
        rejects it, fall back to _set_ul_freq_via_sub_select(). Whichever
        worked is remembered in self._ul_write_method and logged, so a trace
        from a real rig shows which path the IC-910H needs (GitHub Issue #33).
        Raises RigControlError when no method works.
        """
        hamlib: Any = self._hamlib
        if hamlib is None:  # freq preset runs before connect(): not set yet
            import Hamlib as _H  # lazy — avoids Qt TLS collision at startup

            hamlib = _H
        if self._ul_write_method != "sub_select":
            rig.set_freq(int(hamlib.RIG_VFO_TX), ul_hz)
            try:
                _check_rig_ok(rig, f"{what} set_freq(VFO_TX)")
            except RigControlError as exc:
                if self._ul_write_method == "tx":
                    raise
                logger.warning("RigDirect: %s; trying Sub select instead", exc)
            else:
                if self._ul_write_method is None:
                    self._ul_write_method = "tx"
                    logger.info("RigDirect: IC-910H UL write method: set_freq(VFO_TX)")
                return
        _set_ul_freq_via_sub_select(rig, hamlib, ul_hz)
        if self._ul_write_method != "sub_select":
            self._ul_write_method = "sub_select"
            logger.info("RigDirect: IC-910H UL write method: Sub select (VFO_TX was rejected)")

    def _civ_addr_int(self) -> int:
        """Return the CI-V rig address as an integer (default 0x65 for IC-9100)."""
        if self._civ_addr:
            try:
                return int(normalize_civ_addr(self._civ_addr), 16)
            except ValueError:
                pass
        return 0x65

    @staticmethod
    def _civ_bcd_tone(tone_hz: float) -> bytes:
        """Encode CTCSS tone Hz as 2-byte BCD for IC-9100 CI-V command 1B 00.

        IC-9100 encodes the tone as 4 BCD digits (67.0 Hz -> 0670 -> 0x06 0x70).
        """
        val = int(round(tone_hz * 10))
        high = val // 100
        low = val % 100
        return bytes([(high // 10) << 4 | (high % 10), (low // 10) << 4 | (low % 10)])

    def _apply_ctcss_civ(self, tone_hz: float) -> bool:
        """Send CI-V commands to set CTCSS on IC-9100 Sub band via pyserial.

        Replicates the rigctl sequence confirmed to work:
          V Sub -> set_ctcss_tone 670 -> U TONE 1/0 -> V Main

        CI-V frames (example civ_addr=0x65, ctrl=0xE0):
          Select Sub:    FE FE 65 E0 07 D1 FD
          Set tone freq: FE FE 65 E0 1B 00 <bcd> FD
          TONE ON/OFF:   FE FE 65 E0 16 42 01/00 FD
          Select Main:   FE FE 65 E0 07 D0 FD
        """
        try:
            import serial
        except ImportError:
            logger.warning("RigDirect: pyserial not available — cannot apply CTCSS via CI-V")
            return False

        civ = self._civ_addr_int()
        ctrl = 0xE0

        def frame(*payload: int) -> bytes:
            return bytes([0xFE, 0xFE, civ, ctrl, *payload, 0xFD])

        # IC-9100 CI-V mode bytes for command 0x06
        _civ_mode: dict[str, int] = {
            "FM": 0x05,
            "DIGITALVOICE": 0x05,
            "AFSK": 0x05,
            "USB": 0x01,
            "SSB": 0x01,
            "BPSK": 0x01,
            "LSB": 0x00,
            "CW": 0x03,
            "CW-R": 0x07,
            "AM": 0x02,
        }
        enable = tone_hz > 0
        tone_bcd = self._civ_bcd_tone(tone_hz) if enable else b"\x00\x00"
        tone_byte = 0x01 if enable else 0x00
        dl_civ = _civ_mode.get(self._current_dl_mode, 0x05)
        ul_civ = _civ_mode.get(self._current_ul_mode, 0x05)

        try:
            with self._port_lock:
                ser = serial.Serial(
                    self._port,
                    self._baud_rate,
                    bytesize=self._data_bits,
                    stopbits=self._stop_bits,
                    timeout=0.5,
                )
                logger.info(
                    "RigDirect: CI-V CTCSS %.1fHz enable=%s civ=0x%02X port=%s dl=%s ul=%s",
                    tone_hz,
                    enable,
                    civ,
                    self._port,
                    self._current_dl_mode,
                    self._current_ul_mode,
                )

                def send(f: bytes) -> None:
                    for attempt in range(3):
                        ser.write(f)
                        ser.flush()
                        resp = ser.read_until(b"\xfd")
                        if resp.endswith(b"\xfd"):
                            return
                        logger.warning(
                            "RigDirect: CI-V no ACK (attempt %d/3): %s",
                            attempt + 1,
                            f.hex(),
                        )
                    raise RigControlError(f"CI-V no ACK after 3 attempts: {f.hex()}")

                try:
                    send(frame(0x16, 0x5A, 0x00))  # SAT MODE OFF — reset state (16 5A = SAT mode)
                    send(frame(0x16, 0x5A, 0x01))  # SAT MODE ON — re-enter clean
                    send(frame(0x07, 0xD1))  # Select Sub
                    send(frame(0x1B, 0x00, *tone_bcd))  # Tone freq
                    send(frame(0x16, 0x42, tone_byte))  # TONE ON/OFF on Sub
                    send(frame(0x06, ul_civ))  # UL mode on Sub
                    send(frame(0x07, 0xD0))  # Select Main
                    send(frame(0x16, 0x42, 0x00))  # TONE OFF on Main (prevents bleed-through)
                    send(frame(0x06, dl_civ))  # DL mode on Main
                    logger.info("RigDirect: CI-V CTCSS applied OK")
                finally:
                    ser.close()
            return True
        except Exception as exc:
            logger.error("RigDirect._apply_ctcss_civ: %s", exc)
            return False

    def _send_split_on_civ_pyserial(self) -> None:
        """Turn the rig's split ON with a raw CI-V frame (0F 01) over pyserial.

        Used for the IC-9700, whose Hamlib ``set_split_vfo()`` fails with error -1
        in the pre-connect same-band preset (GitHub Issue #35). The caller must
        have closed the Hamlib session on ``self._port`` first and must reopen one
        afterwards. Expected to run while ``self._port_lock`` is held. Raises
        ``RigControlError`` when the rig never ACKs.
        """
        self._send_split_civ_pyserial(True)

    def _send_split_off_civ_pyserial(self) -> None:
        """Turn the rig's split OFF with a raw CI-V frame (0F 00); see the ON variant."""
        self._send_split_civ_pyserial(False)

    def _send_split_civ_pyserial(self, on: bool) -> None:
        """Send CI-V ``0F 01`` (split ON) or ``0F 00`` (split OFF) over pyserial."""
        import serial

        if self._civ_addr:
            civ = int(normalize_civ_addr(self._civ_addr), 16)
        elif self._model_id in _SATMODE_USE_VFO_SUB:
            civ = _IC9700_DEFAULT_CIV_ADDR
        else:
            civ = self._civ_addr_int()
        frame = bytes([0xFE, 0xFE, civ, 0xE0, 0x0F, 0x01 if on else 0x00, 0xFD])
        ser = serial.Serial(
            self._port,
            self._baud_rate,
            bytesize=self._data_bits,
            stopbits=self._stop_bits,
            timeout=0.5,
        )
        try:
            for attempt in range(3):
                ser.write(frame)
                ser.flush()
                resp = bytes(ser.read_until(b"\xfd"))
                if resp == frame:
                    # USB CI-V interfaces may echo the frame before the real reply.
                    resp = bytes(ser.read_until(b"\xfd"))
                if resp.endswith(b"\xfb\xfd"):
                    logger.info(
                        "RigDirect: split %s sent as raw CI-V (0F %02X)",
                        "ON" if on else "OFF",
                        frame[5],
                    )
                    return
                logger.warning(
                    "RigDirect._send_split_civ_pyserial: no ACK (attempt %d/3)", attempt + 1
                )
            raise RigControlError(f"CI-V no ACK after 3 attempts: {frame.hex()}")
        finally:
            ser.close()

    def _read_split_civ_pyserial(self) -> bool | None:
        """Read the rig's split state with a raw CI-V ``0F`` query over pyserial.

        Returns True/False for split ON/OFF, or None when no valid reply arrived.
        The caller must have closed the Hamlib session on ``self._port`` first.
        """
        import serial

        if self._civ_addr:
            civ = int(normalize_civ_addr(self._civ_addr), 16)
        elif self._model_id in _SATMODE_USE_VFO_SUB:
            civ = _IC9700_DEFAULT_CIV_ADDR
        else:
            civ = self._civ_addr_int()
        frame = bytes([0xFE, 0xFE, civ, 0xE0, 0x0F, 0xFD])
        ser = serial.Serial(
            self._port,
            self._baud_rate,
            bytesize=self._data_bits,
            stopbits=self._stop_bits,
            timeout=0.5,
        )
        try:
            for _ in range(3):
                ser.reset_input_buffer()
                ser.write(frame)
                ser.flush()
                # Skip the echo of our own frame (USB CI-V interfaces) and
                # look for the reply ``FE FE E0 <civ> 0F <00|01> FD``.
                for _ in range(3):
                    resp = bytes(ser.read_until(b"\xfd"))
                    if len(resp) >= 7 and resp[4] == 0x0F and resp[5] in (0x00, 0x01):
                        return resp[5] == 0x01
        finally:
            ser.close()
        return None

    def _ensure_split_state_civ(self, want_on: bool, label: str, send_first: bool = False) -> None:
        """Read back the split state after a preset and re-send it once if it differs.

        Issue #36: on the IC-9700 the split state was seen to differ from what the
        app had just sent. This logs the real state and corrects it. The caller
        must have closed the Hamlib session. Never raises (diagnostic/best effort).
        """
        try:
            if send_first:
                self._send_split_civ_pyserial(want_on)
                time.sleep(0.3)
            actual = self._read_split_civ_pyserial()
            logger.info(
                "RigDirect: split verify (%s): wanted %s, rig reports %s",
                label,
                "ON" if want_on else "OFF",
                "ON" if actual else "OFF" if actual is not None else "no reply",
            )
            if actual is None or actual == want_on:
                return
            self._send_split_civ_pyserial(want_on)
            time.sleep(0.3)
            again = self._read_split_civ_pyserial()
            logger.warning(
                "RigDirect: split verify (%s): mismatch corrected, rig now reports %s",
                label,
                "ON" if again else "OFF" if again is not None else "no reply",
            )
        except Exception as exc:
            logger.warning("RigDirect: split verify (%s) failed: %s", label, exc)

    def _send_sub_mode_civ_pyserial(self, ul_mode: str) -> tuple[int, int]:
        """Set the Sub (UL) VFO's mode + DATA flag via raw CI-V over pyserial,
        bypassing Hamlib's set_mode() for this one step (GitHub Issue #16).

        Hamlib's own icom_set_mode() cannot reliably apply the DATA-mode
        flag to Sub on Main/Sub+A/B rigs like the IC-9700: it forces its
        fast combined "0x26" command off whenever force_vfo_swap is set
        (always true for RIG_VFO_SUB on this rig family) and falls back to
        a legacy C_CTL_MEM/S_MEM_DATA_MODE ("1A 06") command that does not
        stick on Sub for this specific rig (confirmed live — base sideband
        lands correctly, DATA flag does not). This sends the identical
        CI-V bytes directly, in case the failure is in Hamlib's own
        client-side handling of that command rather than the rig's actual
        support for it.

        A prior attempt used Hamlib's rig.send_raw() and crashed the
        process (stack smashing in the Python SWIG binding — see
        CLAUDE.md). Plain pyserial has no such crash risk.

        For IC-9700 only (_SATMODE_USE_VFO_SUB), also sends CI-V 27 12
        00 ("Scope select: Main") once at the end of this same pyserial
        window — see GitHub Issue #25. This is a separate, persistent
        rig setting for which VFO's spectrum scope/waterfall is shown,
        independent of the 07 VFO-select commands used above/below.

        Caller must close the Hamlib session on self._port BEFORE calling
        this (pyserial needs exclusive access), and must reopen a fresh
        Hamlib session afterward to continue. Expected to run while
        self._port_lock is already held by the caller.

        Returns (mode_byte, data_flag) read back after the write for
        diagnostic logging (mode_byte: 0x00=LSB/0x01=USB/etc.; data_flag:
        0=DATA off, nonzero=DATA on). Raises RigControlError if the rig
        never ACKs a command after 3 attempts.
        """
        import serial

        if self._civ_addr:
            civ = int(normalize_civ_addr(self._civ_addr), 16)
        elif self._model_id in _SATMODE_USE_VFO_SUB:
            civ = _IC9700_DEFAULT_CIV_ADDR
        else:
            civ = self._civ_addr_int()
        ctrl = 0xE0

        def frame(*payload: int) -> bytes:
            return bytes([0xFE, 0xFE, civ, ctrl, *payload, 0xFD])

        def send(ser: Any, f: bytes) -> bytes:
            for attempt in range(3):
                ser.write(f)
                ser.flush()
                resp = bytes(ser.read_until(b"\xfd"))
                if resp == f:
                    # This CI-V interface echoes the transmitted frame back
                    # before the rig's real reply arrives (confirmed live
                    # on an IC-9700/COM9 setup — every write showed up as
                    # <our own frame><real reply> concatenated). Without
                    # this check, read_until() stops at the echo's own
                    # trailing 0xFD and never sees the genuine ACK/data,
                    # corrupting every readback and leaving the real reply
                    # sitting unread for the next command to trip over.
                    resp = bytes(ser.read_until(b"\xfd"))
                if resp.endswith(b"\xfd"):
                    return resp
                logger.warning(
                    "RigDirect._send_sub_mode_civ_pyserial: no ACK (attempt %d/3): %s",
                    attempt + 1,
                    f.hex(),
                )
            raise RigControlError(f"CI-V no ACK after 3 attempts: {f.hex()}")

        mode_byte, is_data = _ICOM_CIV_MODE_CODES.get(ul_mode, (0x05, False))

        ser = serial.Serial(
            self._port,
            self._baud_rate,
            bytesize=self._data_bits,
            stopbits=self._stop_bits,
            timeout=0.5,
        )
        try:
            send(ser, frame(0x07, 0xD1))  # Select Sub

            # Preserve the rig's current filter selection instead of
            # hard-coding one -- read it back first. C_RD_MODE (0x04)
            # reply layout: FE FE E0 <addr> 04 <mode_byte> <filter> FD.
            rd = send(ser, frame(0x04))
            filt = rd[6] if len(rd) >= 8 and rd[4] == 0x04 else 0x01

            send(ser, frame(0x06, mode_byte, filt))  # base sideband
            # Legacy DATA-mode flag (C_CTL_MEM/S_MEM_DATA_MODE): D0=1/0, D1=filter.
            send(ser, frame(0x1A, 0x06, 0x01 if is_data else 0x00, filt))

            rd_mode = send(ser, frame(0x04))
            rb_mode_byte = rd_mode[5] if len(rd_mode) >= 8 and rd_mode[4] == 0x04 else -1

            # Query form (no data bytes) reads back the current DATA-mode
            # flag. Reply layout: FE FE E0 <addr> 1A 06 <flag> FD.
            rd_flag = send(ser, frame(0x1A, 0x06))
            rb_data_flag = (
                rd_flag[6]
                if len(rd_flag) >= 8 and rd_flag[4] == 0x1A and rd_flag[5] == 0x06
                else -1
            )

            send(ser, frame(0x07, 0xD0))  # Select Main (restore)

            if self._model_id in _SATMODE_USE_VFO_SUB:
                # GitHub Issue #25: IC-9700's front-panel spectrum
                # scope/waterfall tracks a separate, persistent hardware
                # setting -- CI-V command 27, sub-command 12 ("Send/read
                # the Main or Sub scope setting", data 00=Main/01=Sub per
                # the official IC-9700 CI-V Reference Guide) -- entirely
                # independent of the VFO-select command (07) above, which
                # only changes which VFO subsequent read/write commands
                # address. An earlier fix that repeatedly called Hamlib's
                # set_vfo(MAIN) on every periodic Doppler UL write
                # succeeded on every single call (confirmed live: 114/114
                # successes logged) yet never changed the displayed
                # scope, because 07 was simply the wrong command for
                # this. Sent once here at transponder selection (Stage 1)
                # rather than every Doppler cycle: this is a persistent
                # rig setting, not a transient display state that
                # follows VFO select, so nothing else moves it back on
                # its own.
                send(ser, frame(0x27, 0x12, 0x00))  # Scope select: Main
        finally:
            ser.close()

        return rb_mode_byte, rb_data_flag

    def set_dcs_code(self, code: int) -> bool:
        """Set the DCS code. Pass code=0 to disable."""
        if not self.is_connected or self._rig is None:
            return False
        if self._hamlib is None:
            with self._lock:
                self._freq_state.dcs_code = code
            return True
        try:
            # GitHub Issue #26: see set_frequency() above.
            with self._rig_cmd_lock:
                if code > 0:
                    self._rig.set_func(
                        self._hamlib.RIG_VFO_CURR,
                        self._hamlib.RIG_FUNC_TSQL,
                        1,
                    )
                    self._rig.set_level(
                        self._hamlib.RIG_VFO_CURR,
                        self._hamlib.RIG_LEVEL_CTCSS_SQL,
                        code,
                    )
                else:
                    self._rig.set_func(
                        self._hamlib.RIG_VFO_CURR,
                        self._hamlib.RIG_FUNC_TSQL,
                        0,
                    )
            with self._lock:
                self._freq_state.dcs_code = code
            return True
        except Exception as exc:
            logger.error("RigDirect.set_dcs_code: %s", exc)
            return False

    def set_vfo(self, vfo: str) -> bool:
        """Switch the active VFO."""
        if not self.is_connected or self._rig is None:
            return False
        try:
            # GitHub Issue #26: see set_frequency() above.
            with self._rig_cmd_lock:
                self._rig.set_vfo(self._vfo_str_to_const(vfo))
            return True
        except Exception as exc:
            logger.error("RigDirect.set_vfo: %s", exc)
            return False

    def set_ptt(self, enabled: bool, *, freeze_doppler: bool = True) -> bool:
        """Key or un-key the transmitter via Hamlib direct binding."""
        super().set_ptt(enabled, freeze_doppler=freeze_doppler)
        if not self.is_connected or self._rig is None:
            self._clear_tx_flags_if_keying(enabled)
            return False
        if enabled and not freeze_doppler:
            # Tone modes keep tracking through TX, so the carrier must come up
            # already on frequency: the UL write throttle below can leave Sub
            # up to _UL_THRESH (20 Hz) stale, and the first in-TX correction is
            # a whole Doppler cycle away. Flush the newest computed UL first so
            # the transmission starts accurate instead of stepping mid-burst.
            self._flush_pending_frequencies()
        if self._ptt_method == PTT_VOX:
            # The rig's own VOX keys off the audio; nothing is sent from here.
            return True
        if self._uses_pyserial_ptt():
            return self._set_ptt_line(enabled)
        try:
            # GitHub Issue #26: this is the highest-risk unlocked call --
            # _TxWorker (FT4/Q65) fires it from its own thread right at TX
            # key-up/key-down, exactly when DopplerWorker's thread is most
            # likely to be mid-CAT-call. Without -threads, the GIL being held
            # for that whole call accidentally serialised this against
            # DopplerWorker; -threads removes that accident, so it must now
            # be serialised explicitly. Worst case this blocks briefly (up to
            # one CAT round-trip, ~200-266ms measured) waiting for
            # DopplerWorker's in-flight write to finish -- unlike the
            # underflow bug, this only delays _TxWorker's own thread, not the
            # unrelated PortAudio callback thread, so it does not reintroduce
            # the stretched-TX symptom this issue is about.
            with self._rig_cmd_lock:
                ptt_val = self._hamlib.RIG_PTT_ON if enabled else self._hamlib.RIG_PTT_OFF
                self._rig.set_ptt(self._hamlib.RIG_VFO_CURR, ptt_val)
                # The binding never raises on a CAT failure; the result is only
                # in error_status (see _check_rig_ok()). Without this a PTT
                # command that failed inside Hamlib was reported as success.
                _check_rig_ok(self._rig, f"set_ptt({'on' if enabled else 'off'})")
            return True
        except Exception as exc:
            logger.error("RigDirect.set_ptt(%s): %s", enabled, exc)
            self._clear_tx_flags_if_keying(enabled)
            return False

    def _set_ptt_line(self, enabled: bool) -> bool:
        """Raise or drop the pyserial RTS/DTR line (key-off retried like NET mode)."""
        line = self._ptt_line
        if enabled:
            ok = line is not None and line.key(True)
            if not ok:
                # A USB serial bridge that dropped off the bus and came back
                # leaves the open port dead: reopen the port once.
                logger.warning("RigDirect: PTT line would not key; reopening %s", self._ptt_port)
                self._open_ptt_line()
                line = self._ptt_line
                ok = line is not None and line.key(True)
            if not ok:
                self._clear_tx_flags_if_keying(True)
            return ok
        for attempt in range(1, 4):
            if line is not None and line.key(False):
                return True
            if attempt < 3:
                time.sleep(0.2)
        logger.error("RigDirect: PTT line off FAILED after 3 attempts")
        return False

    def _clear_tx_flags_if_keying(self, enabled: bool) -> None:
        """Undo the TX-window flags when a key-up failed (the rig never keyed).

        Otherwise _doppler_frozen would keep Doppler updates suppressed (and
        _ptt_active keep the in-TX write throttles on) until some later
        set_ptt(False).
        """
        if enabled:
            self._ptt_active = False
            self._doppler_frozen = False

    def _flush_pending_frequencies(self) -> None:
        """Re-apply the most recently *computed* DL/UL pair right now.

        set_vfo_frequencies() records every pair it is handed, but the UL
        write is throttled: it only reaches the rig once it has drifted past
        _UL_THRESH. That throttle exists to keep IC-9100's display from
        flickering (its targetable_vfo == 0, so every Sub write is an actual
        VFO switch), and it is harmless while receiving -- the uplink is not
        on the air. It is not harmless at the instant we key up.

        Called from set_ptt(enabled=True, freeze_doppler=False) before the
        carrier comes up, so the rig is still in RX and this is an ordinary
        safe write. _ptt_active is already True and _doppler_frozen already
        False by this point, so _set_vfo_frequencies_locked() sees
        _tracking_through_tx() == True same as any other in-TX cycle would.
        Both frequencies are replayed rather than the UL alone because
        _set_vfo_frequencies_locked() needs both to tell same-band from
        cross-band; the DL write is skipped internally when it has not moved.

        The time floors that now govern in-TX DL/UL writes (GitHub Issue
        #26; see _TX_DL_MIN_INTERVAL_S / _TX_UL_MIN_INTERVAL_S) would
        otherwise also gate *this* write whenever the previous DL/UL write
        happened to be recent -- defeating the whole point of flushing a
        possibly much staler value right as the carrier is about to come
        up. Resetting both _last_dl_update_time and _last_ul_update_time to
        0 first forces both floors to always be satisfied here, independent
        of how recently the rig was last written to.

        Best-effort: failures are logged and swallowed rather than blocking
        the PTT that is about to follow.
        """
        if self._pending_ul_hz is None or self._rig is None or self.slot_sync:
            return
        try:
            with self._rig_cmd_lock:
                self._last_dl_update_time = 0.0
                self._last_ul_update_time = 0.0
                self._set_vfo_frequencies_locked(self._pending_dl_hz, self._pending_ul_hz)
        except Exception as exc:
            logger.warning("RigDirect: pre-TX frequency flush failed: %s", exc)

    def set_vfo_frequencies(
        self,
        vfoa_hz: float | None,
        vfob_hz: float | None,
    ) -> bool:
        """Set DL and UL frequencies with 1 Hz delta suppression.

        Icom satmode rigs (IC-9700 etc.) use RIG_VFO_MAIN for both set_freq
        and set_split_freq; the firmware routes DL→Main and UL→Sub internally.
        Generic rigs use VFOA for DL and set_split_freq for UL (VFOB/split TX).
        Skips the command when the frequency has not changed by 1 Hz or more,
        or when the argument is None.
        """
        if not self.is_connected or self._rig is None:
            return False
        if self.slot_sync:
            return True  # the FT4 tab writes once per period instead
        # Split-rig roles: an RX-only rig never receives the uplink. A TX-only
        # rig is plain simplex: the uplink is its one frequency (VFOA), no split.
        if self._radio_type == "rx_only":
            vfob_hz = None
        elif self._radio_type == "tx_only":
            vfoa_hz, vfob_hz = vfob_hz, None
        # Remember what we were told even if we skip the write below, so
        # _flush_pending_frequencies() can bring the rig fully up to date at
        # the instant a tone mode keys up (GitHub Issue #16).
        self._pending_dl_hz = vfoa_hz
        self._pending_ul_hz = vfob_hz
        if self._doppler_frozen:
            return True
        with self._rig_cmd_lock:
            return self._set_vfo_frequencies_locked(vfoa_hz, vfob_hz)

    def _set_vfo_frequencies_locked(
        self,
        vfoa_hz: float | None,
        vfob_hz: float | None,
    ) -> bool:
        """Inner implementation of set_vfo_frequencies; caller must hold _rig_cmd_lock."""
        vfob_hz = self._held_ul(vfob_hz)
        try:
            if self._satmode:
                # IC-9100/9700 satmode: satmode routes Main=RX(DL) and Sub=TX(UL).
                # RIG_VFO_SUB_A (0x00200000) bypasses vfo_fixup so ic9700_set_vfo
                # sends CI-V 07 d1 (Sub Band select) rather than 07 01 (VFO-B of
                # current band) — the latter was the root cause of Sub stuck at 7 MHz.
                #
                # IC-9100 hardware constraint: satmode ALWAYS assigns Main and Sub to
                # DIFFERENT bands.  Same-band satmode (V/V FM, ISS APRS etc.) is not
                # supported by IC-9100 firmware — the rig forces Sub to the opposite
                # band.  For same-band pairs we fall back to conventional VFO-A/B split
                # to get correct frequencies (display alternates during UL updates but
                # at most every 5 s, which is acceptable).
                _H = self._hamlib
                rx_vfo = self._vfo_str_to_const("VFOA")

                # Detect same-band: when DL and UL are in the same frequency band
                # (both VHF, both UHF, etc.) satmode cannot work correctly.
                _is_same_band = (
                    vfoa_hz is not None
                    and vfob_hz is not None
                    and self._freq_band(vfoa_hz) == self._freq_band(vfob_hz)
                )

                if self._transponder_is_rx_only():
                    # Receive-only transponder (no uplink): plain VFO-A receive, no
                    # SAT mode, no split (GitHub Issue #36).
                    if self._satmode_active:
                        self._satmode_exit_rx_only()
                    if vfoa_hz is not None:
                        last_dl = self._last_dl_hz
                        if last_dl is None or abs(vfoa_hz - last_dl) >= 1.0:
                            self._rig.set_freq(rx_vfo, int(vfoa_hz))
                            _check_rig_ok(self._rig, "rx-only DL set_freq(VFOA)")
                            self._last_dl_hz = vfoa_hz
                            self._last_dl_update_time = time.monotonic()
                elif _is_same_band:
                    # Same-band fallback: exit satmode once and use VFO-A/B split.
                    if self._satmode_active:
                        self._satmode_exit()
                    tx_vfo = self._vfo_str_to_const("VFOB")
                    is_fm = self._current_dl_mode in ("FM", "AFSK", "DIGITALVOICE")
                    now = time.monotonic()
                    if vfoa_hz is not None:
                        last_dl = self._last_dl_hz
                        elapsed_dl = now - self._last_dl_update_time
                        # FM same-band: Hamlib icom backend prefixes each set_freq(VFOA)
                        # with a CI-V VFO-select frame (07 00) which causes IC-9100 to
                        # flicker the main display every call.  FM capture range (±5 kHz)
                        # covers ISS max Doppler (±3.5 kHz), so coarse DL updates suffice.
                        _DL_THRESH = 2000.0 if is_fm else 1.0
                        _DL_MAX_S = 60.0 if is_fm else 0.0
                        if (
                            last_dl is None
                            or abs(vfoa_hz - last_dl) >= _DL_THRESH
                            or (is_fm and elapsed_dl >= _DL_MAX_S)
                        ):
                            logger.info("RigDirect same-band DL: set_freq(VFOA, %d)", int(vfoa_hz))
                            self._rig.set_freq(rx_vfo, int(vfoa_hz))
                            _check_rig_ok(self._rig, "same-band DL set_freq(VFOA)")
                            self._last_dl_hz = vfoa_hz
                            self._last_dl_update_time = now
                    if vfob_hz is not None:
                        last_ul = self._last_ul_hz
                        elapsed = now - self._last_ul_update_time
                        # FM same-band split: VFO-B switch causes display flicker on
                        # IC-9100.  FM/AFSK capture range (±5 kHz) exceeds ISS max
                        # Doppler (±3.5 kHz at 145 MHz), so infrequent UL updates are
                        # fine.  2 kHz threshold + 60 s ceiling minimises flicker while
                        # keeping UL within the capture range throughout the pass.
                        _UL_THRESH = 2000.0 if is_fm else 20.0
                        _UL_MAX_S = 60.0 if is_fm else 15.0
                        if (
                            last_ul is None
                            or abs(vfob_hz - last_ul) >= _UL_THRESH
                            or elapsed >= _UL_MAX_S
                        ):
                            # Use set_freq(VFOB) instead of set_split_freq: Hamlib's
                            # set_split_freq checks an internal tx_freq cache populated
                            # by set_split_vfo and may skip the actual CI-V command
                            # ("freq set not needed") even when VFO-B on the rig still
                            # holds a stale value from a previous session.
                            logger.info("RigDirect same-band UL: set_freq(VFOB, %d)", int(vfob_hz))
                            self._rig.set_freq(tx_vfo, int(vfob_hz))
                            _check_rig_ok(self._rig, "same-band UL set_freq(VFOB)")
                            self._last_ul_hz = vfob_hz
                            self._last_ul_update_time = now
                            # Restore VFO-A as the displayed VFO so IC-9100 shows
                            # DL (Main) after the UL write.  set_freq(VFOB) leaves
                            # the icom backend's internal CURR on VFO-B; set_vfo()
                            # sends CI-V 07 00 explicitly to switch the display back
                            # to VFO-A without re-writing the DL frequency.
                            logger.info("RigDirect same-band: set_vfo(VFOA) to restore DL display")
                            self._rig.set_vfo(rx_vfo)
                else:
                    # Cross-band: SAT mode is active (entered via CI-V 16 5A 01
                    # before rig.open()).  Hamlib cache.satmode stays 0, so
                    # set_freq(VFO_TX) writes Sub (TX/UL) without ic9700_set_vfo
                    # rejection.  No satmode toggle needed.
                    main_vfo = int(_H.RIG_VFO_MAIN)
                    # IC-9700 needs RIG_VFO_SUB; IC-9100/910H/821H need RIG_VFO_TX.
                    if self._model_id in _SATMODE_USE_VFO_SUB:
                        vfo_tx = int(_H.RIG_VFO_SUB)
                    else:
                        vfo_tx = int(_H.RIG_VFO_TX)
                    if vfoa_hz is not None:
                        last_dl = self._last_dl_hz
                        now_dl = time.monotonic()
                        if last_dl is None or self._freq_band(vfoa_hz) != self._freq_band(last_dl):
                            # Band change or first tick: write DL and reset UL
                            # cache so VFO_TX fires on the very next iteration.
                            #
                            # GitHub Issue #26 diagnostic (temporary, remove once
                            # root-caused): the Hamlib Python (SWIG) binding is
                            # built without -threads (see .github/workflows/
                            # ci.yml's `swig -python -Wall` for Hamlib vs.
                            # `swig -c++ -python -threads` for SoapySDR), so this
                            # call holds the GIL for its whole blocking CAT
                            # round-trip. During FT4/Q65 TX, _tracking_through_tx()
                            # (below) throttles both DL and UL, which can still
                            # turn this into a near-continuous stream of calls on
                            # a slow-Doppler pass — suspected of starving
                            # _TxWorker's PortAudio callback thread of the GIL and
                            # causing the "output underflow" / stretched-
                            # transmission symptom reported there. Timing each
                            # call directly here (rather than only inferring it
                            # from the gap between log lines) lets a reproduction
                            # be compared against ft4_decode.log's
                            # "tx callback_stats" for the same session.
                            _cat_t0 = time.monotonic()
                            self._rig.set_freq(main_vfo, int(vfoa_hz))
                            _cat_dt_ms = (time.monotonic() - _cat_t0) * 1000.0
                            _log_cat_call_diag(
                                _cat_dt_ms,
                                "RigDirect satmode DL (band/init): set_freq(MAIN, %d) took=%.0fms",
                                int(vfoa_hz),
                                _cat_dt_ms,
                            )
                            _check_rig_ok(self._rig, "satmode DL set_freq(MAIN)")
                            self._last_dl_hz = vfoa_hz
                            self._last_dl_update_time = now_dl
                            self._last_ul_hz = None
                            self._last_ul_update_time = 0.0
                            self._last_written_vfo = "Main"
                        elif self._tracking_through_tx():
                            # See _TX_DL_MIN_INTERVAL_S above: while actually
                            # transmitting, DL is throttled to a flat multi-
                            # second floor instead of the normal 1 Hz delta
                            # threshold, since it has no effect on the tone
                            # being transmitted right now and this cuts GIL
                            # contention with the TX audio callback thread
                            # (same rationale as the UL floor below).
                            elapsed_dl = now_dl - self._last_dl_update_time
                            if elapsed_dl >= _TX_DL_MIN_INTERVAL_S:
                                _cat_t0 = time.monotonic()
                                self._rig.set_freq(main_vfo, int(vfoa_hz))
                                _cat_dt_ms = (time.monotonic() - _cat_t0) * 1000.0
                                _log_cat_call_diag(
                                    _cat_dt_ms,
                                    "RigDirect satmode DL (in-TX floor): "
                                    "set_freq(MAIN, %d) took=%.0fms",
                                    int(vfoa_hz),
                                    _cat_dt_ms,
                                )
                                _check_rig_ok(self._rig, "satmode DL set_freq(MAIN)")
                                self._last_dl_hz = vfoa_hz
                                self._last_dl_update_time = now_dl
                                self._last_written_vfo = "Main"
                        elif abs(vfoa_hz - last_dl) >= 1.0:
                            # See the GitHub Issue #26 diagnostic comment above.
                            _cat_t0 = time.monotonic()
                            self._rig.set_freq(main_vfo, int(vfoa_hz))
                            _cat_dt_ms = (time.monotonic() - _cat_t0) * 1000.0
                            _log_cat_call_diag(
                                _cat_dt_ms,
                                "RigDirect satmode DL: set_freq(MAIN, %d) took=%.0fms",
                                int(vfoa_hz),
                                _cat_dt_ms,
                            )
                            _check_rig_ok(self._rig, "satmode DL set_freq(MAIN)")
                            self._last_dl_hz = vfoa_hz
                            self._last_dl_update_time = now_dl
                            self._last_written_vfo = "Main"

                    if vfob_hz is None:
                        logger.debug(
                            "RigDirect satmode: vfob_hz is None — no uplink defined, UL skipped"
                        )
                    else:
                        last_ul = self._last_ul_hz
                        now = time.monotonic()
                        elapsed = now - self._last_ul_update_time
                        is_fm = self._current_dl_mode in ("FM", "DIGITALVOICE")
                        _UL_MAX_S = 5.0 if is_fm else 15.0
                        _UL_THRESH = 10.0 if is_fm else 20.0
                        if self._tracking_through_tx():
                            # Actually transmitting a tone mode: the uplink is
                            # on the air right now, so keep tracking it rather
                            # than letting it sit up to 20 Hz stale for the
                            # whole burst -- but on a flat time floor instead
                            # of a delta threshold (see _TX_UL_MIN_INTERVAL_S
                            # above for why: the delta-based 1 Hz threshold
                            # this replaced fired almost every DopplerWorker
                            # cycle and stalled TX audio, GitHub Issue #26).
                            should_write_ul = last_ul is None or elapsed >= _TX_UL_MIN_INTERVAL_S
                        else:
                            should_write_ul = (
                                last_ul is None
                                or abs(vfob_hz - last_ul) >= _UL_THRESH
                                or elapsed >= _UL_MAX_S
                            )
                        if should_write_ul:
                            vfo_name = (
                                "VFO_SUB" if self._model_id in _SATMODE_USE_VFO_SUB else "VFO_TX"
                            )
                            was_first_ul = last_ul is None
                            # No local try/except here (there used to be one) --
                            # a failure now propagates to the shared handler
                            # below via RigControlError instead of being
                            # silently logged and forgotten. This also means
                            # _last_ul_hz is only cached on actual success, so
                            # a persistently failing UL keeps retrying every
                            # cycle instead of being (incorrectly) considered
                            # "already applied" after the first failed attempt.
                            #
                            # See the GitHub Issue #26 diagnostic comment on the
                            # DL write above -- this UL write is the one
                            # _tracking_through_tx() makes fire on (almost)
                            # every cycle during FT4/Q65 TX, so it is the prime
                            # suspect for holding the GIL long enough to starve
                            # the TX audio callback.
                            _cat_t0 = time.monotonic()
                            if self._model_id in _SATMODE_UL_SUB_SELECT_FALLBACK:
                                self._write_satmode_ul_freq(self._rig, int(vfob_hz), "satmode UL")
                            else:
                                self._rig.set_freq(vfo_tx, int(vfob_hz))
                            _cat_dt_ms = (time.monotonic() - _cat_t0) * 1000.0
                            _log_cat_call_diag(
                                _cat_dt_ms,
                                "RigDirect satmode UL: set_freq(%s, %d) took=%.0fms",
                                vfo_name,
                                int(vfob_hz),
                                _cat_dt_ms,
                            )
                            if self._model_id not in _SATMODE_UL_SUB_SELECT_FALLBACK:
                                _check_rig_ok(self._rig, f"satmode UL set_freq({vfo_name})")
                            self._last_ul_hz = vfob_hz
                            self._last_ul_update_time = now
                            self._last_written_vfo = "Sub"
                            if was_first_ul and self._pending_mode_ctcss:
                                # Raised before the flag drops, lowered when the resend
                                # is over: slot-synchronous mode waits for both.
                                self._stage2_running = True
                                try:
                                    self._pending_mode_ctcss = False
                                    self._resend_mode_ctcss_via_rig()
                                finally:
                                    self._stage2_running = False

            elif self._model_id in _FT991_DIRECT_MODEL_IDS and self._ft991_cat_blocked():
                # FT-991/FT-991A ignore a frequency write while transmitting --
                # confirmed via rigctld (NET mode, see
                # HamlibNetController.set_vfo_frequencies()), and the same
                # physical radio applies regardless of which CAT transport
                # reaches it. Skip DL/UL entirely so _last_dl_hz/_last_ul_hz
                # stay pinned at the pre-TX value (FT4's TX-time residual
                # Doppler correction needs that as a stable baseline); the
                # first cycle after PTT off writes the current values as usual.
                return True
            elif self._model_id in _FTX1_MODEL_IDS:
                # FTX-1F has its own dedicated write path, fully separate from
                # the generic (IC-705 etc.) branch below. FBSAT59 deliberately
                # never sends FTX-1F's official split ("ST") command (see
                # _init_split()'s FT1;/FT0; raw-CAT bypass), so this path must
                # never issue a VFO-select ("VS0;" via set_vfo) -- that resets
                # TX from Sub back to Main. DL/UL are written straight to
                # VFO-A / VFO-B and the active VFO is never restored.
                rx_vfo = self._vfo_str_to_const("VFOA")
                dl_written = False
                if vfoa_hz is not None:
                    last_dl = self._last_dl_hz
                    if last_dl is None or abs(vfoa_hz - last_dl) >= 1.0:
                        _cat_t0 = time.monotonic()
                        self._rig.set_freq(rx_vfo, int(vfoa_hz))
                        _cat_dt_ms = (time.monotonic() - _cat_t0) * 1000.0
                        _log_cat_call_diag(
                            _cat_dt_ms,
                            "RigDirect FTX-1 DL: set_freq(VFOA, %d) took=%.0fms",
                            int(vfoa_hz),
                            _cat_dt_ms,
                        )
                        _check_rig_ok(self._rig, "FTX-1 DL set_freq(VFOA)")
                        self._last_dl_hz = vfoa_hz
                        dl_written = True
                if vfob_hz is not None:
                    last_ul = self._last_ul_hz
                    if last_ul is None or abs(vfob_hz - last_ul) >= 1.0:
                        if dl_written:
                            time.sleep(0.05)
                        tx_vfo = self._vfo_str_to_const("VFOB")
                        _cat_t0 = time.monotonic()
                        self._rig.set_freq(tx_vfo, int(vfob_hz))
                        _cat_dt_ms = (time.monotonic() - _cat_t0) * 1000.0
                        _log_cat_call_diag(
                            _cat_dt_ms,
                            "RigDirect FTX-1 UL: set_freq(VFOB, %d) took=%.0fms",
                            int(vfob_hz),
                            _cat_dt_ms,
                        )
                        _check_rig_ok(self._rig, "FTX-1 UL set_freq(VFOB)")
                        self._last_ul_hz = vfob_hz
            else:
                rx_vfo = self._vfo_str_to_const("VFOA")
                dl_written = False
                if vfoa_hz is not None:
                    last_dl = self._last_dl_hz
                    if last_dl is None or abs(vfoa_hz - last_dl) >= 1.0:
                        # _check_rig_ok() added 2026-09-29 so a silently
                        # failing/ignored CAT write surfaces as a
                        # RigControlError, matching the satmode branch above
                        # -- this generic branch previously never checked
                        # set_freq()'s outcome at all.
                        self._rig.set_freq(rx_vfo, int(vfoa_hz))
                        _check_rig_ok(self._rig, "generic DL set_freq(VFOA)")
                        self._last_dl_hz = vfoa_hz
                        dl_written = True
                if vfob_hz is not None:
                    last_ul = self._last_ul_hz
                    if last_ul is None or abs(vfob_hz - last_ul) >= 1.0:
                        if self._model_id in _FT991_DIRECT_MODEL_IDS:
                            # Hamlib set_split_freq returns -11 (ENAVAIL) for
                            # FT-991/991A and silently does nothing.  Send the
                            # raw CAT FB command directly instead.
                            #
                            # This opens a SECOND, independent file descriptor
                            # on the same serial port Hamlib's Rig object
                            # already holds open for DL (unlike the mode/CTCSS
                            # write path below, which goes through pyserial +
                            # _port_lock). Timing/INFO logging added
                            # 2026-09-30 to help check whether this dual-open
                            # correlates with the RX audio instability
                            # observed on a real RS-44 pass (see
                            # docs/hamlib.md "FT4 送信中ドップラー残差補正" ->
                            # "Direct モード generic 分岐に CAT 失敗検出を追加"
                            # follow-up) -- no error checking is possible here
                            # (raw serial write, no ACK in the protocol), so
                            # an OSError from os.write()/os.open() still only
                            # surfaces via the existing outer except-clause.
                            import os as _os

                            cmd = f"FB{int(vfob_hz):09d};".encode()
                            _cat_t0 = time.monotonic()
                            _fd = _os.open(self._port, _os.O_WRONLY | _os.O_NOCTTY | _os.O_NONBLOCK)
                            try:
                                _os.write(_fd, cmd)
                            finally:
                                _os.close(_fd)
                            _cat_dt_ms = (time.monotonic() - _cat_t0) * 1000.0
                            _log_cat_call_diag(
                                _cat_dt_ms,
                                "RigDirect FT-991 UL raw FB: %d Hz took=%.0fms",
                                int(vfob_hz),
                                _cat_dt_ms,
                            )
                        else:
                            # Hamlib set_split_freq is unreliable on generic
                            # rigs (e.g. IC-705): passing either the RX vfo or
                            # RIG_VFO_CURR ends up overwriting VFOA instead of
                            # VFOB, or silently doing nothing (confirmed via
                            # scripts/test_ic705_split.py 2026-07-06 — same
                            # root cause already documented for the satmode
                            # same-band fallback above).  Target VFO-B
                            # directly instead.
                            #
                            # Every other Icom CI-V write sequence in this
                            # file (mode/CTCSS setup) separates commands with
                            # 0.05s+ sleeps because Icom rigs drop closely-
                            # spaced CI-V frames.  This DL/UL/restore triple
                            # had none, which let the rig silently miss the
                            # restore despite every call reporting success
                            # (confirmed on an IC-705).
                            if dl_written:
                                time.sleep(0.05)
                            tx_vfo = self._vfo_str_to_const("VFOB")
                            # _check_rig_ok() added 2026-09-29 -- see the DL
                            # write above for why.
                            self._rig.set_freq(tx_vfo, int(vfob_hz))
                            _check_rig_ok(self._rig, "generic UL set_freq(VFOB)")
                            time.sleep(0.05)
                            # Icom CI-V backends (e.g. IC-705) leave their
                            # internal CURR on VFO-B after this call, so the
                            # rig keeps displaying UL as the main frequency.
                            # Same quirk as the satmode same-band fallback
                            # above — explicitly reselect VFO-A to restore
                            # the DL display.
                            #
                            # (FTX-1F has its own branch above and never reaches here.)
                            self._rig.set_vfo(rx_vfo)
                        self._last_ul_hz = vfob_hz
            return True
        except RigControlError as exc:
            # Explicit Hamlib-return-code failure from a _check_rig_ok() call
            # above -- re-raise so it reaches HamlibDirectController's caller
            # (main_window.py's _rig_send(), which already emits it to the
            # status bar) instead of being silently logged and forgotten,
            # unlike an unexpected/unclassified exception (below).
            logger.error("RigDirect.set_vfo_frequencies: %s", exc)
            raise
        except Exception as exc:
            logger.error("RigDirect.set_vfo_frequencies: %s", exc)
            return False

    def send_mode_only(self, dl_mode: str, ul_mode: str) -> None:
        """Set mode on the DL (RX) and UL (TX) VFOs.

        Opens a dedicated short-lived serial connection so that the mode can be
        set even when the main tracking connection has already been disconnected
        — mirroring HamlibNetController which opens a fresh TCP socket per call.
        Icom satmode rigs use RIG_VFO_MAIN/SUB; generic rigs use RIG_VFO_A/B.
        Silently ignores all errors (best-effort).

        Icom satmode rigs use RIG_VFO_MAIN for DL and RIG_VFO_SUB for UL;
        generic rigs use RIG_VFO_A and RIG_VFO_B respectively.
        """
        self._current_dl_mode = dl_mode
        self._current_ul_mode = ul_mode
        logger.info("RigDirect: send_mode_only dl=%s ul=%s", dl_mode, ul_mode)
        if not HAMLIB_AVAILABLE:
            return
        rig: Any = None
        try:
            import Hamlib as _H  # lazy — avoids Qt TLS collision at startup

            # Build mode map from real Hamlib constants (available after import).
            # Python binding: set_mode(mode, passband[, vfo]) — vfo is the last arg.
            hamlib_mode: dict[str, int] = _build_live_hamlib_mode_map(_H, self._model_id)
            dl_hamlib = hamlib_mode.get(dl_mode, _H.RIG_MODE_FM)
            ul_hamlib = hamlib_mode.get(ul_mode, _H.RIG_MODE_FM)
            # For satmode rigs: use Main/Sub VFOs only while satmode is active
            # (cross-band operation).  When satmode has been exited (same-band
            # duplex path called _satmode_exit), use VFOA/VFOB so that mode is
            # set on the correct split VFOs.  Using _satmode_active avoids the
            # earlier _last_ul_hz=None race that selected wrong VFOs on the very
            # first mode-set call after connect.
            _use_satmode_vfo = self._satmode and self._satmode_active
            dl_vfo = _H.RIG_VFO_MAIN if _use_satmode_vfo else _H.RIG_VFO_A
            # RIG_VFO_SUB (ic9700_set_vfo: CI-V 07 D1 = Sub Band select) is the
            # correct VFO for satmode UL mode setting.  RIG_VFO_SUB_A is invalid
            # in satmode and ic9700_set_vfo rejects it with EINVAL.
            ul_vfo = int(_H.RIG_VFO_SUB) if _use_satmode_vfo else _H.RIG_VFO_B
            rig = _H.Rig(self._model_id)
            rig.set_conf("rig_pathname", self._port)
            rig.set_conf("serial_speed", str(self._baud_rate))
            if self._civ_addr:
                rig.set_conf("civaddr", normalize_civ_addr(self._civ_addr))
            with self._port_lock:
                _open_rig_with_retry(rig, "RigDirect send_mode_only: open()")
                if self._radio_type == "tx_only":
                    # Simplex TX rig: one VFO, so the mode is set once with no
                    # VFO switching.
                    rig.set_mode(dl_hamlib, 0)
                elif _use_satmode_vfo:
                    # Icom satmode rigs support set_mode(mode, 0, VFO_MAIN/SUB_A)
                    # directly — no VFO switch needed.
                    rig.set_mode(dl_hamlib, 0, dl_vfo)
                    rig.set_mode(ul_hamlib, 0, ul_vfo)
                else:
                    # Non-satmode rigs (FTX-1F, FT-991A etc.): set_mode with an
                    # explicit VFO_B argument hangs (~39 s Hamlib timeout) because
                    # the backend does not support per-VFO mode setting without
                    # switching the active VFO first.  Mirror the rigctld sequence:
                    #   V VFOB → set_mode(UL) → V VFOA → set_mode(DL)
                    vfo_b = int(_H.RIG_VFO_B)
                    vfo_a = int(_H.RIG_VFO_A)
                    rig.set_vfo(vfo_b)
                    rig.set_mode(ul_hamlib, 0)
                    rig.set_vfo(vfo_a)
                    rig.set_mode(dl_hamlib, 0)
            logger.info("RigDirect: send_mode_only done")
        except Exception as exc:
            logger.error("RigDirect.send_mode_only: %s", exc)
        finally:
            if rig is not None:
                with contextlib.suppress(Exception):
                    rig.close()

    def _apply_mode_and_ctcss_hamlib(self, dl_mode: str, ul_mode: str, ctcss_hz: float) -> bool:
        """Set mode and CTCSS on satmode rigs via Hamlib (cross-platform).

        Opens a fresh Hamlib session (satmode=1 is already set in the rig
        hardware from a prior connect() or satmode_warmup()).  The second
        rig.open() reads satmode=1 from the rig → cache->satmode=1 is
        established, which allows set_mode(VFO_MAIN/SUB) and correct CI-V
        routing.

        Sequence:
          open()
          set_mode(dl_hamlib, 0, VFO_MAIN)
          set_mode(ul_hamlib, 0, VFO_SUB)
          set_vfo(VFO_SUB)
          set_ctcss_tone(VFO_SUB, deci_hz)  [tone=0 to clear]
          set_func(FUNC_TONE, 1/0)           [on Sub]
          set_vfo(VFO_MAIN)
          set_func(FUNC_TONE, 0)             [clear any bleed on Main]
          close()

        Returns True on success, False on error.
        """
        try:
            import Hamlib as _H  # noqa: PLC0415
        except ImportError:
            self._last_hamlib_error = "Hamlib not available"
            logger.error("RigDirect._apply_mode_and_ctcss_hamlib: Hamlib not available")
            return False

        hamlib_mode: dict[str, int] = _build_live_hamlib_mode_map(_H, self._model_id)
        dl_hamlib = hamlib_mode.get(dl_mode, _H.RIG_MODE_FM)
        ul_hamlib = hamlib_mode.get(ul_mode, _H.RIG_MODE_FM)
        vfo_main = int(_H.RIG_VFO_MAIN)
        vfo_sub = int(_H.RIG_VFO_SUB)
        func_tone = _H.RIG_FUNC_TONE
        enable = ctcss_hz > 0
        tone_deci = int(round(abs(ctcss_hz) * 10)) if enable else 0

        # TEMP_DATA_MODE_DIAG_LOG (GitHub Issue #16 — remove once root-caused):
        # confirm the requested mode strings resolved to the Hamlib constants
        # we expect (e.g. "-D" modes -> RIG_MODE_PKTUSB/PKTLSB) before any CI-V
        # is sent. _open_rig_with_retry() below already activates Hamlib's own
        # raw CI-V trace to hamlib_trace.log, so this app-level log line is
        # only for correlating that trace with which call it belongs to.
        logger.info(
            "RigDirect._apply_mode_and_ctcss_hamlib: DIAG requested dl_mode=%s(hamlib=%d) "
            "ul_mode=%s(hamlib=%d)",
            dl_mode,
            dl_hamlib,
            ul_mode,
            ul_hamlib,
        )

        def _make_rig() -> Any:
            r = _H.Rig(self._model_id)
            r.set_conf("rig_pathname", self._port)
            r.set_conf("serial_speed", str(self._baud_rate))
            if self._civ_addr:
                r.set_conf("civaddr", normalize_civ_addr(self._civ_addr))
            return r

        # Detect same-band from stored transponder frequencies.
        # IC-9100/9700 satmode requires different bands for Main/Sub; same-band
        # pairs must use normal split (VFO-A=RX, VFO-B=TX) instead.
        is_same_band = (
            self._transponder_dl_hz is not None
            and self._transponder_ul_hz is not None
            and self._freq_band(self._transponder_dl_hz) == self._freq_band(self._transponder_ul_hz)
        )

        is_rx_only = self._transponder_is_rx_only()

        rig = None
        rig2 = None
        with self._port_lock:
            try:
                # Delays throughout this sequence are deliberately more
                # generous than the ~0.1-0.3s that sufficed in Linux testing
                # -- see the equivalent comment in connect() for why. Each
                # write is also return-code-checked (raises RigControlError
                # on failure) so a rejected/timed-out command surfaces
                # instead of leaving part of the rig un-configured while
                # everything else silently proceeds as if it succeeded.
                if is_rx_only:
                    # Receive-only transponder (no uplink, e.g. the ISS SSTV
                    # downlink): SAT mode off, split off, DL on VFO-A (GitHub Issue #36).
                    vfo_a = int(_H.RIG_VFO_A)
                    rig2 = _make_rig()
                    _open_rig_with_retry(rig2, "rx-only: open()")
                    time.sleep(0.5)
                    rig2.set_func(_H.RIG_FUNC_SATMODE, 0)
                    _check_rig_ok(rig2, "rx-only: set_func(SATMODE,0)")
                    time.sleep(0.6)  # wait for the rig's normal-mode memory restore
                    if self._model_id in _SATMODE_USE_VFO_SUB:
                        # IC-9700: Hamlib's set_split_vfo is unreliable (Issue #35),
                        # and writing a frequency on another band makes the rig
                        # restore that band's own split state, so split is sent
                        # as raw CI-V once, AFTER the frequency/mode writes below.
                        pass
                    else:
                        rig2.set_split_vfo(int(_H.RIG_VFO_CURR), 0, vfo_a)
                        _check_rig_ok(rig2, "rx-only: set_split_vfo(off)")
                        time.sleep(0.2)
                    rig2.set_freq(vfo_a, int(self._transponder_dl_hz))  # type: ignore[arg-type]
                    _check_rig_ok(rig2, "rx-only: set_freq(VFOA/DL)")
                    time.sleep(0.2)
                    rig2.set_mode(dl_hamlib, 0, vfo_a)
                    _check_rig_ok(rig2, "rx-only: set_mode(VFOA/DL)")
                    time.sleep(0.2)
                    rb_dl_mode, rb_dl_pb = rig2.get_mode(vfo_a)
                    logger.info(
                        "RigDirect._apply_mode_and_ctcss_hamlib: DIAG readback "
                        "VFOA/DL mode=%d(requested %d) pb=%d (rx-only)",
                        rb_dl_mode,
                        dl_hamlib,
                        rb_dl_pb,
                    )
                    rig2.set_vfo(vfo_a)
                    if self._model_id in _SATMODE_USE_VFO_SUB:
                        rig2.close()
                        rig2 = None
                        time.sleep(0.3)
                        self._ensure_split_state_civ(False, "rx-only", send_first=True)
                    logger.info("RigDirect._apply_mode_and_ctcss_hamlib: rx-only dl=%s OK", dl_mode)
                elif is_same_band:
                    # Same-band path (V/V or U/U): exit SAT mode, use normal split.
                    # CTCSS is intentionally skipped — same-band satellite transponders
                    # do not require uplink access tones.
                    vfo_a = int(_H.RIG_VFO_A)
                    vfo_b = int(_H.RIG_VFO_B)
                    vfo_curr = int(_H.RIG_VFO_CURR)
                    rig2 = _make_rig()
                    _open_rig_with_retry(rig2, "same-band: open()")
                    time.sleep(0.5)
                    rig2.set_func(_H.RIG_FUNC_SATMODE, 0)
                    _check_rig_ok(rig2, "same-band: set_func(SATMODE,0)")
                    time.sleep(0.6)  # wait for IC-9100 normal-mode memory restore
                    if self._model_id in _SATMODE_USE_VFO_SUB:
                        # IC-9700: Hamlib's set_split_vfo() is rejected here (error -1,
                        # GitHub Issue #35), which aborted the whole preset. Split ON
                        # is sent as a raw CI-V frame once, AFTER the frequency/mode
                        # writes below (an earlier send is undone when the rig
                        # restores another band's split state; Issue #36).
                        pass
                    else:
                        rig2.set_split_vfo(vfo_curr, 1, vfo_b)
                        _check_rig_ok(rig2, "same-band: set_split_vfo")
                        time.sleep(0.2)
                    # Write frequencies to anchor VFO-A/B band assignment
                    rig2.set_freq(vfo_a, int(self._transponder_dl_hz))  # type: ignore[arg-type]
                    _check_rig_ok(rig2, "same-band: set_freq(VFOA/DL)")
                    time.sleep(0.2)
                    rig2.set_freq(vfo_b, int(self._transponder_ul_hz))  # type: ignore[arg-type]
                    _check_rig_ok(rig2, "same-band: set_freq(VFOB/UL)")
                    time.sleep(0.2)
                    rig2.set_mode(dl_hamlib, 0, vfo_a)
                    _check_rig_ok(rig2, "same-band: set_mode(VFOA/DL)")
                    time.sleep(0.2)
                    rb_dl_mode, rb_dl_pb = rig2.get_mode(vfo_a)
                    logger.info(
                        "RigDirect._apply_mode_and_ctcss_hamlib: DIAG readback "
                        "VFOA/DL mode=%d(requested %d) pb=%d",
                        rb_dl_mode,
                        dl_hamlib,
                        rb_dl_pb,
                    )
                    rig2.set_mode(ul_hamlib, 0, vfo_b)
                    _check_rig_ok(rig2, "same-band: set_mode(VFOB/UL)")
                    time.sleep(0.2)
                    rb_ul_mode, rb_ul_pb = rig2.get_mode(vfo_b)
                    logger.info(
                        "RigDirect._apply_mode_and_ctcss_hamlib: DIAG readback "
                        "VFOB/UL mode=%d(requested %d) pb=%d",
                        rb_ul_mode,
                        ul_hamlib,
                        rb_ul_pb,
                    )
                    rig2.set_vfo(vfo_a)  # restore display to DL VFO
                    if self._model_id in _SATMODE_USE_VFO_SUB:
                        rig2.close()
                        rig2 = None
                        time.sleep(0.3)
                        self._ensure_split_state_civ(True, "same-band", send_first=True)
                    logger.info(
                        "RigDirect._apply_mode_and_ctcss_hamlib: same-band dl=%s ul=%s no-CTCSS OK",
                        dl_mode,
                        ul_mode,
                    )
                else:
                    # Cross-band path: SAT mode sequence.
                    # Step 1: open → set_func(SATMODE, 1) → close
                    rig = _make_rig()
                    _open_rig_with_retry(rig, "cross-band: open() [step 1]")
                    time.sleep(0.5)
                    rig.set_func(_H.RIG_FUNC_SATMODE, 1)
                    _check_rig_ok(rig, "cross-band: set_func(SATMODE,1)")
                    time.sleep(0.5)
                    rig.close()
                    rig = None
                    time.sleep(0.5)

                    # Step 2: second open() reads satmode=1 → cache->satmode=1
                    rig2 = _make_rig()
                    _open_rig_with_retry(rig2, "cross-band: open() [step 2]")
                    time.sleep(0.5)
                    # IC-9700: force cache->satmode=1 with extra set_func after open().
                    if self._model_id in _SATMODE_USE_VFO_SUB:
                        rig2.set_func(_H.RIG_FUNC_SATMODE, 1)
                        _check_rig_ok(rig2, "cross-band: IC-9700 extra set_func(SATMODE,1)")
                        time.sleep(0.2)
                        logger.info(
                            "RigDirect._apply_mode_and_ctcss_hamlib: IC-9700 extra set_func"
                        )

                    # Stage 1: write DL/UL frequencies to anchor IC-9100/9700 SAT mode
                    # Main/Sub band assignment BEFORE setting modes.
                    if self._transponder_dl_hz is not None:
                        vfo_ul_preset = (
                            int(_H.RIG_VFO_SUB)
                            if self._model_id in _SATMODE_USE_VFO_SUB
                            else int(_H.RIG_VFO_TX)
                        )
                        logger.info(
                            "RigDirect._apply_mode_and_ctcss_hamlib: freq preset DL=%.3fMHz",
                            self._transponder_dl_hz / 1e6,
                        )
                        rig2.set_freq(vfo_main, int(self._transponder_dl_hz))
                        _check_rig_ok(rig2, "cross-band: freq preset DL")
                        time.sleep(0.2)
                        if self._transponder_ul_hz is not None:
                            logger.info(
                                "RigDirect._apply_mode_and_ctcss_hamlib: freq preset UL=%.3fMHz",
                                self._transponder_ul_hz / 1e6,
                            )
                            if self._model_id in _SATMODE_UL_SUB_SELECT_FALLBACK:
                                self._write_satmode_ul_freq(
                                    rig2, int(self._transponder_ul_hz), "cross-band: freq preset UL"
                                )
                            else:
                                rig2.set_freq(vfo_ul_preset, int(self._transponder_ul_hz))
                                _check_rig_ok(rig2, "cross-band: freq preset UL")
                            time.sleep(0.2)

                    # Mode: Main (DL) and Sub (UL)
                    rig2.set_mode(dl_hamlib, 0, vfo_main)
                    _check_rig_ok(rig2, "cross-band: set_mode(MAIN/DL)")
                    time.sleep(0.2)
                    rb_dl_mode, rb_dl_pb = rig2.get_mode(vfo_main)
                    logger.info(
                        "RigDirect._apply_mode_and_ctcss_hamlib: DIAG readback "
                        "MAIN/DL mode=%d(requested %d) pb=%d",
                        rb_dl_mode,
                        dl_hamlib,
                        rb_dl_pb,
                    )
                    # Sub (UL): base sideband + DATA flag via raw CI-V over
                    # pyserial instead of Hamlib's set_mode() (GitHub Issue
                    # #16). Hamlib's own icom_set_mode() cannot reliably
                    # apply the DATA-mode flag to Sub on Main/Sub+A/B rigs
                    # like the IC-9700 (confirmed live -- base sideband
                    # lands correctly but the DATA flag does not; traced to
                    # icom_set_mode() forcing -RIG_ENAVAIL for its fast
                    # combined "0x26" command whenever force_vfo_swap is
                    # set, which it always is for RIG_VFO_SUB here, falling
                    # back to a legacy "1A 06" command that does not stick
                    # on Sub for this rig family). A previous attempt used
                    # Hamlib's rig.send_raw() here and crashed the process
                    # (stack smashing in the Python SWIG binding -- the same
                    # class of risk this project's CLAUDE.md already flagged
                    # send_raw() for). Plain pyserial has no such crash risk,
                    # so this sends the identical CI-V bytes via pyserial
                    # instead, closing Hamlib's session first (pyserial needs
                    # exclusive access to the port) and reopening it
                    # afterward to continue with CTCSS below.
                    rig2.close()
                    rig2 = None
                    time.sleep(0.3)
                    rb_ul_mode_byte, rb_ul_data_flag = self._send_sub_mode_civ_pyserial(ul_mode)
                    logger.info(
                        "RigDirect._apply_mode_and_ctcss_hamlib: DIAG readback (pyserial) "
                        "SUB/UL mode_byte=0x%02X data_flag=0x%02X (ul_mode=%s; "
                        "0x00=LSB 0x01=USB; data_flag!=0 means DATA mode ON)",
                        rb_ul_mode_byte,
                        rb_ul_data_flag,
                        ul_mode,
                    )
                    time.sleep(0.3)
                    rig2 = _make_rig()
                    _open_rig_with_retry(rig2, "cross-band: reopen after Sub mode (pyserial)")
                    time.sleep(0.5)
                    # IC-9700: re-force cache->satmode=1 with the same extra
                    # set_func used after Step 2's open() above -- this
                    # reopen is a THIRD open() on this same logical
                    # operation, and without repeating this cache fix here
                    # too, this fresh Hamlib session doesn't believe
                    # satmode is active (even though the physical rig still
                    # is -- our pyserial writes only changed VFO selection
                    # and mode, never satmode itself), and the later
                    # set_vfo(MAIN) restore below gets rejected by the rig
                    # (Hamlib error -9, confirmed live).
                    if self._model_id in _SATMODE_USE_VFO_SUB:
                        rig2.set_func(_H.RIG_FUNC_SATMODE, 1)
                        _check_rig_ok(
                            rig2, "cross-band: IC-9700 extra set_func(SATMODE,1) after reopen"
                        )
                        time.sleep(0.2)
                        logger.info(
                            "RigDirect._apply_mode_and_ctcss_hamlib: IC-9700 extra set_func "
                            "after Sub mode (pyserial) reopen"
                        )

                    # CTCSS on Sub (TX/UL)
                    rig2.set_vfo(vfo_sub)
                    _check_rig_ok(rig2, "cross-band: set_vfo(SUB) for CTCSS")
                    time.sleep(0.2)
                    if enable:
                        # Only send an actual tone value when enabling one --
                        # sending tone_deci=0 (no real CTCSS tone is 0 Hz) to
                        # "disable" is rejected by the rig (Hamlib error -9,
                        # confirmed live against an IC-9700 selecting RS-44,
                        # which has no CTCSS tone at all). set_func(TONE, 0)
                        # below is what actually disables the encoder.
                        rig2.set_ctcss_tone(vfo_sub, tone_deci)
                        _check_rig_ok(rig2, "cross-band: set_ctcss_tone(SUB)")
                        time.sleep(0.2)
                    rig2.set_func(func_tone, 1 if enable else 0)
                    _check_rig_ok(rig2, "cross-band: set_func(TONE, SUB)")
                    time.sleep(0.2)
                    # Restore Main and clear any bleed-through
                    rig2.set_vfo(vfo_main)
                    _check_rig_ok(rig2, "cross-band: set_vfo(MAIN) restore")
                    time.sleep(0.1)
                    rig2.set_func(func_tone, 0)
                    _check_rig_ok(rig2, "cross-band: set_func(TONE off, MAIN)")
                    logger.info(
                        "RigDirect._apply_mode_and_ctcss_hamlib: dl=%s ul=%s ctcss=%.1fHz OK",
                        dl_mode,
                        ul_mode,
                        ctcss_hz,
                    )
                self._last_hamlib_error = None
                return True
            except Exception as exc:
                self._last_hamlib_error = str(exc)
                logger.error("RigDirect._apply_mode_and_ctcss_hamlib: %s", exc)
                return False
            finally:
                if rig is not None:
                    with contextlib.suppress(Exception):
                        rig.close()
                if rig2 is not None:
                    with contextlib.suppress(Exception):
                        rig2.close()

    def _apply_mode_and_ctcss_cat_ftx1(self, dl_mode: str, ul_mode: str, ctcss_hz: float) -> None:
        """Set mode and CTCSS on FTX-1F via raw CAT commands (no Hamlib calls).

        Uses MD commands (no VFO switching required) followed by existing
        CN/CT CTCSS commands.  All writes go through os.open() on the serial
        port so the rig does not need to be connected via Hamlib.

        Sequence:
          MD1{ul_code};   — SUB side (TX/UL) mode
          MD0{dl_code};   — MAIN side (RX/DL) mode
          CN10{tone:03d}; — CTCSS tone number on SUB (if tone > 0)
          CT11;           — CTCSS ENC ON on SUB (if tone > 0)
          CT10;           — CTCSS OFF on SUB (if tone <= 0)
        """
        ul_code = _FTX1_MODE_CODES.get(ul_mode, "4")
        dl_code = _FTX1_MODE_CODES.get(dl_mode, "4")

        commands: list[bytes] = [
            f"MD1{ul_code};".encode(),
            f"MD0{dl_code};".encode(),
        ]

        if ctcss_hz > 0:
            tone_number = CTCSS_TABLE.get(ctcss_hz)
            if tone_number is not None:
                commands.append(f"CN10{tone_number:03d};".encode())
                commands.append(b"CT11;")
            else:
                logger.warning(
                    "RigDirect.ftx1: %.1f Hz not in CTCSS_TABLE, skipping CTCSS", ctcss_hz
                )
        else:
            commands.append(b"CT10;")

        logger.info(
            "RigDirect: FTX-1 CAT mode+CTCSS dl=%s ul=%s ctcss=%.1f port=%s",
            dl_mode,
            ul_mode,
            ctcss_hz,
            self._port,
        )
        # pyserial (not raw os.open) so the port is opened at the baud rate
        # configured in Rig Settings. A raw open leaves the tty at the OS
        # default (9600 on macOS), so commands sent to a rig configured for
        # e.g. 38400 baud are silently ignored.
        try:
            import serial  # pyserial — optional dependency

            with self._port_lock, serial.Serial(self._port, self._baud_rate, timeout=1) as ser:
                for raw in commands:
                    ser.write(raw)
                    time.sleep(0.05)  # brief inter-command gap
        except Exception as exc:
            logger.error("RigDirect.ftx1 CAT: %s", exc)

    def _apply_mode_and_ctcss_cat_ft991(self, dl_mode: str, ul_mode: str, ctcss_hz: float) -> None:
        """Set mode and CTCSS on FT-991/FT-991A via raw CAT commands (no Hamlib calls).

        FT-991/FT-991A MD command only targets Main VFO (P1=0 fixed).
        VFO-B (UL/TX) mode requires SV swap:
          SV;            — swap VFO-B to Main
          MD0{ul_code};  — set UL mode on (now Main = original VFO-B)
          SV;            — swap back, VFO-A is Main again
          MD0{dl_code};  — set DL mode on Main (VFO-A)

        CTCSS (TX-global, no SV swap needed):
          CN00{tone:03d}; — CTCSS tone index (P1=0 fixed, P2=0=CTCSS)
          CT02;           — CTCSS ENC ON
          CT00;           — CTCSS OFF (when ctcss_hz <= 0)

        Uses pyserial (not os.open) so that termios / baud rate are configured
        correctly.  Acquires _port_lock to prevent race with rig.open() in
        connect().
        """
        dl_code = _FT991_MODE_MAP.get(dl_mode, "4")
        ul_code = _FT991_MODE_MAP.get(ul_mode, "4")

        if self._radio_type == "tx_only":
            # Simplex TX rig: one VFO, no SV swap.
            commands: list[bytes] = [f"MD0{dl_code};".encode()]
        else:
            commands = [b"SV;", f"MD0{ul_code};".encode()]
            if ctcss_hz <= 0:
                # CTCSS OFF must reach the TX VFO (VFO-B in the split used for
                # satellites) too, not just VFO-A: a tone left on VFO-B made
                # the rig show ENC and add a sub-audible tone to every data
                # transmission. Done inside the swap, where VFO-B is Main.
                commands.append(b"CT00;")
            commands += [b"SV;", f"MD0{dl_code};".encode()]

        if ctcss_hz > 0:
            tone_number = CTCSS_TABLE.get(ctcss_hz)
            if tone_number is not None:
                commands.append(f"CN00{tone_number:03d};".encode())
                commands.append(b"CT02;")
            else:
                logger.warning(
                    "RigDirect.ft991: %.1f Hz not in CTCSS_TABLE, skipping CTCSS", ctcss_hz
                )
        else:
            commands.append(b"CT00;")

        logger.info(
            "RigDirect: FT-991 CAT mode+CTCSS dl=%s ul=%s ctcss=%.1f port=%s",
            dl_mode,
            ul_mode,
            ctcss_hz,
            self._port,
        )
        try:
            import serial  # pyserial — optional dependency

            with self._port_lock, serial.Serial(self._port, self._baud_rate, timeout=2) as ser:
                for raw in commands:
                    ser.write(raw)
                    time.sleep(0.05)  # brief inter-command gap for FT-991 processing
        except Exception as exc:
            logger.error("RigDirect.ft991 CAT: %s", exc)

    def _open_new_rig_session(self, _H: Any, what: str) -> Any:
        """Create and open a fresh Hamlib Rig for this controller's port.

        Closes the half-opened Rig if open fails, so a failed attempt never
        leaves the serial port held (Issue #37).
        """
        new_rig = _H.Rig(self._model_id)
        new_rig.set_conf("rig_pathname", self._port)
        new_rig.set_conf("serial_speed", str(self._baud_rate))
        if self._civ_addr:
            new_rig.set_conf("civaddr", normalize_civ_addr(self._civ_addr))
        try:
            _open_rig_with_retry(new_rig, what)
        except Exception:
            with contextlib.suppress(Exception):
                new_rig.close()
            raise
        return new_rig

    def _resend_mode_ctcss_via_rig(self) -> None:
        """Stage 2: re-apply mode and CTCSS via self._rig after first UL write.

        Called from _set_vfo_frequencies_locked when _pending_mode_ctcss is True
        and the first DL+UL frequency pair has been written to the rig.
        At that point IC-9100/9700 SAT mode Main/Sub band assignment is locked
        to the new satellite, so modes/CTCSS land on the correct VFOs.
        Called with _rig_cmd_lock held; self._rig is guaranteed non-None here.

        GitHub Issue #16 follow-up: the Sub (UL) mode step used to go through
        self._rig.set_mode() directly, which cannot reliably apply the
        DATA-mode flag on Sub for this rig family (the same bug already
        fixed in _apply_mode_and_ctcss_hamlib()) -- reverting a just-applied
        LSB-D/USB-D back to plain LSB/USB right after Connect. This now uses
        the same _send_sub_mode_civ_pyserial() fix, which requires closing
        this live Hamlib session first (pyserial needs exclusive port
        access) and reopening it afterward. This whole method runs
        synchronously with _rig_cmd_lock already held by the caller (see
        _set_vfo_frequencies_locked), so no other Doppler write can race
        with the close/reopen -- the rig's actual tuned frequency/mode is
        unaffected by the software session being closed and reopened.
        """
        if self._rig is None:
            return
        try:
            import Hamlib as _H  # noqa: PLC0415

            hamlib_mode: dict[str, int] = _build_live_hamlib_mode_map(_H, self._model_id)
            dl_hamlib = hamlib_mode.get(self._current_dl_mode, _H.RIG_MODE_FM)
            vfo_main = int(_H.RIG_VFO_MAIN)
            vfo_sub = int(_H.RIG_VFO_SUB)
            func_tone = _H.RIG_FUNC_TONE
            enable = self._current_ctcss_hz > 0
            tone_deci = int(round(self._current_ctcss_hz * 10)) if enable else 0

            self._rig.set_mode(dl_hamlib, 0, vfo_main)
            _check_rig_ok(self._rig, "stage2: set_mode(MAIN/DL)")
            time.sleep(0.05)

            self._rig.close()
            self._rig = None
            time.sleep(0.3)
            try:
                self._send_sub_mode_civ_pyserial(self._current_ul_mode)
            except Exception as exc:
                logger.warning(
                    "RigDirect: stage2 Sub pyserial write failed, "
                    "reopening anyway to keep Doppler tracking alive: %s",
                    exc,
                )
            time.sleep(0.3)
            new_rig = self._open_new_rig_session(_H, "stage2: reopen after Sub mode (pyserial)")
            time.sleep(0.5)
            # Publish the reopened session immediately: from here on the
            # Doppler loop has a live handle again even if one of the
            # CI-V steps below fails (Issue #37: a rejected SATMODE write
            # used to leave self._rig None and stop Doppler for good).
            self._rig = new_rig
            # IC-9700: re-force cache->satmode=1, same as the reopen in
            # _apply_mode_and_ctcss_hamlib() (without it, set_vfo(MAIN)
            # below gets rejected with Hamlib error -9). The rig can answer
            # NG right after a reopen, so retry a few times.
            if self._model_id in _SATMODE_USE_VFO_SUB:
                for _attempt in range(1, 4):
                    new_rig.set_func(_H.RIG_FUNC_SATMODE, 1)
                    try:
                        _check_rig_ok(
                            new_rig, "stage2: IC-9700 extra set_func(SATMODE,1) after reopen"
                        )
                        break
                    except RigControlError:
                        if _attempt == 3:
                            raise
                        logger.warning(
                            "RigDirect stage2: SATMODE set rejected (attempt %d/3), retrying",
                            _attempt,
                        )
                        time.sleep(0.5)
                time.sleep(0.2)

            self._rig.set_vfo(vfo_sub)
            _check_rig_ok(self._rig, "stage2: set_vfo(SUB) for CTCSS")
            time.sleep(0.05)
            if enable:
                # Only send an actual tone value when enabling one -- tone_deci=0
                # ("no tone") is rejected by the rig (Hamlib error -9), same
                # known quirk already guarded against in
                # _apply_mode_and_ctcss_hamlib().
                self._rig.set_ctcss_tone(vfo_sub, tone_deci)
                _check_rig_ok(self._rig, "stage2: set_ctcss_tone(SUB)")
                time.sleep(0.05)
            self._rig.set_func(func_tone, 1 if enable else 0)
            _check_rig_ok(self._rig, "stage2: set_func(TONE, SUB)")
            time.sleep(0.05)
            self._rig.set_vfo(vfo_main)
            _check_rig_ok(self._rig, "stage2: set_vfo(MAIN) restore")
            time.sleep(0.05)
            self._rig.set_func(func_tone, 0)
            _check_rig_ok(self._rig, "stage2: set_func(TONE off, MAIN)")
            logger.info(
                "RigDirect: Stage-2 mode/CTCSS resent dl=%s ul=%s ctcss=%.1fHz",
                self._current_dl_mode,
                self._current_ul_mode,
                self._current_ctcss_hz,
            )
        except Exception as exc:
            logger.warning("RigDirect._resend_mode_ctcss_via_rig: %s", exc)
            if self._rig is None:
                # The old session was closed and no new one was published
                # (reopen itself failed): try once more so Doppler tracking
                # does not stay dead with "NoneType has no attribute set_freq".
                try:
                    import Hamlib as _H2  # noqa: PLC0415

                    time.sleep(0.5)
                    self._rig = self._open_new_rig_session(_H2, "stage2: recovery reopen")
                    logger.info("RigDirect: stage2 recovery reopen succeeded")
                except Exception as exc2:
                    logger.error("RigDirect: stage2 recovery reopen failed: %s", exc2)
            # Recorded (not raised) so on-demand callers -- currently just
            # apply_mode_ctcss_live() -- can surface the failure to the user.
            # The Stage-2 caller (_set_vfo_frequencies_locked) does not check
            # this field, so its existing swallow-and-log behaviour on connect
            # is unchanged.
            self._last_hamlib_error = str(exc)

    def apply_mode_ctcss_live(self, dl_mode: str, ul_mode: str, ctcss_hz: float) -> None:
        """Change mode/CTCSS on an already-connected cross-band satmode rig
        without disconnecting (GitHub Issues #21/#22).

        Used by the Radio Control CW and DATA toggle buttons so a mid-pass
        mode change on IC-9100/9700 etc. (e.g. switching to CW to find the
        signal, then back to SSB or to a DATA mode for FT4) no longer forces
        a reconnect. Reuses the exact CI-V sequence already proven for
        Stage-2 resend (_resend_mode_ctcss_via_rig()) -- self._rig stays
        open throughout except for the brief pyserial-exclusive close/reopen
        needed for the Sub DATA-flag write; no SAT mode OFF/ON re-entry.

        Only valid while satmode is actively cross-band
        (self._satmode_active) -- the DL/UL band anchor is assumed
        unchanged (mode toggles never touch frequency). Same-band duplex
        and not-yet-connected rigs are handled elsewhere by the caller.

        Raises RigControlError if not connected/cross-band, or if the CI-V
        sequence itself fails.
        """
        if self._rig is None or not self.is_connected:
            raise RigControlError("Rig not connected")
        if not self._satmode_active:
            raise RigControlError("Not in cross-band SAT mode")
        with self._rig_cmd_lock:
            self._current_dl_mode = dl_mode
            self._current_ul_mode = ul_mode
            self._current_ctcss_hz = ctcss_hz
            self._last_hamlib_error = None
            self._resend_mode_ctcss_via_rig()
            failure = self._last_hamlib_error
        if failure:
            # Issue #37: after a failed live resend the IC-9700 can keep
            # answering NG to every CI-V command for a minute or more, which
            # freezes Doppler until the user disconnects and reconnects by
            # hand. Do exactly that automatically.
            if self._auto_reconnect_after_live_failure(failure):
                return
            raise RigControlError(failure)
        logger.info(
            "RigDirect: apply_mode_ctcss_live dl=%s ul=%s ctcss=%.1f (no disconnect)",
            dl_mode,
            ul_mode,
            ctcss_hz,
        )

    def _auto_reconnect_after_live_failure(self, reason: str) -> bool:
        """Disconnect and reconnect after a failed live mode/CTCSS change.

        The cached transponder state (_current_dl/ul_mode, _current_ctcss_hz)
        was already updated by the caller, so raising _pending_mode_ctcss makes
        the normal Stage-2 resend apply it on the first Doppler write after
        connect(). Returns True if the rig is connected again.
        """
        logger.warning("RigDirect: live mode/CTCSS failed (%s) -- auto-reconnecting", reason)
        try:
            self.disconnect()
            time.sleep(1.0)
            self._pending_mode_ctcss = True
            ok = self.connect()
        except Exception as exc:
            logger.error("RigDirect: auto-reconnect raised: %s", exc)
            return False
        if ok:
            logger.info("RigDirect: auto-reconnect succeeded; Doppler tracking resumes")
        else:
            logger.error("RigDirect: auto-reconnect failed")
        return bool(ok)

    def _send_freq_preset_direct(self, dl_hz: float, ul_hz: float) -> None:
        """Briefly open the rig to write DL/UL frequencies at transponder selection.

        Mirrors NET-mode _send_freq_preset_independent() so the rig display
        shows the correct frequencies immediately, before the user presses Connect.
        Skipped when the rig is already connected (Doppler loop writes frequencies).
        Uses _port_lock so it cannot race with connect() / apply_transponder_state().

        FT-991/991A/991AM: use raw CAT via pyserial (FA/FB/FT3) — Hamlib
        set_split_vfo is unreliable for this model (ST command not supported).
        Other models: use Hamlib open/set_freq/close as before.
        """
        with self._port_lock:
            if self._rig is not None:
                return  # Doppler loop is running; let it handle frequencies
            try:
                if self._model_id in _FTX1_MODEL_IDS:
                    import serial as _serial

                    with _serial.Serial(self._port, self._baud_rate, timeout=1) as ser:
                        ser.write(f"FA{int(dl_hz):09d};".encode())
                        time.sleep(0.05)
                        ser.write(f"FB{int(ul_hz):09d};".encode())
                        time.sleep(0.05)
                        ser.write(b"FT1;")  # VFO-B TX = split ON (FTX-1F)
                elif self._model_id in _FT991_DIRECT_MODEL_IDS:
                    import serial as _serial

                    with _serial.Serial(self._port, self._baud_rate, timeout=1) as ser:
                        ser.write(f"FA{int(dl_hz):09d};".encode())
                        time.sleep(0.05)
                        ser.write(f"FB{int(ul_hz):09d};".encode())
                        time.sleep(0.05)
                        ser.write(b"FT3;")  # VFO-B TX = split ON (FT-991)
                elif self._model_id in _IC705_MODEL_IDS:
                    # IC-705: Hamlib's set_split_vfo() intermittently rejects
                    # this call (confirmed live — see _init_split() for the
                    # same fix). Send the raw CI-V split-ON frame via a
                    # separate pyserial connection first, then use Hamlib
                    # normally for the DL/UL frequency writes (those are
                    # reliable).
                    #
                    # Read back the rig's ACK before closing this session —
                    # see _init_split() for why an unread reply left in the
                    # kernel's tty input queue desyncs the Hamlib session
                    # opened right after.
                    import serial as _serial

                    civ = (
                        int(normalize_civ_addr(self._civ_addr), 16)
                        if self._civ_addr
                        else _IC705_DEFAULT_CIV_ADDR
                    )
                    with _serial.Serial(self._port, self._baud_rate, timeout=1) as ser:
                        ser.write(bytes([0xFE, 0xFE, civ, 0xE0, 0x0F, 0x01, 0xFD]))
                        ser.read(32)
                    time.sleep(0.1)

                    import Hamlib as _H

                    r = _H.Rig(self._model_id)
                    r.set_conf("rig_pathname", self._port)
                    r.set_conf("serial_speed", str(self._baud_rate))
                    r.open()
                    time.sleep(0.1)
                    r.set_freq(_H.RIG_VFO_A, int(dl_hz))
                    r.set_freq(_H.RIG_VFO_B, int(ul_hz))
                    r.close()
                else:
                    import Hamlib as _H

                    r = _H.Rig(self._model_id)
                    r.set_conf("rig_pathname", self._port)
                    r.set_conf("serial_speed", str(self._baud_rate))
                    r.open()
                    time.sleep(0.1)
                    r.set_split_vfo(_H.RIG_VFO_CURR, 1, _H.RIG_VFO_B)
                    r.set_freq(_H.RIG_VFO_A, int(dl_hz))
                    r.set_freq(_H.RIG_VFO_B, int(ul_hz))
                    r.close()
                logger.info(
                    "RigDirect: freq preset DL=%.3fMHz UL=%.3fMHz done",
                    dl_hz / 1e6,
                    ul_hz / 1e6,
                )
            except Exception as exc:
                logger.error("RigDirect: freq preset failed: %s", exc)

    def apply_transponder_state(self, dl_mode: str, ul_mode: str, ctcss_hz: float) -> None:
        """Apply mode and CTCSS atomically for Direct-mode rigs.

        Satmode rigs (IC-9100 / IC-9700 etc.):
          A single CI-V serial session handles SATMODE OFF→ON, DL/UL mode
          bytes, and CTCSS tone — no Hamlib call, no race condition.

        FTX-1F (model 1051):
          Raw CAT commands (MD / CN / CT) via os.open() — no VFO switching,
          no Hamlib call.  (The long freeze seen during development was caused
          by an incorrect baud rate setting, not a fundamental GIL issue.)

        FT-991 / FT-991A / FT-991AM (model 1035):
          Raw CAT via pyserial — SV swap for UL mode, CN/CT for CTCSS (no swap).

        Non-satmode rigs (other):
          Falls back to the base-class default (send_mode_only via Hamlib,
          then set_ctcss_tone via Hamlib).  These rigs are unaffected.
        """
        if self._satmode:
            self._current_dl_mode = dl_mode
            self._current_ul_mode = ul_mode
            self._current_ctcss_hz = ctcss_hz
            logger.info(
                "RigDirect: apply_transponder_state (satmode Hamlib) dl=%s ul=%s ctcss=%.1f",
                dl_mode,
                ul_mode,
                ctcss_hz,
            )
            if not self._apply_mode_and_ctcss_hamlib(dl_mode, ul_mode, ctcss_hz):
                detail = self._last_hamlib_error or "unknown error"
                raise RigControlError(f"Mode/CTCSS Error: {detail}")
            # Stage 2: after connect() + first Doppler UL write, re-confirm mode/CTCSS.
            # Only for cross-band — same-band uses normal split and _satmode_exit()
            # re-applies modes at Doppler startup; Stage-2 VFO_MAIN/SUB would be wrong.
            is_same_band_xpdr = (
                self._transponder_dl_hz is not None
                and self._transponder_ul_hz is not None
                and self._freq_band(self._transponder_dl_hz)
                == self._freq_band(self._transponder_ul_hz)
            )
            if not is_same_band_xpdr and not self._transponder_is_rx_only():
                self._pending_mode_ctcss = True
        elif self._model_id in _FTX1_MODEL_IDS:
            self._apply_mode_and_ctcss_cat_ftx1(dl_mode, ul_mode, ctcss_hz)
        elif self._model_id in _FT991_DIRECT_MODEL_IDS:
            self._apply_mode_and_ctcss_cat_ft991(dl_mode, ul_mode, ctcss_hz)
        else:
            super().apply_transponder_state(dl_mode, ul_mode, ctcss_hz)

    def send_ctcss_cat(
        self,
        tone_hz: float,
        cat_on_template: str,
        cat_off_template: str,
    ) -> None:
        """Send a custom CTCSS CAT command directly to the serial port.

        Writes each ';'-separated sub-command to the serial device using a
        direct file write (equivalent to printf '...' > /dev/FTX1CAT).
        Silently ignores errors (best-effort).
        """
        if tone_hz > 0 and cat_on_template:
            tone_number = CTCSS_TABLE.get(tone_hz)
            if tone_number is None:
                logger.warning("RigDirect.send_ctcss_cat: %.1f Hz not in CTCSS_TABLE", tone_hz)
                return
            template = cat_on_template.format(tone=tone_number)
        elif cat_off_template:
            template = cat_off_template
        else:
            return
        logger.info("RigDirect: send_ctcss_cat template=%r port=%s", template, self._port)
        for sub in template.split(";"):
            sub = sub.strip()
            if not sub:
                continue
            raw = (sub + ";").encode()
            try:
                fd = os.open(self._port, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
                try:
                    os.write(fd, raw)
                finally:
                    os.close(fd)
            except OSError as exc:
                logger.error("RigDirect.send_ctcss_cat write(%r): %s", raw, exc)

    def get_rig_info(self) -> RigInfo | None:
        """Return info about the connected rig."""
        if not self.is_connected:
            return None
        model_name = f"Model {self._model_id}"
        if self._hamlib is not None and self._rig is not None:
            with contextlib.suppress(Exception):
                model_name = self._rig.caps.model_name
        return RigInfo(
            model_id=self._model_id,
            model_name=model_name,
            port=self._port,
            baud_rate=self._baud_rate,
            state=self.state,
        )

    # -- Internal utilities --

    def _apply_ctcss_civ_via_send_raw(self, tone_hz: float) -> None:
        """Apply CTCSS via rig.send_raw() while Hamlib already holds the port.

        rig.send_raw(bytes) writes arbitrary bytes to the CI-V bus without
        going through Hamlib's command dispatching, so it works even when
        set_func(TONE) generates no CI-V for the IC-9100.
        """
        if self._rig is None:
            return
        civ = self._civ_addr_int()
        ctrl = 0xE0

        def frame(*payload: int) -> bytes:
            return bytes([0xFE, 0xFE, civ, ctrl, *payload, 0xFD])

        enable = tone_hz > 0
        tone_bcd = self._civ_bcd_tone(tone_hz) if enable else b"\x00\x00"
        tone_byte = 0x01 if enable else 0x00
        try:
            import time as _time

            self._rig.send_raw(frame(0x07, 0xD1))  # Select Sub
            _time.sleep(0.15)
            self._rig.send_raw(frame(0x1B, 0x00, *tone_bcd))  # Tone freq
            _time.sleep(0.15)
            self._rig.send_raw(frame(0x16, 0x42, tone_byte))  # TONE ON/OFF
            _time.sleep(0.15)
            self._rig.send_raw(frame(0x07, 0xD0))  # Select Main
            logger.info(
                "RigDirect: send_raw CTCSS %.1fHz enable=%s civ=0x%02X applied",
                tone_hz,
                enable,
                civ,
            )
        except Exception as exc:
            logger.error("RigDirect._apply_ctcss_civ_via_send_raw: %s", exc)

    def _satmode_exit(self) -> None:
        """Disable satmode and enable normal VFO-A/B split (same-band duplex).

        IC-9100 satmode always assigns Main and Sub to *different* bands, so
        same-band pairs (V/V FM, U/U) must use conventional split instead.
        """
        if self._rig is None or self._hamlib is None:
            return
        _H = self._hamlib
        if not hasattr(_H, "RIG_FUNC_SATMODE"):
            return
        rx_vfo = self._vfo_str_to_const("VFOA")
        tx_vfo = self._vfo_str_to_const("VFOB")
        logger.info("RigDirect: exiting satmode → normal VFO-A/B split (same-band)")
        try:
            self._rig.set_func(_H.RIG_FUNC_SATMODE, 0)
            time.sleep(0.4)  # wait for IC-9100 internal normal-mode memory restore
            self._rig.set_split_vfo(rx_vfo, 1, tx_vfo)
            # IC-9100 restores normal-mode memory on SAT exit (typically USB).
            # Re-apply the transponder's DL/UL modes explicitly.
            if self._current_dl_mode:
                self.set_mode(self._current_dl_mode, vfo="VFOA")
            if self._current_ul_mode:
                self.set_mode(self._current_ul_mode, vfo="VFOB")
        except Exception as exc:
            logger.warning("RigDirect: _satmode_exit failed — %s", exc)
        finally:
            self._satmode_active = False
            self._last_dl_hz = None
            self._last_dl_update_time = 0.0
            self._last_ul_hz = None
            self._last_ul_update_time = 0.0

    def _satmode_exit_rx_only(self) -> None:
        """Leave SAT mode for a receive-only transponder: SATMODE off, split off, DL mode.

        Fallback for a rig still in SAT mode when the Doppler loop starts; connect()
        normally leaves SAT mode already.
        """
        if self._rig is None or self._hamlib is None:
            return
        _H = self._hamlib
        if not hasattr(_H, "RIG_FUNC_SATMODE"):
            return
        rx_vfo = self._vfo_str_to_const("VFOA")
        logger.info("RigDirect: exiting satmode → plain VFO-A receive (no uplink)")
        try:
            self._rig.set_func(_H.RIG_FUNC_SATMODE, 0)
            time.sleep(0.4)  # wait for the rig's internal normal-mode memory restore
            with contextlib.suppress(Exception):
                self._rig.set_split_vfo(rx_vfo, 0, rx_vfo)
            if self._current_dl_mode:
                self.set_mode(self._current_dl_mode, vfo="VFOA")
        except Exception as exc:
            logger.warning("RigDirect: _satmode_exit_rx_only failed — %s", exc)
        finally:
            self._satmode_active = False
            self._last_dl_hz = None
            self._last_dl_update_time = 0.0

    def _init_split(self) -> None:
        """Enable split/satmode. Called once at connect.

        Satmode rigs (IC-9100/IC-9700/IC-910H): SAT mode was entered via
        Hamlib set_func(SATMODE, 1) in connect() before the final rig.open().
        On the final open Hamlib reads satmode=1 and sets cache->satmode=1,
        which allows set_freq(VFO_TX) to write the UL frequency correctly.
        Generic rigs: conventional VFOA/VFOB split via set_split_vfo.
        """
        if self._rig is None:
            return
        if self._radio_type == "tx_only":
            logger.info("RigDirect: TX-only rig runs simplex, split not enabled")
            return
        try:
            if self._satmode and self._transponder_is_rx_only():
                # Receive-only transponder: SAT mode was left in connect(); plain VFO-A RX.
                self._satmode_active = False
                logger.info("RigDirect: receive-only transponder — SAT mode off, split off")
                if self._model_id not in _SATMODE_USE_VFO_SUB and self._hamlib is not None:
                    try:
                        vfo_a = self._vfo_str_to_const("VFOA")
                        self._rig.set_split_vfo(vfo_a, 0, vfo_a)
                    except Exception as exc:
                        logger.warning("RigDirect: split off failed — %s", exc)
            elif self._satmode and self._transponder_is_same_band():
                # Same-band pair: SAT mode was left in connect(); the transponder preset
                # turns on conventional VFO-A/B split.
                self._satmode_active = False
                logger.info("RigDirect: same-band transponder — SAT mode off, split via preset")
            elif self._satmode:
                self._satmode_active = True
                logger.info("RigDirect: satmode active (entered via CI-V 16 5A before open)")
            elif self._model_id in _FTX1_MODEL_IDS:
                # FTX-1F: Hamlib set_split_vfo returns None and does not
                # reliably set VFO-B as TX.  Use raw CAT instead:
                #   FT0; = VFO-A TX (Main TX — used on app exit)
                #   FT1; = VFO-B TX (Sub TX — split ON)
                import os as _os

                _fd = _os.open(self._port, _os.O_WRONLY | _os.O_NOCTTY | _os.O_NONBLOCK)
                try:
                    _os.write(_fd, b"FT1;")
                finally:
                    _os.close(_fd)
                logger.info("RigDirect: split enabled via raw CAT FT1; (FTX-1)")
            elif self._model_id in _FT991_DIRECT_MODEL_IDS:
                # FT-991/991A: Hamlib set_split_vfo is unreliable.
                # The FT-991A does not implement the ST command (?; response).
                # Split is controlled via the FT command:
                #   FT2; = VFO-A TX (split OFF)
                #   FT3; = VFO-B TX (split ON)
                # We use os.open(O_NOCTTY|O_NONBLOCK) so Hamlib's termios
                # settings are not disturbed while it holds the port open.
                import os as _os

                _fd = _os.open(self._port, _os.O_WRONLY | _os.O_NOCTTY | _os.O_NONBLOCK)
                try:
                    _os.write(_fd, b"FT3;")
                finally:
                    _os.close(_fd)
                logger.info("RigDirect: split enabled via raw CAT FT3; (FT-991)")
            elif self._model_id in _IC705_MODEL_IDS:
                # IC-705: Hamlib's set_split_vfo() intermittently rejects
                # this call with "unsupported split" (confirmed live — same
                # flakiness already worked around on the exit-cleanup path
                # in main_window._release_rig_split_on_exit()).  Send the
                # raw CI-V split-ON frame directly instead, same os.open()
                # pattern as FTX-1F/FT-991 above (works alongside Hamlib
                # already holding the port).
                #
                # The write used to be fire-and-forget (no read of the
                # rig's ACK).  The IC-705 always replies to a CI-V command;
                # an unread reply byte sits in the kernel's tty input queue
                # (shared across every fd opened on this device node, not
                # per-fd) until *something* reads it — which ends up being
                # Hamlib's own self._rig session on its next unrelated
                # read(), permanently offsetting every subsequent
                # request/response pair for the rest of the connection
                # (confirmed 2026-07-07 via Hamlib debug trace: a VFO-select
                # ACK request came back with an unrelated stale frequency-
                # query response).  Read back the reply before closing so
                # nothing is left for Hamlib to trip over.
                import os as _os

                civ = (
                    int(normalize_civ_addr(self._civ_addr), 16)
                    if self._civ_addr
                    else _IC705_DEFAULT_CIV_ADDR
                )
                frame = bytes([0xFE, 0xFE, civ, 0xE0, 0x0F, 0x01, 0xFD])
                _fd = _os.open(self._port, _os.O_RDWR | _os.O_NOCTTY | _os.O_NONBLOCK)
                try:
                    _os.write(_fd, frame)
                    time.sleep(0.1)
                    with contextlib.suppress(OSError):
                        _os.read(_fd, 32)
                finally:
                    _os.close(_fd)
                logger.info("RigDirect: split enabled via raw CI-V 0F 01 (IC-705)")
            else:
                import Hamlib as _H

                # Passing an explicit RX vfo (RIG_VFO_A) here caused the
                # Icom CI-V backend (confirmed on IC-705) to invert which
                # VFO becomes TX.  RIG_VFO_CURR avoids the inversion — it's
                # what _send_freq_preset_direct() already uses successfully.
                tx_vfo = self._vfo_str_to_const("VFOB")
                ret = self._rig.set_split_vfo(_H.RIG_VFO_CURR, 1, tx_vfo)
                logger.info("RigDirect: set_split_vfo(CURR,1,VFOB) ret=%d", ret)
        except Exception as exc:
            logger.warning("RigDirect: _init_split failed — %s", exc)

    def satmode_warmup(self) -> None:
        """Pre-initialize satmode hardware before the user presses Connect.

        Opens the rig, sends set_func(RIG_FUNC_SATMODE, 1) via Hamlib (which
        automatically uses the correct CI-V per model: 16 5A for IC-9100/9700,
        1A 07 for IC-910H), then closes.  Called from a background thread at
        app startup so the delay is invisible to the user.
        """
        if not self._satmode:
            return
        try:
            import Hamlib as _H
        except ImportError:
            logger.warning("RigDirect: satmode_warmup — Hamlib not available")
            return
        if not hasattr(_H, "RIG_FUNC_SATMODE"):
            return
        try:
            rig = _H.Rig(self._model_id)
            rig.set_conf("rig_pathname", self._port)
            rig.set_conf("serial_speed", str(self._baud_rate))
            if self._civ_addr:
                rig.set_conf("civaddr", normalize_civ_addr(self._civ_addr))
            _open_rig_with_retry(rig, "RigDirect satmode_warmup: open()")
            time.sleep(0.3)
            rig.set_func(_H.RIG_FUNC_SATMODE, 1)
            time.sleep(0.1)
            rig.close()
            logger.info("RigDirect: satmode warmup complete (Hamlib set_func SATMODE)")
        except Exception as exc:
            logger.warning("RigDirect: satmode warmup failed — %s", exc)

    def _vfo_str_to_const(self, vfo: str) -> int:
        """Convert a VFO string to the corresponding Hamlib constant (or 0 in mock mode)."""
        if self._hamlib is None:
            return 0
        vfo_map = {
            "VFOA": self._hamlib.RIG_VFO_A,
            "VFOB": self._hamlib.RIG_VFO_B,
            "Main": self._hamlib.RIG_VFO_MAIN,
            "Sub": self._hamlib.RIG_VFO_SUB,
            "TX": self._hamlib.RIG_VFO_TX,
        }
        return int(vfo_map.get(vfo, self._hamlib.RIG_VFO_CURR))


# ---------------------------------------------------------------------------
# HamlibNetController (rigctld TCP connection)
# ---------------------------------------------------------------------------

# FT-991/FT-991A CAT mode codes for the MD command (e.g. MD02; = USB on VFO-A).
_FT991_MODE_MAP: dict[str, str] = {
    "LSB": "1",
    "USB": "2",
    "CW": "3",
    "FM": "4",
    "AM": "5",
    "CW-R": "7",
    "LSB-D": "8",  # DATA-LSB (data mode, e.g. FT4 calling freqs)
    "FM-N": "B",
    "USB-D": "C",  # DATA-USB
    "FM-D": "A",  # DATA-FM (e.g. terrestrial APRS)
    # SATNOGS "GMSK" (e.g. ARICA-2's 4800 baud message box, 9k6 telemetry) is a
    # data signal: DATA-FM selects the rig's packet/data audio path instead of FM.
    "GMSK": "A",  # DATA-FM
    # SATNOGS "FSK"/"GFSK" (e.g. KNACKSAT-2's 9k6 G3RUH) are data signals too.
    "FSK": "A",  # DATA-FM
    "GFSK": "A",  # DATA-FM
    # SATNOGS "AFSK" (1200 baud APRS digipeaters such as the ISS and SONATE-2) is a data
    # signal too: DATA-FM, with the rig's FM PKT MODE menu (079) at 1200.
    "AFSK": "A",  # DATA-FM
}


class HamlibNetController(RigController):
    """
    Transceiver controller that connects to rigctld over TCP.

    Compatible with GPredict NET Control mode — works with any existing
    rigctld setup. Uses the rigctld newline-delimited text protocol.
    """

    _TIMEOUT = 10.0  # seconds — allows for slow CAT backends such as FTX-1
    # Longest connect() waits for a running mode/CTCSS setup (about 15 s on FT-991).
    _SETUP_WAIT_TIMEOUT: float = 40.0
    # PTT-off delivery (see _ptt_off_independent()): per-attempt socket timeout,
    # number of attempts, and the pause between them.
    _PTT_OFF_TIMEOUT = 5.0
    _PTT_OFF_ATTEMPTS = 3
    _PTT_OFF_RETRY_DELAY = 0.3
    # How long to wait for _cmd_lock before giving up on reusing the shared
    # connection (see _try_ptt_off_shared()) -- long enough to ride out an
    # ordinary CAT round trip (~200-266ms measured), short enough that a
    # genuinely stuck command (which can hold the lock for the full 10s
    # _TIMEOUT) is not waited out here.
    _PTT_OFF_SHARED_LOCK_WAIT = 0.3
    # Read timeout used only for this one "T 0" on the shared connection --
    # deliberately much shorter than the connection's normal 10s _TIMEOUT, so
    # a rig that has gone quiet cannot block this call; falls back to
    # _ptt_off_independent() instead.
    _PTT_OFF_SHARED_TIMEOUT = 1.5

    def __init__(
        self,
        host: str = "localhost",
        port: int = 4532,
        radio_type: str = "full_duplex",
        ctcss_method: str = "hamlib",
        ctcss_civ_addr: str = "",
        is_satmode_rig: bool = False,
        ctcss_cat_on: str = "",
        ctcss_cat_off: str = "",
    ) -> None:
        """
        Args:
            host:           Host where rigctld is running
            port:           rigctld port number (default 4532)
            radio_type:     "full_duplex"=send both F and I (default) /
                            "rx_only"=F only / "tx_only"=I only
            ctcss_method:   CTCSS method key ("hamlib", "ftx1", "ft991", "custom_cat").
            ctcss_civ_addr: Unused; kept for backward compatibility only.
            is_satmode_rig: True when the rig is an Icom satmode rig (IC-9100/9700/910H/821H).
                            Controls satmode split init and same-band detection.
            ctcss_cat_on / ctcss_cat_off: this rig's own CAT command templates for
                            the CAT CTCSS methods, so Rig 1 and Rig 2 need not share them.
        """
        super().__init__()
        self.ctcss_cat_on = ctcss_cat_on
        self.ctcss_cat_off = ctcss_cat_off
        self._host = host
        self._port = port
        self._radio_type = radio_type
        self._ctcss_method = ctcss_method
        self._ctcss_civ_addr = ctcss_civ_addr.strip()
        self._is_satmode_rig = is_satmode_rig
        self._sock: socket.socket | None = None
        self._vfo_mode: bool = False
        self._cmd_lock = threading.Lock()  # serialise send+recv to prevent response misalignment
        self._satmode: bool = False
        self._is_same_band: bool = False  # True when DL and UL are on the same band (V/V or U/U)
        # True for ground-based simplex operation (core.engine.TERRESTRIAL_IDS): TX and RX
        # share one frequency on VFO-A, so split is switched off and no TX frequency is written.
        self._simplex: bool = False
        self._current_dl_mode: str = ""  # updated by set_current_modes(); used for UL throttle
        self._current_ul_mode: str = (
            ""  # updated by set_current_modes() and apply_transponder_state
        )
        self._last_dl_hz: float | None = None  # None = just connected; forces the first F/I send
        self._last_ul_hz: float | None = None
        self._last_ul_update_time: float = 0.0  # monotonic; used for same-band UL throttle
        self._pending_ctcss_hz: float | None = None  # re-applied after connect() on satmode rigs
        # Transponder DL/UL frequencies stored at selection time for Stage-1 freq
        # pre-write in _send_freq_preset_independent (IC-9100/9700 SAT mode anchor).
        self._transponder_dl_hz: float | None = None
        self._transponder_ul_hz: float | None = None
        # Stage-2 flag: after first I (UL) write post-connect, re-send mode/CTCSS
        # with the connection's send_mode_only and _apply_ctcss_civ_direct.
        self._pending_mode_net: bool = False
        # True while the Stage-2 resend is running (see _resend_stage2()).
        self._stage2_running: bool = False
        # RTS/DTR PTT: rigctld cannot be reconfigured from here, so the app
        # holds the PTT serial port itself (opened in connect()).
        self._ptt_line: SerialPttLine | None = None
        # Slot-synchronous mode (FT4 "ADC RX", FT-991 only): the per-second
        # Doppler writes are off and the FT4 tab writes DL/UL itself, once per
        # period, through write_dl_hz()/write_ul_hz().
        self._slot_sync: bool = False
        # Mode/CTCSS setup sequences started at transponder selection (see
        # wrap_mode_setup()). connect() waits until none is left.
        self._setup_cond = threading.Condition()
        self._setup_pending: int = 0
        self._setup_run_lock = threading.Lock()  # one setup sequence at a time

    # -- Mode/CTCSS setup sequences --

    def wrap_mode_setup(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Register a mode/CTCSS setup sequence and return the function that runs it.

        Call this on the thread that starts the sequence, before the worker
        thread starts: connect() then waits for it even when Connect is
        pressed before the worker has sent its first command. The returned
        function must be run exactly once.
        """
        with self._setup_cond:
            self._setup_pending += 1

        def _run() -> None:
            try:
                with self._setup_run_lock:
                    fn()
            finally:
                with self._setup_cond:
                    self._setup_pending -= 1
                    self._setup_cond.notify_all()

        return _run

    @property
    def mode_setup_pending(self) -> bool:
        """True while a registered mode/CTCSS setup sequence has not finished."""
        with self._setup_cond:
            return self._setup_pending > 0

    def wait_mode_setup(self, timeout: float) -> bool:
        """Block until no setup sequence is left; False when *timeout* expired."""
        with self._setup_cond:
            return self._setup_cond.wait_for(lambda: self._setup_pending == 0, timeout)

    # -- Slot-synchronous CAT (FT4 ADC RX) --

    @property
    def supports_slot_sync(self) -> bool:
        """True for an FT-991/FT-991A, FTX-1F or a generic rig (IC-705) reached via rigctld.

        The model cannot be read over rigctld, so the rig is recognised the way the
        rest of this class does: an Icom SAT-mode rig by its Rig Settings checkbox,
        a generic rig (IC-705) by the "Hamlib standard" CTCSS method.
        """
        if self._radio_type != "full_duplex":
            return False
        if self._ctcss_method in ("ft991", "ftx1"):
            return True
        if self.is_satmode:
            # Icom SAT-mode rigs: cross-band transponders only (the only ones FT4 is
            # used on; a same-band pair makes the rig leave SAT mode, a different path),
            # and only once the Stage-2 mode/CTCSS resend, which the per-second loop
            # runs after the first uplink write, has completed.
            return not self._is_same_band and not self._stage2_pending()
        return self._ctcss_method == "hamlib"

    @property
    def slot_sync(self) -> bool:
        """Whether the per-second Doppler writes are suspended for slot-synchronous writes.

        Also False as soon as the selected transponder is one this mode does not cover
        (a SAT-mode rig switched to a same-band pair), so tracking is never left silent.
        """
        return self._slot_sync and self.supports_slot_sync

    def set_slot_sync(self, enabled: bool) -> None:
        """Turn slot-synchronous mode on/off (ignored on rigs that do not support it)."""
        enabled = enabled and self.supports_slot_sync
        if enabled != self._slot_sync:
            logger.info("RigNet: slot-synchronous CAT %s", "ON" if enabled else "OFF")
        self._slot_sync = enabled

    def _slot_cat_blocked(self) -> bool:
        # FT-991 ignores CAT while keyed; the same is assumed for a generic rig
        # (IC-705 etc.). Only the FTX-1 keeps answering.
        return self._ctcss_method != "ftx1" and self._ft991_cat_blocked()

    @property
    def cat_blocked(self) -> bool:
        """True while the rig would not answer CAT (an FT-991 that is keyed or just was)."""
        return self._slot_cat_blocked()

    # Longest a CAT access without a window of its own keeps probing for an answer.
    _CAT_ANSWER_MAX_WAIT_S = 1.5
    # Safety cap for a caller that has a window: it probes until that window closes
    # (the rig often needs 2-5 s after a transmission), never longer than this.
    _CAT_ANSWER_WINDOW_CAP_S = 8.0
    # One probe is short so that, when the window closes, the CAT job hands the
    # worker back almost at once: the quiet-tail job that writes the uplink must not
    # be starved of it (2026-10-10).
    _CAT_PROBE_TIMEOUT_S = 0.8

    def _cat_answers(self) -> bool:
        """True when the FT-991 answers a harmless raw CAT read ("ID;") right now."""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            sock.settimeout(self._CAT_PROBE_TIMEOUT_S)
            sock.sendall(b"w ID;\n")
            buf = b""
            with contextlib.suppress(OSError):
                while b"ID" not in buf and b"RPRT" not in buf and len(buf) < 64:
                    chunk = sock.recv(64)
                    if not chunk:
                        break
                    buf += chunk
            sock.close()
        except Exception:
            return False
        return b"ID0" in buf

    def _await_cat_answer(self, still_ok: Callable[[], bool] | None = None) -> bool:
        """After a transmission, wait until the rig answers CAT again (once per TX).

        Hamlib answers a frequency write that finds the rig deaf by sending its
        band-select command anyway, and the FT-991 then recalls that band's last
        mode (FM) -- so nothing may be written before the rig has answered.
        False when the caller's window closed (or the cap passed) first.
        """
        if not self._cat_probe_due or self._ctcss_method != "ft991":
            return True
        cap = self._CAT_ANSWER_MAX_WAIT_S if still_ok is None else self._CAT_ANSWER_WINDOW_CAP_S
        deadline = time.monotonic() + cap
        while True:
            if still_ok is not None and not still_ok():
                return False
            if self._cat_answers():
                self._cat_probe_due = False
                logger.info("RigNet: rig answers CAT again after the transmission")
                return True
            if time.monotonic() >= deadline:
                logger.info("RigNet: rig still not answering CAT -- skipping this access")
                return False
            time.sleep(0.3)

    def restore_rx_mode(self, still_ok: Callable[[], bool] | None = None) -> str | None:
        """Put the receive VFO back on the data mode of the selected transponder.

        For an FT-991 left on FM after a transmission. Returns the mode read
        back afterwards, or None when there was nothing to restore / no answer.
        """
        code = _FT991_MODE_MAP.get(self._current_dl_mode)
        if (
            self._ctcss_method != "ft991"
            or code is None
            or not self._current_dl_mode.endswith("-D")
            or not self.is_connected
            or self._slot_cat_blocked()
            or not self._await_cat_answer(still_ok)
            or (still_ok is not None and not still_ok())
        ):
            return None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            sock.settimeout(1.0)
            sock.sendall(f"w MD0{code};\n".encode())
            with contextlib.suppress(OSError):
                sock.recv(64)
            sock.close()
        except Exception as exc:
            logger.warning("RigNet: could not restore the receive mode: %s", exc)
            return None
        time.sleep(0.3)
        now = self._ft991_read_mode()
        logger.warning(
            "RigNet: receive mode restored to %s (read back: %s)", self._current_dl_mode, now
        )
        return now

    def _write_once(
        self, command: str, hz: float, still_ok: Callable[[], bool] | None = None
    ) -> bool:
        """Send one "F"/"I" write; False when blocked, disconnected, late or rejected.

        *still_ok* is evaluated under the command lock right before sending: a
        job that was held up (a failed write makes rigctld retry for several
        seconds) must not reach the rig once the window it was meant for has
        closed -- on 2026-10-08 a late "I" went out as the PTT came on and the
        rig was left on FM several times.
        """
        if not self.is_connected or self._slot_cat_blocked():
            return False
        if not self._await_cat_answer(still_ok):
            logger.info("RigNet: slot write %s %d skipped (rig not answering)", command, int(hz))
            return False
        with self._cmd_lock:
            if self._slot_cat_blocked():
                return False
            if still_ok is not None and not still_ok():
                logger.info("RigNet: slot write %s %d skipped (window closed)", command, int(hz))
                return False
            resp = self._cmd_raw(f"{command} {int(hz)}")
        ok = "RPRT 0" in resp
        logger.info("RigNet: slot write %s %d -> %s", command, int(hz), "ok" if ok else repr(resp))
        return ok

    def write_dl_hz(self, hz: float, still_ok: Callable[[], bool] | None = None) -> bool:
        """Write the downlink (Main VFO) once. Returns True when rigctld accepted it."""
        ok = self._write_once("F", hz, still_ok)
        if ok:
            self._last_dl_hz = hz
            with self._lock:
                self._freq_state.freq_hz = hz
        return ok

    def write_ul_hz(self, hz: float, still_ok: Callable[[], bool] | None = None) -> bool:
        """Write the uplink (Sub VFO) once. Returns True when rigctld accepted it."""
        ok = self._write_once("I", hz, still_ok)
        if ok:
            self._last_ul_hz = hz
            self._last_ul_update_time = time.monotonic()
        return ok

    def read_dial_hz(
        self, still_ok: Callable[[], bool] | None = None
    ) -> tuple[float | None, float | None]:
        """(downlink, uplink) as the radio reports them now; None for one it did not answer."""
        if not self.is_connected or self._slot_cat_blocked():
            return None, None
        if still_ok is not None and not still_ok():
            return None, None
        if not self._await_cat_answer(still_ok):
            return None, None
        if still_ok is not None and not still_ok():
            return None, None
        dl = self.get_frequency()
        if still_ok is not None and not still_ok():
            return (dl if dl > 0 else None), None
        ul = self.get_split_frequency()
        return (dl if dl > 0 else None), (ul if ul > 0 else None)

    def read_mode_name(self, still_ok: Callable[[], bool] | None = None) -> str | None:
        """The mode rigctld reports for the receive VFO (e.g. "PKTUSB"), or None.

        *still_ok* is the caller's window: nothing is sent once it has closed (a
        probe that ran on into the next transmission put a CAT command on the air
        period, 2026-10-10).
        """
        if not self.is_connected or self._slot_cat_blocked():
            return None
        if still_ok is not None and not still_ok():
            return None
        if not self._await_cat_answer(still_ok):
            return None
        if still_ok is not None and not still_ok():
            return None
        return self._ft991_read_mode()

    # -- Connection management --

    @property
    def is_satmode(self) -> bool:
        """True when the rig uses satmode.

        Returns True if the model name was detected at connect time, or if the
        "Icom SAT mode rig" checkbox was checked in Rig Settings — reliable even
        when rigctld model-name detection fails.
        """
        return self._satmode or self._is_satmode_rig

    def set_transponder_freqs(self, dl_hz: float, ul_hz: float) -> None:
        """Update same-band flag from transponder DL/UL frequencies.

        Called by the UI when a transponder is selected so that _init_vfo()
        and send_mode_only() know whether to use satmode (S 1 Main) or normal
        split (S 1 VFOB) for same-band transponders like ISS APRS (V/V).
        """
        self._is_same_band = self._freq_band(dl_hz) == self._freq_band(ul_hz)
        self._transponder_dl_hz = dl_hz
        self._transponder_ul_hz = ul_hz
        logger.info(
            "RigNet: transponder freqs dl=%.3fMHz ul=%.3fMHz same_band=%s",
            dl_hz / 1e6,
            ul_hz / 1e6,
            self._is_same_band,
        )

    def set_simplex(self, simplex: bool) -> None:
        """Run the rig simplex (split off, everything on VFO-A) for a terrestrial transmitter.

        Hamlib's FT-991 split TX frequency write is unreliable (``Protocol error``,
        out-of-sync replies, or a cached no-op), so a ground-based transmitter whose
        uplink equals its downlink must not depend on it: with split off the rig
        transmits on the very frequency it receives.
        """
        if simplex != self._simplex:
            logger.info("RigNet: simplex operation %s", "ON (split off)" if simplex else "OFF")
        self._simplex = simplex

    def set_current_modes(self, dl_mode: str, ul_mode: str) -> None:
        """Store current DL/UL modes so same-band UL throttle can pick the right threshold."""
        self._current_dl_mode = dl_mode
        self._current_ul_mode = ul_mode

    @property
    def is_connected(self) -> bool:
        """True only when connected and the socket is valid."""
        with self._lock:
            return self._state == RigState.CONNECTED and self._sock is not None

    def connect(self) -> bool:
        """Establish a TCP connection to rigctld."""
        with self._lock:
            if self._state == RigState.CONNECTED:
                return True
            self._state = RigState.CONNECTING

        # Connecting while the mode/CTCSS sequence is still running lets
        # S 1 Main slip between its SV ... SV pairs and leaves the FT-991 with
        # the downlink and uplink sidebands exchanged (2026-12-05).
        if self.mode_setup_pending:
            logger.info("RigNet: connect waits for the mode/CTCSS setup to finish")
            started = time.monotonic()
            if self.wait_mode_setup(self._SETUP_WAIT_TIMEOUT):
                logger.info(
                    "RigNet: mode/CTCSS setup done after %.1f s", time.monotonic() - started
                )
            else:
                logger.warning("RigNet: mode/CTCSS setup still running, connecting anyway")

        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            self._sock = sock
            with self._lock:
                self._state = RigState.CONNECTED
            # Reset frequency state so reconnection does not inherit the previous session.
            # Without this, _last_dl_hz is not None → the initial f-check is sent →
            # CAT delay after S 1 Main causes a timeout → immediate disconnect loop.
            self._last_dl_hz = None
            self._last_ul_hz = None
            self._last_ul_update_time = 0.0
            logger.info("RigNet: connected to %s:%d", self._host, self._port)
            # _ and \chk_vfo are optional info-query commands.
            # Sending them with a 2 s timeout over a raw socket leaves stale data in the
            # receive buffer on slow backends (e.g. FTX-1), causing subsequent _cmd() calls
            # to read the wrong response (command/response misalignment).
            # Only S 1 Main is sent during the connection sequence.
            self._init_vfo()
            # If _init_vfo()'s _cmd() raises OSError (including timeout) and closes the
            # socket, treat the connection as failed and transition to ERROR.
            if self._sock is None:
                with self._lock:
                    self._state = RigState.ERROR
                logger.error("RigNet: S 1 Main timed out or failed — aborting connect")
                return False
            # Re-apply CTCSS after SAT mode is established for satmode rigs (IC-9700 etc.).
            # Transponder selection sends CTCSS before connect(), at which point the rig
            # may not yet be in SAT mode — IC-9700 stores Normal-mode and SAT-mode CTCSS
            # separately, so the earlier write goes to Normal mode.  Resending here ensures
            # the tone lands in SAT mode after _init_vfo() (S 1 Main) has been sent.
            if self.is_satmode and self._pending_ctcss_hz is not None:
                logger.info(
                    "RigNet: re-applying CTCSS %.1f Hz after connect (satmode)",
                    self._pending_ctcss_hz,
                )
                self._apply_ctcss_civ_direct(self._pending_ctcss_hz)
            self._open_ptt_line()
            return True
        except OSError as exc:
            with self._lock:
                self._state = RigState.ERROR
            logger.error("RigNet: connect failed — %s", exc)
            return False

    def _open_ptt_line(self, count_holders: bool = True) -> None:
        """Open the RTS/DTR PTT port (no-op for CAT/VOX).

        A failure does not drop the rig connection (Doppler/RX keep working);
        it only makes set_ptt(True) fail, which aborts a transmission with a
        clear "PTT command failed" message instead of transmitting unkeyed.
        """
        self._close_ptt_line()
        if self._ptt_method not in PTT_LINE_METHODS:
            return
        if not self._ptt_port:
            logger.error(
                "RigNet: PTT method %s needs a PTT port (Rig Settings > PTT)",
                self._ptt_method.upper(),
            )
            return
        line = SerialPttLine(self._ptt_port, self._ptt_method)
        if line.open(count_holders=count_holders):
            self._ptt_line = line
            logger.info("RigNet: PTT via %s on %s", self._ptt_method.upper(), self._ptt_port)

    def reopen_ptt_line(self) -> None:
        """Swap in a freshly opened PTT port (best effort); never while transmitting.

        Called when a transmit tab is opened, never during communication. The new
        port is opened while the old one is still held and the old one is closed
        only afterwards, so a failed open never costs us the line we already have.
        """
        if self._ptt_method not in PTT_LINE_METHODS or not self._ptt_port or self._ptt_active:
            return
        fresh = SerialPttLine(self._ptt_port, self._ptt_method)
        if not fresh.open(count_holders=False):
            return
        old, self._ptt_line = self._ptt_line, fresh
        if old is not None:
            old.close()

    def _close_ptt_line(self) -> None:
        line, self._ptt_line = self._ptt_line, None
        if line is not None:
            line.close()

    def disconnect(self) -> None:
        """Disconnect the TCP connection.

        Closes the socket under _cmd_lock so this cannot race with an
        in-flight _cmd_raw() call from the background Doppler-update thread
        (which would otherwise raise "Bad file descriptor" there).
        """
        with self._lock:
            if self._state == RigState.DISCONNECTED:
                # The socket may already be gone, but an RTS/DTR PTT port can
                # still be held open: release it.
                self._close_ptt_line()
                return
        with self._cmd_lock:
            try:
                if self._sock:
                    self._sock.close()
            except OSError:
                pass
            finally:
                self._sock = None
        self._last_dl_hz = None
        self._last_ul_hz = None
        self._last_ul_update_time = 0.0
        with self._lock:
            self._state = RigState.DISCONNECTED
        self._close_ptt_line()

    # -- Low-level communication --

    def _cmd_raw(self, command: str) -> str:
        """Send a command and return the response. Caller MUST hold _cmd_lock.

        Set commands (uppercase, e.g. "F", "I", "S") always reply with a
        trailing "RPRT <code>" line, so we read until that appears.

        Query commands (lowercase, e.g. "f", "i", "m") do NOT send an RPRT
        line on success -- only the raw value terminated by a newline (RPRT
        only appears on the query's *error* path). Waiting for RPRT on a
        successful query blocks until the socket timeout, since it never
        arrives. Confirmed live (2026-07-15, FTX-1F via rigctld) that this
        was the actual cause of "get_freq never works on this rig", not a
        genuine Hamlib/backend limitation as previously documented here.
        For query commands we instead stop as soon as a complete line
        (ending in "\\n") has been read.
        """
        if self._sock is None:
            return ""
        is_query = command[:1].islower()
        try:
            self._sock.sendall((command + "\n").encode())
            data = b""
            while True:
                chunk = self._sock.recv(4096)
                if not chunk:
                    break
                data += chunk
                if is_query:
                    if data.endswith(b"\n"):
                        break
                elif b"RPRT" in data:
                    break
            return data.decode(errors="replace").strip()
        except OSError as exc:
            logger.error("RigNet._cmd(%r): %s", command, exc)
            with contextlib.suppress(OSError):
                if self._sock:
                    self._sock.close()
            self._sock = None
            with self._lock:
                self._state = RigState.DISCONNECTED
            if self._ptt_active and self._ptt_method == PTT_CAT:
                # Dropped mid-transmission: nothing else is guaranteed to
                # un-key the rig now that the tracking connection is gone.
                self._emergency_ptt_off_async()
            return ""

    def _cmd(self, command: str) -> str:
        """Send a command to rigctld and return the response (thread-safe)."""
        with self._cmd_lock:
            return self._cmd_raw(command)

    def _init_vfo(self) -> None:
        """Enable split (called once at connect time).

        Satmode rigs (IC-9100 etc.) + same-band: S 1 VFOB → normal split
          (VFOA=RX, VFOB=TX).  Satmode rigs require this instead of S 1 Main
          because S 1 Main activates hardware satmode, which requires different
          bands on Main and Sub.
        Cross-band satmode, and FTX-1F/FT-991A (ctcss_method): S 1 Main.
          FTX-1F/FT-991A's rigctld backend forces Sub=TX regardless of the
          VFO argument, so S 1 VFOB would produce undefined behaviour — this
          was confirmed working specifically for those two models.
        Other non-satmode rigs (e.g. IC-705): S 1 VFOB.  These have no true
          Main/Sub VFO concept, so sending the literal "Main" as the tx_vfo
          argument gets misparsed by that rig's Hamlib backend and inverts
          which VFO becomes RX/TX (confirmed live on IC-705 — downlink
          landed on VFO-B instead of VFO-A). Plain VFOA/VFOB split (the same
          command already used for the satmode same-band fallback above)
          works correctly instead.
        Sent through _cmd() so _cmd_lock serialises it and prevents buffer
        residue from an independent recv loop on the raw socket.
        """
        is_satmode_rig = self._satmode or self._is_satmode_rig
        is_yaesu_cat = self._ctcss_method in ("ftx1", "ft991")
        if self._radio_type == "tx_only":
            # Simplex TX rig: no split. (The \uplink reset below still applies.)
            logger.info("RigNet: TX-only rig runs simplex, split not enabled")
        elif self._simplex:
            resp = self._cmd("S 0 VFOA")
            logger.info("RigNet: simplex transmitter, split off (S 0 VFOA) -> %r", resp.strip())
            if "RPRT 0" not in resp:
                logger.warning("RigNet: split off returned %r", resp)
        else:
            if (is_satmode_rig and self._is_same_band) or (not is_satmode_rig and not is_yaesu_cat):
                resp = self._cmd("S 1 VFOB")
                logger.info("RigNet: VFOA/VFOB split init (S 1 VFOB)")
            else:
                resp = self._cmd("S 1 Main")
            if "RPRT 0" not in resp:
                logger.warning("RigNet: split setup returned %r", resp)

        if is_yaesu_cat:
            # rigctld shares a single RIG object across every TCP client
            # (tests/rigctld.c: static RIG *my_rig), so a past client on this
            # same port (GPredict itself, per rig_set_uplink()'s own doc
            # comment "For GPredict to avoid reading frequency on uplink
            # VFO") may have sent "\uplink 1"/"\uplink 2". Hamlib's
            # rig_get_freq() then returns a frozen cached value for the
            # ignored VFO indefinitely -- not on any timeout -- until reset
            # (src/rig.c). This is what caused the Lock dial-feedback
            # feature's live_dl read to freeze for arbitrary, varying
            # durations (confirmed 2026-07-20). Reset unconditionally on
            # every connect; harmless if it was already 0.
            uplink_resp = self._cmd(r"\uplink 0")
            if "RPRT 0" not in uplink_resp:
                logger.warning("RigNet: \\uplink 0 reset returned %r", uplink_resp)

    # -- Internal utilities --

    def _detect_vfo_mode(self) -> bool:
        r"""Send \chk_vfo to detect the rigctld VFO mode.

        Operates on the raw socket directly so that a timeout or unsupported
        command does not break the connection — returns False in that case.

        rigctld response format:
          vfo_mode=on  → "1\nRPRT 0\n"
          vfo_mode=off → "0\nRPRT 0\n"
          unsupported  → "RPRT -1\n"
          timeout      → OSError (socket.timeout)
        """
        if self._sock is None:
            return False
        prev_timeout = self._sock.gettimeout()
        try:
            self._sock.settimeout(2.0)
            self._sock.sendall(b"\\chk_vfo\n")
            data = b""
            while True:
                chunk = self._sock.recv(4096)
                if not chunk:
                    break
                data += chunk
                if b"RPRT" in data:
                    break
            resp = data.decode(errors="replace").strip()
            lines = resp.splitlines()
            return bool(lines and lines[0].strip() == "1")
        except OSError as exc:
            logger.warning("RigNet: \\chk_vfo failed (vfo_mode=False assumed): %s", exc)
            return False
        finally:
            with contextlib.suppress(OSError):
                if self._sock is not None:
                    self._sock.settimeout(prev_timeout)

    @staticmethod
    def _normalize_vfo(vfo: str) -> str:
        """Normalise a VFO string to the form accepted by rigctld."""
        _map = {"VFOA": "VFOA", "VFOB": "VFOB", "Main": "Main", "Sub": "Sub"}
        return _map.get(vfo, vfo)

    # -- Frequency and mode --

    def _set_one_vfo(self, vfo: str, freq_hz: float) -> None:
        """Internal helper to set a single VFO frequency. Raises RigControlError on failure."""
        norm_vfo = self._normalize_vfo(vfo)
        if self._vfo_mode:
            resp = self._cmd(f"\\set_freq {norm_vfo} {int(freq_hz)}")
        else:
            vfo_resp = self._cmd(f"V {norm_vfo}")
            if "RPRT 0" not in vfo_resp:
                raise RigControlError(f"set_vfo({norm_vfo!r}) failed: {vfo_resp!r}")
            resp = self._cmd(f"F {int(freq_hz)}")
        if "RPRT 0" not in resp:
            raise RigControlError(f"set_frequency({freq_hz!r}, {norm_vfo!r}) failed: {resp!r}")
        with self._lock:
            self._freq_state.freq_hz = freq_hz

    def set_frequency(self, freq_hz: float, vfo: str = "VFOA") -> bool:
        """Set the frequency in Hz.

        Returns False when not connected.
        Raises RigControlError when the command fails while connected.
        No split command is sent (avoids split issues on FTX-1 and similar rigs).
        """
        if not self.is_connected:
            return False
        self._set_one_vfo(vfo, freq_hz)
        return True

    def set_vfo_frequencies(
        self,
        vfoa_hz: float | None,
        vfob_hz: float | None,
    ) -> bool:
        """Set RX/TX frequencies in the per-second tracking loop.

        Never sends f/i (get_freq/get_split_freq) commands itself -- this
        method remains write-only. Those reads do happen elsewhere now
        (get_frequency()/get_split_frequency(), called from
        MainWindow._rig_send() for Lock dial feedback) and work reliably.
        The original justification here ("f can take more than 10s and
        trigger a timeout") was a client-side bug in _cmd_raw(), not a
        genuine FTX-1F/backend limitation: it unconditionally waited for
        an "RPRT" line, which query commands never send on success (only
        on their error path) -- so a successful "f" blocked until the
        socket timeout every time. Fixed 2026-07-15; see _cmd_raw()'s
        docstring. This method itself is unchanged and still deliberately
        write-only, simply because nothing here needs to read anything.

        Write-only protocol:
          [RX cycle]
            F {dl_hz}  — write to Sub (RX/downlink)
                         only when changed by 1 Hz or more, or on the first call
                         (_last_dl_hz is None).
          [TX cycle]
            After the RX cycle, is_connected is checked; TX is skipped if disconnected.
            I {ul_hz}  — write to Main (TX/uplink)
                         only when changed by 1 Hz or more, or on the first call
                         (_last_ul_hz is None).

        connect() calls _init_vfo() which sends S 1 Sub (split ON, TX VFO=Sub):
          F → Main (RX/downlink)
          I → Sub (TX/uplink)
        The TX cycle is skipped when vfob_hz is None.
        """
        if not self.is_connected:
            return False

        # Skip Doppler updates during a packet-mode CAT PTT TX window (~0.8 s)
        # to avoid a mid-burst carrier jump. Tone modes (FT4/Q65) pass
        # freeze_doppler=False to set_ptt() and keep tracking right through
        # their much longer transmissions -- see set_ptt()'s docstring.
        if self._doppler_frozen:
            return True

        # FT-991/FT-991A ignore a frequency write while transmitting, so an
        # in-TX F/I buys no tracking and only risks a rigctld stall: in five
        # logged FT4 transmissions (2026-09-21, 09-28) an F sent mid-TX was
        # never answered, timed out after 10 s and dropped the shared socket.
        # Skip it; _last_dl_hz/_last_ul_hz are untouched, so the first cycle
        # after PTT off writes the current values. Icom rigs do accept mid-TX
        # changes (GitHub Issue #16) and keep tracking.
        if self._ctcss_method == "ft991" and self._ft991_cat_blocked():
            return True

        # Slot-synchronous mode: the FT4 tab writes once per period instead.
        if self.slot_sync:
            return True

        # After a transmission the FT-991 stays deaf to CAT for a few seconds, and a
        # write sent into that silence is never answered: it holds the command lock
        # for the whole 10 s timeout, straddles the next transmission and drops the
        # shared connection (2026-10-11, 15:04). Write only once it answers a harmless
        # read; until then skip this cycle -- the next one retries a second later.
        if self._ctcss_method == "ft991" and self._cat_probe_due:
            if not self._cat_answers():
                return True
            self._cat_probe_due = False
            logger.info("RigNet: rig answers CAT again after the transmission")

        # A TX-only rig is plain simplex: the uplink is sent as its one
        # frequency (F, VFOA) and no split TX frequency (I) is ever written.
        if self._radio_type == "tx_only":
            vfoa_hz, vfob_hz = vfob_hz, None
        elif self._simplex:
            vfob_hz = None  # terrestrial: TX follows VFO-A, no split TX frequency
        else:
            vfob_hz = self._held_ul(vfob_hz)
        send_rx = True
        send_tx = self._radio_type != "rx_only"

        with self._cmd_lock:
            # The check above ran before this lock was free. A write that
            # passed it and then waited here (e.g. behind a reconnect's
            # "S 1 Main", up to 9 s) used to go out after a transmission had
            # started -- 5 such F writes hung rigctld in the 2026-10-05 pass.
            if self._ctcss_method == "ft991" and self._ft991_cat_blocked():
                return True
            # RX cycle
            if send_rx and vfoa_hz is not None:
                last_dl = self._last_dl_hz
                if last_dl is None or abs(vfoa_hz - last_dl) >= 1.0:
                    logger.info("RigNet: sending F %d", int(vfoa_hz))
                    resp = self._cmd_raw(f"F {int(vfoa_hz)}")
                    if "RPRT 0" not in resp:
                        raise RigControlError(f"set RX freq failed: {resp!r}")
                    with self._lock:
                        self._freq_state.freq_hz = vfoa_hz
                    self._last_dl_hz = vfoa_hz

            # Skip TX and mode if F caused an OSError and disconnected
            if not self.is_connected:
                return True

            # TX cycle
            if send_tx and vfob_hz is not None:
                last_ul = self._last_ul_hz
                now = time.monotonic()
                elapsed = now - self._last_ul_update_time
                is_satmode_rig = self._satmode or self._is_satmode_rig
                if is_satmode_rig and self._is_same_band:
                    # Satmode rigs (IC-9100 etc.) same-band: throttle I command to
                    # suppress display flicker caused by rapid VFOA↔VFOB switching.
                    # FM capture range (±5 kHz) exceeds ISS max Doppler (±3.5 kHz),
                    # so coarse updates are sufficient.
                    # Non-satmode rigs (FTX-1F, FT-991A) do not flicker and always
                    # use the standard 1 Hz threshold below.
                    is_fm = self._current_dl_mode in ("FM", "AFSK", "DIGITALVOICE")
                    ul_thresh = 2000.0 if is_fm else 20.0
                    ul_max_s = 60.0 if is_fm else 15.0
                    send_ul = (
                        last_ul is None
                        or abs(vfob_hz - last_ul) >= ul_thresh
                        or elapsed >= ul_max_s
                    )
                else:
                    send_ul = last_ul is None or abs(vfob_hz - last_ul) >= 1.0
                if send_ul:
                    was_first_ul = last_ul is None
                    logger.info("RigNet: sending I %d", int(vfob_hz))
                    resp = self._cmd_raw(f"I {int(vfob_hz)}")
                    if "RPRT 0" not in resp:
                        raise RigControlError(f"set TX freq failed: {resp!r}")
                    self._last_ul_hz = vfob_hz
                    self._last_ul_update_time = now
                    if was_first_ul:
                        self._resend_stage2()

        return True

    def _stage2_pending(self) -> bool:
        """True from transponder selection until the Stage-2 resend has completed."""
        return self._pending_mode_net or self._pending_ctcss_hz is not None or self._stage2_running

    def _resend_stage2(self) -> None:
        """Stage 2: SAT mode band assignment is locked by the first live frequency
        write -- re-send modes and CTCSS (once; a no-op when nothing is pending).

        send_mode_only and _apply_ctcss_civ_direct use independent sockets and do
        not acquire _cmd_lock, so this is safe to call with or without it held.
        _stage2_running is raised before the pending flags drop and lowered when
        the resend is over, so slot-synchronous mode (which waits for Stage 2 to be
        finished, see supports_slot_sync) never starts in the middle of it.
        """
        if not (self._pending_mode_net or self._pending_ctcss_hz is not None):
            return
        self._stage2_running = True
        try:
            _dl = self._current_dl_mode
            _ul = self._current_ul_mode
            _ctcss = self._pending_ctcss_hz
            self._pending_mode_net = False
            self._pending_ctcss_hz = None
            if _dl:
                self.send_mode_only(_dl, _ul)
            if _ctcss is not None and _ctcss > 0.0:
                self._apply_ctcss_civ_direct(_ctcss)
            logger.info(
                "RigNet: Stage-2 mode/CTCSS resent dl=%s ul=%s ctcss=%.1fHz",
                _dl,
                _ul,
                _ctcss or 0.0,
            )
        finally:
            self._stage2_running = False

    def get_frequency(self, vfo: str = "VFOA") -> float:
        resp = self._cmd("f")
        try:
            return float(resp.splitlines()[0])
        except (ValueError, IndexError):
            return -1.0

    def get_split_frequency(self) -> float:
        """Read back the split (TX/UL) frequency via rigctld's "i" command.

        Mirrors the write side's "I" (set_split_freq) exactly -- like "I",
        this does not depend on rigctld's "current VFO" tracking, and is
        reliable regardless of read/write ordering (confirmed live,
        2026-07-15, FTX-1F: unlike bare "f", "i" never returned a stale or
        wrong value across 10+ consecutive cycles including immediately
        after a fresh connection's first "I" write).
        """
        resp = self._cmd("i")
        try:
            return float(resp.splitlines()[0])
        except (ValueError, IndexError):
            return -1.0

    def set_mode(self, mode: str, passband_hz: int = 0, vfo: str = "VFOA") -> bool:
        # rigctld M command format: "M <mode> <passband>"
        hamlib_mode_name = _SATNOGS_TO_RIGCTLD_MODE.get(mode, "FM")
        resp = self._cmd(f"M {hamlib_mode_name} {passband_hz}")
        ok = "RPRT 0" in resp
        if ok:
            with self._lock:
                self._freq_state.mode = mode
        return ok

    def get_mode(self, vfo: str = "VFOA") -> str:
        resp = self._cmd("m")
        lines = resp.splitlines()
        if lines:
            rigctld_mode = lines[0].strip()
            return _RIGCTLD_MODE_TO_SATNOGS.get(rigctld_mode, "FM")
        return "FM"

    def set_ctcss_tone(self, tone_hz: float) -> bool:
        """Set CTCSS tone on VFO-B (the UL/TX vfo) via rigctld's "C" command.

        "L CTCSS_TONE {value}" (the LEVEL-set syntax) was used here
        previously, but CTCSS_TONE is not a rigctld LEVEL — it has its own
        command letter. rigctld rejects "L CTCSS_TONE" with RPRT -11
        (ENAVAIL), so this silently never worked for generic (non-CAT-
        template) rigs; confirmed live against an IC-705 via rigctld, where
        "C {value}" succeeds (RPRT 0) and reads back correctly.

        "C" applies to whichever VFO is currently selected — confirmed live
        that CTCSS tone is stored independently per VFO on the IC-705 (VFOA
        and VFOB can hold different tones). send_mode_only() leaves VFOA
        (downlink) selected, so writing the tone without first switching to
        VFOB landed it on the wrong (RX) side — it "succeeded" (RPRT 0) but
        had no effect on the satellite uplink. Select VFOB first, then
        restore VFOA so the rig's display doesn't change.

        "C" only sets the tone *frequency* — confirmed live that it does
        NOT enable the encoder: "u TONE" read back 0 both before and after
        a successful "C 670". The encoder is a separate rigctld func ("U
        TONE 1"/"U TONE 0"), same func/frequency split already known from
        the Direct-mode satmode path. Earlier manual tests only appeared to
        work because TONE happened to already be enabled from prior
        Direct-mode testing. A tone_hz <= 0 skips "C" (rigctld rejects tone
        0 with RPRT -9) and only disables the encoder.

        When not yet connected (e.g. transponder selected before Connect is
        pressed), self._cmd() requires the persistent self._sock and would
        silently no-op. Open a short-lived independent socket instead,
        mirroring _send_freq_preset_independent() / send_mode_only(), so
        CTCSS is applied at transponder-selection time like DL/UL and mode
        already are, instead of requiring Connect first.
        """
        enable = tone_hz > 0
        tone_int = int(round(tone_hz * 10))
        if self._sock is not None:
            self._cmd("V VFOB")
            resp = self._cmd(f"C {tone_int}") if enable else "RPRT 0"
            self._cmd(f"U TONE {1 if enable else 0}")
            self._cmd("V VFOA")
            return "RPRT 0" in resp
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            sock.settimeout(2.0)

            def _send_recv(cmd: str) -> str:
                sock.sendall((cmd + "\n").encode())
                buf = b""
                with contextlib.suppress(OSError):
                    while b"RPRT" not in buf:
                        chunk = sock.recv(256)
                        if not chunk:
                            break
                        buf += chunk
                return buf.decode(errors="replace").strip()

            _send_recv("V VFOB")
            resp = _send_recv(f"C {tone_int}") if enable else "RPRT 0"
            _send_recv(f"U TONE {1 if enable else 0}")
            _send_recv("V VFOA")
            sock.close()
            logger.info("RigNet: CTCSS preset %.1fHz via independent socket -> %r", tone_hz, resp)
            return "RPRT 0" in resp
        except Exception as exc:
            logger.error("RigNet: set_ctcss_tone (independent socket): %s", exc)
            return False

    def set_dcs_code(self, code: int) -> bool:
        resp = self._cmd(f"L DCS_CODE {code}")
        return "RPRT 0" in resp

    def set_vfo(self, vfo: str) -> bool:
        resp = self._cmd(f"V {vfo}")
        return "RPRT 0" in resp

    def set_ptt(self, enabled: bool, *, freeze_doppler: bool = True) -> bool:
        """Key (T 1) or un-key (T 0) via rigctld CAT PTT command.

        Key-up goes over the shared command socket like any other command.
        Un-keying tries the shared connection first (_try_ptt_off_shared()) and
        only opens a new one if that is not available right now -- see
        _ptt_off_independent()'s docstring for why un-keying cannot simply
        depend on the shared connection unconditionally.
        RTS/DTR rigs are keyed on their own serial line instead, and VOX rigs
        are not keyed at all (the rig's VOX does it from the audio).
        """
        was_active = self._ptt_active
        super().set_ptt(enabled, freeze_doppler=freeze_doppler)
        if self._ptt_method == PTT_VOX:
            return True
        if not enabled:
            # Also attempted when we had keyed the rig but the shared socket has
            # since dropped: the rig must never be left transmitting just
            # because the tracking connection died.
            if not (was_active or self.is_connected):
                return False
            if self._ptt_method not in PTT_LINE_METHODS and self._try_ptt_off_shared():
                return True
            return self._ptt_off_independent()
        if self._ptt_method in PTT_LINE_METHODS:
            line = self._ptt_line
            ok = self.is_connected and line is not None and line.key(True)
            if not ok and self.is_connected:
                # A USB serial bridge that dropped off the bus and came back
                # leaves the open port dead ([Errno 6] Device not configured)
                # while the device is fine again: reopen the port once.
                logger.warning("RigNet: PTT line would not key; reopening %s", self._ptt_port)
                self._open_ptt_line()
                line = self._ptt_line
                ok = line is not None and line.key(True)
        else:
            ok = self.is_connected and "RPRT 0" in self._cmd("T 1")
        if not ok:
            # Never keyed: don't leave the TX-window flags set, or Doppler
            # writes would stay suppressed (FT-991) / frozen until the next PTT.
            self._ptt_active = False
            self._doppler_frozen = False
        return ok

    def _try_ptt_off_shared(self) -> bool:
        """Try "T 0" on the already-open persistent connection, without blocking.

        FT4/Q65 un-key roughly every 15 s while transmitting -- on top of the
        Doppler thread's own ~1/s "F"/"I" traffic, unconditionally opening a
        new TCP connection for every un-key (the original fix below) adds a
        recurring burst of connection churn to a link that a satellite pass's
        continuous 1 Hz Doppler correction already keeps busier than, say, a
        terrestrial WSJT-X session ever does -- and that appears to make an
        already fragile rigctld/FT-991A CAT link (recv timeouts observed well
        before this PTT work existed) drop out more, not less (2026-09-29,
        RS-44 pass: frequent "Connection reset by peer" / "Broken pipe" across
        *all* sockets, CAT and DTR PTT alike, not specific to either).

        So: reuse the existing connection when it is actually free. Acquiring
        _cmd_lock is attempted with a short timeout rather than blocking, so a
        Doppler write that is genuinely stuck (and could hold the lock for
        this connection's full 10 s _TIMEOUT) is not waited out here -- that
        is exactly the scenario _ptt_off_independent() exists for, so this
        just falls through to it instead. When the lock is free, "T 0" is
        sent under a temporary short read timeout of its own (independent of
        the connection's normal 10 s), so a rig that has gone quiet since the
        lock was released still cannot block this call for long.
        """
        if self._sock is None:
            return False
        if not self._cmd_lock.acquire(timeout=self._PTT_OFF_SHARED_LOCK_WAIT):
            return False
        try:
            if self._sock is None:
                return False
            prev_timeout = self._sock.gettimeout()
            try:
                self._sock.settimeout(self._PTT_OFF_SHARED_TIMEOUT)
                resp = self._cmd_raw("T 0")
            finally:
                if self._sock is not None:
                    with contextlib.suppress(OSError):
                        self._sock.settimeout(prev_timeout)
            return "RPRT 0" in resp
        finally:
            self._cmd_lock.release()

    def _ptt_off_independent(self) -> bool:
        """Send T 0 over a fresh, short-lived TCP connection, with retries.

        Fallback for when _try_ptt_off_shared() could not use the shared
        connection (its lock was held -- a command already in flight -- or
        the socket was already gone). The shared connection's own timeout is
        10 s; when rigctld stops answering a Doppler "F"/"I" write, that
        timeout closes the shared socket, and a "T 0" that had been queued
        behind it (the pre-2026-09-28 behaviour) found _sock None and was
        silently never sent -- the rig stayed keyed after an FT4 transmission
        (ft4_decode.log: ptt_off took 5.7-9.7 s, ending exactly when the hung
        F timed out; 09-21 and 09-28). rigctld serves each client connection
        separately, so a new connection can still deliver T 0 independently
        of whatever the stuck shared connection is doing.

        RTS/DTR rigs drop their serial line instead (no rigctld involved).
        """
        if self._ptt_method in PTT_LINE_METHODS:
            line = self._ptt_line
            for attempt in range(1, self._PTT_OFF_ATTEMPTS + 1):
                if line is not None and line.key(False):
                    return True
                if attempt < self._PTT_OFF_ATTEMPTS:
                    time.sleep(self._PTT_OFF_RETRY_DELAY)
            logger.error("RigNet: PTT line off FAILED after %d attempts", self._PTT_OFF_ATTEMPTS)
            return False
        for attempt in range(1, self._PTT_OFF_ATTEMPTS + 1):
            sock: socket.socket | None = None
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(self._PTT_OFF_TIMEOUT)
                sock.connect((self._host, self._port))
                sock.sendall(b"T 0\n")
                buf = b""
                while b"RPRT" not in buf:
                    chunk = sock.recv(256)
                    if not chunk:
                        break
                    buf += chunk
                if b"RPRT 0" in buf:
                    return True
                logger.warning(
                    "RigNet: PTT off attempt %d/%d got %r",
                    attempt,
                    self._PTT_OFF_ATTEMPTS,
                    buf,
                )
            except OSError as exc:
                logger.warning(
                    "RigNet: PTT off attempt %d/%d failed: %s",
                    attempt,
                    self._PTT_OFF_ATTEMPTS,
                    exc,
                )
            finally:
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.close()
            if attempt < self._PTT_OFF_ATTEMPTS:
                time.sleep(self._PTT_OFF_RETRY_DELAY)
        logger.error("RigNet: PTT off FAILED after %d attempts", self._PTT_OFF_ATTEMPTS)
        return False

    def _emergency_ptt_off_async(self) -> None:
        """Un-key from a background thread after the shared socket was lost mid-TX.

        Called from _cmd_raw()'s error path, which runs on whichever thread
        issued the failing command (typically the Doppler worker) and holds
        _cmd_lock; the retrying independent-socket un-key must not stall it.
        """

        def _run() -> None:
            logger.warning("RigNet: connection lost while keyed — forcing PTT off")
            if self._ptt_off_independent():
                self._ptt_active = False
                self._doppler_frozen = False

        threading.Thread(target=_run, name="rigctld-ptt-off", daemon=True).start()

    def _apply_ctcss_civ_direct(self, tone_hz: float) -> None:
        """Set CTCSS on Icom Sub band (TX/UL) via rigctld commands.

        Sends rigctld commands over an independent TCP socket (same pattern
        as send_mode_only).  No pyserial required — works on Linux, macOS,
        and Windows regardless of port locking.

        "L CTCSS_TONE {value}" (the LEVEL-set syntax) was used here
        previously, but CTCSS_TONE is not a rigctld LEVEL — it has its own
        command letter "C". rigctld rejects "L CTCSS_TONE" with RPRT -11
        (ENAVAIL), so the tone frequency was never actually written; only
        "U TONE" (the encoder on/off func, a separate command) succeeded,
        which is why the TONE indicator lit up while the tone itself stayed
        at whatever value was previously set on the rig. Confirmed live on
        an IC-9100 (2026-07-15) — same failure mode as the IC-705 fix in
        set_ctcss_tone() above. A tone_hz <= 0 skips "C" (rigctld rejects
        tone 0 with RPRT -9) and only disables the encoder.

        Sequence (via rigctld extended commands):
          V Sub          — select Sub VFO
          C <deci_hz>     — set tone frequency (deci-Hz integer; skipped when disabling)
          U TONE 1        — enable CTCSS encoder (0 to disable)
          V Main          — restore Main VFO
          U TONE 0        — clear CTCSS on Main (prevent bleed-through)
        """
        enable = tone_hz > 0
        tone_deci = int(round(abs(tone_hz) * 10)) if enable else 0
        logger.info(
            "RigNet._apply_ctcss_civ_direct: %.1f Hz enable=%s via rigctld", tone_hz, enable
        )
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            sock.settimeout(2.0)

            def _cmd_drain(cmd: str) -> None:
                sock.sendall((cmd + "\n").encode())
                buf = b""
                with contextlib.suppress(OSError):
                    while b"RPRT" not in buf:
                        chunk = sock.recv(256)
                        if not chunk:
                            break
                        buf += chunk

            _cmd_drain("V Sub")
            if enable:
                _cmd_drain(f"C {tone_deci}")
            _cmd_drain(f"U TONE {'1' if enable else '0'}")
            _cmd_drain("V Main")
            _cmd_drain("U TONE 0")
            sock.close()
            logger.info("RigNet._apply_ctcss_civ_direct: done (%.1f Hz enable=%s)", tone_hz, enable)
        except Exception as exc:
            logger.error("RigNet._apply_ctcss_civ_direct: %s", exc)

    def _ft991_restore_swap(self) -> None:
        """Send the missing SV that undoes a half-finished VFO A/B swap (FT-991).

        send_mode_only() and send_ctcss_cat() bracket their work in SV ... SV.
        If the connection drops in between (2026-10-07: "Broken pipe" on the
        closing SV) the rig is left with VFO A and B swapped -- the downlink
        then sits in the uplink's LSB-D and every received FT4 tone is
        mirrored. Retried on fresh connections because the first failure
        usually means rigctld was busy or restarting.
        """
        for attempt in range(1, 4):
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(self._TIMEOUT)
                sock.connect((self._host, self._port))
                sock.settimeout(1.0)
                sock.sendall(b"w SV;\n")
                with contextlib.suppress(OSError):
                    sock.recv(256)
                sock.close()
                logger.warning("RigNet: FT-991 VFO swap restored (attempt %d)", attempt)
                return
            except Exception as exc:
                logger.warning(
                    "RigNet: FT-991 VFO swap restore attempt %d failed: %s", attempt, exc
                )
                time.sleep(0.5)
        logger.error("RigNet: FT-991 VFO swap could NOT be restored -- check VFO A/B on the rig")

    def _ft991_wait_idle(self, sock: socket.socket) -> None:
        """Wait until rigctld has carried out everything sent on *sock*.

        A "w" command that the rig does not answer (SV, MD, CT) keeps rigctld
        busy for about 2 s, longer than the client-side timeout, so the last
        commands can still be queued when the client is done sending. rigctld
        handles one connection's commands in order: the answer to a query sent
        now means all earlier ones are finished.
        """
        sock.settimeout(self._TIMEOUT)
        sock.sendall(b"+f\n")
        buf = b""
        deadline = time.monotonic() + self._TIMEOUT
        with contextlib.suppress(OSError):
            while time.monotonic() < deadline:
                chunk = sock.recv(256)
                if not chunk:
                    break
                buf += chunk
                answer = buf.partition(b"get_freq:")[2]
                if b"RPRT" in answer:
                    break

    def _ft991_write_modes(self, dl_mode: str, ul_mode: str) -> None:
        """Write the DL mode to VFO-A and the UL mode to VFO-B (SV ... SV)."""
        # Default to FM ("4") for modes absent from _FT991_MODE_MAP (e.g.
        # SSTV, SSDV, AFSK, DOKA, FSK) so the rig always lands on a
        # sensible receive mode. Mirrors the Direct-mode counterpart
        # (_apply_mode_and_ctcss_cat_ft991's own .get(mode, "4")) — without
        # this default, an unmapped mode silently sent no CAT command at
        # all, leaving the rig parked in whatever mode a previous
        # transponder selection had set (e.g. stuck in CW after testing a
        # CW-mode transponder, then switching to an APRS/SSTV one).
        dl_code = _FT991_MODE_MAP.get(dl_mode, "4")
        ul_code = _FT991_MODE_MAP.get(ul_mode, "4")
        swapped = False  # True while an odd number of SV (VFO A/B swap) has been sent
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            sock.settimeout(2.0)  # short per-command timeout; SV may not send RPRT

            def _w(cmd: str) -> None:
                sock.sendall(f"w {cmd}\n".encode())
                buf = b""
                with contextlib.suppress(OSError):
                    while b"RPRT" not in buf:
                        chunk = sock.recv(256)
                        if not chunk:
                            break
                        buf += chunk

            if dl_code:
                _w(f"MD0{dl_code};")
            if ul_code and self._radio_type != "tx_only":
                swapped = True
                _w("SV;")
                _w(f"MD0{ul_code};")
                _w("SV;")
                swapped = False
            self._ft991_wait_idle(sock)
            sock.close()
            logger.info("RigNet: FT-991 mode dl=%s ul=%s", dl_mode, ul_mode)
        except Exception as exc:
            logger.warning("RigNet: FT-991 mode send failed: %s", exc)
            if swapped:
                self._ft991_restore_swap()

    def _ft991_read_mode(self) -> str | None:
        """The mode rigctld reports for the receive VFO, or None when unreadable."""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            sock.settimeout(2.0)
            sock.sendall(b"m\n")
            buf = b""
            with contextlib.suppress(OSError):
                while buf.count(b"\n") < 2 and b"RPRT" not in buf:
                    chunk = sock.recv(256)
                    if not chunk:
                        break
                    buf += chunk
            sock.close()
        except Exception as exc:
            logger.warning("RigNet: FT-991 mode read-back failed: %s", exc)
            return None
        first = buf.decode(errors="replace").strip().split("\n")[0].strip()
        return first or None

    def verify_mode(self, dl_mode: str, ul_mode: str) -> bool:
        """Check the FT-991 receive VFO's sideband and rewrite the modes if wrong.

        Only the USB/LSB side of VFO-A is compared (the case that mirrors the
        received audio). On a mismatch the whole mode sequence is sent again
        rather than a lone SV, which would itself swap the sidebands if the
        reading was wrong. Run it after every SV sequence is finished.

        Returns False only when the receive mode is still wrong afterwards.
        Other rigs, a TX-only rig and an unreadable mode return True.
        """
        if self._ctcss_method != "ft991" or self._radio_type == "tx_only":
            return True
        expected = _SATNOGS_TO_RIGCTLD_MODE.get(dl_mode)
        sides = {"USB": "U", "PKTUSB": "U", "LSB": "L", "PKTLSB": "L"}
        if expected not in sides:
            return True

        def _wrong() -> str | None:
            # A read that comes too early can return the other VFO's mode (seen
            # on 2026-10-08): wait, and only act when two reads in a row agree.
            got: str | None = None
            for _attempt in range(2):
                time.sleep(0.5)
                got = self._ft991_read_mode()
                if got is None or got not in sides:
                    return None
                if sides[got] == sides[expected]:
                    logger.info("RigNet: FT-991 receive mode verified: %s", got)
                    return None
            return got

        got = _wrong()
        if got is None:
            return True
        logger.warning(
            "RigNet: FT-991 receive mode is %s, expected %s -- sending the modes again",
            got,
            expected,
        )
        self._ft991_write_modes(dl_mode, ul_mode)
        got = _wrong()
        if got is None:
            return True
        logger.error("RigNet: FT-991 receive mode is still %s, expected %s", got, expected)
        return False

    def send_ctcss_cat(
        self,
        tone_hz: float,
        cat_on_template: str,
        cat_off_template: str,
    ) -> None:
        """Send a custom CTCSS CAT command via a fresh TCP connection to rigctld.

        Opens an independent socket (same pattern as send_mode_only()) so this
        works regardless of the main connection state — _send_mode_only_to_rig()
        disconnects the main socket before calling send_mode_only(), which would
        leave self._sock=None and silently discard commands sent via _cmd().

        Each ';'-separated sub-command is wrapped as 'w <part>;' and forwarded
        verbatim to the rig's serial port by rigctld.
        """
        if tone_hz > 0 and cat_on_template:
            tone_number = CTCSS_TABLE.get(tone_hz)
            if tone_number is None:
                logger.warning("RigNet.send_ctcss_cat: %.1f Hz not in CTCSS_TABLE", tone_hz)
                return
            template = cat_on_template.format(tone=tone_number)
        elif cat_off_template:
            template = cat_off_template
        else:
            return
        parts = [p.strip() for p in template.split(";") if p.strip()]
        if not parts:
            return
        # CTCSS OFF must reach the TX VFO (VFO-B) as well as VFO-A: do it once
        # inside an SV swap (VFO-B is Main there), then again on VFO-A. The
        # caller has the rig disconnected, so the Doppler F/I writes cannot
        # land on the swapped VFOs (same assumption as send_mode_only()).
        off_both_vfos = (
            self._ctcss_method == "ft991"
            and self._radio_type != "tx_only"
            and not (tone_hz > 0 and cat_on_template)
        )
        if off_both_vfos:
            parts = ["SV", *parts, "SV", *parts]
        logger.info("RigNet.send_ctcss_cat: tone_hz=%s cmd=%r", tone_hz, template)
        swapped = False  # True while an odd number of SV (VFO A/B swap) has been sent
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            # Use a short recv timeout: the w command may return "?;" (rig CAT error),
            # empty string, or RPRT 0. We only care that the bytes were sent, not the
            # rig's response, so drain the buffer without blocking on slow rigs.
            sock.settimeout(1.0)
            for part in parts:
                cmd = f"w {part};"
                logger.info("RigNet.send_ctcss_cat: sending %r", cmd)
                sock.sendall((cmd + "\n").encode())
                if part == "SV":
                    swapped = not swapped
                with contextlib.suppress(OSError):
                    sock.recv(256)
            if self._ctcss_method == "ft991":
                swapped = False  # every SV has been sent; do not "restore" on a late error
                self._ft991_wait_idle(sock)
            sock.close()
        except Exception as exc:
            logger.error("RigNet.send_ctcss_cat: %s", exc)
            if swapped:
                self._ft991_restore_swap()

    def send_mode_only(self, dl_mode: str, ul_mode: str, verify: bool = True) -> None:
        """Set mode on both VFOs via an independent TCP connection.

        FT-991/FT-991A path (ctcss_method == "ft991"):
          Opens a fresh independent socket; main connection is kept alive.
          MD0{code};           — set VFO-A (DL) mode via rigctld w command
          SV; MD0{code}; SV;  — swap to VFO-B, set UL mode, swap back
          Each command waits for RPRT in the response before proceeding.
          verify=False leaves the receive-mode check to the caller, which runs
          verify_mode() after the CTCSS sequence's own SVs.
          2-second per-command timeout (SV may not return RPRT on some firmwares).

        FTX-1F / generic path:
          Opens a fresh socket (main socket disconnected by the caller).
          V Sub → M {ul} 0 → V Main → M {dl} 0
          On S 1 Main split: Sub=TX (uplink), Main=RX (downlink).
        """
        if self._ctcss_method == "ft991":
            self._ft991_write_modes(dl_mode, ul_mode)
            if verify:
                self.verify_mode(dl_mode, ul_mode)
            return
        # Default to FM for modes absent from _SATNOGS_TO_RIGCTLD_MODE (e.g.
        # SSTV, SSDV, DOKA, FSK) — see the ft991 branch above for why an
        # unmapped mode must never silently skip sending a CAT command.
        rigctld_ul = _SATNOGS_TO_RIGCTLD_MODE.get(ul_mode, "FM")
        rigctld_dl = _SATNOGS_TO_RIGCTLD_MODE.get(dl_mode, "FM")
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))

            def _send_recv(cmd: str) -> str:
                sock.sendall((cmd + "\n").encode())
                buf = b""
                with contextlib.suppress(OSError):
                    while b"RPRT" not in buf:
                        chunk = sock.recv(256)
                        if not chunk:
                            break
                        buf += chunk
                resp = buf.decode(errors="replace").strip()
                if resp and "RPRT 0" not in resp:
                    logger.warning("RigNet.send_mode_only: %r -> %r", cmd, resp)
                return resp

            if self._radio_type == "tx_only" or self._simplex:
                # Simplex TX rig (or a terrestrial transmitter): set the mode once
                # on its one VFO. No VFO switching and no split (re)initialisation.
                if self._vfo_mode:
                    _send_recv(f"\\set_mode VFOA {rigctld_dl} 0")
                else:
                    _send_recv(f"M {rigctld_dl} 0")
                sock.close()
                logger.info("RigNet: send_mode_only (simplex) mode=%s done", dl_mode)
                return

            # For icom satmode rigs establish split before setting modes.
            # Same-band (V/V or U/U): S 1 VFOB → normal split (VFOA=RX, VFOB=TX).
            # Cross-band: S 1 Main → satmode (Main=RX, Sub=TX).
            is_satmode_rig = self._satmode or self._is_satmode_rig
            is_yaesu_cat = self._ctcss_method in ("ftx1", "ft991")
            if is_satmode_rig:
                if self._is_same_band:
                    # Same-band (V/V or U/U): normal split, VFOB=TX
                    _send_recv("S 1 VFOB")
                    ul_vfo_v = "VFOB"
                    ul_vfo_set = "VFOB"
                    dl_vfo_v = "VFOA"
                else:
                    # Cross-band: satmode, Sub=TX
                    _send_recv("S 1 Main")
                    ul_vfo_v = "Sub"
                    ul_vfo_set = "Sub"
                    dl_vfo_v = "Main"
            elif is_yaesu_cat:
                # FTX-1F/FT-991A: Sub/Main naming, confirmed working for
                # these two models' rigctld backend (see _init_vfo()).
                ul_vfo_v = "Sub"
                ul_vfo_set = "Sub"
                dl_vfo_v = "Main"
            else:
                # Other non-satmode rigs (e.g. IC-705): no true Main/Sub
                # concept — "Main"/"Sub" gets misparsed and inverts RX/TX
                # (confirmed live). Use plain VFOA/VFOB instead.
                ul_vfo_v = "VFOB"
                ul_vfo_set = "VFOB"
                dl_vfo_v = "VFOA"

            if self._vfo_mode:
                # Extended rigctld protocol: VFO is specified inline.
                if rigctld_ul:
                    _send_recv(f"\\set_mode {ul_vfo_set} {rigctld_ul} 0")
                if rigctld_dl:
                    _send_recv(f"\\set_mode {dl_vfo_v} {rigctld_dl} 0")
            else:
                # Legacy rigctld protocol: switch active VFO then set mode.
                if rigctld_ul:
                    _send_recv(f"V {ul_vfo_v}")
                    _send_recv(f"M {rigctld_ul} 0")
                if rigctld_dl:
                    _send_recv(f"V {dl_vfo_v}")
                    _send_recv(f"M {rigctld_dl} 0")

            # For non-satmode rigs the V <dl_vfo_v> above leaves TX on the RX
            # VFO.  Re-send split init so TX returns to the uplink VFO
            # immediately.
            if not is_satmode_rig:
                if is_yaesu_cat:
                    split_cmd = "S 1 VFOB" if self._is_same_band else "S 1 Main"
                else:
                    split_cmd = "S 1 VFOB"
                _send_recv(split_cmd)

            sock.close()
            logger.info("RigNet: send_mode_only dl=%s ul=%s done", dl_mode, ul_mode)
        except Exception as exc:
            logger.warning("RigNet: send_mode_only failed: %s", exc)

    def _send_freq_preset_independent(self) -> None:
        """Stage 1: write DL/UL frequencies via independent TCP socket.

        Anchors IC-9100/9700 SAT mode Main/Sub band assignment BEFORE
        send_mode_only() and _apply_ctcss_civ_direct() are called.
        Uses F (Main=DL) and I (Sub/TX=UL), matching the Doppler cycle.
        Called inside apply_transponder_state immediately after
        _send_split_init_independent() so SAT mode is already established.

        Generic rigs (e.g. IC-705): F/I write to the correct VFO internally
        (confirmed live via readback), but the display doesn't refresh to
        show it unless VFOA is explicitly reselected afterward — same
        display-refresh quirk as _send_split_init_independent().
        """
        if not self._transponder_dl_hz and not self._transponder_ul_hz:
            return
        logger.info(
            "RigNet: freq preset DL=%.3fMHz UL=%.3fMHz via independent socket",
            (self._transponder_dl_hz or 0) / 1e6,
            (self._transponder_ul_hz or 0) / 1e6,
        )
        is_generic = not (self._satmode or self._is_satmode_rig) and self._ctcss_method not in (
            "ftx1",
            "ft991",
        )
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            sock.settimeout(2.0)

            def _send_recv(cmd: str) -> None:
                sock.sendall((cmd + "\n").encode())
                buf = b""
                with contextlib.suppress(OSError):
                    while b"RPRT" not in buf:
                        chunk = sock.recv(256)
                        if not chunk:
                            break
                        buf += chunk

            if self._transponder_dl_hz:
                _send_recv(f"F {int(self._transponder_dl_hz)}")
            if self._transponder_ul_hz and not self._simplex:
                _send_recv(f"I {int(self._transponder_ul_hz)}")
            if is_generic:
                _send_recv("V VFOA")
            sock.close()
            logger.info("RigNet: freq preset done")
        except Exception as exc:
            logger.error("RigNet: freq preset failed: %s", exc)

    def read_dl_ul_independent(self) -> tuple[float, float] | None:
        """Read live DL/UL frequencies via a fresh, independent TCP socket.

        For Lock (L button) dial feedback (see MainWindow._lock_watch_cycle())
        before Connect has been pressed -- there is no persistent self._sock
        to read from yet, so this opens a short-lived connection, sends
        "S 1 Main" (idempotent -- matches the production connect sequence,
        the only command besides plain F/I ever confirmed live not to
        disturb the rig's Main/Sub role assignment) followed by read-only
        "f"/"i", and closes.

        Confirmed live (2026-07-15, FTX-1F): unlike a connection that has
        already sent "F"/"I" writes, a read-only "S 1 Main" -> "f" -> "i"
        sequence returns the correct DL/UL values from the very first read
        -- no self-heal delay, no wrong-VFO reading.

        Only meaningful for Yaesu-CAT NET-mode rigs (ctcss_method "ftx1" /
        "ft991") -- the only configuration this read mechanism has been
        verified against. Returns None for any other rig, or on any I/O
        failure.
        """
        if self._ctcss_method not in ("ftx1", "ft991"):
            return None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            sock.settimeout(2.0)

            def _send_recv(cmd: str, is_query: bool) -> str:
                sock.sendall((cmd + "\n").encode())
                buf = b""
                with contextlib.suppress(OSError):
                    while True:
                        chunk = sock.recv(256)
                        if not chunk:
                            break
                        buf += chunk
                        if is_query:
                            if buf.endswith(b"\n"):
                                break
                        elif b"RPRT" in buf:
                            break
                return buf.decode(errors="replace").strip()

            _send_recv("S 1 Main", is_query=False)
            f_resp = _send_recv("f", is_query=True)
            i_resp = _send_recv("i", is_query=True)
            sock.close()
            dl = float(f_resp.splitlines()[0])
            ul = float(i_resp.splitlines()[0])
            return dl, ul
        except (OSError, ValueError, IndexError) as exc:
            logger.warning("RigNet: read_dl_ul_independent failed: %s", exc)
            return None

    def _send_split_init_independent(self) -> None:
        """Send satmode/split init via a fresh TCP socket (mirrors Direct-mode set_func(SATMODE,1)).

        Called at transponder selection time so that CTCSS is always set AFTER
        satmode is established — the same order as HamlibDirectController's
        _apply_mode_and_ctcss_hamlib().  If connect() later re-sends S 1 Main,
        the rig is already in satmode and will not reset the CTCSS state.

        Non-satmode, non-Yaesu rigs (e.g. IC-705) have no true Main/Sub VFO
        concept, so "S 1 Main" gets misparsed and inverts RX/TX (confirmed
        live) — use plain VFOA/VFOB split instead. See _init_vfo() for the
        satmode/FTX-1F/FT-991A cases this preserves unchanged.
        """
        if self._radio_type == "tx_only":
            return  # simplex TX rig: never split
        is_satmode_rig = self._satmode or self._is_satmode_rig
        is_yaesu_cat = self._ctcss_method in ("ftx1", "ft991")
        is_generic = not is_satmode_rig and not is_yaesu_cat
        use_vfob_split = (is_satmode_rig and self._is_same_band) or is_generic
        cmd = "S 1 VFOB" if use_vfob_split else "S 1 Main"
        if self._simplex:
            cmd = "S 0 VFOA"  # terrestrial: TX = RX on VFO-A, no split
        logger.info("RigNet: pre-connect split init (%s) via independent socket", cmd)
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._TIMEOUT)
            sock.connect((self._host, self._port))
            sock.settimeout(2.0)

            def _send_recv(c: str) -> bytes:
                sock.sendall((c + "\n").encode())
                buf = b""
                with contextlib.suppress(OSError):
                    while b"RPRT" not in buf:
                        chunk = sock.recv(256)
                        if not chunk:
                            break
                        buf += chunk
                return buf

            buf = _send_recv(cmd)
            if is_generic:
                # IC-705 (and generic rigs like it): the frequency/mode
                # writes below land on the correct VFO internally, but the
                # display doesn't refresh unless VFOA is explicitly
                # reselected afterward (confirmed live — same display-
                # refresh quirk fixed for Direct mode elsewhere in this
                # file). Restore VFOA so the display matches.
                _send_recv("V VFOA")
            sock.close()
            logger.info(
                "RigNet: pre-connect split init done -> %r",
                buf.decode(errors="replace").strip(),
            )
        except Exception as exc:
            logger.error("RigNet: pre-connect split init failed: %s", exc)

    def apply_transponder_state(self, dl_mode: str, ul_mode: str, ctcss_hz: float) -> None:
        """Apply mode and CTCSS sequentially in the same thread for NET-mode rigs.

        Satmode rigs (IC-9100 / IC-9700 etc.) via rigctld:
          Holds _cmd_lock for the entire operation so the Doppler cycle cannot
          send frequency commands to rigctld while mode and CTCSS are being set.
          1. _send_split_init_independent — S 1 Main (or S 1 VFOB) to establish
             satmode BEFORE mode/CTCSS, matching Direct-mode order.
          2. send_mode_only — sets DL/UL modes via rigctld.
          3. _apply_ctcss_civ_direct — sets CTCSS encoder via rigctld commands.
          This order ensures the T mark appears immediately at transponder
          selection, same as Direct mode.

        Non-satmode rigs:
          Falls back to the base-class default (send_mode_only via rigctld,
          then set_ctcss_tone via rigctld L command).
        """
        if self.is_satmode:
            logger.info(
                "RigNet: apply_transponder_state (satmode) dl=%s ul=%s ctcss=%.1f",
                dl_mode,
                ul_mode,
                ctcss_hz,
            )
            # Cache modes for Stage-2 resend.
            self._current_dl_mode = dl_mode
            self._current_ul_mode = ul_mode
            # Store so connect() and Stage-2 can re-apply CTCSS after SAT mode is confirmed.
            # IC-9700 keeps Normal-mode and SAT-mode CTCSS registers separately;
            # writing before connect() lands in Normal mode, so we resend after
            # the first live F/I write locks the band assignment.
            self._pending_ctcss_hz = ctcss_hz if ctcss_hz > 0.0 else None
            with self._cmd_lock:
                self._send_split_init_independent()
                # Stage 1: write DL/UL frequencies BEFORE modes/CTCSS so that
                # IC-9100/9700 SAT mode Main/Sub band assignment is anchored to
                # the new satellite before mode bytes are sent.
                self._send_freq_preset_independent()
                self.send_mode_only(dl_mode, ul_mode)
                self._apply_ctcss_civ_direct(ctcss_hz)
            # Stage 2: after connect() + first Doppler I write, re-confirm
            # mode/CTCSS now that freq anchor is established on the live connection.
            self._pending_mode_net = True
        else:
            # Non-satmode rigs (FTX-1F, FT-991A, etc.):
            # send_mode_only uses V Sub/V Main which leaves TX on Main after the
            # last V Main command.  Bracket the mode set with split init so TX
            # stays on Sub (uplink) both before and after mode is applied.
            logger.info(
                "RigNet: apply_transponder_state dl=%s ul=%s ctcss=%.1f",
                dl_mode,
                ul_mode,
                ctcss_hz,
            )
            self._send_split_init_independent()
            self.send_mode_only(dl_mode, ul_mode)
            self._send_split_init_independent()
            self.set_ctcss_tone(ctcss_hz)

    def get_rig_info(self) -> RigInfo | None:
        if not self.is_connected:
            return None
        return RigInfo(
            model_id=0,
            model_name=f"{self._host}:{self._port}",
            port=f"{self._host}:{self._port}",
            baud_rate=0,
            state=self.state,
        )


# rigctld mode name mapping
_SATNOGS_TO_RIGCTLD_MODE: dict[str, str] = {
    "DIGITALVOICE": "FM",
    "FM": "FM",
    "USB": "USB",  # rigctld-style name used by some SatNOGS entries; placed first
    "SSB": "USB",  # canonical SatNOGS name; wins in reverse map
    "LSB": "LSB",
    "CW": "CW",
    "CW-R": "CWR",
    "BPSK": "PKTUSB",
    "AFSK": "PKTFM",
    "AM": "AM",
    "USB-D": "PKTUSB",  # data mode, e.g. FT4 calling freqs
    "LSB-D": "PKTLSB",
    # 4k8/9k6 data signals (SATNOGS GMSK / FSK / GFSK) are sent as data FM too, like AFSK.
    # Listed before "FM-D" so the reverse map still turns PKTFM into "FM-D".
    "GMSK": "PKTFM",
    "FSK": "PKTFM",
    "GFSK": "PKTFM",
    "FM-D": "PKTFM",  # data FM, e.g. terrestrial APRS
}
_RIGCTLD_MODE_TO_SATNOGS: dict[str, str] = {v: k for k, v in _SATNOGS_TO_RIGCTLD_MODE.items()}


# ---------------------------------------------------------------------------
# Abstract base class — RotatorController
# ---------------------------------------------------------------------------


class RotatorController(ABC):
    """Abstract base class for rotator control."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = RigState.DISCONNECTED
        self._rotor_state = RotatorState()
        # Optional callback: given a lead time in seconds, returns the
        # predicted (azimuth_deg, elevation_deg) that many seconds from now,
        # or None if no prediction is available. Set via set_predictor() —
        # used by HamlibRotatorController's initial catch-up jump to aim
        # ahead of an already-visible, fast-moving target. Base class stores
        # it so callers can set it on any RotatorController without an
        # isinstance check; subclasses that don't support look-ahead simply
        # never read it.
        self._predictor: Callable[[float], tuple[float, float] | None] | None = None
        # Assumed catch-up slew speed (degrees/second), used by
        # HamlibRotatorController to size the lead-time distance in
        # _lead_target(). Real slew speed varies by rotator model and by
        # the weight/wind-load of whatever antenna is mounted on it, so
        # this is not a fixed constant: MainWindow loads a persisted,
        # previously-measured value at startup via set_assumed_slew_speed()
        # (falling back to a conservative 2.5 deg/s default the first time),
        # and HamlibRotatorController overwrites it automatically after each
        # completed catch-up via set_slew_speed_observer() — see
        # docs/hamlib.md "想定スルー速度の自動計測・永続化". Base class
        # stores both so callers can register them on any RotatorController
        # without an isinstance check; subclasses without a catch-up
        # mechanism simply never read/invoke them.
        self._assumed_slew_deg_per_s: float = 2.5
        self._slew_speed_observer: Callable[[float], None] | None = None
        # Optional callback returning the azimuth (south-offset-adjusted,
        # same coordinate system as set_position()'s azimuth_deg) of the
        # current tracking target's next AOS, or None if unknown. Set via
        # set_next_aos_predictor() — used by HamlibRotatorController
        # whenever a catch-up target (or the live tracked position at LOS)
        # is below the horizon, so the rotator can pre-position toward the
        # next rise instead of sitting idle. Base class stores it so
        # callers can register it on any RotatorController without an
        # isinstance check; subclasses without this behavior simply never
        # read it.
        self._next_aos_predictor: Callable[[], float | None] | None = None
        # Optional callback returning the seconds until the current target's
        # next AOS (None if unknown) and the margin (seconds) around a pass:
        # start moving that long before AOS, keep tracking that long after
        # LOS. See set_pass_margin() / set_next_aos_eta_predictor().
        self._next_aos_eta_predictor: Callable[[], float | None] | None = None
        self._pass_margin_s: float = 0.0
        # Rotator frame. All the catch-up / wrap logic treats azimuth 0/360
        # as the point the rotator cannot cross without unwinding. A rotator
        # whose mechanical stop is elsewhere (e.g. a south-stop rotator, stop
        # at 180) sets _seam_cmd_az so that this controller's own azimuth
        # ("u") is measured from the stop: u = (wire azimuth - seam) mod 360.
        # With the default seam of 0 every conversion is the identity, so
        # ordinary rotators behave exactly as before.
        self._seam_cmd_az: float = 0.0
        # True when the elevation axis can swing to 180 deg so the antenna can
        # be flipped over (az + 180, el -> 180 - el). See set_flip().
        self._flip_capable: bool = False
        self._flip: bool = False
        # Park position as (u azimuth, elevation), or None for the rotator's
        # own park command. See set_park().
        self._park_target: tuple[float, float] | None = None
        self._park_after_pass: bool = False
        self._park_on_disconnect: bool = False

    def set_frame(self, seam_cmd_az: float, flip_capable: bool) -> None:
        """Declare where the rotator's mechanical stop is and whether it can flip."""
        self._seam_cmd_az = seam_cmd_az % 360.0
        self._flip_capable = flip_capable

    def set_flip(self, flip: bool) -> None:
        """Select the pose used for the following commands (flipped = az + 180,
        elevation sent as 180 - el). Has no effect unless set_frame() declared
        the rotator flip-capable."""
        self._flip = flip

    def set_park(
        self,
        target: tuple[float, float] | None,
        *,
        after_pass: bool = False,
        on_disconnect: bool = False,
    ) -> None:
        """Configure the park position (u azimuth, elevation) or None to use the
        rotator's own park command. after_pass: wait there between passes
        instead of pre-positioning at the next AOS. on_disconnect: move there
        before the connection is closed."""
        self._park_target = target
        self._park_after_pass = after_pass
        self._park_on_disconnect = on_disconnect

    def _to_wire(self, az_u: float, el: float, flip: bool | None = None) -> tuple[float, float]:
        """Convert a controller-frame (azimuth, true elevation) to wire values."""
        use_flip = self._flip if flip is None else flip
        az = az_u if self._seam_cmd_az == 0.0 else (az_u + self._seam_cmd_az) % 360.0
        if use_flip and self._flip_capable:
            return az, 180.0 - el
        return az, el

    def _from_wire(self, az: float, el: float) -> tuple[float, float, bool]:
        """Inverse of _to_wire(): returns (u azimuth, true elevation, flipped)."""
        az_u = az if self._seam_cmd_az == 0.0 else (az - self._seam_cmd_az) % 360.0
        if self._flip_capable and el > 90.0:
            return az_u, 180.0 - el, True
        return az_u, el, False

    def set_predictor(
        self, predictor: Callable[[float], tuple[float, float] | None] | None
    ) -> None:
        """Register a lead-time position predictor (or None to disable it)."""
        self._predictor = predictor

    def set_next_aos_predictor(self, predictor: Callable[[], float | None] | None) -> None:
        """Register the next-AOS azimuth predictor (or None to disable it)."""
        self._next_aos_predictor = predictor

    def set_next_aos_eta_predictor(self, predictor: Callable[[], float | None] | None) -> None:
        """Register the seconds-until-next-AOS predictor (or None to disable it)."""
        self._next_aos_eta_predictor = predictor

    def set_pass_margin(self, seconds: float) -> None:
        """Set the margin around a pass in seconds (0 disables it).

        Before AOS the rotator leaves the park position this long early;
        after LOS it keeps following the satellite this long, so a stale TLE
        does not leave the antenna pointing away from the real satellite.
        """
        self._pass_margin_s = max(0.0, float(seconds))

    def set_assumed_slew_speed(self, deg_per_s: float) -> None:
        """Set the assumed rotator slew speed (deg/s) used to size catch-up lead time."""
        self._assumed_slew_deg_per_s = deg_per_s

    def set_slew_speed_observer(self, observer: Callable[[float], None] | None) -> None:
        """Register a callback invoked with a newly measured slew speed
        (deg/s, already safety-derated) whenever a catch-up episode
        completes. Callers that want the measurement to survive a restart
        (see MainWindow) should persist it here.
        """
        self._slew_speed_observer = observer

    @abstractmethod
    def connect(self) -> bool:
        """Establish a connection."""

    @abstractmethod
    def disconnect(self) -> None:
        """Disconnect."""

    @property
    def is_connected(self) -> bool:
        """Whether currently connected."""
        with self._lock:
            return self._state == RigState.CONNECTED

    @property
    def state(self) -> RigState:
        """Current connection state."""
        with self._lock:
            return self._state

    @abstractmethod
    def set_position(self, azimuth_deg: float, elevation_deg: float) -> bool:
        """Set the azimuth and elevation in degrees."""

    @abstractmethod
    def get_position(self) -> RotatorState:
        """Return the current azimuth and elevation."""

    def get_cached_position(self) -> RotatorState:
        """Return the last known position without touching the rotator.

        Never performs I/O and never waits on the I/O lock, so it is safe to
        call from the UI thread even while a background transaction is stuck
        on an unresponsive rotator.  The value is refreshed by the tracking
        thread's get_position() calls.
        """
        with self._lock:
            return RotatorState(
                azimuth_deg=self._rotor_state.azimuth_deg,
                elevation_deg=self._rotor_state.elevation_deg,
                is_moving=self._rotor_state.is_moving,
                flipped=self._rotor_state.flipped,
            )

    @abstractmethod
    def stop(self) -> bool:
        """Stop rotation."""

    @abstractmethod
    def park(self) -> bool:
        """Return to the home position."""

    @abstractmethod
    def goto(self, azimuth_deg: float, elevation_deg: float) -> bool:
        """Move once to an operator-chosen azimuth/elevation (manual control).

        Unlike set_position(), which is the per-cycle satellite-tracking
        path with its catch-up state machine, this sends a single position
        command and leaves the controller ready to re-enter catch-up on the
        next set_position() call (i.e. when the operator resumes tracking).
        """


# ---------------------------------------------------------------------------
# HamlibRotatorController
# ---------------------------------------------------------------------------


class HamlibRotatorController(RotatorController):
    """
    Rotator controller using Hamlib.

    Supports both direct serial connection (equivalent to HamlibDirect) and
    NET connection (rotctld). When net_mode=True, connects to rotctld over TCP.
    """

    _CATCH_UP_THRESHOLD: float = 5.0  # degrees; switch to normal tracking when within this
    # Safety margin applied to a freshly measured catch-up slew speed before
    # it replaces self._assumed_slew_deg_per_s (see _record_measured_slew_speed()):
    # the assumed speed must stay a lower bound on the rotator's true speed
    # (see _lead_target()'s docstring), and a single measurement can run a
    # little fast (favorable poll timing, no wind load that day, etc.), so
    # only 80% of it is trusted. Raise toward 1.0 later if real-world use
    # shows the lead time consistently overshooting by more than needed.
    _SLEW_SPEED_SAFETY_MARGIN: float = 0.8
    # A 0-degree wrap's start and target are always numerically adjacent
    # across the 0/360 seam, so right after re-entering catch-up the
    # shortest-path arrival check would read "close" before the rotor has
    # genuinely moved. Require it to travel at least this far from where
    # the wrap began (2x _CATCH_UP_THRESHOLD, so there's no overlap between
    # "still near the start" and "near the target") before trusting any
    # arrival check — distance-based rather than time-based, so it self-
    # adjusts to however fast the rotator actually turns out to slew.
    _CATCH_UP_WRAP_DEPARTURE_MARGIN_DEG: float = 10.0
    # How long (seconds) position exchanges (set_position/get_position) must
    # fail without a single success before a previously connected rotator
    # is declared unreachable. Isolated or brief failures (a serial hiccup,
    # a busy rotator) are ignored during tracking; only a sustained outage
    # — cable pulled, rotator powered off — drops the connection.
    _UNREACHABLE_AFTER_S: float = 30.0

    def __init__(
        self,
        model_id: int = 1,
        port: str = "/dev/ttyUSB0",
        baud_rate: int = 9600,
        *,
        net_mode: bool = False,
        net_host: str = "localhost",
        net_port: int = 4533,
    ) -> None:
        super().__init__()
        self._model_id = model_id
        self._port = port
        self._baud_rate = baud_rate
        self._net_mode = net_mode
        self._net_host = net_host
        self._net_port = net_port
        self._rot: Any = None
        self._hamlib: Any = None  # Hamlib module, set lazily in connect()
        self._sock: socket.socket | None = None
        self._last_az: float | None = None  # last commanded AZ for shortest-path calc
        self._catching_up: bool = False  # True while rotator is moving to initial position
        # True once the rotator has been parked at the next AOS's azimuth
        # (elevation 0) because the live target — or its lead-time catch-up
        # target — was below the horizon. Stays True (independent of
        # _catching_up, which only covers the travel-there leg) until the
        # target's real elevation rises above 0 — see _start_aos_wait() and
        # set_position()'s handling of this flag.
        self._awaiting_aos: bool = False
        # True once the early move from the park position toward the AOS
        # point has been sent for the current wait (see set_pass_margin()).
        self._aos_lead_sent: bool = False
        # monotonic() time at which the tracked target first went below the
        # horizon (LOS); None while it is above the horizon or not yet seen.
        self._los_time: float | None = None
        # Rotator's real azimuth at the moment a 0-degree wrap re-entered
        # catch-up (None otherwise — including for the initial jump, which
        # doesn't need this gate). A wrap's start and target are always
        # numerically adjacent across the 0/360 seam by construction, so the
        # shortest-path az_diff arrival check below would immediately read
        # "close" even though the rotor has barely moved — see
        # set_position()'s use of this for the departure gate that guards
        # against that false positive.
        self._catch_up_wrap_origin_az: float | None = None
        # Wall-clock start time and rotor origin azimuth of the current
        # catch-up episode (initial jump or wrap re-entry), used only to
        # measure the real slew speed once catch-up completes — see
        # _record_measured_slew_speed(). Not used for any timeout (removed
        # entirely, see docs/hamlib.md).
        self._catch_up_measure_start_time: float | None = None
        self._catch_up_measure_start_az: float | None = None
        # Whether this catch-up episode's origin and live satellite position
        # straddled the 0/360 seam at the moment it started (the same
        # condition _lead_target() calls boundary_forced) — recorded so
        # _record_measured_slew_speed() knows the rotor was forced the long
        # way around and must measure distance accordingly, instead of
        # assuming the shorter numeric arc was the one actually traveled.
        self._catch_up_measure_long_path: bool = False
        # Monotonic times of the first and the most recent failed position
        # exchange in the current unbroken run of failures (None when the
        # last exchange succeeded) — see _record_io_result().
        self._io_fail_since: float | None = None
        self._io_fail_last: float = 0.0
        # Serialises every rotator I/O exchange (open/close/set_position/
        # get_position/stop/park) across all caller threads.  Re-entrant so
        # set_position() can call _send_p() and get_position() within one
        # thread.  Without this, two concurrent set_position() calls (e.g. the
        # tracking tick racing the connect-time initial jump) interleave two
        # multi-transaction Hamlib serial exchanges on the same port and
        # deadlock a Direct-mode rotator on Windows.
        self._io_lock = threading.RLock()

    def _probe_rotator_open(self) -> bool:
        """Run rot.open()/close() in a throwaway subprocess before doing it for real.

        Hamlib's SkyWatcher backend has been observed to SIGSEGV inside its
        native skywatcher_open() when the rotator is physically powered off
        (the handshake gets no reply) — a native crash that a Python
        try/except cannot catch and that takes the whole app down with it
        (see docs/known-issues.md, "macOS — SkyWatcherローテーター...").
        Running the same open()/close() exchange in a short-lived subprocess
        first (mirrors SdrDevice._enumerate_via_subprocess()'s crash-isolation
        pattern in src/sdr/device.py) means that crash, if it happens, kills
        only this subprocess — a non-zero/negative exit code here is treated
        as a connect failure instead of letting the same crash happen again
        in the main process's rot.open() right below.
        """
        if getattr(sys, "frozen", False):
            cmd = [
                sys.executable,
                "--_fbsat59_rotator_probe",
                self._port,
                str(self._baud_rate),
                str(self._model_id),
            ]
        else:
            main_py = Path(__file__).resolve().parent.parent / "main.py"
            cmd = [
                sys.executable,
                str(main_py),
                "--_fbsat59_rotator_probe",
                self._port,
                str(self._baud_rate),
                str(self._model_id),
            ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15.0)
        except subprocess.TimeoutExpired:
            logger.error("Rotator: probe subprocess timed out — no response from rotator?")
            return False
        if proc.returncode < 0:
            logger.error(
                "Rotator: probe subprocess crashed (signal %d) — rotator likely "
                "unresponsive (powered off?); aborting connect without touching "
                "the real Hamlib handle",
                -proc.returncode,
            )
            return False
        try:
            result = json.loads(proc.stdout.strip() or "{}")
        except ValueError:
            logger.error(
                "Rotator: probe subprocess produced no valid output (exit %d): %s",
                proc.returncode,
                proc.stderr.strip()[:200],
            )
            return False
        if not result.get("ok"):
            logger.error("Rotator: probe open() failed — %s", result.get("error"))
            return False
        return True

    def connect(self) -> bool:
        """Connect to the rotator."""
        with self._lock:
            if self._state == RigState.CONNECTED:
                return True
            self._state = RigState.CONNECTING

        try:
            with self._io_lock:
                if self._net_mode:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sock.settimeout(5.0)
                    sock.connect((self._net_host, self._net_port))
                    self._sock = sock
                elif HAMLIB_AVAILABLE:
                    import Hamlib as _H  # lazy — avoids Qt TLS collision at startup

                    self._hamlib = _H
                    logger.info(
                        "Rotator: creating controller port=%s model=%s",
                        self._port,
                        self._model_id,
                    )
                    if not self._probe_rotator_open():
                        with self._lock:
                            self._state = RigState.UNREACHABLE
                        return False
                    rot = _H.Rot(self._model_id)
                    rot.set_conf("rot_pathname", self._port)
                    rot.set_conf("serial_speed", str(self._baud_rate))
                    rot.open()
                    # Hamlib's Python binding never raises from open(); a
                    # failed open (e.g. the USB adapter is unplugged, so the
                    # port does not exist) only shows up in error_status.
                    open_status = getattr(rot, "error_status", 0)
                    if open_status != 0:
                        logger.error(
                            "Rotator: open() failed (Hamlib error %s) — not connected",
                            open_status,
                        )
                        with contextlib.suppress(Exception):
                            rot.close()
                        with self._lock:
                            self._state = RigState.UNREACHABLE
                        return False
                    self._rot = rot
                else:
                    self._rot = _MockRotator()

                with self._lock:
                    self._state = RigState.CONNECTED
                self._last_az = None
                self._catching_up = False
                self._awaiting_aos = False
                self._aos_lead_sent = False
                self._los_time = None
                self._catch_up_wrap_origin_az = None
                self._catch_up_measure_start_time = None
                self._catch_up_measure_start_az = None
                self._catch_up_measure_long_path = False
                self._io_fail_since = None
                logger.info("Rotator: connected")
                return True
        except OSError as exc:
            # rotctld refused/unreachable (NET mode): the rotator is simply
            # not there, not a fault worth flagging as an error.
            with self._lock:
                self._state = RigState.UNREACHABLE
            logger.error("Rotator: not reachable — %s", exc)
            return False
        except Exception as exc:
            with self._lock:
                self._state = RigState.ERROR
            logger.error("Rotator: connect failed — %s", exc)
            return False

    def disconnect(self) -> None:
        """Disconnect the rotator."""
        with self._io_lock:
            if self._park_on_disconnect and self._park_target is not None and self.is_connected:
                # Leave the antenna at the park position; the rotator keeps
                # moving by itself once the command has been accepted.
                try:
                    self._send_p(*self._park_target, flip=False)
                    logger.info("Rotator: moving to park position before disconnect")
                except Exception as exc:
                    logger.warning("Rotator: park before disconnect failed: %s", exc)
            try:
                if self._net_mode and self._sock:
                    self._sock.close()
                elif self._rot is not None and self._hamlib is not None:
                    self._rot.close()
            except Exception:
                pass
            finally:
                self._rot = None
                self._sock = None
                with self._lock:
                    self._state = RigState.DISCONNECTED

    def _record_io_result(self, ok: bool, what: str) -> None:
        """Track position-exchange outcomes and drop a dead rotator.

        Hamlib's Python binding (and rotctld's "RPRT <code>" reply) report a
        failed exchange without raising, so a rotator that is unplugged or
        powered off mid-session would otherwise keep showing "Connected"
        and keep receiving commands forever. Failures are deliberately
        ignored while they are short-lived: only when exchanges have been
        failing continuously — with no success in between — for
        _UNREACHABLE_AFTER_S seconds is the connection closed and the state
        set to UNREACHABLE, which makes every caller's is_connected guard
        stop sending. Any success ends the run; a gap of more than
        _UNREACHABLE_AFTER_S seconds between two failures also starts a new
        run (no evidence in between).
        """
        with self._io_lock:
            if ok:
                self._io_fail_since = None
                return
            now = time.monotonic()
            if self._io_fail_since is None or now - self._io_fail_last > self._UNREACHABLE_AFTER_S:
                self._io_fail_since = now
                logger.warning(
                    "Rotator: %s failed — will drop the connection if this lasts %.0fs",
                    what,
                    self._UNREACHABLE_AFTER_S,
                )
            self._io_fail_last = now
            if now - self._io_fail_since < self._UNREACHABLE_AFTER_S:
                return
            self._io_fail_since = None
            with self._lock:
                if self._state != RigState.CONNECTED:
                    return  # already disconnected by the user meanwhile
            logger.error("Rotator: no response from the rotator — marking as not connected")
            try:
                if self._net_mode and self._sock:
                    self._sock.close()
                elif self._rot is not None and self._hamlib is not None:
                    self._rot.close()
            except Exception:
                pass
            finally:
                self._rot = None
                self._sock = None
                with self._lock:
                    self._state = RigState.UNREACHABLE

    @staticmethod
    def _rprt_failed(reply: str) -> bool:
        """True if a rotctld reply carries a negative "RPRT <code>" status."""
        for line in reply.splitlines():
            line = line.strip()
            if line.startswith("RPRT"):
                with contextlib.suppress(ValueError, IndexError):
                    return int(line.split()[1]) < 0
        return False

    def _send_p(self, az: float, el: float, flip: bool | None = None) -> None:
        """Send the P command and check its outcome (NET: RPRT reply; Direct: error_status).

        az/el are in the controller frame (see set_frame()); flip overrides the
        pose chosen with set_flip() for this one command.
        """
        wire_az, wire_el = self._to_wire(az, el, flip)
        with self._io_lock:
            if self._net_mode and self._sock:
                try:
                    self._sock.sendall(f"P {wire_az:.1f} {wire_el:.1f}\n".encode())
                except OSError:
                    self._record_io_result(False, "P command")
                    raise
                failed = False
                reply = ""
                with contextlib.suppress(Exception):
                    # Also drains the reply to keep the socket buffer clean.
                    reply = self._sock.recv(256).decode(errors="replace")
                    failed = reply == "" or self._rprt_failed(reply)
                if failed:
                    logger.warning(
                        "Rotator: P %.1f %.1f rejected, reply=%r", wire_az, wire_el, reply
                    )
                self._record_io_result(not failed, "P command")
            elif self._rot is not None:
                self._rot.set_position(wire_az, wire_el)
                status = getattr(self._rot, "error_status", 0)
                self._record_io_result(status == 0, f"set_position (Hamlib error {status})")
            # Same frame get_position() reports (a wire elevation above 90 is
            # the flipped pose, e.g. after a manual move past 90 degrees).
            state_az, state_el, state_flipped = self._from_wire(wire_az, wire_el)
            with self._lock:
                self._rotor_state.azimuth_deg = state_az
                self._rotor_state.elevation_deg = state_el
                self._rotor_state.is_moving = True
                self._rotor_state.flipped = state_flipped

    def _sane_origin_az(self, raw_az: float) -> float:
        """Treat an out-of-[0, 360) azimuth reading as the rotator's home position.

        A SkyWatcher rotator has been observed on real hardware to report an
        azimuth far outside [0, 360) (e.g. 2912.7) at the very start of a
        session, before any P command (set_position) has been sent yet — this
        app only ever commands azimuths inside [0, 360) (the Hamlib backend
        itself refuses anything outside that range), so such a reading is
        never a legitimate position. Used only for the once-per-episode
        "where did this catch-up start" snapshot (the initial jump's
        lead-time calculation and its slew-speed-measurement start point) —
        never for a live reading taken after a P command has already been
        sent this session, since real hardware has been observed to resync
        to a correct reading as soon as any P command goes out. See
        docs/hamlib.md for the full investigation.
        """
        if raw_az < -1.0 or raw_az >= 361.0:
            logger.error(
                "Rotator: treating out-of-range azimuth %.1f as home position 0.0",
                raw_az,
            )
            return 0.0
        return raw_az

    def _aos_lead_due(self) -> bool:
        """True when waiting at the park position and the next AOS is within
        the pass margin (and the early move has not been sent yet)."""
        if (
            self._aos_lead_sent
            or self._pass_margin_s <= 0.0
            or not self._park_after_pass
            or self._park_target is None
            or self._next_aos_eta_predictor is None
        ):
            return False
        try:
            eta = self._next_aos_eta_predictor()
        except Exception as exc:
            logger.error("Rotator: next-AOS ETA prediction failed: %s", exc)
            return False
        return eta is not None and eta <= self._pass_margin_s

    def _start_aos_wait(self, origin_az: float, *, force_aos: bool = False) -> bool:
        """Jump toward the next AOS's azimuth instead of holding in place.

        Called wherever set_position() would otherwise just log and hold
        because the current target is below the horizon: a catch-up lead
        target that hasn't risen yet (initial jump or 0-degree wrap
        re-entry), or the live tracked satellite itself going below the
        horizon (LOS). Rather than sitting at whatever azimuth happened to
        be last commanded, this points the rotator at a known future AOS
        so it is already in position (elevation 0) well before the target
        rises again — see docs/hamlib.md for the investigation this
        addresses.

        Reuses the existing catch-up machinery (_catching_up / _last_az /
        arrival polling / slew-speed measurement) since travelling to a
        fixed future AOS point is mechanically identical to travelling to
        a lead-time catch-up target — no lead-time math is needed here
        since the AOS azimuth is a known fixed point, not a moving one.

        Sets self._awaiting_aos so that, once arrived, set_position() holds
        at this point (rather than falling through to normal tracking)
        until the target's real elevation rises above 0 — see
        set_position()'s handling of that flag.

        Returns True if a jump was sent (the caller should return True
        without its own "holding" log), False if no next-AOS predictor is
        registered or it couldn't produce an azimuth — the caller should
        fall back to its pre-existing behavior.
        """
        # force_aos: leave the park position early for the AOS point (the
        # pass margin before AOS), instead of waiting at the park position.
        park_wait = self._park_after_pass and self._park_target is not None and not force_aos
        wait_el = 0.0
        if park_wait and self._park_target is not None:
            # Operator chose to wait at the park position between passes
            # instead of pre-positioning at the next AOS.
            next_az, wait_el = self._park_target
        else:
            if self._next_aos_predictor is None:
                return False
            try:
                predicted_az = self._next_aos_predictor()
            except Exception as exc:
                logger.error("Rotator: next-AOS prediction failed: %s", exc)
                return False
            if predicted_az is None:
                return False
            next_az = predicted_az

        self._send_p(next_az, wait_el, flip=False if park_wait else None)
        self._catching_up = True
        self._awaiting_aos = True
        self._catch_up_wrap_origin_az = None
        self._last_az = next_az
        self._catch_up_measure_start_time = time.monotonic()
        self._catch_up_measure_start_az = origin_az
        # Same boundary_forced condition _lead_target() uses, so a jump
        # that happens to straddle the 0/360 seam still measures the real
        # (long-path) travel distance rather than the trivial short one.
        self._catch_up_measure_long_path = (origin_az > 270 and next_az < 90) or (
            origin_az < 90 and next_az > 270
        )
        logger.info(
            "Rotator: target below horizon, moving to %s az=%.1f (origin=%.1f)",
            "park position" if park_wait else "next AOS",
            next_az,
            origin_az,
        )
        return True

    def _lead_target(self, azimuth_deg: float, el_cmd: float) -> tuple[float, float] | None:
        """Compute a catch-up jump target: the initial jump, or a 0-degree
        wrap re-entry.

        Without a predictor (or if it fails to produce a result), falls back
        to (azimuth_deg, el_cmd) — the current position, i.e. the previous
        no-look-ahead behavior. With one, estimates how long the rotator
        needs to close the current gap — assuming a slew rate
        (self._assumed_slew_deg_per_s, safely below any real-world
        measurement; see set_assumed_slew_speed()/set_slew_speed_observer()
        on the base class and _record_measured_slew_speed() below for how
        it is calibrated from real catch-up episodes rather than left as a
        fixed constant) — and aims that far ahead along the target's real
        future path instead of its current position. Since the aim point
        lies on the real path, the target is guaranteed to sweep through
        the rotator's eventual vicinity regardless of how inaccurate the
        slew-rate assumption is, as long as it doesn't overestimate the
        rotator's true speed.

        Returns None if the predicted point is below the horizon — the
        caller should hold off moving rather than jump to a point the
        target hasn't risen to yet.

        The Hamlib SkyWatcher backend only accepts azimuths within [0, 360)
        and refuses to route a GOTO through negative/>360 values. Whenever
        the rotor's real position and the target straddle the 0/360 seam
        (one near 0, the other near 360 — the same condition set_position()
        checks for crossed_zero), the shortest numeric path would need to
        cross that boundary, so the backend is forced to travel the OTHER
        way around instead — confirmed on real hardware to take nearly a
        full lap. Using the short-path distance to size the lead time would
        badly underestimate the rotator's real travel time in that case (a
        wrap's origin and target are, by construction, both near the 0/360
        seam, so the short-path distance is always tiny even though the
        forced journey is nearly 360 degrees) — so the long-path distance
        (360 minus the short one) is used instead whenever that situation is
        detected, regardless of whether this call came from the initial
        jump or a 0-degree wrap re-entry.

        There is no cap on the resulting lead time: the only other
        motivation for one — not aiming at a point already below the
        horizon — is independently handled by the below-horizon check
        below, and the worst case (forced almost all the way around) is
        already bounded at just under 360 degrees of real travel.
        """
        if self._predictor is None:
            return azimuth_deg, el_cmd

        try:
            current = self.get_position()
            origin = self._sane_origin_az(current.azimuth_deg)
            az_diff = abs(origin - azimuth_deg)
            if az_diff > 180:
                az_diff = 360.0 - az_diff
            boundary_forced = (origin > 270 and azimuth_deg < 90) or (
                origin < 90 and azimuth_deg > 270
            )
            if boundary_forced:
                az_diff = 360.0 - az_diff
            lead_s = az_diff / self._assumed_slew_deg_per_s
            predicted = self._predictor(lead_s)
        except Exception as exc:
            logger.error("Rotator: lead-time prediction failed, using current position: %s", exc)
            return azimuth_deg, el_cmd

        if predicted is None:
            return azimuth_deg, el_cmd

        pred_az, pred_el = predicted
        if pred_el < 0.0:
            logger.info(
                "Rotator: lead target below horizon (rotor_origin=%.1f live_sat_az=%.1f "
                "boundary_forced=%s az_diff=%.1f lead_s=%.1f assumed_deg_per_s=%.2f "
                "pred_az=%.1f pred_el=%.1f)",
                origin,
                azimuth_deg,
                boundary_forced,
                az_diff,
                lead_s,
                self._assumed_slew_deg_per_s,
                pred_az,
                pred_el,
            )
            return None
        return pred_az, max(0.0, min(90.0, pred_el))

    # Look-ahead used to detect a target whose azimuth is about to outrun
    # the rotator (near-zenith passes), and the scan limits used to find the
    # point where the rotator can meet it — see _try_fast_pass_intercept().
    _INTERCEPT_RATE_PROBE_S: float = 5.0
    _INTERCEPT_SCAN_STEP_S: float = 2.0
    _INTERCEPT_SCAN_MAX_S: float = 180.0
    # Ignore intercepts that would need less than this much lead time or
    # less than this much rotation: the rotor is then close enough to keep
    # up with ordinary per-cycle tracking.
    _INTERCEPT_MIN_LEAD_S: float = 6.0
    _INTERCEPT_MIN_TRAVEL_DEG: float = 15.0

    def _try_fast_pass_intercept(self, azimuth_deg: float, el_cmd: float) -> bool:
        """Near-zenith passes: send the rotor to where it can meet the target.

        Around the TCA of a high pass the target's azimuth rate can reach
        several times the rotator's slew speed (13 deg/s observed against
        2-4 deg/s), so following the live position each cycle leaves the
        rotor far behind for tens of seconds. Following it also re-sends a
        GOTO every cycle, which on the SkyWatcher restarts the motor's
        acceleration each time, so it is not even slewing at full speed —
        confirmed on real hardware (see scripts/test_rotator_resend_stutter.py
        and docs/hamlib.md): resending every cycle, even with an unchanged
        azimuth, roughly halves the rotor's effective slew speed because
        every P command's transaction includes an axis-stop.

        When the target's azimuth 5 s ahead is further away than the
        rotator can travel in that time (self._assumed_slew_deg_per_s, a
        lower bound on the true speed), scan forward for the earliest
        moment t at which the rotor can reach the target's azimuth by then
        (angular distance / speed <= t), and send it there once through
        the existing catch-up state machine: no per-cycle re-sends until it
        has arrived, after which normal tracking resumes (which sends the
        real live position exactly once, right as catch-up ends — see the
        "Fall through to normal tracking" comment in set_position()).
        Returns True if that was done (the caller must not send the live
        position).

        The elevation sent with that single command is el_cmd — the
        CURRENT live elevation, not the target's predicted elevation at
        arrival time t. Near zenith the target's real elevation stays high
        for the whole transit and only descends afterwards, so holding the
        rotor at today's elevation tracks the truth far more closely
        throughout the transit than jumping straight to the (much lower)
        arrival-time elevation would — confirmed against real pass logs
        (2026-09-25 KOSEN-2R, 2026-09-29 BY70-4): average elevation error
        during the transit measured about 9 degrees with this approach
        versus about 25 degrees when the arrival-time elevation was used
        instead. The predictor's elevation is still used to size the az
        scan and to reject an intercept point that is below the horizon.

        Deliberately does nothing (returns False) when there is no
        predictor, when the intercept point is below the horizon, when the
        scan would involve the 0/360 seam (the existing wrap handling owns
        that), or when the needed lead/travel is small — so ordinary passes
        are never affected.
        """
        if self._predictor is None:
            return False
        try:
            speed = self._assumed_slew_deg_per_s
            probe = self._predictor(self._INTERCEPT_RATE_PROBE_S)
            if probe is None:
                return False
            ahead = abs(probe[0] - azimuth_deg)
            if ahead > 180:
                ahead = 360.0 - ahead
            if ahead <= speed * self._INTERCEPT_RATE_PROBE_S:
                return False

            origin_az = self._sane_origin_az(self.get_position().azimuth_deg)
            t = self._INTERCEPT_SCAN_STEP_S
            while t <= self._INTERCEPT_SCAN_MAX_S:
                pred = self._predictor(t)
                if pred is None or pred[1] < 0.0:
                    return False
                pred_az, pred_el = pred
                if (origin_az > 270 and pred_az < 90) or (origin_az < 90 and pred_az > 270):
                    return False
                dist = abs(origin_az - pred_az)
                if dist > 180:
                    dist = 360.0 - dist
                if dist / speed <= t:
                    break
                t += self._INTERCEPT_SCAN_STEP_S
            else:
                return False
        except Exception as exc:
            logger.error("Rotator: fast-pass intercept prediction failed: %s", exc)
            return False

        if t < self._INTERCEPT_MIN_LEAD_S or dist < self._INTERCEPT_MIN_TRAVEL_DEG:
            return False

        az_target = pred_az
        el_target = el_cmd  # current live elevation, not pred_el — see docstring
        self._send_p(az_target, el_target)
        self._catching_up = True
        self._catch_up_wrap_origin_az = None
        self._last_az = az_target
        self._catch_up_measure_start_time = time.monotonic()
        self._catch_up_measure_start_az = origin_az
        self._catch_up_measure_long_path = False
        logger.info(
            "Rotator: fast pass, sat az %.1f -> %.1f within %.0fs; intercepting at "
            "az=%.1f el=%.1f in %.0fs (rotor_origin=%.1f assumed=%.2fdeg/s)",
            azimuth_deg,
            probe[0],
            self._INTERCEPT_RATE_PROBE_S,
            az_target,
            el_target,
            t,
            origin_az,
            speed,
        )
        return True

    def _record_measured_slew_speed(self, rot_az_now: float) -> None:
        """Measure the real slew speed of the catch-up episode that just
        completed and, if it looks reliable, use it to update
        self._assumed_slew_deg_per_s for future catch-ups.

        The real slew speed varies by rotator model and by the weight/wind
        load of whatever antenna happens to be mounted, so a single
        hardcoded constant can't be right for every installation — see
        docs/hamlib.md "想定スルー速度の自動計測・永続化". Every completed
        catch-up is a free real-world measurement (distance actually
        traveled / time actually taken), so it's used to keep the assumed
        speed calibrated automatically, without the operator ever needing to
        measure it by hand.

        A margin (_SLEW_SPEED_SAFETY_MARGIN) is applied before the measured
        value is trusted: the assumed speed must stay a genuine lower bound
        on the rotator's true speed (see _lead_target()'s docstring for why
        overestimating it would break the whole catch-up scheme), and a
        single measurement can run a little fast — favorable poll timing, no
        wind load that particular pass, etc.

        Skips recording (leaves self._assumed_slew_deg_per_s untouched) when
        the catch-up traveled less than _CATCH_UP_THRESHOLD: at that point
        the rotor may have started only a hair from the target, and
        distance-over-time from such a short trip is too noisy to trust.

        Distance is computed via the shortest arc between origin_az and
        rot_az_now UNLESS this episode's origin and live satellite position
        straddled the 0/360 seam when catch-up started
        (self._catch_up_measure_long_path, the same condition _lead_target()
        calls boundary_forced) — in that case the rotor was forced the long
        way around (see _lead_target()'s docstring), so the shortest arc
        between the two endpoints would badly understate how far it actually
        traveled, exactly the same reasoning _lead_target() itself applies
        when sizing the lead-time distance.
        """
        start_time = self._catch_up_measure_start_time
        origin_az = self._catch_up_measure_start_az
        long_path = self._catch_up_measure_long_path
        self._catch_up_measure_start_time = None
        self._catch_up_measure_start_az = None
        self._catch_up_measure_long_path = False
        if start_time is None or origin_az is None:
            return

        elapsed_s = time.monotonic() - start_time
        if elapsed_s <= 0.0:
            return

        distance_deg = abs(rot_az_now - origin_az)
        if distance_deg > 180:
            distance_deg = 360.0 - distance_deg
        if long_path:
            distance_deg = 360.0 - distance_deg
        if distance_deg <= self._CATCH_UP_THRESHOLD:
            return

        measured_deg_per_s = distance_deg / elapsed_s
        new_assumed = measured_deg_per_s * self._SLEW_SPEED_SAFETY_MARGIN
        get_rotor_record_logger().info(
            "catch-up complete origin=%.1f end=%.1f distance=%.1f elapsed=%.2fs "
            "measured=%.3fdeg/s assumed(after %.0f%% margin)=%.3fdeg/s",
            origin_az,
            rot_az_now,
            distance_deg,
            elapsed_s,
            measured_deg_per_s,
            self._SLEW_SPEED_SAFETY_MARGIN * 100.0,
            new_assumed,
        )
        self._assumed_slew_deg_per_s = new_assumed
        if self._slew_speed_observer is not None:
            try:
                self._slew_speed_observer(new_assumed)
            except Exception as exc:
                logger.error("Rotator: slew-speed observer callback failed: %s", exc)

    def set_position(self, azimuth_deg: float, elevation_deg: float) -> bool:
        """Rotate to the specified azimuth and elevation.

        Four phases:
        1. First call after connect (_last_az is None): send P command and enter
           catch-up mode. If a predictor is registered (see set_predictor()),
           aim ahead along the target's real path instead of its current
           position — see _lead_target() — so an already-visible, fast-moving
           target doesn't leave the rotator chasing a stale position.
        2. Catch-up mode: poll the rotator position each cycle and compare it
           to the target we last commanded (_last_az) — not the live,
           continuously-moving satellite position — so the rotator always
           travels all the way to that target before switching to per-cycle
           tracking, rather than stopping early just because the live
           satellite position happened to sweep close to wherever the
           rotator currently is.
           - If this catch-up episode came from a 0-degree wrap
             (_catch_up_wrap_origin_az is set): the arrival check itself is
             gated until the rotor has moved at least
             _CATCH_UP_WRAP_DEPARTURE_MARGIN_DEG away from where the wrap
             began — see phase 4 for why.
           - Within _CATCH_UP_THRESHOLD degrees of that target (azimuth
             only): exit catch-up, start normal tracking, and measure the
             real slew speed this episode just demonstrated (see
             _record_measured_slew_speed()) to keep self._assumed_slew_deg_per_s
             calibrated to this rotator/antenna combination.
           - Otherwise: return and wait for the next cycle, however long
             that takes. There's no timeout: the aim point lies on the
             target's real future path (see _lead_target()), so as long as
             the rotator hasn't genuinely stopped moving it's guaranteed to
             get there eventually — no elapsed-time threshold could tell a
             legitimately slow catch-up apart from one that needs more
             time, and a wrong threshold only ever misfires by cutting a
             still-progressing catch-up short (confirmed twice in
             practice — see docs/hamlib.md).
        3. Normal tracking: send P command with current satellite AZ/EL each cycle.
        4. 0-degree wrap (large AZ jump): re-enter catch-up the same way as phase
           1 — aim ahead via _lead_target() rather than jumping to the live
           position, since a wrap tends to coincide with the highest
           azimuth-rate moments of a pass (e.g. a near-zenith TCA), where the
           live position goes stale almost immediately. A wrap's start and
           target are also always numerically adjacent across the 0/360 seam
           by construction, so the shortest-path arrival check in phase 2
           would read "close" the instant catch-up begins, before the rotor
           has genuinely moved — record the rotor's real position at this
           moment (_catch_up_wrap_origin_az) so phase 2 can gate on it.

        Whenever a below-horizon situation would otherwise leave the rotator
        holding in place (phases 1 and 4 below, plus a new below-horizon
        check in phase 3 for LOS), _start_aos_wait() is tried first: if a
        next-AOS predictor is registered (see set_next_aos_predictor()) and
        produces an azimuth, the rotator jumps there instead and
        self._awaiting_aos is set. While that flag is set, this method
        parks at that point (ignoring the live, still-below-horizon target)
        until elevation_deg is actually positive, then resumes normal
        catch-up/tracking from scratch — see the top of the try block below.
        """
        if not self.is_connected:
            return False
        try:
            # Hold _io_lock for the whole state-machine step so the catch-up
            # flags and _last_az cannot be mutated by a concurrent caller and
            # so the serial exchanges never interleave with another thread's.
            with self._io_lock:
                el_cmd = max(0.0, min(90.0, elevation_deg))

                if elevation_deg > 0.0:
                    self._los_time = None

                if self._awaiting_aos and not self._catching_up:
                    # Parked at a previously-computed next-AOS point (see
                    # _start_aos_wait()) and already arrived — stay put
                    # until the target's real elevation actually rises
                    # above the horizon, ignoring the live (still
                    # below-horizon) azimuth_deg this cycle would otherwise
                    # chase.
                    if elevation_deg <= 0.0:
                        if self._aos_lead_due():
                            # Parked and the AOS is within the pass margin:
                            # head for the AOS point now.
                            self._aos_lead_sent = True
                            origin_az = self.get_position().azimuth_deg
                            self._start_aos_wait(origin_az, force_aos=True)
                        return True
                    self._awaiting_aos = False
                    self._aos_lead_sent = False
                    self._last_az = None  # force a fresh initial jump below

                if self._last_az is None:
                    target = self._lead_target(azimuth_deg, el_cmd)
                    if target is None:
                        # Lead target is below the horizon — the rotator would
                        # have nothing to point at yet. Try parking at the
                        # next AOS instead; if that's unavailable too, stay
                        # put and retry next cycle with a fresh lead target.
                        origin_az = self._sane_origin_az(self.get_position().azimuth_deg)
                        if self._start_aos_wait(origin_az):
                            return True
                        logger.info(
                            "Rotator: lead target below horizon, holding before initial jump"
                        )
                        return True
                    origin_az = self._sane_origin_az(self.get_position().azimuth_deg)
                    az_target, el_target = target
                    self._send_p(az_target, el_target)
                    self._catching_up = True
                    self._catch_up_wrap_origin_az = None
                    self._last_az = az_target
                    self._catch_up_measure_start_time = time.monotonic()
                    self._catch_up_measure_start_az = origin_az
                    # Same boundary_forced condition _lead_target() used to
                    # pick the lead-time distance — recorded here so
                    # _record_measured_slew_speed() applies the matching
                    # long-path distance formula once this episode completes.
                    self._catch_up_measure_long_path = (origin_az > 270 and azimuth_deg < 90) or (
                        origin_az < 90 and azimuth_deg > 270
                    )
                    logger.info(
                        "Rotator: initial jump from origin=%.1f to az=%.1f el=%.1f",
                        origin_az,
                        az_target,
                        el_target,
                    )
                    return True

                if self._catching_up:
                    current = self.get_position()
                    rot_az = current.azimuth_deg

                    get_rotor_record_logger().info(
                        "catch-up poll rot_az=%.1f rot_el=%.1f target_az=%.1f wrap_origin_az=%s",
                        rot_az,
                        current.elevation_deg,
                        self._last_az if self._last_az is not None else float("nan"),
                        (
                            f"{self._catch_up_wrap_origin_az:.1f}"
                            if self._catch_up_wrap_origin_az is not None
                            else "None"
                        ),
                    )

                    if self._catch_up_wrap_origin_az is not None:
                        departed = abs(rot_az - self._catch_up_wrap_origin_az)
                        if departed > 180:
                            departed = 360.0 - departed
                        if departed < self._CATCH_UP_WRAP_DEPARTURE_MARGIN_DEG:
                            # Still too close to where the 0-degree wrap
                            # began — a wrap's start and target are always
                            # numerically adjacent across the 0/360 seam, so
                            # an arrival check right now would very likely
                            # read "close" as a false positive rather than
                            # genuine arrival. Wait for real departure before
                            # trusting any check below.
                            return True
                        # Departed far enough — stop gating for the rest of
                        # this catch-up episode.
                        self._catch_up_wrap_origin_az = None

                    # Compare against the target we're actually moving toward
                    # (the lead point we last commanded via _send_p — not the
                    # live per-cycle satellite position), so the rotator
                    # keeps moving all the way to that target instead of
                    # stopping early wherever the live target happens to
                    # sweep past it. self._last_az is always set by this
                    # point (see the _last_az is None branch above).
                    target_az = self._last_az
                    if target_az is None:
                        return True

                    az_diff = abs(rot_az - target_az)
                    if az_diff > 180:
                        az_diff = 360.0 - az_diff

                    if az_diff <= self._CATCH_UP_THRESHOLD:
                        self._catching_up = False
                        logger.info(
                            "Rotator: caught up at rot=%.1f target=%.1f sat=%.1f",
                            rot_az,
                            target_az,
                            azimuth_deg,
                        )
                        self._record_measured_slew_speed(rot_az)
                        if self._awaiting_aos:
                            # Arrived at a next-AOS parking point (see
                            # _start_aos_wait()), not a live target — stay
                            # here instead of falling through to normal
                            # tracking with a still-below-horizon azimuth.
                            # The top-of-function check above releases this
                            # once elevation_deg actually turns positive.
                            return True
                        # Fall through to normal tracking below
                    else:
                        return True  # Still waiting for rotator to reach target

                last = self._last_az
                crossed_zero = (last > 270 and azimuth_deg < 90) or (
                    last < 90 and azimuth_deg > 270
                )

                if crossed_zero:
                    # A 0-degree wrap tends to happen exactly during the
                    # highest-azimuth-rate moments of a pass (e.g. a
                    # near-zenith TCA), so the live position at this instant
                    # goes stale almost immediately. Aim ahead the same way
                    # the initial jump does — see _lead_target() — instead of
                    # a single static jump to the live position.
                    target = self._lead_target(azimuth_deg, el_cmd)
                    if target is None:
                        # Lead target below the horizon (pass ending soon) —
                        # try parking at the next AOS instead; if that's
                        # unavailable too, hold off and re-evaluate the wrap
                        # fresh next cycle.
                        wrap_origin_az = self.get_position().azimuth_deg
                        if self._start_aos_wait(wrap_origin_az):
                            return True
                        logger.info(
                            "Rotator: 0-degree wrap %.1f->%.1f, lead target below horizon, holding",
                            last,
                            azimuth_deg,
                        )
                        return True
                    wrap_origin_az = self.get_position().azimuth_deg
                    az_target, el_target = target
                    self._catching_up = True
                    self._catch_up_wrap_origin_az = wrap_origin_az
                    self._last_az = az_target
                    self._send_p(az_target, el_target)
                    self._catch_up_measure_start_time = time.monotonic()
                    self._catch_up_measure_start_az = wrap_origin_az
                    # Same boundary_forced condition _lead_target() used to
                    # pick the lead-time distance — recorded here so
                    # _record_measured_slew_speed() applies the matching
                    # long-path distance formula once this episode completes.
                    self._catch_up_measure_long_path = (
                        wrap_origin_az > 270 and azimuth_deg < 90
                    ) or (wrap_origin_az < 90 and azimuth_deg > 270)
                    logger.info(
                        "Rotator: 0-degree wrap %.1f->%.1f, rotor_origin=%.1f, "
                        "re-entering catch-up toward az=%.1f el=%.1f",
                        last,
                        azimuth_deg,
                        wrap_origin_az,
                        az_target,
                        el_target,
                    )
                    return True

                if elevation_deg <= 0.0:
                    # LOS (or continuing to track a target that's already
                    # below the horizon) — instead of parking at whatever
                    # azimuth the orbit currently predicts, try jumping
                    # ahead to the next pass's AOS point so the rotor is
                    # ready before the target rises again.
                    if self._los_time is None:
                        self._los_time = time.monotonic()
                    if time.monotonic() - self._los_time < self._pass_margin_s:
                        # Within the pass margin after LOS: keep following the
                        # satellite (elevation clamped to 0) in case the TLE is
                        # off, instead of leaving for the next AOS right away.
                        self._last_az = azimuth_deg
                        self._send_p(azimuth_deg, el_cmd)
                        return True
                    origin_az = self.get_position().azimuth_deg
                    if self._start_aos_wait(origin_az):
                        return True
                    # No next-AOS prediction available — fall back to the
                    # pre-existing behavior below (keep sending the live,
                    # below-horizon azimuth with elevation clamped to 0).

                if elevation_deg > 0.0 and self._try_fast_pass_intercept(azimuth_deg, el_cmd):
                    return True

                self._last_az = azimuth_deg
                self._send_p(azimuth_deg, el_cmd)
                return True
        except Exception as exc:
            logger.error("Rotator.set_position: %s", exc)
            return False

    def goto(self, azimuth_deg: float, elevation_deg: float) -> bool:
        """Send a single manual position command (operator, not tracking).

        Resets the catch-up state so the next set_position() call (resumed
        satellite tracking) starts a fresh initial-jump / catch-up cycle
        from wherever the manual move left the rotator.
        """
        if not self.is_connected:
            return False
        try:
            with self._io_lock:
                # Manual elevation is the elevation axis itself: a rotator that
                # can flip may be sent past 90 degrees (antenna tipped over).
                el_cmd = max(0.0, min(180.0 if self._flip_capable else 90.0, elevation_deg))
                # Manual moves never use the automatic flip pose.
                self._send_p(azimuth_deg, el_cmd, flip=False)
                self._last_az = None
                self._catching_up = False
                self._awaiting_aos = False
                self._aos_lead_sent = False
                self._los_time = None
                self._catch_up_wrap_origin_az = None
                self._catch_up_measure_start_time = None
                self._catch_up_measure_start_az = None
                self._catch_up_measure_long_path = False
                logger.info("Rotator: manual goto az=%.1f el=%.1f", azimuth_deg, el_cmd)
                return True
        except Exception as exc:
            logger.error("Rotator.goto: %s", exc)
            return False

    def get_position(self) -> RotatorState:
        """Return the current azimuth and elevation."""
        if not self.is_connected:
            return RotatorState()
        with self._io_lock:
            try:
                if self._net_mode and self._sock:
                    self._sock.sendall(b"p\n")
                    data = self._sock.recv(512).decode(errors="replace")
                    values: list[float] = []
                    for line in data.split("\n"):
                        line = line.strip()
                        if line and not line.startswith("RPRT"):
                            with contextlib.suppress(ValueError):
                                values.append(float(line))
                    if len(values) >= 2:
                        az_u, el_true, flipped = self._from_wire(values[0], values[1])
                        with self._lock:
                            self._rotor_state.azimuth_deg = az_u
                            self._rotor_state.elevation_deg = el_true
                            self._rotor_state.flipped = flipped
                        self._record_io_result(True, "get_position")
                    else:
                        # Empty reply (socket closed) or "RPRT <error>".
                        self._record_io_result(False, "get_position")
                elif self._rot is not None:
                    az, el = self._rot.get_position()
                    # A failed read (dead port, no reply) still returns
                    # garbage values without raising — only error_status
                    # tells them apart, so never publish a failed reading.
                    status = getattr(self._rot, "error_status", 0)
                    if status == 0:
                        az_u, el_true, flipped = self._from_wire(float(az), float(el))
                        with self._lock:
                            self._rotor_state.azimuth_deg = az_u
                            self._rotor_state.elevation_deg = el_true
                            self._rotor_state.flipped = flipped
                        self._record_io_result(True, "get_position")
                    else:
                        self._record_io_result(False, f"get_position (Hamlib error {status})")
            except Exception as exc:
                logger.error("Rotator.get_position: %s", exc)
                self._record_io_result(False, "get_position")

            with self._lock:
                return RotatorState(
                    azimuth_deg=self._rotor_state.azimuth_deg,
                    elevation_deg=self._rotor_state.elevation_deg,
                    is_moving=self._rotor_state.is_moving,
                    flipped=self._rotor_state.flipped,
                )

    def stop(self) -> bool:
        """Stop rotation."""
        if not self.is_connected:
            return False
        try:
            with self._io_lock:
                if self._net_mode and self._sock:
                    self._sock.sendall(b"S\n")
                elif self._rot is not None:
                    self._rot.stop()
                with self._lock:
                    self._rotor_state.is_moving = False
                return True
        except Exception as exc:
            logger.error("Rotator.stop: %s", exc)
            return False

    def park(self) -> bool:
        """Return to the home position.

        With a park position configured (see set_park()) this moves there with
        an ordinary position command, which works on every rotator — many
        backends (e.g. GS-232 / ST-2) do not implement Hamlib's own park and
        fail silently. Otherwise falls back to the rotator's own park
        (rotctld: K command).
        """
        if not self.is_connected:
            return False
        if self._park_target is not None:
            return self.goto(*self._park_target)
        try:
            with self._io_lock:
                if self._net_mode and self._sock:
                    self._sock.sendall(b"K\n")
                elif self._rot is not None:
                    self._rot.park()
                return True
        except Exception as exc:
            logger.error("Rotator.park: %s", exc)
            return False


# ---------------------------------------------------------------------------
# HamlibVersionChecker
# ---------------------------------------------------------------------------
# SdrRigAdapter — wraps an SdrDevice as a RigController slot
# ---------------------------------------------------------------------------


_SDR_RETUNE_DEADBAND_HZ: float = 0.0
"""Minimum Doppler drift (Hz) that justifies retuning the SDR hardware.

Historically set to 200 Hz (2026-08-06) on the hypothesis that every
hardware retune re-locks the tuner PLL and breaks phase continuity in the
sample stream badly enough to cut 1200 baud AX.25 frames. That effect was
never actually measured, and unlike a mechanical rig's CAT bus, an SDR's
tuner PLL has no meaningful limit on retune rate or wear from retuning --
so the deadband bought (unverified) demodulator robustness at the cost of
leaving the SDR permanently mistuned by up to this many Hz relative to the
true Doppler-corrected centre. Reverted to 0 (2026-09-15) after that
trade-off was judged not worth it for narrowband digital signals (BPSK1200,
FSK9600), where a constant few-hundred-Hz offset hurts more than an
occasional brief PLL relock. See set_retune_deadband() to reinstate a
deadband if retune glitches turn out to matter in practice.
"""

_SDR_HW_RETUNE_MARGIN_HZ: float = 50_000.0
"""Minimum drift (Hz) of the Doppler target from the SDR's hardware centre
before set_frequency() physically retunes it -- the floor of
SdrRigAdapter._hw_retune_margin_hz().

Only used once an SDRPipeline is attached (see attach_pipeline()) -- that
pipeline applies the *real* Doppler tracking digitally, every call,
regardless of the margin (see SDRPipeline.set_doppler_target()); the margin
only governs how rarely the underlying hardware PLL gets touched.

At 435 MHz the Doppler stays within +-15 kHz, so a 50 kHz margin meant the
hardware was retuned once per pass. At 5.84 GHz (+-135 kHz) it was retuned
several times per pass, and each retune re-locks the tuner PLL, breaking the
phase of the sample stream (and making the HackRF's LO spike jump back to the
signal). _hw_retune_margin_hz() therefore widens the margin with the sample
rate so that one pass needs no retune at all. Without an attached pipeline
(e.g. briefly during connect(), before attach_pipeline() runs) set_frequency()
falls back to the deadband-gated direct retune instead.
"""

# Share of the sample rate the tracked signal may sit away from the hardware
# centre (anti-alias filter roll-off starts beyond it).
_SDR_USABLE_RATE_FRACTION: float = 0.45


class SdrRigAdapter(RigController):
    """
    Adapter that presents an SDR device as a Rig 1 / Rig 2 controller.

    The SDR does not transmit, so set_mode / set_ctcss_tone / set_dcs_code are
    no-ops.  set_frequency / set_vfo_frequencies update the SDR center frequency
    so the Doppler-correction loop drives the SDR tuning.

    is_sdr = True lets the UI distinguish SDR slots from Hamlib rigs.
    """

    is_sdr: bool = True

    def __init__(self) -> None:
        super().__init__()
        # Lazily imported to avoid loading SoapySDR at startup
        self._sdr_device: SdrDevice | SdrFileDevice | None = None
        self._pipeline: SDRPipeline | None = None
        self._device_info: SdrDeviceInfo | None = None
        # Audio params applied after open()
        self._sample_rate_hz: float = 2_400_000
        self._ppm: float = 0.0
        self._gain_auto: bool = True
        self._gain_db: float = 40.0
        self._bias_tee: bool = False
        # Hardware LO offset (Hz) -- see set_audio_params().
        self._lo_offset_hz: float = 0.0
        self._lo_offset_warned: bool = False
        # Retune deadband state -- see _SDR_RETUNE_DEADBAND_HZ.
        self._retune_deadband_hz: float = _SDR_RETUNE_DEADBAND_HZ
        self._last_tuned_hz: float | None = None
        # True while replaying a recorded IQ file instead of live hardware
        # -- see is_replay's docstring and connect_from_file().
        self._is_replay: bool = False

    def set_retune_deadband(self, deadband_hz: float) -> None:
        """Override the retune deadband (0 restores per-cycle retuning)."""
        self._retune_deadband_hz = max(0.0, deadband_hz)
        self._last_tuned_hz = None

    def invalidate_retune_cache(self) -> None:
        """Force the next set_frequency() to write, bypassing the deadband.

        Must be called whenever the target frequency moves for a reason
        other than Doppler drift -- Passband Tune arrows (whose smallest
        step, 100 Hz, is below the deadband and would otherwise be
        swallowed), a manually typed frequency, a transponder change, or
        releasing SDR Lock.  Without this the user's deliberate retune
        would silently do nothing.
        """
        self._last_tuned_hz = None

    def set_device_info(self, info: SdrDeviceInfo) -> None:
        """Attach an SdrDeviceInfo before calling connect()."""
        self._device_info = info

    def set_audio_params(
        self,
        sample_rate_hz: float = 2_400_000,
        ppm: float = 0.0,
        gain_auto: bool = True,
        gain_db: float = 40.0,
        bias_tee: bool = False,
        lo_offset_hz: float = 0.0,
    ) -> None:
        """Store sample rate, PPM correction, gain, Bias-T and LO offset applied on connect().

        *lo_offset_hz* parks the hardware LO that far above the tracked signal
        (the digital Doppler correction removes the offset again), so the
        receiver's own LO-leakage / DC spike, which sits at the LO, lands that
        far from the signal instead of on top of it. 0 disables it.
        """
        self._sample_rate_hz = sample_rate_hz
        self._ppm = ppm
        self._gain_auto = gain_auto
        self._gain_db = gain_db
        self._bias_tee = bias_tee
        self._lo_offset_hz = float(lo_offset_hz)
        self._lo_offset_warned = False

    def _hw_retune_margin_hz(self) -> float:
        """How far the Doppler target may drift before the hardware is retuned.

        Half of the room left in the stream once the LO offset is taken out
        (usable half-span 0.45 x sample rate, minus |offset|), never below
        _SDR_HW_RETUNE_MARGIN_HZ. 4 MHz with a 700 kHz offset gives 550 kHz; 2 MHz
        gives 450 kHz -- both far more than a LEO pass's +-135 kHz at 5.84 GHz.
        """
        room = _SDR_USABLE_RATE_FRACTION * self._sample_rate_hz - abs(
            self._effective_lo_offset_hz()
        )
        return max(_SDR_HW_RETUNE_MARGIN_HZ, 0.5 * room)

    def _effective_lo_offset_hz(self) -> float:
        """The LO offset to apply: 0 unless the tracked signal still fits in the stream.

        The signal ends up at -offset in the raw stream, so the offset must stay
        well inside +-sample_rate/2 (the anti-alias filter rolls off near the edge).
        """
        off = self._lo_offset_hz
        if off == 0.0:
            return 0.0
        limit = _SDR_USABLE_RATE_FRACTION * self._sample_rate_hz
        if abs(off) > limit:
            if not self._lo_offset_warned:
                self._lo_offset_warned = True
                logger.warning(
                    "SDR LO offset %.0f Hz ignored: it must be within %.0f Hz "
                    "(0.45 x the %.0f Hz sample rate)",
                    off,
                    limit,
                    self._sample_rate_hz,
                )
            return 0.0
        return off

    def attach_pipeline(self, pipeline: SDRPipeline) -> None:
        """Attach a running SDRPipeline (set after connect succeeds).

        Also hands it the LO offset for SDR Control's free tuning (not for a
        recording replay, which has no hardware LO).
        """
        self._pipeline = pipeline
        pipeline.set_lo_offset(0.0 if self._is_replay else self._effective_lo_offset_hz())

    @property
    def is_replay(self) -> bool:
        """True while this slot is replaying a recorded IQ file instead of live hardware.

        MainWindow._sdr_doppler_cycle() must skip a replaying slot
        entirely: that worker writes the *current, real-time* TLE-based
        Doppler target every 50ms, which would immediately overwrite the
        file device's fixed 0 Hz center_freq reference and the manual
        Offset the user is dialing in via SdrControlWidget's playback
        panel with a value that has nothing to do with the recording.
        """
        return self._is_replay

    def connect_from_file(self, wav_path: Path, start_paused: bool = False) -> bool:
        """Open a recorded .iq.wav file for playback instead of live hardware.

        Disconnects any existing connection first (live hardware or a
        previous recording). Mirrors only the device-opening half of
        connect() -- pipeline creation, attach_pipeline(), and notifying
        SDR Control / Telemetry / FT4 / Q65 of the new pipeline are
        MainWindow's job (_on_rig_slot_connected()), exactly like a live
        connect, so that code is not duplicated here. See is_replay's
        docstring for the one behavioral difference that matters
        afterward. With *start_paused* the file waits for the first play
        request instead of playing as soon as the pipeline starts.
        """
        self.disconnect()
        try:
            from sdr.file_device import SdrFileDevice

            self._sdr_device = SdrFileDevice(wav_path, start_paused=start_paused)
            self._is_replay = True
            self._last_tuned_hz = None
            with self._lock:
                self._state = RigState.CONNECTED
            logger.info("SDR replay opened: %s", wav_path)
            return True
        except Exception:
            logger.exception("SdrRigAdapter.connect_from_file failed: %s", wav_path)
            with self._lock:
                self._state = RigState.ERROR
            return False

    def seek_file(self, position_s: float) -> None:
        """Jump the replay position. No-op unless currently replaying."""
        seek = getattr(self._sdr_device, "seek", None)
        if seek is not None:
            seek(position_s)

    @property
    def file_playback_position_s(self) -> float:
        """Current replay position in seconds. 0.0 unless currently replaying."""
        return float(getattr(self._sdr_device, "position_s", 0.0))

    @property
    def file_playback_duration_s(self) -> float:
        """Total length of the file being replayed in seconds. 0.0 unless replaying."""
        return float(getattr(self._sdr_device, "duration_s", 0.0))

    @property
    def file_playback_at_end(self) -> bool:
        """True once replay has reached the end of the file."""
        return bool(getattr(self._sdr_device, "at_end", False))

    def connect(self) -> bool:
        """Open the SoapySDR device. Returns True on success."""
        if self._device_info is None:
            logger.warning("SdrRigAdapter: no device_info set")
            return False
        try:
            from sdr.device import SdrDevice

            dev = SdrDevice(self._device_info)
            logger.info(
                "SdrRigAdapter.connect: sample_rate=%.0f ppm=%g gain_auto=%s "
                "gain_db=%g bias_tee=%s",
                self._sample_rate_hz,
                self._ppm,
                self._gain_auto,
                self._gain_db,
                self._bias_tee,
            )
            if dev.open():
                # Apply stored audio settings immediately after open
                dev.set_sample_rate(self._sample_rate_hz)
                dev.set_ppm(self._ppm)
                if self._gain_auto:
                    dev.set_gain_auto()
                else:
                    dev.set_gain_db(self._gain_db)
                dev.set_bias_tee(self._bias_tee)
                self._sdr_device = dev
                # Fresh device: nothing has been tuned yet, so the first
                # Doppler write must not be swallowed by the deadband.
                self._last_tuned_hz = None
                with self._lock:
                    self._state = RigState.CONNECTED
                logger.info("SDR connected: %s", self._device_info.display_name)
                return True
        except Exception:
            logger.exception("SdrRigAdapter.connect failed")
        with self._lock:
            self._state = RigState.ERROR
        return False

    def disconnect(self) -> None:
        """Stop the pipeline and close the device."""
        if self._pipeline is not None:
            try:
                self._pipeline.stop()
                self._pipeline.wait(3000)
            except Exception:
                pass
            self._pipeline = None
        if self._sdr_device is not None:
            with contextlib.suppress(Exception):
                self._sdr_device.close()
            self._sdr_device = None
        self._last_tuned_hz = None
        self._is_replay = False
        with self._lock:
            self._state = RigState.DISCONNECTED

    def set_frequency(self, freq_hz: float, vfo: str = "VFOA") -> bool:
        """Track *freq_hz* (the live Doppler-corrected downlink).

        With a pipeline attached (the normal case once connect() has run),
        this hands *freq_hz* to the SDRPipeline's digital Doppler correction
        (SDRPipeline.set_doppler_target()) on every single call — cheap, no
        hardware I/O, so tracking is exact regardless of call rate. The SDR's
        actual hardware center frequency is only touched when *freq_hz* has
        drifted more than _hw_retune_margin_hz() from the last real retune
        (never within one pass at the default sample rates), matching how real SatNOGS
        ground stations park the hardware for the whole pass and do all
        tracking digitally (see SDRPipeline's docstring).

        Without a pipeline attached yet (briefly, early in connect()), falls
        back to the previous direct-retune-with-deadband behavior: writes
        are suppressed while the requested frequency stays within
        _SDR_RETUNE_DEADBAND_HZ of the last one actually written.
        Deliberate retunes must call invalidate_retune_cache() first either
        way — it simply forces the next call to treat the hardware as
        needing a fresh retune, which both paths honor.

        A failed hardware retune in the pipeline-attached branch still
        updates _last_tuned_hz (unlike the no-pipeline branch below, where
        a failure deliberately stays uncached so a transient failure near
        connect() can be retried with the very next call). At this
        worker's fixed 50ms cadence, a target outside the tuner's range
        (e.g. an S-band downlink on an RTL-SDR) would otherwise fail and
        retry the *same doomed frequency* 20 times a second forever --
        confirmed live (2026-09-16): a continuous setFrequency-failed flood
        from SoapySDR's R820X driver. Caching the failed value here means
        it's only retried once the target has actually moved by the margin
        (e.g. real Doppler drift), not every single cycle.
        """
        if self._sdr_device is None:
            return False

        if self._pipeline is not None:
            if self._last_tuned_hz is None or (
                abs(freq_hz - self._last_tuned_hz) >= self._hw_retune_margin_hz()
            ):
                self._last_tuned_hz = freq_hz
                # The pipeline's digital correction (target - hardware centre)
                # takes the LO offset out again, so the signal still lands at 0 Hz.
                if not self._sdr_device.set_center_freq(freq_hz + self._effective_lo_offset_hz()):
                    return False
            self._pipeline.set_doppler_target(freq_hz)
            return True

        if (
            self._last_tuned_hz is not None
            and abs(freq_hz - self._last_tuned_hz) < self._retune_deadband_hz
        ):
            return True
        if not self._sdr_device.set_center_freq(freq_hz):
            return False
        self._last_tuned_hz = freq_hz
        return True

    def get_frequency(self, vfo: str = "VFOA") -> float:
        """The frequency currently being tracked.

        With a pipeline attached this is the live Doppler-tracking target
        (SDRPipeline.effective_center_freq) — what SDR Lock's read-back and
        the waterfall marker actually care about — not the rarely-changing
        hardware register value.
        """
        if self._pipeline is not None:
            return self._pipeline.effective_center_freq
        if self._sdr_device is not None:
            return self._sdr_device.center_freq
        return -1.0

    def set_vfo_frequencies(
        self,
        vfoa_hz: float | None,
        vfob_hz: float | None,
    ) -> bool:
        """For SDR, only the downlink (vfoa_hz) matters."""
        if vfoa_hz is not None:
            return self.set_frequency(vfoa_hz)
        return True

    def set_mode(self, mode: str, passband_hz: int = 0, vfo: str = "VFOA") -> bool:
        """SDR mode is controlled via SDR Control tab, not Hamlib."""
        return True

    def get_mode(self, vfo: str = "VFOA") -> str:
        return self._freq_state.mode

    def set_ctcss_tone(self, tone_hz: float) -> bool:
        return True  # SDR RX only — no CTCSS

    def set_dcs_code(self, code: int) -> bool:
        return True

    def set_vfo(self, vfo: str) -> bool:
        return True

    def get_rig_info(self) -> RigInfo | None:
        """Return a minimal RigInfo for the SDR device (RX-only)."""
        if self._device_info is None:
            return None
        return RigInfo(
            model_id=0,
            model_name=self._device_info.display_name,
            port="SoapySDR",
            baud_rate=0,
            state=self._state,
        )

    @property
    def sdr_device(self) -> SdrDevice | SdrFileDevice | None:
        return self._sdr_device


# ---------------------------------------------------------------------------


class HamlibVersionChecker:
    """
    Fetches the installed Hamlib version and compares it against the latest
    GitHub release, returning a warning when an upgrade is available.
    """

    _GITHUB_API = "https://api.github.com/repos/Hamlib/Hamlib/releases/latest"

    def get_installed_version(self) -> str:
        """Return the installed Hamlib version string, or "not installed" when absent."""
        if HAMLIB_AVAILABLE:
            try:
                import Hamlib as _H

                return str(_H.cvar.hamlib_version)
            except Exception:
                return "unknown"
        return "not installed"

    async def check_version(self, timeout: float = 10.0) -> VersionInfo:
        """
        Check the latest version via the GitHub API and return a VersionInfo.

        When the network is unavailable, returns the installed version only
        with is_outdated=False (no warning).
        """
        installed = self.get_installed_version()
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(
                    self._GITHUB_API,
                    headers={"Accept": "application/vnd.github+json"},
                )
                resp.raise_for_status()
                data = resp.json()
                latest = str(data.get("tag_name", "")).lstrip("v")
                release_url = str(data.get("html_url", ""))
        except Exception as exc:
            logger.warning("HamlibVersionChecker: could not fetch latest version — %s", exc)
            return VersionInfo(installed=installed, latest=installed, is_outdated=False)

        is_outdated = installed not in ("not installed", "unknown") and self._version_lt(
            installed, latest
        )
        return VersionInfo(
            installed=installed,
            latest=latest,
            is_outdated=is_outdated,
            release_url=release_url,
        )

    @staticmethod
    def _version_lt(a: str, b: str) -> bool:
        """Return True when version string a is less than b (semantic versioning assumed)."""

        def _parts(v: str) -> tuple[int, ...]:
            parts = []
            for seg in v.split(".")[:3]:
                try:
                    parts.append(int(seg))
                except ValueError:
                    parts.append(0)
            while len(parts) < 3:
                parts.append(0)
            return tuple(parts)

        return _parts(a) < _parts(b)


# ---------------------------------------------------------------------------
# Internal mock classes (for environments without Hamlib)
# ---------------------------------------------------------------------------


class _MockRig:
    """Stub for environments where python-hamlib is unavailable. Used in tests and CI."""

    def __init__(self, model_id: int) -> None:
        self._model_id = model_id
        self._freq: float = 145_800_000.0
        self._mode: int = 32  # RIG_MODE_FM
        self._passband: int = 15000

    class caps:  # noqa: N801
        model_name = "Mock Rig"

    def set_freq(self, vfo: int, freq: float) -> None:
        self._freq = freq

    def get_freq(self, vfo: int) -> float:
        return self._freq

    def set_mode(self, vfo: int, mode: int, passband: int) -> None:
        self._mode = mode
        self._passband = passband

    def get_mode(self, vfo: int) -> tuple[int, int]:
        return self._mode, self._passband

    def set_split_vfo(self, vfo: int, split: int, tx_vfo: int) -> None:
        pass

    def set_split_freq(self, vfo: int, freq: float) -> None:
        pass

    def set_func(self, vfo: int, func: int, status: int) -> None:
        pass

    def set_level(self, vfo: int, level: int, value: int) -> None:
        pass

    def set_vfo(self, vfo: int) -> None:
        pass

    def close(self) -> None:
        pass


class _MockRotator:
    """Rotator stub for environments where python-hamlib is unavailable."""

    def __init__(self) -> None:
        self._az: float = 0.0
        self._el: float = 0.0

    def set_position(self, az: float, el: float) -> None:
        self._az = az
        self._el = el

    def get_position(self) -> tuple[float, float]:
        return self._az, self._el

    def stop(self) -> None:
        pass

    def park(self) -> None:
        pass

    def close(self) -> None:
        pass
