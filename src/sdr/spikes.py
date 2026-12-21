"""Display-only suppression of very strong narrow lines in a spectrum.

A zero-IF SDR (HackRF, PlutoSDR, ...) puts a strong line at its own LO. It is
~60 dB over the noise, hundreds of Hz wide, and in a Doppler-corrected stream it
drifts across the band. It carries no information, but it dominates the colour
scale and the trace. This replaces such lines with a straight line between their
neighbours, so a picture is built from the rest. The recording and the decoders
are never touched.

A line counts as a spike when it is more than ``threshold_db`` above the median
of its row AND no wider than ``max_width_frac`` of the row. A wide strong signal
(a broadcast station) or a real wideband lift is therefore left alone, but a real
strong narrow carrier (a CW beacon) is removed too, which is why this is a switch.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

DEFAULT_THRESHOLD_DB = 15.0
DEFAULT_MAX_WIDTH_FRAC = 0.012
_GROW_BINS = 2  # also take the skirts of a line


def suppress_spikes(
    power_db: NDArray[np.floating],
    threshold_db: float = DEFAULT_THRESHOLD_DB,
    max_width_frac: float = DEFAULT_MAX_WIDTH_FRAC,
) -> NDArray[np.floating]:
    """Return *power_db* (1-D row or 2-D rows x bins) with narrow strong lines removed."""
    rows = np.atleast_2d(power_db)
    out = rows.copy()
    n = rows.shape[1]
    max_width = max(3, int(n * max_width_frac))
    median = np.median(rows, axis=1)
    hot = rows > (median + threshold_db)[:, None]
    idx = np.arange(n)
    for r in np.flatnonzero(hot.any(axis=1)):
        edges = np.diff(np.concatenate(([0], hot[r].astype(np.int8), [0])))
        starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
        bad = np.zeros(n, dtype=bool)
        for s, e in zip(starts, ends, strict=True):
            if e - s <= max_width:
                bad[max(0, s - _GROW_BINS) : e + _GROW_BINS] = True
        if bad.any() and not bad.all():
            out[r, bad] = np.interp(idx[bad], idx[~bad], rows[r, ~bad])
    return out.reshape(np.shape(power_db))
