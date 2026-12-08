"""Worker thread that decodes the LoRa packets of a whole I/Q recording."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, Signal

from comms.telemetry.iq_wav import WavError, iter_iq_blocks, read_wav_info
from comms.telemetry.lora_phy import LoraParams, decode_stream


class LoraFileDecoder(QThread):
    """Decode a recording; the signals match the other "Decode IQ Recording" workers."""

    frame_found: Signal = Signal(bytes, float)  # payload, seconds from the file start
    progress: Signal = Signal(float, int)
    decoded: Signal = Signal(float, float, int)
    failed: Signal = Signal(str)

    def __init__(self, path: Path, params: LoraParams, parent: Any = None) -> None:
        super().__init__(parent)
        self._path = Path(path)
        self._params = params
        self._cancel = threading.Event()

    def cancel(self) -> None:
        """Ask the worker to stop at the next step and wait for it."""
        self._cancel.set()
        self.wait(10000)

    def run(self) -> None:
        started = time.monotonic()
        frames = 0
        try:
            info = read_wav_info(self._path)
            if info.sample_rate < self._params.bandwidth:
                raise WavError("the recording is narrower than the LoRa signal")
            blocks = iter_iq_blocks(self._path, info)
            for found, consumed in decode_stream(blocks, info.sample_rate, self._params):
                if self._cancel.is_set():
                    return
                for frame in found:
                    frames += 1
                    self.frame_found.emit(frame.payload, frame.seconds)
                self.progress.emit(min(consumed / max(info.frames, 1), 1.0), frames)
        except (OSError, ValueError) as exc:
            self.failed.emit(str(exc))
            return
        self.decoded.emit(info.duration_s, time.monotonic() - started, frames)
