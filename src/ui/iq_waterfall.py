"""Waterfall window for the raw int8 I/Q of the Iridium and Inmarsat tabs."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QHideEvent, QImage, QPainter, QPaintEvent, QShowEvent
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout, QWidget

from i18n import _
from ui.meteor_waterfall import _color_map

COLUMNS = 1024
ROWS = 400
MAX_FRAMES = 256  # FFTs used for one row
_DYNAMIC_RANGE_DB = 30.0


def spectrum_row(block: bytes, fft_size: int, peak: bool) -> NDArray[np.float32] | None:
    """One waterfall line (dB, COLUMNS wide) from interleaved int8 I/Q.

    *peak* keeps the strongest value of each bin, so a burst much shorter than
    the block stays visible; otherwise the frames are averaged, which brings a
    weak continuous carrier out of the noise.
    """
    samples = np.frombuffer(block, dtype=np.int8)
    frames = len(samples) // (2 * fft_size)
    if frames == 0:
        return None
    used = samples[: frames * 2 * fft_size].reshape(frames, 2 * fft_size)
    used = used[:: max(1, frames // MAX_FRAMES)].astype(np.float32)
    iq = used[:, 0::2] + 1j * used[:, 1::2]
    spectrum = np.fft.fft(iq * np.hanning(fft_size), axis=1)
    power = spectrum.real**2 + spectrum.imag**2
    line = np.fft.fftshift(power.max(axis=0) if peak else power.mean(axis=0))
    # Strongest bin of each column, so a narrow signal is not thinned out.
    columns = line.reshape(COLUMNS, -1).max(axis=1)
    return np.asarray(10.0 * np.log10(columns + 1e-9), dtype=np.float32)


class _Canvas(QWidget):
    """The scrolling image, newest line at the top, with a frequency scale."""

    SCALE_HEIGHT = 18
    MARK_HEIGHT = 12  # strip above the image for channel marks

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(700, 360)
        self.rows: deque[NDArray[np.float32]] = deque(maxlen=ROWS)
        self.center_hz = 0.0
        self.rate_hz = 0.0
        self.marks: list[tuple[float, QColor]] = []  # channel frequency in Hz, colour

    def mark_x(self, hz: float) -> float:
        """Horizontal position of a frequency."""
        return (0.5 + (hz - self.center_hz) / self.rate_hz) * self.width()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(17, 17, 17))
        painter.setPen(QColor(200, 200, 200))
        top_margin = self.MARK_HEIGHT if self.marks else 0
        height = self.height() - self.SCALE_HEIGHT - top_margin
        if not self.rows:
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, _("Waiting for signal data…")
            )
            return
        data = np.stack(list(reversed(self.rows)))
        floor = float(np.percentile(data, 30.0))
        top = max(float(np.percentile(data, 99.9)), floor + _DYNAMIC_RANGE_DB)
        norm = ((data - floor) / (top - floor)).astype(np.float32)
        rgb = np.ascontiguousarray(_color_map(norm))
        image = QImage(rgb.data, COLUMNS, len(data), COLUMNS * 3, QImage.Format.Format_RGB888)
        painter.drawImage(QRectF(0, top_margin, self.width(), height * len(data) / ROWS), image)
        for hz, colour in self.marks:
            x = self.mark_x(hz)
            painter.fillRect(QRectF(x - 1, 0, 2, self.MARK_HEIGHT - 2), colour)
        painter.setPen(QColor(200, 200, 200))
        for i in range(5):
            mhz = (self.center_hz + (i / 4 - 0.5) * self.rate_hz) / 1e6
            x = i * self.width() / 4
            left = min(max(x - 50, 0), self.width() - 100)
            box = QRectF(left, self.height() - self.SCALE_HEIGHT, 100, self.SCALE_HEIGHT)
            align = Qt.AlignmentFlag.AlignCenter
            if i == 0:
                align = Qt.AlignmentFlag.AlignLeft
            elif i == 4:
                align = Qt.AlignmentFlag.AlignRight
            painter.drawText(box, align, f"{mhz:.3f}")


class IqWaterfallDialog(QDialog):
    """Non-modal waterfall of the samples the tab is receiving.

    push_iq() may be called from the reception thread; it does nothing while
    the window is hidden.
    """

    _row_ready = Signal(object)

    def __init__(
        self, title: str, note: str, *, fft_size: int, peak: bool, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self._fft_size = fft_size
        self._peak = peak
        self._wanted = False
        layout = QVBoxLayout(self)
        label = QLabel(note)
        label.setWordWrap(True)
        layout.addWidget(label)
        self.canvas = _Canvas()
        layout.addWidget(self.canvas, 1)
        close = QPushButton(_("Close"))
        close.setAutoDefault(False)
        close.clicked.connect(self.close)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        self._row_ready.connect(self._add_row)

    def set_tuning(
        self, center_hz: float, rate_hz: float, marks: Sequence[tuple[float, str]] = ()
    ) -> None:
        """Start a new picture for a reception at this frequency and sample rate."""
        self.canvas.center_hz = center_hz
        self.canvas.rate_hz = rate_hz
        self.canvas.marks = [(hz, QColor(colour)) for hz, colour in marks]
        self.canvas.rows.clear()
        self.canvas.update()

    def push_iq(self, block: bytes) -> None:
        """Add one line from a block of interleaved int8 I/Q."""
        if not self._wanted:
            return
        row = spectrum_row(block, self._fft_size, self._peak)
        if row is not None:
            self._row_ready.emit(row)

    def _add_row(self, row: NDArray[np.float32]) -> None:
        self.canvas.rows.append(row)
        self.canvas.update()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self._wanted = True

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802
        self._wanted = False
        super().hideEvent(event)
