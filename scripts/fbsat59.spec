# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for FBSAT59.

Bundles:
  - src/main.py (entry point)
  - src/web/static/  (FastAPI static files)
  - locale/          (i18n .mo files)
  - src/data/community_transmitters.json
  - src/data/cities15000.tsv.gz  (offline GeoNames extract, CC BY 4.0)

Hamlib note:
  Linux  : collected from /opt/hamlib/4.7 or system path.
  macOS  : collected from Homebrew (brew install hamlib).
  Windows: DLLs pre-downloaded by CI into hamlib-win64/; Python binding
           copied to site-packages before this spec runs.
"""

import os
import sys
from pathlib import Path

block_cipher = None

# Repository root (one level up from scripts/)
ROOT = Path(SPECPATH).parent  # noqa: F821  (SPECPATH is injected by PyInstaller)
SRC = ROOT / "src"

# --------------------------------------------------------------------------- #
# Platform-specific Hamlib binary collection
# --------------------------------------------------------------------------- #
hamlib_binaries: list[tuple[str, str]] = []
soapy_binaries: list[tuple[str, str]] = []

if sys.platform == "win32":
    # CI places hamlib DLLs in hamlib-win64/bin/ relative to repo root
    hamlib_bin_dir = ROOT / "hamlib-win64" / "bin"
    if hamlib_bin_dir.exists():
        for dll in hamlib_bin_dir.glob("*.dll"):
            hamlib_binaries.append((str(dll), "."))

    # SoapySDR: core DLLs + Python binding bundled flat in ".";
    # device-module DLLs in "soapy_modules" (SOAPY_SDR_PLUGIN_PATH target).
    # Extracted from conda-forge packages by CI before this spec runs.
    _soapy_dir = ROOT / "soapy-win64"
    if _soapy_dir.exists():
        for _dll in (_soapy_dir / "bin").glob("*.dll"):
            soapy_binaries.append((str(_dll), "."))
        for _f in (_soapy_dir / "python").iterdir():
            soapy_binaries.append((str(_f), "."))
        for _dll in (_soapy_dir / "modules").glob("*.dll"):
            soapy_binaries.append((str(_dll), "soapy_modules"))

elif sys.platform == "darwin":
    # Homebrew hamlib dylibs
    brew_lib = Path("/opt/homebrew/lib")
    if not brew_lib.exists():
        brew_lib = Path("/usr/local/lib")
    for dylib in brew_lib.glob("libhamlib*.dylib"):
        hamlib_binaries.append((str(dylib), "."))

    # SoapySDR: core dylibs + Python binding bundled flat in "." (same
    # convention as the Hamlib dylibs above); device-module .so files in
    # "soapy_modules" (SOAPY_SDR_PLUGIN_PATH target). Extracted from
    # conda-forge (pinned to Python 3.11, matching this app's bundled
    # interpreter) and rpath-fixed by dylibbundler in CI before this spec
    # runs — see extract_soapy_conda_macos.py and the "Bundle SoapySDR for
    # macOS" / "Fix up SoapySDR dylib rpaths" CI steps.
    _soapy_macos_dir = ROOT / "soapy-macos"
    if _soapy_macos_dir.exists():
        for _f in (_soapy_macos_dir / "root").iterdir():
            soapy_binaries.append((str(_f), "."))
        for _so in (_soapy_macos_dir / "modules").glob("*.so"):
            soapy_binaries.append((str(_so), "soapy_modules"))

elif sys.platform == "linux":
    # When built in CI (or locally) with /opt/hamlib/4.7, collect the shared
    # libraries explicitly so they are bundled and not required on the end-user's system.
    _hamlib_lib = Path("/opt/hamlib/4.7/lib")
    if _hamlib_lib.exists():
        for _so in _hamlib_lib.glob("libhamlib*.so*"):
            if not _so.is_symlink():
                hamlib_binaries.append((str(_so), "."))
        # Also collect the versioned symlink target (libhamlib.so.4 → libhamlib.so.4.x.y)
        for _so in _hamlib_lib.glob("libhamlib.so.*"):
            hamlib_binaries.append((str(_so), "."))

# --------------------------------------------------------------------------- #
# Direwolf bundle (downloaded from direwolf-bundle release by CI)
# Placed at _MEIPASS root so find_direwolf() finds it as _MEIPASS/direwolf
# --------------------------------------------------------------------------- #
direwolf_binaries: list[tuple[str, str]] = []
_direwolf_dir = ROOT / "direwolf-bundle"
if _direwolf_dir.exists():
    _dw_exe = _direwolf_dir / ("direwolf.exe" if sys.platform == "win32" else "direwolf")
    if _dw_exe.exists():
        direwolf_binaries.append((str(_dw_exe), "."))
    if sys.platform == "win32":
        for _dll in _direwolf_dir.glob("*.dll"):
            direwolf_binaries.append((str(_dll), "."))
    elif sys.platform == "darwin":
        for _dylib in _direwolf_dir.glob("*.dylib"):
            direwolf_binaries.append((str(_dylib), "."))

# --------------------------------------------------------------------------- #
# ssdv bundle (downloaded from the ssdv-bundle release by CI; see build-ssdv.yml)
# The SSDV tab runs it as a separate program. Placed at _MEIPASS root so
# find_ssdv() finds it as _MEIPASS/ssdv[.exe]. ssdv is GPL-3.0: its licence text
# and source location ship next to it under licenses/ssdv/. The bundle also holds
# ssdv-dslwp (daniestevez/ssdv fork, GPL-3.0; find_ssdv_dslwp(), ASRTU-1 SSDV).
# --------------------------------------------------------------------------- #
ssdv_binaries: list[tuple[str, str]] = []
ssdv_datas: list[tuple[str, str]] = []
_ssdv_dir = ROOT / "ssdv-bundle"
if _ssdv_dir.exists():
    _ssdv_exe = _ssdv_dir / ("ssdv.exe" if sys.platform == "win32" else "ssdv")
    if _ssdv_exe.exists():
        ssdv_binaries.append((str(_ssdv_exe), "."))
        _ssdv_dslwp_exe = _ssdv_dir / ("ssdv-dslwp.exe" if sys.platform == "win32" else "ssdv-dslwp")
        if _ssdv_dslwp_exe.exists():
            ssdv_binaries.append((str(_ssdv_dslwp_exe), "."))
        for _note in ("COPYING", "COPYING-dslwp", "SOURCE.txt"):
            if (_ssdv_dir / _note).exists():
                ssdv_datas.append((str(_ssdv_dir / _note), "licenses/ssdv"))

# --------------------------------------------------------------------------- #
# libcodec2 bundle (downloaded from the codec2-bundle release by CI; see build-codec2.yml)
# Loaded by comms/voice/codec2.py with ctypes from _MEIPASS (the Digital Voice tab).
# libcodec2 is LGPL-2.1: its licence text and source location ship under licenses/codec2/.
# --------------------------------------------------------------------------- #
codec2_binaries: list[tuple[str, str]] = []
codec2_datas: list[tuple[str, str]] = []
_codec2_dir = ROOT / "codec2-bundle"
if _codec2_dir.exists():
    for _lib in _codec2_dir.glob("libcodec2*"):
        codec2_binaries.append((str(_lib), "."))
    for _note in ("COPYING", "SOURCE.txt"):
        if (_codec2_dir / _note).exists():
            codec2_datas.append((str(_codec2_dir / _note), "licenses/codec2"))

q65lib_binaries: list[tuple[str, str]] = []
_q65lib_dir = ROOT / "q65lib-bundle"
if _q65lib_dir.exists():
    if sys.platform == "win32":
        for _dll in _q65lib_dir.glob("*.dll"):
            q65lib_binaries.append((str(_dll), "."))
    elif sys.platform == "darwin":
        for _dylib in _q65lib_dir.glob("*.dylib"):
            q65lib_binaries.append((str(_dylib), "."))
    else:
        for _so in _q65lib_dir.glob("*.so"):
            q65lib_binaries.append((str(_so), "."))

ft8lib_binaries: list[tuple[str, str]] = []
_ft8lib_dir = ROOT / "ft8lib-bundle"
if _ft8lib_dir.exists():
    if sys.platform == "win32":
        for _dll in _ft8lib_dir.glob("*.dll"):
            ft8lib_binaries.append((str(_dll), "."))
    elif sys.platform == "darwin":
        for _dylib in _ft8lib_dir.glob("*.dylib"):
            ft8lib_binaries.append((str(_dylib), "."))
    else:
        for _so in _ft8lib_dir.glob("*.so"):
            ft8lib_binaries.append((str(_so), "."))

# --------------------------------------------------------------------------- #
# Collect binary-heavy packages that PyInstaller cannot auto-detect fully
# --------------------------------------------------------------------------- #
from PyInstaller.utils.hooks import collect_all  # noqa: E402

extra_datas: list[tuple[str, str]] = []
extra_binaries: list[tuple[str, str]] = []
extra_hidden: list[str] = []

for _pkg in (
    "scipy",
    "sounddevice",
    "lameenc",
    "onnxruntime",
    # Digital Voice speech-to-text (faster-whisper): CTranslate2 ships native libraries
    "faster_whisper",
    "ctranslate2",
    "tokenizers",
    "huggingface_hub",
    "av",
):
    try:
        _d, _b, _h = collect_all(_pkg)
        extra_datas += _d
        extra_binaries += _b
        extra_hidden += _h
    except Exception:
        pass

# --------------------------------------------------------------------------- #
# Data files
# --------------------------------------------------------------------------- #
datas = [
    # Web UI static files
    (str(SRC / "web" / "static"), "web/static"),
    # i18n compiled catalogs
    (str(ROOT / "locale"), "locale"),
    # Community frequency database
    (str(SRC / "data" / "community_transmitters.json"), "data"),
    # Telemetry tab: per-satellite field definitions (decoder._formats_dir() looks here)
    (str(SRC / "data" / "telemetry_formats"), "data/telemetry_formats"),
    # satyaml definitions for satellites gr-satellites' own catalog lacks (Telemetry tab)
    (str(SRC / "data" / "gr_satellites_extra"), "data/gr_satellites_extra"),
    # satyaml definitions that replace gr-satellites' own entry (e.g. UmKA-1: 9600 baud only)
    (str(SRC / "data" / "gr_satellites_override"), "data/gr_satellites_override"),
    # Offline GeoNames city extract for the APRS Plain view's "near <city>"
    (str(SRC / "data" / "cities15000.tsv.gz"), "data"),
    # App icon PNGs (used by Qt window icon at runtime on all platforms)
    (str(ROOT / "assets"), "assets"),
    # Version file written by CI before pyinstaller runs (used by _get_version())
    (str(SRC / "version.txt"), "."),
    # FBSAT59's own license (GPL-2.0), shipped next to the bundled libraries' notices
    (str(ROOT / "LICENSE"), "licenses/fbsat59"),
]

# Collect certifi CA bundle (cacert.pem) so httpx HTTPS works in the bundle.
try:
    import certifi as _certifi

    datas.append((_certifi.where(), "certifi"))
except Exception:
    pass

# Collect Skyfield package data (built-in leap-second / time-scale tables).
try:
    import skyfield as _skyfield

    _sf_dir = Path(_skyfield.__file__).parent
    for _sf_data_dir in ["data"]:
        _sf_path = _sf_dir / _sf_data_dir
        if _sf_path.is_dir():
            datas.append((str(_sf_path), f"skyfield/{_sf_data_dir}"))
except Exception:
    pass

# --------------------------------------------------------------------------- #
# Hidden imports (dynamic loaders that PyInstaller cannot auto-detect)
# --------------------------------------------------------------------------- #
hidden_imports = [
    # TX audio output (comms/qt_audio_out.py imports it lazily)
    "PySide6.QtMultimedia",
    # uvicorn workers / reload
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    # FastAPI / Starlette
    "starlette.routing",
    "starlette.staticfiles",
    "starlette.middleware",
    "starlette.middleware.cors",
    # Skyfield
    "skyfield",
    "skyfield.api",
    "skyfield.data",
    "skyfield.iokit",
    # Pydantic v2 core
    "pydantic",
    "pydantic.deprecated",
    "pydantic_core",
    # APScheduler
    "apscheduler",
    "apscheduler.schedulers.background",
    "apscheduler.triggers.interval",
    # zeroconf
    "zeroconf",
    "zeroconf._services",
    # qrcode
    "qrcode",
    "qrcode.image.pil",
    # Shapely
    "shapely",
    "shapely.geometry",
    # BeautifulSoup
    "bs4",
    # PySide6 extras used at runtime
    "PySide6.QtCharts",
    "PySide6.QtSvg",
    "PySide6.QtPrintSupport",
    # Alembic (DB migrations)
    "alembic",
    "alembic.config",
    "alembic.runtime",
    "alembic.runtime.migration",
    # SSL CA bundle (required for httpx HTTPS on macOS/Windows bundles)
    "certifi",
    # Used only by the ARICA-2 image program the user downloads (run by
    # comms.arica2.script_runner), so PyInstaller cannot see these imports
    "csv",
    "math",
    "PIL.Image",
    "PIL.ImageDraw",
    "PIL.ImageFont",
    "PIL.ImageOps",
    "PIL.JpegImagePlugin",
    "PIL.PngImagePlugin",
]

# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #
a = Analysis(
    [str(SRC / "main.py")],
    pathex=[str(SRC)],
    binaries=hamlib_binaries
    + soapy_binaries
    + direwolf_binaries
    + ssdv_binaries
    + codec2_binaries
    + q65lib_binaries
    + ft8lib_binaries
    + extra_binaries,
    datas=datas + extra_datas + ssdv_datas + codec2_datas,
    hiddenimports=hidden_imports + extra_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "IPython",
        "jupyter",
        "notebook",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)  # noqa: F821

# --------------------------------------------------------------------------- #
# Executable
# --------------------------------------------------------------------------- #
# Platform-specific icon path
_icon_dir = ROOT / "assets"
if sys.platform == "win32":
    _exe_icon = str(_icon_dir / "icon.ico") if (_icon_dir / "icon.ico").exists() else None
elif sys.platform == "darwin":
    _exe_icon = str(_icon_dir / "icon.icns") if (_icon_dir / "icon.icns").exists() else None
else:
    _exe_icon = str(_icon_dir / "icon_256.png") if (_icon_dir / "icon_256.png").exists() else None

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="fbsat59",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # GUI app — no terminal window on Windows/macOS
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_exe_icon,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="fbsat59",
)

# macOS: also build an .app bundle
if sys.platform == "darwin":
    # version.txt is written by CI (`echo "$VERSION" > src/version.txt`)
    # right before this spec runs, same file main.py reads at runtime via
    # _get_version(). Falls back to "0.0.0-dev" for local/dev builds where
    # that CI step never ran.
    _version_file = SRC / "version.txt"
    _bundle_version = _version_file.read_text().strip() if _version_file.exists() else "0.0.0-dev"

    app = BUNDLE(  # noqa: F821
        coll,
        name="FBSAT59.app",
        icon=_exe_icon,
        bundle_identifier="org.fbsat59",
        info_plist={
            "NSPrincipalClass": "NSApplication",
            "NSHighResolutionCapable": True,
            "CFBundleShortVersionString": _bundle_version,
            "NSMicrophoneUsageDescription": (
                "FBSAT59 needs microphone access to receive audio from the "
                "connected radio/SDR sound card (APRS, FT4, Q65, SSTV, CW, "
                "telemetry decoding)."
            ),
        },
    )
