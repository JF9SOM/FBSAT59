"""Tests for the display-only suppression of strong narrow lines (sdr/spikes.py)."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from sdr.overview import MODE_BAND, compute_overview, remove_background
from sdr.spikes import suppress_spikes
from tests.test_sdr_overview import _band_lift_signal, _col, _write_wav


def _row(n: int = 1024) -> np.ndarray:
    rng = np.random.default_rng(3)
    return -90.0 + rng.standard_normal(n)


def test_a_narrow_strong_line_is_replaced_by_its_surroundings() -> None:
    row = _row()
    row[300:303] += 60.0
    out = suppress_spikes(row)
    assert out.max() < -80.0
    assert abs(out[301] - np.median(row)) < 5.0
    assert np.array_equal(out[:290], row[:290])  # elsewhere untouched
    assert row[301] > -40.0  # the input is not modified


def test_a_wide_strong_signal_and_a_small_lift_are_kept() -> None:
    row = _row()
    row[100:400] += 30.0  # far wider than a spike
    row[600:700] += 3.0  # below the threshold
    out = suppress_spikes(row)
    assert np.array_equal(out, row)


def test_rows_are_handled_independently() -> None:
    rows = np.stack([_row(), _row()])
    rows[0, 50] += 60.0
    rows[1, 900] += 60.0
    out = suppress_spikes(rows)
    assert out.shape == rows.shape and out.max() < -80.0


def test_overview_without_the_switch_is_unchanged_and_with_it_the_line_is_gone(
    tmp_path: Path,
) -> None:
    p = tmp_path / "s.iq.wav"
    _write_wav(p, _band_lift_signal())
    plain = compute_overview(p, mode=MODE_BAND)
    hidden = compute_overview(p, mode=MODE_BAND, spikes=True)
    assert plain is not None and hidden is not None
    assert not plain.spikes and hidden.spikes
    col = _col(10_000)
    assert plain.power_db[:, col].mean() > plain.power_db[:, _col(-16_000)].mean() + 20.0
    assert abs(hidden.power_db[:, col].mean() - hidden.power_db[:, _col(-16_000)].mean()) < 3.0
    # The wideband lift is still there.
    lift = remove_background(hidden.power_db, MODE_BAND)[:, _col(-20_000) : _col(-12_000)]
    assert lift.mean(axis=1)[15] - lift.mean(axis=1)[1] > 1.0
