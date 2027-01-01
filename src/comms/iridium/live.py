"""Live reception: SDR raw int8 I/Q -> external decoder (Iridium and Inmarsat).

The SDR is read on one thread and the decoder is fed on another, with a bounded
buffer between them, so a momentary decoder stall does not stop reception.
Nothing is written to disk.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections.abc import Callable
from typing import Protocol

from i18n import _
from sdr.device import SdrDevice, SdrDeviceInfo

logger = logging.getLogger(__name__)

# The reader hands over blocks of this size; the buffer holds about 10 s at 10 Msps.
BLOCK_BYTES = 1024 * 1024
MAX_BLOCKS = 200

# The extractor's status line ends "... | ok:   117 | ok_avg: ... | d: 0"; the
# other "ok:" fields are a percentage or a rate and do not match.
_TOTAL_OK = re.compile(r"\bok:\s+(\d+)\s*\|")


def parse_decoded_total(line: str) -> int | None:
    """Return the number of bursts demodulated so far from a status line."""
    m = _TOTAL_OK.search(line)
    return int(m.group(1)) if m else None


class IqSink(Protocol):
    """A started decoder that takes raw interleaved int8 I/Q."""

    def write_iq(self, data: bytes) -> bool:
        """Feed a block; False when the decoder has gone."""
        ...


class LiveReceiver:
    """Feed a HackRF's live I/Q into a started decoder pipeline."""

    def __init__(
        self,
        info: SdrDeviceInfo,
        pipeline: IqSink,
        tap: Callable[[bytes], None] | None = None,
    ) -> None:
        self._info = info
        self._pipeline = pipeline
        self._tap = tap  # also sees every block (waterfall)
        self._bias_off_on_stop = False
        self._dev: SdrDevice | None = None
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=MAX_BLOCKS)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._rate = 0.0
        self._started_at = 0.0
        self.received_bytes = 0
        self.dropped_blocks = 0  # discarded because the decoder fell behind
        self.overflows = 0  # reported by the SDR driver
        self.error = ""

    @property
    def elapsed_s(self) -> float:
        """Seconds since reception started."""
        return time.monotonic() - self._started_at if self._started_at else 0.0

    @property
    def received_fraction(self) -> float:
        """Received samples relative to what the sample rate should deliver."""
        expected = self.elapsed_s * self._rate * 2
        return min(1.0, self.received_bytes / expected) if expected > 0 else 0.0

    def start(
        self,
        *,
        center_hz: float,
        sample_rate_hz: float,
        gain_db: float,
        bias_tee: bool = False,
        gain_elements: dict[str, float] | None = None,
        bias_off_on_stop: bool = False,
    ) -> bool:
        """Open the SDR and start both threads; return False (with .error set) on failure."""
        dev = SdrDevice(self._info)
        dev.set_sample_rate(sample_rate_hz)
        dev.set_center_freq(center_hz)
        dev.set_gain_db(gain_db)
        if bias_tee:
            dev.set_bias_tee(True)
        if not dev.open():
            self.error = _("Could not connect to the HackRF. Check the connection.")
            return False
        if gain_elements is not None:
            dev.set_gain_elements(gain_elements)
        self._bias_off_on_stop = bias_tee and bias_off_on_stop
        if not dev.start_raw_stream():
            dev.close()
            self.error = "Could not start the raw I/Q stream."
            return False
        self._dev = dev
        self._rate = sample_rate_hz
        self._stop.clear()
        self._started_at = time.monotonic()
        self._threads = [
            threading.Thread(target=self._read, name="iridium-rx", daemon=True),
            threading.Thread(target=self._feed, name="iridium-feed", daemon=True),
        ]
        for t in self._threads:
            t.start()
        return True

    def stop(self) -> None:
        """Stop reception and release the SDR (the pipeline is stopped by the caller)."""
        self._stop.set()
        for t in self._threads:
            t.join(timeout=5.0)
        self._threads = []

    def _read(self) -> None:
        dev = self._dev
        assert dev is not None
        block = bytearray()
        try:
            while not self._stop.is_set():
                data = dev.read_raw()
                self.overflows = dev.overflow_count
                if data is None:
                    continue
                self.received_bytes += len(data)
                block += data
                if len(block) >= BLOCK_BYTES:
                    if self._tap is not None:
                        try:
                            self._tap(bytes(block))
                        except Exception:
                            logger.exception("Waterfall update failed")
                            self._tap = None
                    try:
                        self._queue.put_nowait(bytes(block))
                    except queue.Full:
                        self.dropped_blocks += 1
                    block.clear()
        except Exception as exc:
            logger.exception("Iridium reception failed")
            self.error = f"Reception failed: {exc}"
        finally:
            try:
                dev.stop_stream()
                if self._bias_off_on_stop:
                    dev.set_bias_tee(False)
            finally:
                dev.close()
            self._dev = None

    def _feed(self) -> None:
        while not self._stop.is_set():
            try:
                block = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if not self._pipeline.write_iq(block):
                if not self._stop.is_set():
                    self.error = "The decoder stopped."
                break
