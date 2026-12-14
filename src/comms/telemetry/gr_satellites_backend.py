"""gr-satellites subprocess backend for the Telemetry tab.

Launches gr_satellites as a subprocess, forwards IQ samples from the SDR
pipeline via UDP, and parses decoded telemetry text from stdout.

Environment note:
  A *system* gr-satellites install (e.g. apt) requires NumPy 1.x, while the
  FBSAT59 venv has NumPy 2.x, so a PYTHONPATH pointing at the system
  site-packages is added when launching that variant. The *bundled*
  conda-pack environment (see gr_satellites_install.py) is fully
  self-contained and needs no such workaround — see start() below.
"""

from __future__ import annotations

import contextlib
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal

from comms.aprs.direwolf import _kiss_decode_frames
from comms.meteor.fft_waterfall import find_free_port
from comms.telemetry.gr_satellites_install import (
    bundled_satyaml_dir,
    find_gr_satellites_executable,
    resolve_gr_satellites_command,
)
from comms.telemetry.usp import UspSdrDemod, gr_block

# Path that makes a *system* (apt) gr_satellites find system gnuradio + NumPy 1.x
_GR_PYTHONPATH = "/usr/lib/python3/dist-packages"
_SYSTEM_SATYAML_DIR = Path(_GR_PYTHONPATH) / "satellites" / "satyaml"

# NORAD ids at or above this are SATNOGS provisional placeholders (see
# docs/tle.md); gr-satellites' catalog keeps some satellites under them long
# after the satellite received its real catalog number.
PROVISIONAL_NORAD_MIN = 90000
PROVISIONAL_NORAD_MAX = 99999  # real catalogue numbers continue at 100000

# satyaml files this app ships for satellites gr-satellites' own catalog lacks (or has wrong).
# In a PyInstaller bundle the directory is collected to data/ under _MEIPASS.
_EXTRA_SATYAML_DIR = (
    Path(sys._MEIPASS) / "data" / "gr_satellites_extra"  # type: ignore[attr-defined]
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[2] / "data" / "gr_satellites_extra"
)

# satyaml files that replace gr-satellites' own entry for the same NORAD id (the extra directory
# above never overrides the catalog). Used to drop demodulators a satellite does not use, since
# gr_satellites runs one per listed transmitter.
_OVERRIDE_SATYAML_DIR = (
    Path(sys._MEIPASS) / "data" / "gr_satellites_override"  # type: ignore[attr-defined]
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[2] / "data" / "gr_satellites_override"
)

# UDP port used to send IQ from the SDR pipeline to gr_satellites
_UDP_PORT = 7356
# Payload of one UDP datagram carrying IQ. macOS refuses loopback datagrams larger than
# net.inet.udp.maxdgram (9216 bytes by default) with EMSGSIZE; the send error is swallowed,
# so 32 KiB datagrams meant gr_satellites never received a single sample on macOS. A whole
# number of complex64 samples (8 bytes each), and well below every platform's limit.
_UDP_CHUNK_BYTES = 8192

# A frame of the built-in USP decoder waits this long for gr_satellites to report the same one,
# and counts as the same if gr_satellites reported it within the second span.
_USP_HOLD_MS = 2000
_USP_SAME_FRAME_S = 10.0

# How long to wait for gr_satellites' --kiss_server to accept a connection
# after Popen returns (the subprocess needs a moment to bind it).
_KISS_CONNECT_RETRY_INTERVAL_S = 0.2
_KISS_CONNECT_RETRIES = 15  # ~3s total
# gr_satellites prints one decoded frame as a burst of lines; once no line has come for
# this long the frame's block is complete (see GrSatellitesBackend._read_stdout()).
_STDOUT_BLOCK_IDLE_S = 0.3

# How long recv() waits before the reader looks at its stop flag again. A quiet
# link is normal (frames are sparse), so a timeout is not an error.
_KISS_RECV_TIMEOUT_S = 0.5

# Cache of "does this argv_prefix's gr_satellites support --kiss_server?",
# keyed by the resolved command (bundled python+script, or system
# executable) so the ~0.3s --help probe runs at most once per process.
_kiss_server_supported_cache: dict[tuple[str, ...], bool] = {}


