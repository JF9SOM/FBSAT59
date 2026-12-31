"""Locate the external Iridium decoder programs.

gr-iridium (``iridium-extractor``) lives in its own conda environment and
iridium-toolkit is a checkout of scripts; neither is linked into the
application.  ``FBSAT59_IRIDIUM_ENV`` / ``FBSAT59_IRIDIUM_TOOLKIT`` override the
default locations.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

_CONDA_ROOTS = ("radioconda", "miniforge3", "mambaforge", "miniconda3", "anaconda3")


@dataclass(frozen=True)
class IridiumTools:
    """The programs needed to decode an Iridium recording."""

    extractor: list[str]
    python: list[str]
    toolkit_dir: Path


def _programs_in(env: Path) -> tuple[Path, Path]:
    """Return the (python, iridium-extractor) paths inside a conda environment."""
    if sys.platform == "win32":
        return env / "python.exe", env / "Library" / "bin" / "iridium-extractor"
    return env / "bin" / "python", env / "bin" / "iridium-extractor"


def find_tools(home: Path | None = None) -> IridiumTools | None:
    """Return the decoder programs, or None when any of them is missing."""
    home = home or Path.home()
    env_override = os.environ.get("FBSAT59_IRIDIUM_ENV")
    envs = (
        [Path(env_override)]
        if env_override
        else [home / root / "envs" / "iridium" for root in _CONDA_ROOTS]
    )
    toolkit = Path(
        os.environ.get("FBSAT59_IRIDIUM_TOOLKIT") or home / "iridium-tools" / "iridium-toolkit"
    )
    if not (toolkit / "iridium-parser.py").is_file():
        return None
    for env in envs:
        python, extractor = _programs_in(env)
        if python.is_file() and extractor.is_file():
            return IridiumTools(
                extractor=[str(python), str(extractor)], python=[str(python)], toolkit_dir=toolkit
            )
    return None
