"""Tests for the float32 WAV -> header-less int16 I/Q conversion."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from sdr.iq_export import convert_wav_to_int16, float_iq_to_int16, write_side_note
from sdr.recorder import _StreamingWavWriter


def test_scaling_rounding_and_clipping() -> None:
    iq = np.array([0.5 + 0.25j, -1.0 + 1.0j, 0.0 - 0.0001j, 2.0 - 2.0j], dtype=np.complex64)
    out = float_iq_to_int16(iq)
    assert out.dtype == np.dtype("<i2")
    assert out.tolist() == [16384, 8192, -32767, 32767, 0, -3, 32767, -32767]


def test_converts_a_wav_in_blocks_and_matches_direct_computation(tmp_path: Path) -> None:
    rng = np.random.default_rng(3)
    iq = ((rng.random(700_000) - 0.5) + 1j * (rng.random(700_000) - 0.5)).astype(np.complex64)
    src = tmp_path / "68795_OrigamiSat-2_20261227T061454Z.iq.wav"
    w = _StreamingWavWriter(src, 2_000_000)
    w.write(iq)
    w.close()
    dst = tmp_path / "out.int16.iq"
    seen: list[float] = []
    samples, rate = convert_wav_to_int16(src, dst, seen.append)
    assert (samples, rate) == (700_000, 2_000_000.0)
    assert np.array_equal(np.fromfile(dst, dtype="<i2"), float_iq_to_int16(iq))
    assert seen[-1] == 1.0 and len(seen) >= 3  # several blocks, ending at 100%


def test_side_note_has_start_time_rate_and_the_doppler_warning(tmp_path: Path) -> None:
    src = tmp_path / "68795_OrigamiSat-2_20261227T061454Z.iq.wav"
    dst = tmp_path / "x.int16.iq"
    note = write_side_note(src, dst, 4_000_000, 2_000_000.0)
    text = note.read_text(encoding="utf-8")
    assert note.name == "x.int16.iq.txt"
    assert "2026-12-27 06:14:54 UTC" in text
    assert "2000000 Hz" in text and "2.0 s" in text
    assert "already corrected" in text
