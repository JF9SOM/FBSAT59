#!/usr/bin/env python3
"""Plot the wideband power of an IQ recording against time (and the satellite elevation).

A wide, weak signal such as OrigamiSat-2's 500 kbps BPSK (1.5 MHz wide) cannot be seen
in a waterfall, but it lifts the level of its whole band a little. This averages the
level of a signal band and of a reference band once a second, so the start and end of
a transmission show up as steps.

    python scripts/iq_band_power.py REC.iq.wav --signal 0 700 --ref 800 950 \\
        --tx-start 15:14:54 --tx-minutes 10

Bands are |offset| ranges in kHz from the file centre (both sidebands). For a 2 MHz
recording use --signal 0 700 (the signal) and --ref 800 950 (noise only). The tx start
is JST; the file's own start time is read from its name (UTC). Writes REC.bandpower.png
(if matplotlib is installed) and REC.bandpower.csv next to the recording.
See src/sdr/band_power.py for what the level means.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sdr.band_power import BandPowerSeries, band_power_series, window_step  # noqa: E402
from sdr.file_device import parse_start_time_from_filename  # noqa: E402

JST = timezone(timedelta(hours=9))


def _elevations(norad: int, start: datetime, times_s: np.ndarray) -> np.ndarray | None:
    """Satellite elevation (deg) per time from the app's TLE and station; None if unavailable."""
    try:
        import json

        from skyfield.api import EarthSatellite, load, wgs84

        from data.database import get_db_path

        conn = sqlite3.connect(str(get_db_path()))
        tle = conn.execute(
            "SELECT line1, line2 FROM tle_data WHERE norad_cat_id = ?", (norad,)
        ).fetchone()
        loc = conn.execute(
            "SELECT value FROM app_settings WHERE key='observer_location'"
        ).fetchone()
        conn.close()
        if tle is None or loc is None:
            return None
        q = json.loads(loc[0])
        ts = load.timescale()
        sat = EarthSatellite(tle[0], tle[1], str(norad), ts)
        me = wgs84.latlon(
            q["latitude_deg"], q["longitude_deg"], elevation_m=q.get("elevation_m", 0)
        )
        out = []
        for t in times_s:
            when = ts.from_datetime(start + timedelta(seconds=float(t)))
            out.append((sat - me).at(when).altaz()[0].degrees)
        return np.array(out)
    except Exception as exc:  # the plot is still useful without it
        print(f"(elevation unavailable: {exc})", file=sys.stderr)
        return None


def _tx_window(
    arg_start: str | None, minutes: float, file_start: datetime
) -> tuple[float, float] | None:
    """The (start, end) of the transmission in seconds from the file start."""
    if not arg_start:
        return None
    hh, mm, ss = (int(v) for v in arg_start.split(":"))
    local = file_start.astimezone(JST).replace(hour=hh, minute=mm, second=ss, microsecond=0)
    start = (local - file_start).total_seconds()
    return start, start + minutes * 60.0


def _plot(
    path: Path, res: BandPowerSeries, elev: np.ndarray | None, tx: tuple[float, float] | None
) -> Path | None:
    """Write the PNG; None if matplotlib is not installed."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    fig, ax = plt.subplots(figsize=(11, 5))
    ax.plot(res.times_s, res.signal_db, label="signal band", lw=1.2)
    ax.plot(res.times_s, res.ref_db, label="reference band", lw=1.2)
    ax.set_xlabel("seconds from the start of the file")
    ax.set_ylabel("level (dB)")
    if tx:
        ax.axvspan(tx[0], tx[1], color="orange", alpha=0.15, label="expected transmission")
    if elev is not None:
        ax2 = ax.twinx()
        ax2.plot(res.times_s, elev, color="gray", ls="--", lw=0.8)
        ax2.set_ylabel("elevation (deg)")
        ax2.set_ylim(0, 90)
    ax.legend(loc="upper left")
    ax.grid(alpha=0.3)
    out = path.with_name(re.sub(r"\.iq\.wav$|\.wav$", "", path.name) + ".bandpower.png")
    fig.tight_layout()
    fig.savefig(out, dpi=120)
    return out


def main() -> int:
    """Run the analysis; returns the process exit code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("wav", type=Path)
    ap.add_argument("--signal", type=float, nargs=2, default=[0.0, 700.0], metavar=("LO", "HI"))
    ap.add_argument("--ref", type=float, nargs=2, default=[800.0, 950.0], metavar=("LO", "HI"))
    ap.add_argument("--step", type=float, default=1.0, help="seconds per point (default 1)")
    ap.add_argument("--duty", type=float, default=0.25, help="fraction of each step analysed")
    ap.add_argument("--tx-start", help="expected transmission start, JST HH:MM:SS")
    ap.add_argument("--tx-minutes", type=float, default=10.0)
    ap.add_argument(
        "--norad", type=int, help="satellite for the elevation overlay (default: file name)"
    )
    args = ap.parse_args()

    wav: Path = args.wav.expanduser()
    start = parse_start_time_from_filename(wav.name)
    last = [-1]

    def show(frac: float) -> None:
        pct = int(frac * 100)
        if pct != last[0]:
            last[0] = pct
            print(f"\r{pct:3d}%", end="", flush=True)

    res = band_power_series(
        wav,
        tuple(args.signal),
        tuple(args.ref),
        args.step,
        args.duty,
        show,
    )
    print()
    csv = wav.with_name(re.sub(r"\.iq\.wav$|\.wav$", "", wav.name) + ".bandpower.csv")
    elev = None
    norad = args.norad
    if norad is None:
        m = re.match(r"(\d+)_", wav.name)
        norad = int(m.group(1)) if m else None
    if start is not None and norad is not None:
        elev = _elevations(norad, start.astimezone(UTC), res.times_s)
    with open(csv, "w", encoding="utf-8") as fh:
        fh.write("t_s,signal_db,ref_db,elevation_deg\n")
        for i, t in enumerate(res.times_s):
            e = f"{elev[i]:.2f}" if elev is not None else ""
            fh.write(f"{t:.1f},{res.signal_db[i]:.3f},{res.ref_db[i]:.3f},{e}\n")
    print(f"Wrote {csv}")

    tx = _tx_window(args.tx_start, args.tx_minutes, start) if start else None
    if tx:
        for name, series in (
            ("signal band", res.signal_db),
            ("reference band", res.ref_db),
            ("signal - reference", res.signal_db - res.ref_db),
        ):
            r = window_step(res.times_s, series, *tx)
            if r is not None:
                print(
                    f"{name}: inside the transmission window minus outside = "
                    f"{r.delta_db:+.2f} dB (+-{r.sigma_db:.2f}, {r.significance:.1f} sigma)"
                )
        print(
            'A real signal lifts the signal band and "signal - reference", not the reference band.\n'
            'Both bands drift together (receiver noise): judge by "signal - reference".'
        )
    png = _plot(wav, res, elev, tx)
    print(f"Wrote {png}" if png else "matplotlib is not installed: only the CSV was written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
