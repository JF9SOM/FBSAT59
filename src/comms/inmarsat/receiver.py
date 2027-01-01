"""Run inmarsat-sniffer on a HackRF and collect its ACARS and status output.

The decoder opens the SDR itself (through SoapySDR), so the application must not
hold the device while it runs.  Nothing is written to disk.
"""

from __future__ import annotations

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
from sdr.device import SdrDevice, SdrDeviceInfo

logger = logging.getLogger(__name__)

# 3.072 Msps is 64 x 48 kHz, so the decoder can decimate it in two stages.  Its
# own 10 Msps default stalled a remote (SoapyRemote) stream, and 4 Msps dropped
# samples because 4e6 / 48e3 has no useful factors.
SAMPLE_RATE_HZ = 3_072_000
SATELLITE = "F1"  # Inmarsat I-6 F1, 83.5 E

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


def soapy_device_string(args: dict[str, str]) -> str:
    """Build the decoder's ``soapy:`` interface string from SoapySDR device args."""
    keys = ("driver", "remote", "remote:driver", "serial")
    parts = [f"{k}={args[k]}" for k in keys if args.get(k)]
    return "soapy:" + ",".join(parts or ["driver=hackrf"])


def build_command(sniffer: Path, info: SdrDeviceInfo, *, gain_db: int, bias_tee: bool) -> list[str]:
    """Return the decoder command line."""
    lna, vga = hackrf_gains(gain_db)
    cmd = [
        str(sniffer),
        "-i",
        soapy_device_string(info.args or {}),
        f"--satellite={SATELLITE}",
        "--skip-c-channel",  # voice/data channels are never demodulated
        "-r",
        str(SAMPLE_RATE_HZ),
        "--soapy-gain-element=AMP:0",
        f"--soapy-gain-element=LNA:{lna}",
        f"--soapy-gain-element=VGA:{vga}",
        "--feed",
    ]
    if bias_tee:
        # The decoder's own -B option does not work with a HackRF.
        cmd.append("--soapy-setting=bias_tx:true")
    return cmd


def child_environment() -> dict[str, str]:
    """Environment for the decoder, without the application's SoapySDR module paths.

    The application may point SoapySDR at modules built for its own Python; the
    decoder links a different SoapySDR library and must find its own.
    """
    env = dict(os.environ)
    for key in ("SOAPY_SDR_PLUGIN_PATH", "SOAPY_SDR_ROOT"):
        env.pop(key, None)
    return env


def switch_bias_off(info: SdrDeviceInfo) -> None:
    """Turn the antenna power off; the decoder leaves it on when it exits."""
    try:
        dev = SdrDevice(info)
        if dev.open():
            try:
                dev.set_bias_tee(False)
            finally:
                dev.close()
        else:
            logger.warning("Could not open the SDR to switch the Bias-T off")
    except Exception:
        logger.warning("Could not switch the Bias-T off", exc_info=True)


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

    def stop(self) -> None:
        """Ask the decoder to stop and wait until it has released the SDR."""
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
