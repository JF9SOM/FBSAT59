"""Child process that runs the ARICA-2 team's image reconstruction script.

The script is downloaded by the user (it is not part of FBSAT59) and is written to
be edited by hand: the input file and the output folder are assignments at its top,
and it does its work as soon as it is run. This runner replaces those two lines in
memory (the file on disk is not changed), then executes the script with everything
it prints going to a log file.

It runs in a separate process: ``main.py`` hands over to :func:`main` when started
with :data:`FLAG` (a frozen build has no other Python interpreter), and a source
checkout runs this file directly. Only the standard library may be imported here.
"""

from __future__ import annotations

import contextlib
import re
import sys
import traceback
from pathlib import Path

FLAG = "--_fbsat59_arica2_restore"
PATH_VARIABLES = ("downlink_data_path", "result_save_dir")


def set_paths(source: str, data_path: str, result_dir: str) -> str:
    """*source* with the input file and output folder assignments replaced.

    Raises ValueError when either top-level assignment is not there (a version of
    the script this runner does not understand).
    """
    for name, value in zip(PATH_VARIABLES, (data_path, result_dir), strict=True):
        line = f"{name} = {value!r}"
        match = re.search(rf"^{name}[ \t]*=.*$", source, flags=re.MULTILINE)
        if match is None:
            raise ValueError(f"the program has no '{name} = ...' line")
        # Spliced, not re.sub: backslashes of Windows paths must stay as they are
        source = source[: match.start()] + line + source[match.end() :]
    return source


def run(script: str, data_path: str, result_dir: str, log_path: str) -> int:
    """Execute *script* on *data_path*; 0 unless it raised (it often ends quietly)."""
    with (
        open(log_path, "w", encoding="utf-8", errors="replace") as log,
        contextlib.redirect_stdout(log),
        contextlib.redirect_stderr(log),
    ):
        try:
            source = Path(script).read_text(encoding="utf-8-sig")
            code = compile(set_paths(source, data_path, result_dir), script, "exec")
            exec(code, {"__name__": "__main__", "__file__": script})
        except SystemExit:
            return 0  # the script stops this way when there is nothing to decode
        except BaseException:
            traceback.print_exc()
            return 1
    return 0


def main(argv: list[str]) -> int:
    """*argv* is ``[script, data file, result folder, log file]``."""
    if len(argv) != 4:
        return 2
    return run(*argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
