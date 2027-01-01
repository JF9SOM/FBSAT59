"""Wideband raw I/Q recorder (HackRF int8, no float conversion).

Writes the HackRF's native interleaved signed-int8 I/Q stream ("ci8") straight
to a file, which is the input format of gr-iridium's ``iridium-extractor``
(``-f ci8``).  At 10 Msps this is 20 MB/s (about 1.2 GB per minute) -- far
below what the float32 ``IQRecorder`` / ``SDRPipeline`` path would cost, and
that path cannot keep up with 10 Msps in Python anyway.

The recorder owns its own :class:`SdrDevice`, so the caller must make sure no
other part of the application holds the same radio.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from i18n import _
from sdr.device import SdrDevice, SdrDeviceInfo

logger = logging.getLogger(__name__)

# Bytes per second per Msps of ci8 I/Q (2 bytes per complex sample).
BYTES_PER_SAMPLE = 2
# Free disk space kept in reserve; the recording stops rather than fill the disk.
DISK_RESERVE_BYTES = 2 * 1024**3
TAP_BLOCK_BYTES = 1024 * 1024  # block size handed to the waterfall


def estimate_bytes(sample_rate_hz: float, duration_s: float) -> int:
    """Return the file size in bytes of a ci8 recording of the given length."""
    return int(sample_rate_hz * BYTES_PER_SAMPLE * duration_s)


class RawIqRecorder:
    """Record raw int8 I/Q from an SDR to a ``.ci8`` file on a worker thread."""

    def __init__(self, info: SdrDeviceInfo) -> None:
        self._info = info
        self._dev: SdrDevice | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._bytes_written = 0
        self._started_at = 0.0
        self._duration_s = 0.0
        self._sample_rate_hz = 0.0
        self._path: Path | None = None
        self._error = ""
        self._overflows = 0
        self._finished = False

    # -- state ------------------------------------------------------------

    @property
    def running(self) -> bool:
        """True while the worker thread is recording."""
        return self._thread is not None and self._thread.is_alive()

    @property
    def finished(self) -> bool:
        """True once a started recording has ended (stopped, completed or failed)."""
        return self._finished

    @property
    def bytes_written(self) -> int:
        """Bytes written to the file so far."""
        return self._bytes_written

    @property
    def elapsed_s(self) -> float:
        """Seconds of data recorded so far (from the bytes written)."""
        if self._sample_rate_hz <= 0:
            return 0.0
        return self._bytes_written / (self._sample_rate_hz * BYTES_PER_SAMPLE)

    @property
    def overflows(self) -> int:
        """Number of overflow events (dropped sample blocks) seen by the driver."""
        return self._overflows

    @property
    def error(self) -> str:
        """Non-empty when the recording ended because of an error."""
        return self._error

    @property
    def path(self) -> Path | None:
        """Path of the file being written."""
        return self._path

    # -- control ----------------------------------------------------------

    def start(
        self,
        path: Path,
        *,
        center_hz: float,
        sample_rate_hz: float,
        gain_db: float,
        duration_s: float,
        bias_tee: bool = False,
        on_done: Callable[[], None] | None = None,
        tap: Callable[[bytes], None] | None = None,
    ) -> bool:
        """Open the device and start recording; return False (with .error set) on failure."""
        if self.running:
            return True
        self._error = ""
        self._finished = False
        self._bytes_written = 0
        self._overflows = 0
        self._stop.clear()
        self._path = path
        self._duration_s = duration_s
        self._sample_rate_hz = sample_rate_hz

        need = estimate_bytes(sample_rate_hz, duration_s)
        path.parent.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(path.parent).free
        if free < need + DISK_RESERVE_BYTES:
            self._error = (
                f"Not enough free disk space: need {need / 1e9:.1f} GB "
                f"(+{DISK_RESERVE_BYTES / 1e9:.0f} GB reserve), have {free / 1e9:.1f} GB."
            )
            self._finished = True
            return False

        dev = SdrDevice(self._info)
        dev.set_sample_rate(sample_rate_hz)
        dev.set_center_freq(center_hz)
        dev.set_gain_db(gain_db)
        if bias_tee:
            dev.set_bias_tee(True)
        if not dev.open():
            self._error = _("Could not connect to the HackRF. Check the connection.")
            self._finished = True
            return False
        if not dev.start_raw_stream():
            dev.close()
            self._error = "Could not start the raw I/Q stream."
            self._finished = True
            return False
        self._dev = dev
        self._started_at = time.monotonic()
        self._tap = tap
        self._thread = threading.Thread(
            target=self._run, args=(on_done,), name="RawIqRecorder", daemon=True
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        """Ask the worker to stop and wait for it to finish writing."""
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=10.0)

    # -- worker -----------------------------------------------------------

    def _run(self, on_done: Callable[[], None] | None) -> None:
        dev = self._dev
        path = self._path
        assert dev is not None and path is not None
        target_bytes = estimate_bytes(self._sample_rate_hz, self._duration_s)
        next_disk_check = 0
        pending = bytearray()  # collected for the waterfall
        try:
            with open(path, "wb") as fh:
                while not self._stop.is_set() and self._bytes_written < target_bytes:
                    data = dev.read_raw()
                    self._overflows = dev.overflow_count
                    if data is None:
                        continue
                    remain = target_bytes - self._bytes_written
                    if len(data) > remain:
                        data = data[:remain]
                    fh.write(data)
                    if self._tap is not None:
                        pending += data
                        if len(pending) >= TAP_BLOCK_BYTES:
                            self._tap(bytes(pending))
                            pending.clear()
                    self._bytes_written += len(data)
                    if self._bytes_written >= next_disk_check:
                        next_disk_check = self._bytes_written + 512 * 1024**2
                        if shutil.disk_usage(path.parent).free < DISK_RESERVE_BYTES // 2:
                            self._error = "Stopped: free disk space is almost gone."
                            break
        except Exception as exc:
            logger.exception("Raw I/Q recording failed")
            self._error = f"Recording failed: {exc}"
        finally:
            try:
                dev.stop_stream()
            finally:
                dev.close()
            self._dev = None
            self._finished = True
            if on_done is not None:
                try:
                    on_done()
                except Exception:
                    logger.exception("Raw I/Q recorder callback failed")
