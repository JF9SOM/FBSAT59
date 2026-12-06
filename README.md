# FBSAT59

🌐 [日本語](README.ja.md) | English

**Integrated satellite communications software for radio amateurs**

[![CI](https://github.com/JF9SOM/fbsat59/actions/workflows/ci.yml/badge.svg)](https://github.com/JF9SOM/fbsat59/actions)
[![Release](https://img.shields.io/github/v/release/JF9SOM/fbsat59)](https://github.com/JF9SOM/fbsat59/releases/latest)
[![License: GPL v2](https://img.shields.io/badge/License-GPL%20v2-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://python.org)

FBSAT59 is a modern, feature-rich satellite communications application for
amateur radio operators. Alongside satellite tracking and Doppler correction,
it packs in major digital communication modes — FT4, APRS, image reception
(SSTV/SSDV, HRPT/LRPT), and more — all in one application.

> ### 🌍 World's first: ADC — Audio Doppler Correction for FT4
> FBSAT59 is the **world's first** satellite tracking application with **ADC (Audio Doppler Correction)**.
> A CAT-controlled transceiver cannot follow a satellite's Doppler shift closely enough within FT4's
> 7.5-second periods, which makes QSOs around TCA difficult. ADC corrects the remainder in software on the audio itself, quickly and smoothly, so
> FT4 satellite QSOs work with an ordinary rig and a sound card — no SDR required. In an offline replay of a real RS-44 pass, ADC RX decoded
> 71 messages where an uncorrected receiver decoded almost none. See
> [FT4 ADC — status by rig](#ft4-adc-audio-doppler-correction--status-by-rig).

---

| Feature | FBSAT59 |
|---------|-------------------|
| Platform | Desktop + **browser access from phones/tablets on the same LAN** |
| Radio control | **Built-in Hamlib** (700+ radios) — select your rig in the GUI |
| SDR support | **HackRF / RTL-SDR via SoapySDR** — spectrum, demodulation, IQ recording |
| Doppler correction | **Frequency + mode + CTCSS/DCS tone** set automatically |
| Dual-rig | **Rig 1 + Rig 2** — SDR dongle can be assigned as a rig |
| Satellite frequency DB | SATNOGS auto-sync + **add/edit entries from the GUI** |
| TLE updates | **Multi-source auto-update with quality scoring** |
| Pass prediction | **Graphical pass chart + sky radar + footprint on world map** |
| Rotator control | **Built-in Hamlib rotator — select from GUI, no rotctld needed** |
| Supported OS | **Linux, Windows, macOS, Raspberry Pi** |

> ⚠️ **Windows minimum version: Windows 8.1 or later (Windows 10/11 recommended).**
> Plain Windows 8 (without the 8.1 update) is **not supported** and will fail to start
> with a missing DLL error — the bundled Python 3.11 runtime requires Universal C Runtime
> components that are only present on Windows 8.1 and later. There is no workaround on the
> software side; please upgrade Windows to 8.1 or newer.

---

## Key Features

### Desktop UI (Qt6)
- **Dashboard** — zoomed world map + radar + live status bar in one view
- **World map** with satellite footprints, ground tracks, and dot-click selection
- **Radar (sky view)** — north-up, AOS/LOS times, multi-satellite colour-coded
- **Pass chart** — graphical elevation curve with quality colour coding (excellent/good/fair/low)
- **Group Pass Chart** — multi-satellite pass overview with hover tooltips
- **Upcoming Passes** — target or group search, calendar picker, CSV export
- **Radio Control** — Doppler correction, mode/CTCSS auto-set, transponder list; **CW toggle button** (one-click CW-U/CW-L on USB/LSB transponders, reverts to original mode with a second click); **frequency preset** (DL/UL written to rig at transponder selection so frequencies are correct before pressing Connect)
- **SDR Control** — real-time spectrum analyser, NFM/USB/LSB/CW demodulation, IQ recorder, passband tuning with transponder lock
- **Autotrack/Record** — automatic sequential satellite tracking with scheduled timer (start/stop time), auto rig+rotator connect at AOS / disconnect at LOS, automatic SDR audio/IQ recording between AOS and LOS, and **METEOR / HRPT auto-reception** (starts SatDump at AOS, stops at LOS)
  - Satellite picker with live text-search filter (type to narrow down the full satellite list)
- **AOS/LOS desktop notifications** (Linux: notify-send / macOS: osascript / Windows: PowerShell)
- **Radio audio recording** — record the rig's receive audio to MP3 and play recordings back (optionally feeding them to the digital-mode tabs for decoding)
- **Tools menu** — your own list of satellite-related web sites (default: Hams.at, Sked Prediction)
- **AMSAT filters** — Operational, In Testing and TLM/Beacon-only satellite lists

### METEOR / HRPT Weather Satellite Reception
Access via the **METEOR / HRPT** tab (opened from Radio Control when a matching transponder is selected, or manually from the menu).

Receives weather satellite imagery via [SatDump](https://github.com/SatDump/SatDump) running as a subprocess.

| Satellite | Mode | Frequency | SDR required |
|---|---|---|---|
| METEOR-M N2-3 | LRPT | 137.9 MHz | RTL-SDR / HackRF |
| METEOR-M N2-4 | LRPT | 137.9 MHz | RTL-SDR / HackRF |
| METEOR-M N2-3 | HRPT | 1700.0 MHz | HackRF + dish + LNA |
| METEOR-M N2-4 | HRPT | 1700.0 MHz | HackRF + dish + LNA |
| NOAA 18 | HRPT | 1707.0 MHz | HackRF + dish + LNA |
| NOAA 19 | HRPT | 1698.0 MHz | HackRF + dish + LNA |
| Metop-B | HRPT | 1701.3 MHz | HackRF + dish + LNA |
| Metop-C | HRPT | 1701.3 MHz | HackRF + dish + LNA |

- **[SDR Connect]** reads your SDR settings from Rig Settings and connects automatically
- A dedicated **Gain** box in the METEOR tab sets the RF gain manually (automatic gain is not offered: it produces false locks)
- Live waterfall during reception, and a viewer for past reception folders
- **[📋 Log]** opens a floating log window showing SatDump stdout/stderr
- **Autotrack integration** — enable "METEOR / HRPT Reception" in the Autotrack/Record dialog to start SatDump automatically at AOS and stop at LOS
  - The **satellite** in your Autotrack list must match the satellite you want to receive (determines AOS/LOS timing)
  - The transponder choice does not affect SatDump reception (SatDump uses its own fixed frequency)

### Communications (Digital Modes)
Access via the **Communications** menu (between Radio and Autotrack/Record). Each mode opens as a closeable non-resident tab.

- **APRS** — receive and decode AX.25/APRS packets (1200/4800/9600 baud) via Direwolf (TCP KISS) with a Rig + sound card, or via the built-in demodulators when an SDR is connected (including a coherent MSK detector for 4800/9600 baud GMSK satellites). The log can switch between plain-language and raw packet views. Send APRS messages and position beacons (PTT via CAT). Received position packets appear as cyan ▲ pins on the Dashboard map. Callsign, SSID, and via path are saved. ADIF export.
- **Message Box/Digipeater** — AX100 digipeater (e.g. MARMOTSat) and the ARICA-2 message box (4800 baud GMSK: upload/confirm/parrot/download). SDR receive, rig + sound-card transmit, with an uplink-window helper that detects the end of the CW beacon.
- **Telemetry** — receive and decode AX.25 telemetry frames from amateur satellites. Two receive modes:
  - **Bell 202 AFSK** — built-in 1200 baud demodulator (SDR) or Direwolf (rig + sound card). Satellite picker shows the 12 satellites with built-in binary format definitions (ISS, JO-97, RS-44, MO-122, etc.). Raw hex display for all others. SDR auto-connects on Start.
  - **gr-satellites** — if [gr-satellites](https://github.com/daniestevez/gr-satellites) is installed, forwards raw IQ from the SDR to a `gr_satellites` subprocess via UDP. Supports 330+ satellites. SDR auto-connects on Start.
  - Selecting a satellite in either picker automatically syncs the main satellite list and switches Radio Control to the correct telemetry/beacon transponder frequency. CSV export.
- **SSTV / SSDV** — receive SSTV images (Robot36 and PD120 -- the modes satellites use; the HF modes Martin and Scottie are not supported) and SSDV packets (AX.25 or gr-satellites modes) from amateur satellites (e.g. ISS 145.800 MHz PD120 or 437.550 MHz Robot36). Works with SDR audio or a rig sound card. Auto-opens when a transponder description contains "SSTV", "SSDV", or "IMAGING".
- **FT4** — encode and decode FT4 using the built-in ft8_lib (ctypes — no WSJT-X required). Transmit via Rig + PTT, with a docked click-to-set-TX-frequency waterfall, TX/RX Doppler handling (**ADC — Audio Doppler Correction**, see below), TX level in dB and a tune tone. QSOs are auto-logged at RR73. Auto-opens for RS-44, JO-97, MO-122, and other FT4-active satellites. LoTW-compatible ADIF export.
- **Q65** — EME (Earth-Moon-Earth) weak-signal digital mode. Decode via libq65 (built from WSJT-X source; pre-built bundles available via **Help → Q65 Library Installation**). Encode and transmit in pure Python — no libq65 required for TX. QSO state machine (IDLE→CALLING→EXCHANGE→CONFIRM→LOGGED) with PTT via CAT and Doppler freeze during transmission. Submodes A–E, periods 15/30/60 s. ADIF export.
- **UDP log broadcast** — optionally sends one ADIF record per logged QSO (FT4, Q65, confirmed APRS message exchanges) to a configurable host:port (default `127.0.0.1:2333`) over UDP, compatible with lightweight log-relay tools such as wavelog-gate and JT-Linker (not the WSJT-X binary UDP protocol used by JTAlert/GridTracker). Enable and set the destination in **File → General Settings → Logging** — the host can be another machine on the LAN. APRS QSOs are logged with `MODE=PKT` and a nominal `599/599` signal report (APRS has no report exchange) for eQSL/LoTW compatibility.
- **Help → Direwolf Installation…** — detect, install, or update Direwolf on all platforms
- **Help → gr-satellites…** — detect gr-satellites installation and show install instructions (apt / brew / pip)

### Mobile Browser UI
Access from any smartphone or tablet on your local network — no app install needed.

- **Tracking tab** — satellite list with live EL/AZ/Range + radar
- **Antenna tab** — large AZ/EL readout, pass progress bar, transponder cards, remote RIG connect/disconnect
- **Pass Prediction tab** — upcoming passes per satellite
- **Group Pass tab** — search and display passes for a group
- **Compass-linked radar** on Android (auto-rotates with device orientation)

### Radio / Rotator Control
- Hamlib 4.7.2 built-in — no separate rigctld needed
- NET Control mode (rigctld/rotctld compatible) for existing setups
- Dual-rig: Rig 1 + Rig 2 independent control (e.g. IC-9700 + HackRF)
- Inverted transponder support with passband tuning
- Rotator catch-up with predictive lead targeting, automatic slew-speed measurement, pre-positioning to the next AOS, and a selectable update cycle; a red "Not connected" is shown when the rotator does not answer

### Data Management
- **SATNOGS** transmitter DB auto-sync (refreshed at startup when older than 7 days; **Satellite → Fetch Transmitter Database** to refresh on demand)
- **Community frequency DB** — FT4 calling frequencies and other conventions not in SATNOGS
- **TLE multi-source**: CelesTrak Amateur/CubeSat/Weather/Earth-Obs/Science/Stations, SATNOGS TLE API, manual entry
- TLE quality scoring: excellent (<6 h) / good (<24 h) / fair (<72 h) / poor
- Provisional NORAD IDs (90000-series) auto-resolved to real IDs
- Manual TLE and transponder entries — never overwritten by auto-sync
- Custom Favourite groups (configurable names, up to N groups)

### Auto Fetch Schedule

FBSAT59 fetches TLE and transponder data automatically in the background.
**Manual updates are not normally required.**
Use manual sync only when you need the very latest data immediately (e.g. right before a pass of a newly launched satellite).

| Data | Interval |
|---|---|
| Space Stations (ISS, CSS…) | every **1 hour** |
| Amateur Satellites | every **2 hours** |
| CubeSats | every **4 hours** |
| Weather Satellites | every **6 hours** |
| Earth Observation / Science | every **12 hours** |
| Provisional TLEs (NORAD ≥ 90000) | every **12 hours** |
| Active TLE fallback (NORAD 10000–89999) | every **24 hours** |
| AMSAT operational status / upcoming satellites | every **24 hours** |
| SatNOGS transmitter database | when older than **7 days** (checked at startup) |

SATNOGS transponder data is fetched automatically on first launch and again at startup when it is older than 7 days.
Use **Satellite → Fetch Transmitter Database** to refresh it manually if needed.
A summary is also available in the app under **Help → Auto Fetch Rules**.

### In-app Updaters
- **Help → Check for Updates** — downloads and installs the latest release automatically
- **Help → Hamlib Update** — upgrades the bundled Hamlib without reinstalling the app

---

## Installation

### Windows

Requires **Windows 8.1 or later** (Windows 10/11 recommended). Plain Windows 8 is not
supported and will fail to launch with a missing DLL error (see note above).

Download `FBSAT59-Setup.exe` from the
[Releases](https://github.com/JF9SOM/fbsat59/releases/latest) page
and run the installer.

### macOS

**Apple Silicon (M1 or later) only** — the macOS build does not run on Intel Macs.

Download `FBSAT59.dmg` from the
[Releases](https://github.com/JF9SOM/fbsat59/releases/latest) page,
open it, and drag the app to Applications.

### Linux (AppImage)

```bash
# Download and make executable
chmod +x FBSAT59-*.AppImage
./FBSAT59-*.AppImage
```

### Linux (from source — Ubuntu/Debian)

```bash
# 1. System packages
sudo apt install python3.11 python3-pip libhamlib-dev python3-hamlib \
                 libpulse0 libxkbcommon0 libxext6 libxrandr2 libdrm2 libva2 libva-drm2 \
                 python3-soapysdr soapysdr-module-rtlsdr soapysdr-module-hackrf

# 2. Clone
git clone https://github.com/JF9SOM/fbsat59.git
cd fbsat59

# 3. Python virtual environment
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e .

# 4. USB radio permissions (udev rule)
sudo cp scripts/99-fbsat59.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo usermod -aG dialout $USER
# Log out and back in to apply group membership

# 5. Run
python -m src.main
```

---

## SDR Quick Start

1. Connect your SDR device (HackRF One, RTL-SDR, etc.)
2. Open **Radio → Rig Settings → SDR Settings**
3. Click **Enumerate** to detect devices
4. Select your device, set sample rate and gain, assign to Rig 1 or Rig 2
5. Click **Connect** — the **SDR Control** tab becomes active
6. Select a satellite and transponder — mode is set automatically

### SDR — Platform Support

| Platform | SDR support |
|----------|-------------|
| **Windows** | ✅ RTL-SDR, HackRF One (ctypes direct — WinUSB driver via Zadig required) |
| **Linux** | ✅ All SoapySDR-compatible devices (system package install) |
| **macOS** | ✅ RTL-SDR, HackRF One, Airspy, Airspy HF+, Remote SDR — bundled, no install needed |

**Windows** — On Windows, SoapySDR is fundamentally incompatible with WinUSB drivers
and cannot open devices reliably. RTL-SDR and HackRF bypass SoapySDR entirely and
communicate directly with the device DLL (`librtlsdr.dll` / `hackrf.dll`) via ctypes.
**Both RTL-SDR and HackRF require a one-time WinUSB driver setup with Zadig.**
Airspy, Airspy HF+, and ADALM-Pluto are **not supported on Windows**.

> ⚠️ **Windows Zadig setup (RTL-SDR and HackRF)**
> 1. Plug in your device.
> 2. Download and run [Zadig](https://zadig.akeo.ie/) (free).
> 3. In Zadig: **Options → List All Devices**, select your device
>    (RTL-SDR: *Bulk-In, Interface 0* / HackRF: *Hackrf One*).
>    Set driver to **WinUSB** → click **Install Driver**.
>    **Do NOT select libusbK** — it causes device detection failures.
> 4. Restart FBSAT59.
>
> See also **Help → SDR Device Installation** for step-by-step guidance.

**macOS** — RTL-SDR, HackRF One, Airspy, and Airspy HF+ are bundled directly in the
app — no installation needed (confirmed working with RTL-SDR on real hardware).
Remote SDR (the `SoapyRemote` client, for connecting to an SDR on another machine on
the network) is bundled as well. If you'd rather use your own Homebrew install, it
still works as a fallback:
```bash
brew install soapysdr soapyrtlsdr soapyhackrf soapyairspy
```

**Linux** — install via apt:
```bash
sudo apt install python3-soapysdr soapysdr-module-rtlsdr soapysdr-module-hackrf \
                 soapysdr-module-airspy
```

> Other SoapySDR-compatible devices (LimeSDR, etc.) may work on Linux/macOS
> if the corresponding module is installed, but are not bundled on Windows.

> **SDRplay (RSP1, RSP2, RSPdx, etc.)** — Not bundled on any platform because SoapySDRPlay3
> depends on the proprietary SDRplay API library, which cannot be redistributed.
>
> To use an SDRplay device (all platforms):
> 1. Install the **SDRplay API** from [sdrplay.com/downloads](https://www.sdrplay.com/downloads/)
>    (Windows/macOS installer or Linux `.run` script)
> 2. Install **SoapySDRPlay3**:
>    - Linux: `sudo apt install soapysdr-module-sdrplay3`
>    - macOS: build from source or `conda install -c conda-forge soapysdr-module-sdrplay3`
>    - Windows: build from [github.com/pothosware/SoapySDRPlay3](https://github.com/pothosware/SoapySDRPlay3) or use conda
> 3. Restart this software — your device will be detected automatically via SoapySDR.

> **ADALM-Pluto (PlutoSDR)** — Not bundled on any platform (Windows CI build was unstable;
> Linux/macOS users must install manually). Available on all platforms via package managers.
>
> **How PlutoSDR networking works:** when connected via USB, PlutoSDR creates a virtual Ethernet
> adapter. No special driver (Zadig / WinUSB) is needed on any platform. The device is reachable
> at IP address **192.168.2.1**.
>
> To use ADALM-Pluto (all platforms):
> 1. Connect PlutoSDR via USB (the USB network adapter is installed automatically).
> 2. Install **libiio**:
>    - Linux: `sudo apt install libiio-dev`
>    - macOS: `brew install libiio`
>    - Windows: installer from [github.com/analogdevicesinc/libiio/releases](https://github.com/analogdevicesinc/libiio/releases)
> 3. Install **SoapyPlutoSDR**:
>    - Linux: `sudo apt install soapysdr-module-plutosdr`
>    - macOS: `brew install soapyplutosdr` or `conda install -c conda-forge soapysdr-module-plutosdr`
>    - Windows: `conda install -c conda-forge soapysdr-module-plutosdr` or build from [github.com/pothosware/SoapyPlutoSDR](https://github.com/pothosware/SoapyPlutoSDR)
> 4. Restart this software — PlutoSDR will be detected automatically.

---

## Architecture

```
fbsat59/
├── src/
│   ├── core/     # Satellite engine (Skyfield) — elevation, Doppler, pass prediction
│   ├── ui/       # PySide6 Qt6 desktop UI
│   ├── web/      # FastAPI + WebSocket (LAN browser access on port 8080)
│   ├── rig/      # Hamlib radio/rotator control + SdrRigAdapter
│   ├── sdr/      # SoapySDR backend — device, pipeline, demodulator, recorder
│   ├── comms/    # Digital communications — APRS, Direwolf, Bell 202 AFSK, AX.25, FT4, Q65
│   ├── data/     # TLE/SATNOGS sync, SQLite DB, manual entries
│   └── i18n/     # Internationalization (gettext-based)
├── locale/
│   ├── en/LC_MESSAGES/   # English strings
│   └── ja/LC_MESSAGES/   # Japanese strings
└── tests/
```

On startup:
1. Qt6 main window launches
2. FastAPI/uvicorn starts in a background thread (port 8080)
3. `DataSyncManager` fetches TLE and SATNOGS data if stale
4. Status bar shows the LAN URL and a QR-code button for mobile access

---

## Development Setup

```bash
pip install -e ".[dev]"

# Format
ruff format src/ tests/

# Lint
ruff check src/ tests/

# Type check
mypy --strict src/

# Tests (run only test_rig.py locally — full suite may be slow on low-power hardware)
python -m pytest tests/test_rig.py -q

# Recompile translations after editing .po files
msgfmt locale/ja/LC_MESSAGES/fbsat59.po \
      -o locale/ja/LC_MESSAGES/fbsat59.mo
```

See [CLAUDE.md](CLAUDE.md) for the full architecture reference used during development.
End-user documentation lives in [docs/user-guide/](docs/user-guide/en/index.md) (English) and [docs/user-guide/ja/](docs/user-guide/ja/index.md) (日本語).

---

## Hardware Verified

| Device | Type | Windows | Linux/macOS | Notes |
|--------|------|---------|-------------|-------|
| Yaesu FTX-1F | Transceiver | ✓ | ✓ | Hamlib 4.7.1 model 1051, NET Control, Doppler |
| Yaesu FT-991AM | Transceiver | ✓ | ✓ | Hamlib 4.7.1 model 1036, NET Control, Doppler |
| Icom IC-9100 | Transceiver | — | ✓ | Hamlib 4.7.1 model 3068, NET+Direct, SAT mode, Doppler (v0.1.27) |
| Icom IC-9700 | Transceiver | ✓ | ✓ | Hamlib 4.7.1 model 3081, NET+Direct, SAT mode, Doppler (v0.1.27) |
| Icom IC-705 | Transceiver | — | ✓ | Hamlib 4.7.1 model 3085, NET+Direct, generic (non-satmode) rig, frequency/mode/split/CTCSS confirmed working via raw CAT/CI-V fallbacks for several Hamlib backend quirks (2026-07) |
| RTL-SDR | SDR | ✓ (WinUSB/Zadig)* | ✓ | ctypes direct on Windows, SoapyRTLSDR on Linux/macOS |
| HackRF One | SDR | ✓ (WinUSB/Zadig)* | ✓ | ctypes direct on Windows, SoapyHackRF on Linux/macOS |
| Airspy R2 / Mini | SDR | ❌ not supported | ✓ | SoapyAirspy (Linux/macOS only) |
| Airspy HF+ | SDR | ❌ not supported | ✓ | SoapyAirspyHF (Linux/macOS only) |
| ADALM-Pluto | SDR | ❌ not supported | ✓ | SoapyPlutoSDR (Linux/macOS only) |
| FTX-1F + RTL-SDR | Dual-rig | ✓ | ✓ | Passband Tune + Lock verified |

\* Windows: both RTL-SDR and HackRF require a one-time WinUSB driver install via Zadig.
SoapySDR is incompatible with WinUSB on Windows; RTL-SDR and HackRF bypass it via ctypes.

### FT4 ADC (Audio Doppler Correction) — status by rig

A transceiver cannot follow a satellite's Doppler shift fast enough for FT4's 7.5-second periods, so
the FT4 tab can correct the remainder in software (the **ADC** checkboxes next to the TX level):

- **ADC TX** (all rigs): the uplink is held for the length of each burst and the transmit audio tone
  is moved instead, following the Doppler drift. Implemented for every rig; its effect on the
  other station's decode rate has not been evaluated yet.
- **ADC RX**: the per-second tuning is replaced by one downlink write per period (and one uplink write
  in the quiet tail of a receive period), and the received audio is shifted by the difference between
  the dial and the ideal Doppler-corrected frequency, as it changes over the period, before decoding.
  It only takes over the rig while an **FT4 transponder is selected, the FT4 tab is in front and the RX
  checkbox is on**; for any other satellite or tab the normal per-second tracking continues.
  No CAT command is sent while transmitting or in the first second afterwards (except for the FTX-1).
  Icom SAT-mode rigs are covered for cross-band transponders only, and only after their mode/CTCSS
  set-up after Connect has finished. Uses Hamlib calls only (plus the FT-991's raw `FB` uplink write
  in Direct mode, because Hamlib cannot write that VFO).

| Rig | NET (rigctld) | Direct (built-in Hamlib) |
|-----|---------------|--------------------------|
| Yaesu FT-991A | ✓ verified on real passes (offline test: 71 decodes with ADC RX vs. almost none without) | ✓ verified on real passes |
| Yaesu FTX-1F | ◐ CAT writes and 10 CQ transmissions tested; decode gain not yet measured on a pass | ◐ same as NET |
| Icom IC-705 (generic rig) | ⚠ **not verified** (no rig available) | ⚠ **not verified** |
| Icom IC-9100 / IC-910H / IC-821H (SAT mode) | ⚠ **not verified** | ⚠ **not verified** |
| Icom IC-9700 (SAT mode) | ✓ reported working on a real pass (see below) | ⚠ **not verified** |

**IC-9700:** one operator ran ADC (TX and RX both on) on a real pass with an IC-9700 and reported no hangs or freezes and good decoding around the maximum elevation; his decodes matched the developer's own for the same pass. This was in NET mode; Direct mode has not been reported yet, so reports are welcome.

**Not verified (please report results):** everything else marked ⚠ was built from the proven per-second
write sequences but has never run on a real rig. For the IC-705 check that reception does not move to
the uplink frequency (VFO-B) and TX/RX are not swapped after a transmission; for the SAT-mode rigs
check that Main stays the receiver and Sub the transmitter, and that ADC RX starts a few seconds after
Connect (it waits until the rig's mode and CTCSS set-up for the selected transponder has finished, and
until then the normal per-second tracking runs). The decode gain of FTX-1F on a real pass, the effect of ADC TX, and
same-band (V/V, U/U) transponders (not covered) are open as well.

---

## Adding a New Language

1. Copy `locale/en/LC_MESSAGES/fbsat59.po` to
   `locale/<lang>/LC_MESSAGES/fbsat59.po`
2. Translate the `msgstr` lines
3. Compile: `msgfmt locale/<lang>/LC_MESSAGES/fbsat59.po -o locale/<lang>/LC_MESSAGES/fbsat59.mo`
4. The new language will appear automatically in the Settings dialog

---

## Roadmap

### Phase 2 — Planned

#### Digital Modes — Amateur Satellites (SDR)
- ~~**HRPT / LRPT**~~ — **implemented** (METEOR-M / NOAA 18-19 / Metop-B/C via SatDump, with Autotrack integration)
- ~~**CW decode**~~ — **implemented** (AI-based CRNN + CTC decoder via [deepcw-engine](https://github.com/e04/deepcw-engine) ONNX model; one-click install via **Help → CW Model Installation…**; SDR or sound card input; auto-opens on CW/CW-R transponder selection)
- ~~**gr-satellites deep integration**~~ — **implemented** (330+ satellites via gr-satellites subprocess with UDP IQ forwarding, satellite picker, SDR auto-connect, and transponder auto-select in the Telemetry tab)

#### Operational Satellite Reception (SDR) — Planned
Receivable with HackRF / RTL-SDR + appropriate LNA/filter. Open-source decoders exist for all of these and will be integrated as SDR plugins.

| System | Band | Content | OSS Decoder |
|---|---|---|---|
| **Inmarsat-C (STD-C)** | 1.5 GHz L-band | Maritime Safety Info (MSI), EGC, LRIT | [JAERO](https://github.com/jontio/JAERO) |
| **Cospas-Sarsat L-band** | 1544.5 MHz | Search & rescue beacon positions (PLB/EPIRB/ELT) | gr-satellites |
| **Iridium L-band ACARS** | 1616–1626.5 MHz | Aviation ACARS messages over Iridium | [iridium-toolkit](https://github.com/dholm/iridium-toolkit) |
| **Orbcomm** | 137–138 MHz VHF | IoT/M2M data messages, AIS supplemental | [gr-orbcomm](https://github.com/dholm/gr-orbcomm) |
| **QZSS (Michibiki) data broadcast** | 1278.75 MHz L6 | High-precision MADOCA-PPP augmentation, disaster alerts | [qzsl6tool](https://github.com/yoronneko/qzsl6tool) |

Each decoder will run as a subprocess with results displayed in a dedicated plugin panel inside the SDR Control tab. Offline re-analysis from saved IQ recordings is also planned.

#### UI / UX
- ~~**Japanese UI**~~ — **implemented** (View → Language; restart required)
- **Observation log** — record, summarise, and export worked satellite passes
- ~~**SDR Device Installation dialog**~~ — **implemented** (Help → SDR Device Installation…)

#### Hardware
- Real-world Doppler tests with TS-2000, FT-817ND, etc. (IC-9100/IC-9700 confirmed in v0.1.27)
- WSJT-X / JS8Call frequency & mode sync

Contributions and feedback are welcome — open a [GitHub Issue](https://github.com/JF9SOM/fbsat59/issues) or submit a pull request.

---

## License

GPL-2.0-or-later (compatible with GPredict)

FBSAT59 is free software: you can redistribute it and/or modify it under the terms of the GNU General
Public License as published by the Free Software Foundation, either version 2 of the License, or (at your
option) any later version. The text of version 2 is in [LICENSE](LICENSE); because of the "or later" grant,
FBSAT59 can be combined with, and distributed together with, GPL-3.0 components such as the libraries built
from WSJT-X (see Acknowledgements).

---

## Acknowledgements

- [GPredict](https://github.com/csete/gpredict) — Alexandru Csete OZ9AEC
- [Skyfield](https://rhodesmill.org/skyfield/) — Brandon Rhodes
- [Hamlib](https://hamlib.github.io/) — Hamlib Development Team
- [SATNOGS](https://satnogs.org/) — Libre Space Foundation
- [SoapySDR](https://github.com/pothosware/SoapySDR) — Pothosware
- [Direwolf](https://github.com/wb2osz/direwolf) — WB2OSZ (John Langner) — AX.25 / APRS / KISS software TNC
- [ft8_lib](https://github.com/kgoba/ft8_lib) — Kārlis Goba YL3JG — FT4/FT8 codec (C library, MIT)
- [pySSTV](https://github.com/dholm/pySSTV) — Dominik Heidler DL2DH — SSTV encoder (used only in the tests, to generate reference SSTV audio for the decoder)
- [gr-satellites](https://github.com/daniestevez/gr-satellites) — Daniel Estévez EA4GPZ — amateur satellite telemetry decoders
- [SatDump](https://github.com/SatDump/SatDump) — the SatDump Contributors — weather satellite imagery decoder (METEOR LRPT/HRPT, NOAA HRPT, Metop HRPT). FBSAT59 launches SatDump as a subprocess; it is not bundled.
- [WSJT-X](https://wsjt.sourceforge.io/) — Joe Taylor K1JT and the WSJT-X Development Group —
  The Q65 protocol, libq65 source code (`lib/qra/q65/`), and the GF(64) encoding algorithm implemented
  in `src/comms/q65/encoder.py` are derived from WSJT-X (GPL-3.0).
  FBSAT59 does not bundle WSJT-X; libq65 and libft4wsjt (the optional FT4 enhanced decoder) are compiled separately from the WSJT-X source tree.
- [deepcw-engine](https://github.com/e04/deepcw-engine) — e04 — CRNN + CTC model for AI-based CW (Morse code) decoding from audio spectrograms. FBSAT59 downloads the pre-trained `model.onnx` from GitHub and runs inference via onnxruntime; the model is not bundled.
- [Codec 2](https://github.com/drowe67/codec2) — David Rowe VK5DGR — open-source low bit rate speech codec (LGPL-2.1). The Digital Voice tab decodes HADES-SA voice messages (CODEC2 700C) with libcodec2, loaded at run time (never linked); pre-built libraries from [conda-forge](https://conda-forge.org/) are bundled with the license text.
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) — SYSTRAN (MIT), built on [CTranslate2](https://github.com/OpenNMT/CTranslate2) — OpenNMT (MIT) — and [Whisper](https://github.com/openai/whisper) — OpenAI (MIT): speech recognition of received voice messages in the Digital Voice tab. The Whisper model is downloaded on first use (Hugging Face); it is not bundled.
- [ssdv](https://github.com/fsphil/ssdv) — Philip Heron (fsphil) (GPL-3.0) — SSDV (Slow Scan Digital Video) packet encoder/decoder; and its fork [daniestevez/ssdv](https://github.com/daniestevez/ssdv) — Daniel Estévez EA4GPZ (GPL-3.0; ASRTU-1 packet format). Bundled and run as separate programs by the SSDV tab (HADES-SA, ASRTU-1).
- [AMSAT-EA](https://www.amsat-ea.org/) — AMSAT España — the HADES-SA SpinnyONE "Transmissions Description" (packet formats of the 2FSK downlink: SSDV, CODEC2 voice, telemetry) and the HADES-SA Soundmodem / utilities, which were used to work out the voice packet format. FBSAT59 does not include any AMSAT-EA code.
