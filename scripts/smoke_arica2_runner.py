"""CI check: a built FBSAT59 can run the ARICA-2 image program the user downloads.

PyInstaller cannot see what that program imports, so a build that misses one of the
modules only fails on the user's machine. This starts the built executable the way
the SSTV / SSDV tab does, with a stand-in program that uses the same imports.

Usage: python scripts/smoke_arica2_runner.py <command that starts FBSAT59> ...
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

FLAG = "--_fbsat59_arica2_restore"

PROGRAM = """\
import re
import os
from datetime import datetime, timezone
import csv
from PIL import Image, ImageDraw, ImageOps
import math

downlink_data_path = r""
result_save_dir = fr""

with open(os.path.join(result_save_dir, "out.csv"), "w", newline="", encoding="utf-8") as f:
    csv.writer(f).writerow([math.ceil(1.5), datetime.now(timezone.utc)])
jpg = os.path.join(result_save_dir, "out.jpg")
Image.new("RGB", (64, 48), "navy").save(jpg)
framed = ImageOps.expand(Image.open(jpg), border=(0, 0, 0, 100), fill="white")
ImageDraw.Draw(framed).text((5, 60), "packets 1~25", fill="red")
framed.save(os.path.join(result_save_dir, "out.png"))
print("smoke test passed")
"""


def main(argv: list[str]) -> int:
    """Run the stand-in program through *argv*; 0 when it produced its files."""
    if not argv:
        print(__doc__)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        program = folder / "program.py"
        program.write_text(PROGRAM, encoding="utf-8")
        data = folder / "data.txt"
        data.write_text("", encoding="utf-8")
        log = folder / "log.txt"
        done = subprocess.run(
            [*argv, FLAG, str(program), str(data), str(folder), str(log)],
            timeout=180,
            check=False,
        )
        text = log.read_text(encoding="utf-8") if log.exists() else "(no log)"
        print(text)
        ok = done.returncode == 0 and (folder / "out.png").exists()
        print(f"exit code {done.returncode}: {'OK' if ok else 'FAILED'}")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