def _supports_kiss_server(argv_prefix: list[str], env: dict[str, str]) -> bool:
    """Probe whether this gr_satellites build understands --kiss_server.

    --kiss_server exists since gr-satellites 3.x and --kiss_server_address
    since 4.x+; a system (e.g. apt) install could still be older. --help
    itself exits 1 and prints usage to stderr on this argparse setup, so
    only the presence of the flag text is checked, not the exit code.
    """
    key = tuple(argv_prefix)
    cached = _kiss_server_supported_cache.get(key)
    if cached is not None:
        return cached
    supported = False
    try:
        result = subprocess.run(  # noqa: S603
            [*argv_prefix, "--help"],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )
        supported = "--kiss_server" in (result.stdout + result.stderr)
    except (OSError, subprocess.TimeoutExpired):
        supported = False
    _kiss_server_supported_cache[key] = supported
    return supported


# Same idea for --udp_raw (see _supports_udp_raw()).
_udp_raw_supported_cache: dict[tuple[str, ...], bool] = {}


def _supports_udp_raw(argv_prefix: list[str], env: dict[str, str]) -> bool:
    """Probe whether this gr_satellites build has --udp_raw.

    Without it, ``--udp`` expects *16-bit integer* samples; the SDR pipeline
    sends complex64, which gr_satellites then misreads as noise, so nothing is
    ever decoded. With it, ``--udp`` takes raw float32/complex64 (``--iq``).
    Probed once per resolved command, like --kiss_server.
    """
    key = tuple(argv_prefix)
    cached = _udp_raw_supported_cache.get(key)
    if cached is not None:
        return cached
    supported = False
    try:
        result = subprocess.run(  # noqa: S603
            [*argv_prefix, "--help"],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )
        supported = "--udp_raw" in (result.stdout + result.stderr)
    except (OSError, subprocess.TimeoutExpired):
        supported = False
    _udp_raw_supported_cache[key] = supported
    return supported


def detect_gr_satellites() -> bool:
    """Return True if gr_satellites (bundled or system) is available."""
    return find_gr_satellites_executable() is not None


def _satyaml_dir() -> Path | None:
    """Return the satyaml definitions directory for whichever install is active."""
    bundled = bundled_satyaml_dir()
    if bundled is not None:
        return bundled
    return _SYSTEM_SATYAML_DIR if _SYSTEM_SATYAML_DIR.exists() else None


def _load_satyaml(directory: Path) -> list[tuple[Path, dict[str, object]]]:
    """Parse every satyaml in *directory* that has an integer ``norad``."""
    import yaml

    found: list[tuple[Path, dict[str, object]]] = []
    if not directory.is_dir():
        return found
    for yml in directory.glob("*.yml"):
        try:
            with open(yml) as fh:
                data = yaml.safe_load(fh)
        except Exception:
            continue
        if isinstance(data, dict) and isinstance(data.get("norad"), int):
            found.append((yml, data))
    return found


def _catalog_entries() -> list[tuple[Path, dict[str, object]]]:
    """Return (file, parsed satyaml) for the active catalog plus this app's own files.

    An extra file is skipped when the catalog already has an entry for the same NORAD id,
    so a satellite gr-satellites adds later is served by its own, maintained definition.
    An override file does the opposite: it replaces the catalog's entry for its NORAD id
    (and is ignored when the catalog has no such entry).
    Empty when no gr-satellites install (or PyYAML) is available.
    """
    satyaml_dir = _satyaml_dir()
    if satyaml_dir is None:
        return []
    try:
        import yaml  # noqa: F401
    except ImportError:
        return []
    overrides = {int(str(d["norad"])): (y, d) for y, d in _load_satyaml(_OVERRIDE_SATYAML_DIR)}
    entries: list[tuple[Path, dict[str, object]]] = []
    seen: set[int] = set()
    for yml, data in _load_satyaml(satyaml_dir):
        norad = int(str(data["norad"]))
        entries.append(overrides.get(norad, (yml, data)))
        seen.add(norad)
    for yml, data in _load_satyaml(_EXTRA_SATYAML_DIR):
        if int(str(data["norad"])) not in seen:
            entries.append((yml, data))
    return entries


