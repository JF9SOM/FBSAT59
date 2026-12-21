"""Convert a recorded .iq.wav (float32 I/Q) to a header-less int16 I/Q file.

The layout is the one the OrigamiSat-2 team's GNU Radio recorder writes
(``complex_to_interleaved_short`` with scale 32768): little-endian int16,
I0, Q0, I1, Q1, ... with no header. The file is read and written in blocks, so
recordings of many GB convert without loading them into memory.

Note the recorder's files are Doppler-corrected: the tracked signal sits at 0 Hz,
and the file's centre is the predicted received frequency at that moment, not
the nominal downlink frequency. The side note written next to the output says so.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from pathlib import Path

import numpy as np

from comms.telemetry.iq_wav import iter_iq_blocks, read_wav_info
from sdr.file_device import parse_start_time_from_filename

INT16_SCALE = 32768.0


def float_iq_to_int16(iq: np.ndarray) -> np.ndarray:
    """Interleaved little-endian int16 (I, Q, I, Q, ...) from complex samples in [-1, 1].

    Scaled by 32768 like the university's recorder; values are rounded and clipped
    to +-32767 so a full-scale sample cannot wrap around.
    """
    out = np.empty(len(iq) * 2, dtype="<i2")
    out[0::2] = np.clip(np.rint(iq.real * INT16_SCALE), -32767, 32767)
    out[1::2] = np.clip(np.rint(iq.imag * INT16_SCALE), -32767, 32767)
    return out


def convert_wav_to_int16(
    src: Path,
    dst: Path,
    progress: Callable[[float], None] | None = None,
) -> tuple[int, float]:
    """Write *src* (an I/Q WAV) to *dst* as header-less int16 I/Q.

    Returns (number of complex samples written, sample rate in Hz). *progress*, if
    given, is called with the fraction done (0..1) after each block.
    """
    info = read_wav_info(src)
    written = 0
    with open(dst, "wb") as fh:
        for block in iter_iq_blocks(src, info):
            fh.write(float_iq_to_int16(block).tobytes())
            written += len(block)
            if progress is not None and info.frames:
                progress(min(1.0, written / info.frames))
    return written, info.sample_rate


def write_side_note(src: Path, dst: Path, samples: int, sample_rate: float) -> Path:
    """Write ``<dst>.txt`` describing the converted file; returns its path."""
    start = parse_start_time_from_filename(src.name)
    start_text = start.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC") if start else "unknown"
    note = dst.with_name(dst.name + ".txt")
    note.write_text(
        "IQ recording converted by FBSAT59\n"
        f"Source file     : {src.name}\n"
        f"Start (UTC)     : {start_text}\n"
        f"Sample rate     : {sample_rate:.0f} Hz\n"
        f"Samples         : {samples} ({samples / sample_rate:.1f} s)\n"
        "Format          : header-less, int16 little-endian, I/Q interleaved (I0 Q0 I1 Q1 ...)\n"
        "Scaling         : float sample * 32768, rounded, clipped to +-32767\n"
        "Doppler         : already corrected -- the tracked signal is at 0 Hz.\n"
        "                  The file centre is the predicted received frequency at each moment,\n"
        "                  not the nominal downlink frequency.\n",
        encoding="utf-8",
    )
    return note
