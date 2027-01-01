"""Run inmarsat-sniffer and collect its ACARS and status output.

The application reads the SDR and feeds the decoder on standard input, so the
same samples can be drawn in the waterfall.  Nothing is written to disk.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO

from comms.inmarsat.acars import InmarsatAcarsMessage, parse_sniffer_json_line

logger = logging.getLogger(__name__)

# 3.072 Msps is 64 x 48 kHz, so the decoder can decimate it in two stages.  Its
# own 10 Msps default stalled a remote (SoapyRemote) stream, and 4 Msps dropped
# samples because 4e6 / 48e3 has no useful factors.
SAMPLE_RATE_HZ = 3_072_000

# Middle of each satellite's ACARS channels in the decoder's tables.
CENTER_HZ = {
    "F1": 1_545_641_250,
    "AF1": 1_545_571_000,
    "3F5": 1_545_196_250,
    "4F3": 1_545_548_750,
}


def _hz(*khz: float) -> tuple[int, ...]:
    return tuple(1_545_000_000 + int(k * 1000) for k in khz)


# ACARS (Aero P) channels from the decoder's tables: (600/1200 bps, 10500 bps).
ACARS_CHANNELS_HZ = {
    "F1": (_hz(160, 165, 185, 215, 220, 225), _hz(1042.5, 1092.5, 1107.5, 1122.5)),
    "AF1": (_hz(115, 120, 125, 130), _hz(1012.5, 1027.5)),
    "3F5": (_hz(25, 30, 35, 40), _hz(352.5, 367.5)),
    "4F3": (
        _hz(20, 50, 60, 65, 75, 80, 85, 90, 100, 110, 170, 175, 205),
        _hz(1005, 1020, 1062.5, 1077.5),
    ),
}

# "[Aero: 48.4K bursts 13 msgs CRC:13 | drop:0]"
_STATUS = re.compile(r"Aero: \S+ bursts (\d+) msgs CRC:\d+ \| drop:(\d+)")


def parse_status(line: str) -> tuple[int, int] | None:
    """Return (messages, dropped blocks) from a decoder status line."""
    m = _STATUS.search(line)
    return (int(m.group(1)), int(m.group(2))) if m else None


def hackrf_gains(gain_db: int) -> tuple[int, int]:
    """Split one RF gain figure into HackRF (LNA, VGA) gains; LNA is filled first."""
    lna = min(40, max(0, gain_db) // 8 * 8)
    vga = min(62, max(0, gain_db - lna) // 2 * 2)
    return lna, vga


def build_command(sniffer: Path, *, satellite: str = "F1") -> list[str]:
    """Return the decoder command line; it reads int8 I/Q from standard input."""
    return [
        str(sniffer),
        "-f",
        "-",
        "--format=ci8",
        "-r",
        str(SAMPLE_RATE_HZ),
        "-c",
        str(CENTER_HZ[satellite]),
        f"--satellite={satellite}",
        "--skip-c-channel",  # voice/data channels are never demodulated
        "--feed",
    ]


def child_environment() -> dict[str, str]:
    """Environment for the decoder, without the application's SoapySDR module paths.

    The application may point SoapySDR at modules built for its own Python; the
    decoder links a different SoapySDR library and must find its own.
    """
    env = dict(os.environ)
    for key in ("SOAPY_SDR_PLUGIN_PATH", "SOAPY_SDR_ROOT"):
        env.pop(key, None)
    return env


class InmarsatReceiver:
    """One run of the decoder."""

    def __init__(
        self,
        command: list[str],
        on_message: Callable[[InmarsatAcarsMessage], None],
        on_exit: Callable[[], None],
    ) -> None:
        self._command = command
        self._on_message = on_message
        self._on_exit = on_exit
        self._proc: subprocess.Popen[bytes] | None = None
        self._threads: list[threading.Thread] = []
        self._started_at = 0.0
        self._stopping = False
        self.decoded = 0  # ACARS messages counted by the decoder
        self.dropped = 0  # sample blocks it could not keep up with
        self.last_line = ""  # last non-status line, shown when it exits on its own

    @property
    def elapsed_s(self) -> float:
        """Seconds since the decoder started."""
        return time.monotonic() - self._started_at if self._started_at else 0.0

    def start(self) -> None:
        """Start the decoder; raises OSError when it cannot be run."""
        self._proc = subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_environment(),
        )
        self._started_at = time.monotonic()
        assert self._proc.stdout is not None and self._proc.stderr is not None
        self._threads = [
            threading.Thread(target=self._read_messages, args=(self._proc.stdout,), daemon=True),
            threading.Thread(target=self._read_status, args=(self._proc.stderr,), daemon=True),
        ]
        for t in self._threads:
            t.start()

    def write_iq(self, data: bytes) -> bool:
        """Feed a block of int8 I/Q; False when the decoder has gone."""
        proc = self._proc
        if proc is None or proc.stdin is None:
            return False
        try:
            proc.stdin.write(data)
            proc.stdin.flush()
        except (OSError, ValueError):
            return False
        return True

    def stop(self) -> None:
        """Ask the decoder to stop and wait for it."""
        self._stopping = True
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            if sys.platform == "win32":
                proc.terminate()
            else:
                proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=8.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if proc.stdin is not None:
            with contextlib.suppress(OSError):
                proc.stdin.close()
        for t in self._threads:
            t.join(timeout=3.0)
        self._threads = []
        self._proc = None

    def _read_messages(self, stream: IO[bytes]) -> None:
        for raw in iter(stream.readline, b""):
            msg = parse_sniffer_json_line(raw.decode("utf-8", errors="replace"))
            if msg is not None and not self._stopping:
                self._on_message(msg)

    def _read_status(self, stream: IO[bytes]) -> None:
        buffer = b""
        # The status line is redrawn with "\r", so readline() is not enough.
        while chunk := os.read(stream.fileno(), 4096):
            *lines, buffer = re.split(rb"[\r\n]", buffer + chunk)
            for raw in lines:
                self.handle_status_line(raw.decode("utf-8", errors="replace").strip())
        if not self._stopping:
            self._on_exit()

    def handle_status_line(self, line: str) -> None:
        """Update the counters from one line of the decoder's stderr."""
        status = parse_status(line)
        if status is not None:
            self.decoded, self.dropped = status
        elif line:
            self.last_line = line
            logger.info("inmarsat-sniffer: %s", line)