def extra_satyaml_path(norad: int) -> Path | None:
    """Return this app's own satyaml (override or extra) for *norad*, else None.

    gr_satellites accepts a satyaml path wherever it takes a NORAD id.
    """
    for yml, data in _catalog_entries():
        if data.get("norad") == norad and yml.parent in (
            _EXTRA_SATYAML_DIR,
            _OVERRIDE_SATYAML_DIR,
        ):
            return yml
    return None


# Downlinks the built-in coherent USP decoder (comms.telemetry.usp) runs next to gr_satellites.
_USP_BAUDS = (4800, 9600)


def usp_bauds(norad: int) -> list[int]:
    """The USP FSK baud rates of *norad* that the built-in decoder handles."""
    bauds: set[int] = set()
    for _, data in _catalog_entries():
        transmitters = data.get("transmitters")
        if data.get("norad") != norad or not isinstance(transmitters, dict):
            continue
        for tx in transmitters.values():
            if (
                isinstance(tx, dict)
                and tx.get("framing") == "USP"
                and tx.get("modulation") in ("FSK", "GMSK")
                and tx.get("baudrate") in _USP_BAUDS
            ):
                bauds.add(int(tx["baudrate"]))
    return sorted(bauds)


def list_gr_satellites_norads() -> set[int]:
    """Return the set of NORAD IDs supported by the installed gr-satellites."""
    return {int(str(data["norad"])) for _, data in _catalog_entries()}


def _normalize_sat_name(name: str) -> str:
    """Lower-case *name* and drop everything but letters and digits."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def map_provisional_to_tracked(
    catalog: list[tuple[int, str]],
    tracked: list[tuple[int, str]],
) -> dict[int, int]:
    """Map gr-satellites provisional NORAD ids to this app's real ones by name.

    gr-satellites' catalog (satyaml) can still list a satellite under its
    SATNOGS provisional id (>= 90000) after this app's DB has migrated it to
    the real NORAD id, so the two never compare equal. Only catalog entries
    whose id is provisional are matched, on the normalized satellite name: a
    real-id entry that merely shares a name with an unrelated satellite (e.g.
    two different "IRIS" spacecraft) must never be rewired. A catalog entry is
    skipped when zero or several tracked satellites share its name.

    Returns ``{catalog_norad: tracked_norad}``; the caller launches
    gr_satellites with the key and talks to the rest of the app with the value.
    """
    by_name: dict[str, list[int]] = {}
    for norad, name in tracked:
        by_name.setdefault(_normalize_sat_name(name), []).append(norad)
    mapping: dict[int, int] = {}
    for catalog_norad, name in catalog:
        if not PROVISIONAL_NORAD_MIN <= catalog_norad <= PROVISIONAL_NORAD_MAX:
            continue
        candidates = [n for n in by_name.get(_normalize_sat_name(name), []) if n != catalog_norad]
        if len(candidates) == 1:
            mapping[catalog_norad] = candidates[0]
    return mapping


def list_gr_satellites_with_names() -> list[tuple[int, str]]:
    """Return sorted list of (norad, name) for all gr-satellites supported satellites."""
    result = [
        (int(str(data["norad"])), str(data.get("name", str(data["norad"]))))
        for _, data in _catalog_entries()
    ]
    result.sort(key=lambda t: t[1].upper())
    return result


def get_satellite_info(norad: int) -> dict[str, object] | None:
    """Return {'name': str, 'transmitters': list, 'frequencies': list[int]} from the YAML.

    'frequencies' is a sorted list of unique downlink frequencies (Hz) found in the YAML.
    Returns None if the satellite is not found.
    """
    for _, data in _catalog_entries():
        if data.get("norad") != norad:
            continue
        txs = data.get("transmitters", {})
        if not isinstance(txs, dict):
            txs = {}
        freqs: list[int] = sorted(
            {
                int(v["frequency"])
                for v in txs.values()
                if isinstance(v, dict) and v.get("frequency")
            }
        )
        baudrates = [
            v["baudrate"] for v in txs.values() if isinstance(v, dict) and v.get("baudrate")
        ]
        return {
            "name": str(data.get("name", "")),
            "transmitters": list(txs.keys()),
            "frequencies": freqs,
            "baudrates": baudrates,
        }
    return None


# gr_satellites prints a frame either as "-> Packet from ..." (a telemetry format it knows)
# or, for a framing whose payload it cannot parse, as a hex dump between two star lines:
#   ***** VERBOSE PDU DEBUG PRINT ******   ...   ************************************
_PDU_DUMP_HEADER = "***** VERBOSE PDU DEBUG PRINT"


def starts_frame_block(line: str) -> bool:
    """True if *line* is the first line of a decoded frame's text."""
    return line.startswith("-> Packet from") or line.startswith(_PDU_DUMP_HEADER)


