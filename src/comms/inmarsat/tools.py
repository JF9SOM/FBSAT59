"""Locate the external inmarsat-sniffer decoder.

The program (GPL-3.0) is a separate executable; none of its code is part of the
application.  ``FBSAT59_INMARSAT_SNIFFER`` overrides the default locations.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def find_sniffer(home: Path | None = None) -> Path | None:
    """Return the decoder executable, or None when it is not installed."""
    override = os.environ.get("FBSAT59_INMARSAT_SNIFFER")
    if override:
        path = Path(override)
        return path if path.is_file() else None
    home = home or Path.home()
    built = home / "inmarsat-tools" / "inmarsat-sniffer" / "build" / "inmarsat-sniffer"
    if built.is_file():
        return built
    found = shutil.which("inmarsat-sniffer")
    return Path(found) if found else None
