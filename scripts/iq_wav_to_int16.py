#!/usr/bin/env python3
"""Convert a FBSAT59 IQ recording (.iq.wav, float32) to header-less int16 I/Q.

    python scripts/iq_wav_to_int16.py ~/iq_recordings/68795_OrigamiSat-2_....iq.wav [-o OUT]

Writes ``<name>.int16.iq`` (and ``<name>.int16.iq.txt`` describing it) next to the
input unless ``-o`` is given. See ``src/sdr/iq_export.py`` for the format.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from comms.telemetry.iq_wav import WavError  # noqa: E402
from sdr.iq_export import convert_wav_to_int16, write_side_note  # noqa: E402


def main() -> int:
    """Run the conversion; returns the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("wav", type=Path, help="input .iq.wav recording")
    ap.add_argument("-o", "--output", type=Path, help="output file (default: next to the input)")
    args = ap.parse_args()

    src: Path = args.wav.expanduser()
    name = src.name.removesuffix(".iq.wav").removesuffix(".wav")
    dst: Path = (args.output or src.with_name(name + ".int16.iq")).expanduser()
    if dst.exists():
        print(f"Refusing to overwrite {dst}", file=sys.stderr)
        return 2

    last = [-1]

    def show(frac: float) -> None:
        pct = int(frac * 100)
        if pct != last[0]:
            last[0] = pct
            print(f"\r{pct:3d}%", end="", flush=True)

    try:
        samples, rate = convert_wav_to_int16(src, dst, show)
    except (WavError, OSError) as exc:
        print(f"\nFailed: {exc}", file=sys.stderr)
        return 1
    note = write_side_note(src, dst, samples, rate)
    print(f"\nWrote {dst} ({dst.stat().st_size / 1e9:.2f} GB) and {note.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