def ends_frame_block(line: str) -> bool:
    """True if *line* is the closing star line of a PDU dump."""
    return len(line) >= 20 and not line.strip("*")


def is_frame_block(block: list[str]) -> bool:
    """True if *block* holds a decoded frame (rather than a warning or progress message)."""
    return any(starts_frame_block(line) for line in block)


class FrameBlockCollector:
    """Cut gr_satellites' stdout into one text block per decoded frame.

    Feed every line with the time it arrived; a finished block comes back as
    ``(text, time its first line arrived)``. Lines outside a frame (warnings, progress
    messages) are dropped.
    """

    def __init__(self) -> None:
        self._lines: list[str] = []
        self._started_at: float | None = None

    def _take(self) -> tuple[str, float] | None:
        if not self._lines or self._started_at is None:
            self._lines = []
            self._started_at = None
            return None
        block = ("\n".join(self._lines), self._started_at)
        self._lines = []
        self._started_at = None
        return block

    def feed(self, raw_line: str, now: float) -> tuple[str, float] | None:
        """Add one line; return the block it completed, if any."""
        line = raw_line.rstrip()
        done: tuple[str, float] | None = None
        if starts_frame_block(line):
            done = self._take()
            self._started_at = now
        if self._started_at is None:
            return done
        if not line:
            return done or self._take()
        self._lines.append(line)
        if ends_frame_block(line):
            return done or self._take()
        return done

    def finish(self) -> tuple[str, float] | None:
        """Return the block still open at the end of the output."""
        return self._take()


def build_gr_env(is_bundled: bool) -> dict[str, str]:
    """Environment for a gr_satellites subprocess."""
    env = os.environ.copy()
    if not is_bundled:
        # System (e.g. apt) install: needs the NumPy 1.x PYTHONPATH hack.
        # The bundled conda-pack environment is self-contained and needs
        # no such workaround.
        env["PYTHONPATH"] = _GR_PYTHONPATH + os.pathsep + env.get("PYTHONPATH", "")
    # gr_satellites is a Python program whose stdout is a pipe here, so Python block-buffers
    # it: a decoded frame's text only appears once ~8 KiB have accumulated (or at exit),
    # i.e. with sparse frames the table would not show them.
    env["PYTHONUNBUFFERED"] = "1"
    return env


def satellite_argument(norad: int) -> str:
    """What to pass gr_satellites for *norad*: this app's own satyaml path, else the NORAD id."""
    extra_yml = extra_satyaml_path(norad)
    return str(extra_yml) if extra_yml is not None else str(norad)


class _UdpIqForwarder:
    """Sends IQ chunks from the SDR pipeline to gr_satellites via UDP."""

    def __init__(self, port: int = _UDP_PORT) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._port = port
        self._active = False

    def start(self) -> None:
        self._active = True

    def stop(self) -> None:
        self._active = False

    def push_samples(self, samples: np.ndarray) -> None:
        if not self._active:
            return
        data = samples.view(np.float32).tobytes()
        for i in range(0, len(data), _UDP_CHUNK_BYTES):
            with contextlib.suppress(OSError):
                self._sock.sendto(data[i : i + _UDP_CHUNK_BYTES], ("127.0.0.1", self._port))

    def close(self) -> None:
        self._active = False
        with contextlib.suppress(OSError):
            self._sock.close()


