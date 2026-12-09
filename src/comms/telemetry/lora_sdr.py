"""Live LoRa reception: run :func:`decode_stream` on an SDR pipeline's raw I/Q.

Same shape as ``comms.telemetry.hades_fsk_sdr.HadesFskSdrDemod``: the pipeline hands every
I/Q block to :meth:`LoraSdrDemod.push_samples` (any thread), a worker thread decodes and each
packet whose payload CRC matched is emitted as a Qt signal. The decoder works on 20 s chunks,
so a packet is reported up to ~20 s after it was received; the signal carries the packet's
time in seconds from the first sample, and :attr:`pushed_s` is how much input has arrived, so
the caller can date a packet as "now minus the input that came after it".
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Iterator
from typing import Any

import numpy as np
from PySide6.QtCore import QThread, Signal

from comms.telemetry.lora_phy import LoraParams, decode_stream


class LoraSdrDemod(QThread):
    """Decode LoRa packets from an SDR pipeline in a worker thread.

    Usage
    -----
    demod = LoraSdrDemod(int(pipeline._device.sample_rate), params)
    demod.frame_found.connect(consumer)   # (bytes payload, float seconds from the first sample)
    demod.start()
    pipeline.subscribe(demod.push_samples)
    ...
    pipeline.unsubscribe(demod.push_samples)
    demod.stop()
    """

    frame_found: Signal = Signal(bytes, float)

    def __init__(self, sample_rate: int, params: LoraParams, parent: Any = None) -> None:
        super().__init__(parent)
        self._rate = float(sample_rate)
        self._params = params
        # About 25 s of 2 Msps blocks of 16 k samples would be ~3000; keep a generous bound.
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=4096)
        self._stop_event = threading.Event()
        self._diag_drop_count = 0
        self._pushed = 0  # input samples handed in so far (also the dropped ones)

    def push_samples(self, iq: np.ndarray) -> None:
        """Receive one I/Q block from SDRPipeline.subscribe() (any thread)."""
        self._pushed += len(iq)
        try:
            self._q.put_nowait(np.asarray(iq, dtype=np.complex64))
        except queue.Full:
            # A dropped block shifts every later time stamp; say so once in a while.
            self._diag_drop_count += 1
            if self._diag_drop_count == 1 or self._diag_drop_count % 50 == 0:
                from sdr.diag_log import get_sdr_diag_logger

                get_sdr_diag_logger().info(
                    "lora queue full, dropped block (total drops=%d)", self._diag_drop_count
                )

    @property
    def pushed_s(self) -> float:
        """Seconds of input handed in so far, on the same clock as the frames' time stamps."""
        return self._pushed / self._rate

    def stop(self) -> None:
        """Stop the worker thread."""
        self._stop_event.set()
        self.wait(10000)

    def _blocks(self) -> Iterator[np.ndarray]:
        while not self._stop_event.is_set():
            try:
                yield self._q.get(timeout=0.2)
            except queue.Empty:
                continue

    def run(self) -> None:
        try:
            for found, _consumed in decode_stream(self._blocks(), self._rate, self._params):
                for frame in found:
                    if self._stop_event.is_set():
                        return
                    self.frame_found.emit(frame.payload, frame.seconds)
        except Exception:
            from sdr.diag_log import get_sdr_diag_logger

            get_sdr_diag_logger().exception("LoraSdrDemod.run() raised")
            raise
