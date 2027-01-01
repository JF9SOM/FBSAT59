"""Tests for the raw I/Q waterfall of the Iridium and Inmarsat tabs."""

from __future__ import annotations

import numpy as np
from pytestqt.qtbot import QtBot

from comms.inmarsat.receiver import ACARS_CHANNELS_HZ, CENTER_HZ, SAMPLE_RATE_HZ
from ui.iq_waterfall import COLUMNS, IqWaterfallDialog, spectrum_row


def _tone(n: int, offset: float, start: int = 0, length: int | None = None) -> bytes:
    """int8 I/Q with a tone at *offset* (fraction of the sample rate)."""
    iq = 100 * np.exp(2j * np.pi * offset * np.arange(n))
    iq[:start] = 0
    if length is not None:
        iq[start + length :] = 0
    out = np.zeros(2 * n, dtype=np.int8)
    out[0::2], out[1::2] = iq.real.astype(np.int8), iq.imag.astype(np.int8)
    return out.tobytes()


def test_tone_lands_in_the_right_column() -> None:
    row = spectrum_row(_tone(1 << 18, 0.25), 1024, peak=False)
    assert row is not None and row.shape == (COLUMNS,)
    assert abs(int(np.argmax(row)) - COLUMNS * 3 // 4) <= 1
    assert spectrum_row(bytes(10), 1024, peak=False) is None


def test_peak_mode_keeps_a_short_burst() -> None:
    burst = _tone(1 << 18, -0.25, start=4096, length=1024)
    peak = spectrum_row(burst, 1024, peak=True)
    mean = spectrum_row(burst, 1024, peak=False)
    assert peak is not None and mean is not None
    assert peak[COLUMNS // 4] > mean[COLUMNS // 4] + 15


def test_rows_are_added_only_while_shown(qtbot: QtBot) -> None:
    dialog = IqWaterfallDialog("t", "n", fft_size=1024, peak=True)
    qtbot.addWidget(dialog)
    dialog.set_tuning(1.6e9, 1e7, [(1.6025e9, "#ffd000")])
    assert dialog.canvas.mark_x(1.6025e9) == dialog.canvas.width() * 0.75
    block = _tone(1 << 16, 0.1)
    dialog.push_iq(block)
    assert len(dialog.canvas.rows) == 0
    dialog.show()
    dialog.push_iq(block)
    assert len(dialog.canvas.rows) == 1
    dialog.grab()  # paints without error
    dialog.close()
    dialog.push_iq(block)
    assert len(dialog.canvas.rows) == 1


def test_acars_marks_lie_inside_the_received_band() -> None:
    assert set(ACARS_CHANNELS_HZ) == set(CENTER_HZ)
    for satellite, groups in ACARS_CHANNELS_HZ.items():
        for hz in (*groups[0], *groups[1]):
            assert abs(hz - CENTER_HZ[satellite]) < SAMPLE_RATE_HZ / 2
    assert ACARS_CHANNELS_HZ["F1"][0][0] == 1_545_160_000
    assert ACARS_CHANNELS_HZ["F1"][1][0] == 1_546_042_500