class _KissFrameReader(threading.Thread):
    """Reads gr_satellites' ``--kiss_server`` TCP stream and emits raw frames.

    A plain ``threading.Thread`` (not QThread) to match this backend's
    existing ``_read_stdout`` reader. Connects with retries since the
    subprocess needs a moment to bind the KISS server after Popen returns;
    any frames gr_satellites decodes before this thread manages to connect
    are lost (the KISS server buffers nothing for late clients) — accepted,
    same "Start-only" scope as the AFSK/Direwolf path (Phase 1).

    Reuses ``comms.aprs.direwolf._kiss_decode_frames()`` for deframing: it
    already extracts only data frames (KISS command nibble 0) and unescapes
    them, which is exactly gr_satellites' payload here too.
    """

    def __init__(
        self,
        port: int,
        on_frame: Callable[[bytes], None],
        address: str = "127.0.0.1",
    ) -> None:
        super().__init__(daemon=True, name="gr-sat-kiss-reader")
        self._port = port
        self._address = address
        self._on_frame = on_frame
        self._sock: socket.socket | None = None
        self._stop_event = threading.Event()

    def run(self) -> None:
        sock: socket.socket | None = None
        for _ in range(_KISS_CONNECT_RETRIES):
            if self._stop_event.is_set():
                return
            try:
                sock = socket.create_connection((self._address, self._port), timeout=1.0)
                break
            except OSError:
                time.sleep(_KISS_CONNECT_RETRY_INTERVAL_S)
        if sock is None:
            return
        self._sock = sock
        # create_connection(timeout=1.0) left a 1 s timeout on the socket; without this
        # the first quiet second ended the loop below and closed the connection.
        sock.settimeout(_KISS_RECV_TIMEOUT_S)
        buf = bytearray()
        while not self._stop_event.is_set():
            try:
                chunk = sock.recv(4096)
            except TimeoutError:
                continue  # nothing decoded lately: keep listening
            except OSError:
                break
            if not chunk:
                break
            buf.extend(chunk)
            for frame in _kiss_decode_frames(buf):
                self._on_frame(frame)
        with contextlib.suppress(OSError):
            sock.close()

    def close(self) -> None:
        """Signal the thread to stop and unblock a pending recv()."""
        self._stop_event.set()
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                self._sock.close()


