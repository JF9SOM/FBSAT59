"""The extra passes of the coherent AX.25 decoder (runs without scipy)."""

from __future__ import annotations

import numpy as np
import pytest

from comms.aprs import coherent_msk as msk


def test_decode_runs_every_pass_and_merges_their_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    plain, quiet = np.zeros(1), np.ones(1)
    calls: list[tuple[float, int]] = []

    def fake_bits(y: np.ndarray, phase: int, window: int) -> np.ndarray:
        calls.append((float(y[0]), window))
        # 0, 2 or 4 names the pass; decode() also tries the inverted value (+1)
        name = int(y[0]) * 4 + 2 * (window == msk._SHORT_PHASE_WINDOW)
        return np.full(64, name, dtype=np.uint8)

    frames = (b"base", b"short window", b"quiet")
    passes = [
        (plain, msk._PHASE_WINDOW),
        (plain, msk._SHORT_PHASE_WINDOW),
        (quiet, msk._PHASE_WINDOW),
    ]
    monkeypatch.setattr(msk, "_SCIPY_AVAILABLE", True)
    monkeypatch.setattr(msk, "_coherent_bits", fake_bits)
    monkeypatch.setattr(msk, "descramble_nrzi", lambda symbols: symbols)
    monkeypatch.setattr(msk, "hdlc_frames", lambda bits: [(frames[int(bits[0]) // 2], 0)])
    monkeypatch.setattr(msk.CoherentMskDecoder, "__init__", lambda self: None)
    monkeypatch.setattr(msk.CoherentMskDecoder, "_passes", lambda self, iq: passes)
    decoder = msk.CoherentMskDecoder()  # type: ignore[call-arg]
    decoder.symbol_rate_hz = 38400.0

    found = {frame for frame, _ in decoder.decode(np.zeros(4096, np.complex64))}

    assert {(0.0, 12), (0.0, 5), (1.0, 12)} <= set(calls)
    assert found == set(frames)