class GrSatellitesBackend(QObject):
    """Manages a gr_satellites subprocess and emits decoded telemetry."""

    # Emitted with a formatted multi-line text block per received frame
    telemetry_received = Signal(str)
    status_changed = Signal(str)
    # Emitted with the raw deframed bytes of one KISS data frame, received
    # via --kiss_server (SatNOGS DB upload, Phase 2). Not emitted at all
    # when the resolved gr_satellites build doesn't support --kiss_server —
    # see kiss_supported.
    raw_frame_received = Signal(bytes)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._proc: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._forwarder: _UdpIqForwarder | None = None
        self._pipeline: object | None = None
        self._kiss_reader: _KissFrameReader | None = None
        self._started_norad: int | None = None
        self._kiss_supported = False
        self._usp_demods: list[UspSdrDemod] = []
        self._kiss_recent: deque[tuple[float, bytes]] = deque(maxlen=64)

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def started_norad(self) -> int | None:
        """NORAD id of the currently (or most recently) started subprocess.

        The subprocess targets exactly one satellite per run, so a raw
        frame's NORAD attribution is this value rather than something
        resolved per-frame.
        """
        return self._started_norad

    @property
    def kiss_supported(self) -> bool:
        """True if the last start() resolved a gr_satellites build that
        understands --kiss_server (raw_frame_received will actually fire)."""
        return self._kiss_supported

    def start(
        self,
        norad: int,
        samp_rate: int,
        pipeline: object,
        catalog_norad: int | None = None,
    ) -> tuple[bool, str]:
        """Start gr_satellites for *norad* and attach to *pipeline*.

        *norad* is this app's NORAD id (used to attribute received frames).
        *catalog_norad* is the id gr_satellites itself must be launched with
        when its catalog lists the satellite under a different (provisional)
        id; it defaults to *norad*.

        Returns (ok, error_message).
        """
        if self.is_running:
            self.stop()

        # New reception attempt: start gr_satellites.log clean rather than
        # appending after whatever an earlier session left behind (see
        # gr_satellites_log.reset_gr_satellites_log()).
        from comms.telemetry.gr_satellites_log import reset_gr_satellites_log

        reset_gr_satellites_log()

        resolved = resolve_gr_satellites_command()
        if resolved is None:
            return False, "gr_satellites not found — install via Help > gr-satellites…"
        argv_prefix, is_bundled = resolved

        env = build_gr_env(is_bundled)

        self._kiss_supported = _supports_kiss_server(argv_prefix, env)
        kiss_port: int | None = None
        if self._kiss_supported:
            kiss_port = find_free_port()

        target = satellite_argument(catalog_norad if catalog_norad is not None else norad)

        cmd = [
            *argv_prefix,
            target,
            "--udp",
            "--udp_port",
            str(_UDP_PORT),
            "--iq",
            "--samp_rate",
            str(samp_rate),
        ]
        if _supports_udp_raw(argv_prefix, env):
            # The pipeline sends complex64; without --udp_raw gr_satellites reads
            # --udp input as int16 and decodes nothing.
            cmd.append("--udp_raw")
        if kiss_port is not None:
            cmd += ["--kiss_server", str(kiss_port), "--kiss_server_address", "127.0.0.1"]

        # On Windows this ultimately runs python.exe (a console-subsystem
        # executable), which launched from this windowed/console-less
        # PyInstaller build would otherwise pop up a visible console window
        # (same issue fixed for satdump.exe in comms/meteor/satdump.py).
        try:
            if sys.platform == "win32":
                self._proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                    creationflags=subprocess.CREATE_NO_WINDOW,  # type: ignore[attr-defined]
                )
            else:
                self._proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                )
        except OSError as exc:
            return False, str(exc)

        from comms.telemetry.gr_satellites_log import get_gr_satellites_logger

        get_gr_satellites_logger().info("--- start: %s", " ".join(cmd))

        self._reader = threading.Thread(target=self._read_stdout, daemon=True, name="gr-sat-reader")
        self._reader.start()
        self._stderr_reader = threading.Thread(
            target=self._read_stderr, daemon=True, name="gr-sat-stderr-reader"
        )
        self._stderr_reader.start()

        self._started_norad = norad
        if kiss_port is not None:
            self._kiss_reader = _KissFrameReader(kiss_port, self._on_kiss_frame)
            self._kiss_reader.start()

        self._forwarder = _UdpIqForwarder(_UDP_PORT)
        self._forwarder.start()
        self._pipeline = pipeline
        with contextlib.suppress(AttributeError):
            pipeline.subscribe(self._forwarder.push_samples)  # type: ignore[attr-defined]
        self._start_usp(catalog_norad if catalog_norad is not None else norad, samp_rate)

        status = f"gr-satellites running (NORAD {norad})"
        if not self._kiss_supported:
            status += " — SatNOGS upload unavailable (gr_satellites too old for --kiss_server)"
        self.status_changed.emit(status)
        return True, ""

    def stop(self) -> None:
        """Stop the subprocess and detach from the SDR pipeline.

        Order matters: the KISS socket is closed *before* the subprocess is
        terminated (unblocks _KissFrameReader's recv() promptly rather than
        waiting on the OS to notice the peer died), then the process is
        terminated/waited, and only then are both reader threads joined —
        the same "stop the producer before joining" lesson learned from
        AudioBridge/Direwolf (see docs/communications.md).
        """
        pipeline = self._pipeline
        for demod in self._usp_demods:
            with contextlib.suppress(AttributeError):
                pipeline.unsubscribe(demod.push_samples)  # type: ignore[union-attr]

        if self._forwarder is not None and self._pipeline is not None:
            with contextlib.suppress(AttributeError):
                self._pipeline.unsubscribe(self._forwarder.push_samples)  # type: ignore[attr-defined]
            self._forwarder.stop()
            self._forwarder.close()
            self._forwarder = None
            self._pipeline = None

        self._stop_usp()

        if self._kiss_reader is not None:
            self._kiss_reader.close()

        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

        if self._reader is not None:
            self._reader.join(timeout=3)
            self._reader = None
        if self._stderr_reader is not None:
            self._stderr_reader.join(timeout=3)
            self._stderr_reader = None
        if self._kiss_reader is not None:
            self._kiss_reader.join(timeout=3)
            self._kiss_reader = None
        self._started_norad = None

        self.status_changed.emit("gr-satellites stopped")

    # ------------------------------------------------------------------
    # built-in USP decoder (next to gr_satellites)

    def _start_usp(self, norad: int, samp_rate: int) -> None:
        """Run the coherent USP decoder on the same I/Q for this satellite's USP downlinks."""
        self._kiss_recent.clear()
        pipeline = self._pipeline
        for baud in usp_bauds(norad):
            demod = UspSdrDemod(samp_rate, baud)
            demod.frame_received.connect(self._on_usp_frame)
            demod.setObjectName(str(baud))
            demod.start()
            self._usp_demods.append(demod)
            with contextlib.suppress(AttributeError):
                pipeline.subscribe(demod.push_samples)  # type: ignore[union-attr]

    def _stop_usp(self) -> None:
        for demod in self._usp_demods:
            demod.stop()
        self._usp_demods = []

    def _on_kiss_frame(self, raw: bytes) -> None:
        self._kiss_recent.append((time.monotonic(), raw))
        self.raw_frame_received.emit(raw)

    def _on_usp_frame(self, raw: bytes) -> None:
        demod = self.sender()
        baud = int(demod.objectName()) if demod is not None else 9600
        QTimer.singleShot(_USP_HOLD_MS, lambda: self._deliver_usp(raw, baud))

    def _deliver_usp(self, raw: bytes, baud: int) -> None:
        """Report a built-in decoder's frame unless gr_satellites already did."""
        if not self._usp_demods:
            return  # stopped in the meantime
        horizon = time.monotonic() - _USP_SAME_FRAME_S
        if any(at >= horizon and frame == raw for at, frame in self._kiss_recent):
            return
        self.raw_frame_received.emit(raw)
        self.telemetry_received.emit(gr_block(raw, baud))

    # ------------------------------------------------------------------
    # stdout parser
    # ------------------------------------------------------------------

    def _read_stdout(self) -> None:
        """Read gr_satellites stdout and emit one signal per frame block.

        Every line is also mirrored to gr_satellites.log (see
        gr_satellites_log.py) — telemetry_received only carries the
        blank-line-delimited blocks the UI parses, so this is the only
        place gr_satellites' own non-block console output (progress
        messages, warnings that don't go to stderr) is preserved at all.
        """
        from comms.telemetry.gr_satellites_log import get_gr_satellites_logger

        if self._proc is None or self._proc.stdout is None:
            return
        gr_logger = get_gr_satellites_logger()
        buf: list[str] = []
        lock = threading.Lock()
        idle: threading.Timer | None = None

        def flush() -> None:
            with lock:
                if not buf:
                    return
                block = list(buf)
                buf.clear()
            # Only a decoded frame is a table row. gr_satellites' own warnings and
            # progress messages ("udp_source :warning: ...") stay in gr_satellites.log.
            if is_frame_block(block):
                self.telemetry_received.emit("\n".join(block))

        for raw_line in self._proc.stdout:
            line = raw_line.rstrip()
            gr_logger.info(line)
            if idle is not None:
                idle.cancel()
            if not line:
                flush()
                continue
            # A frame's text is not followed by a blank line in every gr_satellites build
            # (the one bundled here prints none), so the next frame's "-> Packet from"
            # heading also ends the previous block ...
            if starts_frame_block(line):
                flush()
            with lock:
                buf.append(line)
            if ends_frame_block(line):
                flush()  # a PDU dump is complete at its closing star line
            # ... and a block is sent once the output goes quiet, so the newest frame
            # shows up when it arrives instead of when the next one does.
            idle = threading.Timer(_STDOUT_BLOCK_IDLE_S, flush)
            idle.daemon = True
            idle.start()
        if idle is not None:
            idle.cancel()
        flush()

    def _read_stderr(self) -> None:
        """Read gr_satellites stderr and mirror it to gr_satellites.log.

        Previously discarded entirely (stderr=subprocess.DEVNULL) — Python
        tracebacks, gnuradio warnings, and "no such satellite" errors from
        gr_satellites itself left no record of why a reception attempt
        produced nothing. Tagged [stderr] to distinguish from the normal
        decode/progress text _read_stdout() logs.
        """
        from comms.telemetry.gr_satellites_log import get_gr_satellites_logger

        if self._proc is None or self._proc.stderr is None:
            return
        gr_logger = get_gr_satellites_logger()
        for raw_line in self._proc.stderr:
            line = raw_line.rstrip()
            if line:
                gr_logger.info("[stderr] %s", line)
