"""
Rig settings dialog.

RigSettingsDialog — Dialog opened from Radio > Rig Settings.
Three tabs: Rig 1 / Rig 2 / SDR Settings.
Supports Hamlib direct connection and NET (rigctld) connection.

DB keys:
  'rig1_settings' — JSON dict for Rig 1 (always active)
  'rig2_settings' — JSON dict for Rig 2 (has an 'enabled' boolean field)
  'sdr_settings'  — JSON dict for SDR (device args, sample rate, gain, etc.)

Backward compatibility: if 'rig1_settings' is absent but the legacy
'rig_settings' key exists, it is migrated to 'rig1_settings' on first open.
"""

from __future__ import annotations

import contextlib
import glob
import json
import math
import shutil
import subprocess
import sys
import time
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QHideEvent, QPalette, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from i18n import _
from rig.controller import CTCSS_PRESET_TEMPLATES, normalize_civ_addr
from sdr import SOAPY_AVAILABLE
from sdr.device import SdrDeviceInfo
from sdr.ppm_measure import PpmMeasureWorker
from ui.ptt_panel import PttPanel

# ---------------------------------------------------------------------------
# Hamlib Python binding (imported lazily to avoid Qt TLS collision at startup)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Fallback model list (actual Hamlib 4.x model numbers)
# ---------------------------------------------------------------------------
# Model IDs verified against Hamlib 4.7.2 riglist.h (RIG_MAKE_MODEL(backend, n)).
# Hamlib 4.x removed riglist dict, so _load_from_hamlib_api() returns [] and
# this list is always used as the fallback on 4.x installations.
_FALLBACK_MODELS: list[tuple[int, str, str]] = [
    # Hamlib internal
    (1, "Hamlib", "Dummy"),
    (2, "Hamlib", "NET rigctl"),
    (4, "FLRig", "FLRig"),
    # Yaesu  (RIG_YAESU=1, base=1000)
    (1001, "Yaesu", "FT-847"),
    (1010, "Yaesu", "FT-736R"),
    (1020, "Yaesu", "FT-817"),
    (1021, "Yaesu", "FT-100"),
    (1022, "Yaesu", "FT-857"),
    (1023, "Yaesu", "FT-897"),
    (1024, "Yaesu", "FT-1000MP"),
    (1027, "Yaesu", "FT-450"),
    (1028, "Yaesu", "FT-950"),
    (1029, "Yaesu", "FT-2000"),
    (1032, "Yaesu", "FTDX-5000"),
    (1034, "Yaesu", "FTDX-1200"),
    (1035, "Yaesu", "FT-991 / FT-991A / FT-991AM"),
    (1036, "Yaesu", "FT-891"),
    (1037, "Yaesu", "FTDX-3000"),
    (1040, "Yaesu", "FTDX-101D"),
    (1041, "Yaesu", "FT-818"),
    (1042, "Yaesu", "FTDX-10"),
    (1044, "Yaesu", "FTDX-101MP"),
    (1046, "Yaesu", "FT-450D"),
    (1051, "Yaesu", "FTX-1"),
    # Kenwood  (RIG_KENWOOD=2, base=2000)
    (2003, "Kenwood", "TS-450S"),
    (2004, "Kenwood", "TS-570D"),
    (2005, "Kenwood", "TS-690S"),
    (2006, "Kenwood", "TS-711A"),
    (2007, "Kenwood", "TS-790E"),
    (2009, "Kenwood", "TS-850S"),
    (2010, "Kenwood", "TS-870S"),
    (2013, "Kenwood", "TS-950SDX"),
    (2014, "Kenwood", "TS-2000"),
    (2016, "Kenwood", "TS-570S"),
    (2026, "Kenwood", "TM-D700"),
    (2027, "Kenwood", "TM-V7"),
    (2028, "Kenwood", "TS-480"),
    (2029, "Elecraft", "K3"),
    (2031, "Kenwood", "TS-590S"),
    (2034, "Kenwood", "TM-D710"),
    (2037, "Kenwood", "TS-590SG"),
    (2039, "Kenwood", "TS-990S"),
    (2041, "Kenwood", "TS-890S"),
    (2042, "Kenwood", "TH-D74"),
    (2043, "Elecraft", "K3S"),
    (2044, "Elecraft", "KX2"),
    (2045, "Elecraft", "KX3"),
    # Icom  (RIG_ICOM=3, base=3000)
    (3013, "Icom", "IC-718"),
    (3023, "Icom", "IC-746"),
    (3026, "Icom", "IC-756"),
    (3027, "Icom", "IC-756Pro"),
    (3029, "Icom", "IC-765"),
    (3030, "Icom", "IC-775"),
    (3031, "Icom", "IC-781"),
    (3032, "Icom", "IC-820H"),
    (3044, "Icom", "IC-910H"),
    (3046, "Icom", "IC-746Pro"),
    (3047, "Icom", "IC-756ProII"),
    (3055, "Icom", "IC-703"),
    (3056, "Icom", "IC-7800"),
    (3057, "Icom", "IC-756ProIII"),
    (3060, "Icom", "IC-7000"),
    (3061, "Icom", "IC-7200"),
    (3062, "Icom", "IC-7700"),
    (3063, "Icom", "IC-7600"),
    (3067, "Icom", "IC-7410"),
    (3068, "Icom", "IC-9100"),
    (3070, "Icom", "IC-7100"),
    (3073, "Icom", "IC-7300"),
    (3078, "Icom", "IC-7610"),
    (3081, "Icom", "IC-9700"),
    (3085, "Icom", "IC-705"),
    # Alinco  (RIG_ALINCO=17, base=17000)
    (17001, "Alinco", "DX-77"),
    # SDR
    (3000801, "HPSDR", "Apache Labs ANAN-7000DLE MKII"),
]


def _load_from_hamlib_api() -> list[tuple[int, str, str]]:
    """Fetch all supported models from the Hamlib Python binding.

    Uses the riglist dict (Hamlib 3.x API). Hamlib 4.x removed riglist and
    provides no efficient API to enumerate model names without creating a Rig
    instance per model — creating 384+ Rig instances exhausts pthread keys
    (PTHREAD_KEYS_MAX=1024) and crashes Qt via QThreadStorage hash collision.

    Returns:
        List of (model_id, manufacturer, model_name). Empty on failure.
    """
    try:
        import Hamlib as _hamlib_mod  # lazy — avoids Qt TLS collision at startup
    except ModuleNotFoundError:
        return []

    if not hasattr(_hamlib_mod, "riglist"):
        return []  # Hamlib 4.x: fall back to _FALLBACK_MODELS

    models: list[tuple[int, str, str]] = []
    try:
        for model_id, info in _hamlib_mod.riglist.items():
            name = str(getattr(info, "model_name", "") or "").strip()
            mfg = str(getattr(info, "mfg_name", "") or "").strip()
            if name:
                models.append((int(model_id), mfg, name))
    except (AttributeError, TypeError):
        pass
    return models


def _set_placeholder_color(widget: QLineEdit) -> None:
    """Set placeholder text to steel blue via QPalette (theme-safe, no stylesheet)."""
    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor("#6B9EC4"))
    widget.setPalette(palette)


def _load_hamlib_models() -> list[tuple[int, str, str]]:
    """Return all supported Hamlib models sorted by manufacturer and model name.

    Priority:
        1. ``riglist`` dictionary from the Hamlib Python binding
        2. Hard-coded fallback list

    Returns:
        List of (model_id, manufacturer, model_name).
    """
    models = _load_from_hamlib_api()
    if not models:
        models = list(_FALLBACK_MODELS)
    return sorted(models, key=lambda x: (x[1].lower(), x[2].lower()))


def _baud_test_type(model_id: int, all_models: list[tuple[int, str, str]]) -> str | None:
    """Return the baud-rate test method for a given Hamlib model ID.

    Returns:
        ``"if"``  — send ``IF;`` (Yaesu / Kenwood / Elecraft CAT protocol)
        ``"civ"`` — send CI-V frequency query (Icom)
        ``None``  — no known test; hide the Test button
    """
    mfg = ""
    for mid, m, _name in all_models:
        if mid == model_id:
            mfg = m.lower()
            break

    if mfg in ("yaesu",):
        return "if"
    if mfg in ("kenwood", "elecraft"):
        return "if"
    if mfg == "icom":
        return "civ"
    # Fallback: guess by model-ID range for rigs not in all_models
    if 1000 <= model_id < 3000:
        return "if"
    if 3000 <= model_id < 4000:
        return "civ"
    return None


_icom_civ_cache: dict[int, str] = {}


def _get_icom_default_civ(model_id: int) -> str:
    """Return the Hamlib default CI-V address for an Icom rig as a hex string.

    Creates a Rig instance without opening the port and reads the compile-time
    default via get_conf("civaddr").  Results are cached so repeated model
    switches don't re-query Hamlib.

    Returns e.g. "60" (without 0x prefix) or "" if unavailable.
    """
    if model_id in _icom_civ_cache:
        return _icom_civ_cache[model_id]
    result = ""
    try:
        import Hamlib as _H  # noqa: N812

        rig = _H.Rig(model_id)
        raw = rig.get_conf("civaddr")
        # Hamlib returns a decimal string (e.g. "96" for 0x60)
        if raw and raw.strip() not in ("", "0"):
            addr_int = int(raw.strip(), 0)
            result = format(addr_int, "X")  # "60", "A2" etc.
    except Exception:
        pass
    _icom_civ_cache[model_id] = result
    return result


def _scan_serial_ports() -> list[str]:
    """Scan for available serial ports and return them. No extra dependencies needed."""
    if sys.platform.startswith("win"):
        try:
            import winreg  # type: ignore[import]

            ports: list[str] = []
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DEVICEMAP\SERIALCOMM",
            )
            i = 0
            while True:
                try:
                    _, port, _ = winreg.EnumValue(key, i)
                    ports.append(str(port))
                    i += 1
                except OSError:
                    break
            return sorted(ports)
        except OSError:
            return []
    else:
        patterns = [
            "/dev/FTX*",
            "/dev/ttyUSB*",
            "/dev/ttyACM*",
            "/dev/ttyS*",
            "/dev/cu.*",
        ]
        found: list[str] = []
        for pattern in patterns:
            found.extend(glob.glob(pattern))
        return sorted(set(found))


# ---------------------------------------------------------------------------
# _RigPanel — reusable settings form for one rig
# ---------------------------------------------------------------------------


class _BaudTestNotifier(QObject):
    """Single-use signal carrier for baud-rate test results.

    Defined at module level so PySide6's meta-object system registers the
    Signal once, avoiding the instability of per-call dynamic QObject classes.
    """

    done = Signal(bool)


class _RigPanel(QWidget):
    """Configuration panel for a single rig.

    Used as a tab page inside RigSettingsDialog.
    Rig 1 is always active; Rig 2 has an "Enable Rig 2" checkbox that
    enables or disables the form below it.
    """

    # Emitted when the SDR radio button is toggled: value is True (SDR selected)
    # or False (Hamlib Direct/NET selected).
    sdr_mode_changed = Signal(bool)

    def __init__(
        self,
        rig_index: int,
        all_models: list[tuple[int, str, str]],
        parent: QWidget | None = None,
    ) -> None:
        """
        Args:
            rig_index:  1 or 2.  Rig 2 renders an enable checkbox.
            all_models: pre-loaded Hamlib model list shared between both panels.
            parent:     parent widget.
        """
        super().__init__(parent)
        self._rig_index = rig_index
        self._all_models = all_models
        self._enable_cb: QCheckBox | None = None
        self._form_widget: QWidget
        # Rig 1 only: manual Radio Type selector
        self._radio_type_combo: QComboBox | None = None
        # Rig 2 only: split-mode selector (determines radio_type for both rigs)
        self._split_mode_combo: QComboBox | None = None
        self._setup_ui()
        self._on_scan_ports()
        self._on_ctcss_method_changed()

    # ------------------------------------------------------------------ #
    # UI construction
    # ------------------------------------------------------------------ #

    def _setup_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(4)

        # Rig 2 only: enable checkbox lives above the scrollable form
        if self._rig_index == 2:
            self._enable_cb = QCheckBox(_("Enable Rig 2"))
            self._enable_cb.toggled.connect(self._on_enable_toggled)
            outer.addWidget(self._enable_cb)

        # Scroll area so the form remains accessible even in a small dialog
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        # Form container placed inside the scroll area
        self._form_widget = QWidget()
        scroll.setWidget(self._form_widget)
        form = QVBoxLayout(self._form_widget)

        # --- Connection mode ---
        mode_group = QGroupBox(_("Connection Mode"))
        mode_outer = QHBoxLayout(mode_group)
        # Left column: Direct / NET
        left_col = QVBoxLayout()
        self._radio_direct = QRadioButton(_("Direct (Hamlib built-in)"))
        self._radio_net = QRadioButton(_("NET (rigctld compatible)"))
        left_col.addWidget(self._radio_direct)
        left_col.addWidget(self._radio_net)
        mode_outer.addLayout(left_col)
        # Right: SDR button (vertically centred)
        self._radio_sdr = QRadioButton(_("SDR"))
        mode_outer.addStretch()
        mode_outer.addWidget(self._radio_sdr, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._radio_direct.setChecked(True)
        self._radio_direct.toggled.connect(self._on_mode_toggled)
        self._radio_net.toggled.connect(self._on_mode_toggled)
        self._radio_sdr.toggled.connect(self._on_mode_toggled)
        form.addWidget(mode_group)

        # --- Direct connection settings ---
        self._direct_group = QGroupBox(_("Direct Connection Settings"))
        direct_form = QFormLayout(self._direct_group)

        port_row = QWidget()
        port_layout = QHBoxLayout(port_row)
        port_layout.setContentsMargins(0, 0, 0, 0)
        self._port_combo = QComboBox()
        self._port_combo.setEditable(True)
        self._port_combo.setMinimumWidth(160)
        self._scan_btn = QPushButton(_("Scan"))
        self._scan_btn.setMaximumWidth(80)
        self._scan_btn.clicked.connect(self._on_scan_ports)
        port_layout.addWidget(self._port_combo)
        port_layout.addWidget(self._scan_btn)
        direct_form.addRow(_("COM Port:"), port_row)

        baud_row = QWidget()
        baud_layout = QHBoxLayout(baud_row)
        baud_layout.setContentsMargins(0, 0, 0, 0)
        self._baud_combo = QComboBox()
        for b in ["4800", "9600", "19200", "38400", "57600", "115200"]:
            self._baud_combo.addItem(b)
        self._baud_combo.setCurrentText("9600")
        self._baud_test_btn = QPushButton(_("Test"))
        self._baud_test_btn.setMaximumWidth(80)
        self._baud_test_btn.clicked.connect(self._on_baud_test)
        baud_layout.addWidget(self._baud_combo)
        baud_layout.addWidget(self._baud_test_btn)
        direct_form.addRow(_("Baud Rate:"), baud_row)

        self._model_search = QLineEdit()
        self._model_search.setPlaceholderText(_("Search by manufacturer or model name..."))
        self._model_search.textChanged.connect(self._on_model_search)
        direct_form.addRow(_("Search:"), self._model_search)

        self._model_combo = QComboBox()
        self._model_combo.setMinimumWidth(280)
        self._populate_model_combo(self._all_models)
        self._model_combo.currentIndexChanged.connect(self._on_model_changed)
        direct_form.addRow(_("Rig Model:"), self._model_combo)

        self._civ_addr_edit = QLineEdit()
        self._civ_addr_edit.setPlaceholderText(
            _("e.g. 65  (hex as shown on rig menu, blank = default)")
        )
        _set_placeholder_color(self._civ_addr_edit)
        self._civ_addr_edit.setMaximumWidth(160)
        direct_form.addRow(_("CI-V Address (Icom):"), self._civ_addr_edit)

        form.addWidget(self._direct_group)

        # --- NET connection settings ---
        self._net_group = QGroupBox(_("NET Connection Settings"))
        net_form = QFormLayout(self._net_group)
        self._host_edit = QLineEdit("localhost")
        net_form.addRow(_("Host:"), self._host_edit)
        self._net_port_spin = QSpinBox()
        self._net_port_spin.setRange(1, 65535)
        # Rig 1 defaults to rigctld port 4532; Rig 2 defaults to 4533
        self._net_port_spin.setValue(4532 if self._rig_index == 1 else 4533)
        net_form.addRow(_("Port:"), self._net_port_spin)
        form.addWidget(self._net_group)
        self._net_group.setVisible(False)

        # --- Radio Type (Rig 1) / Split Mode (Rig 2) ---
        if self._rig_index == 1:
            # Rig 1 running alone: choose full-duplex / RX-only / TX-only
            type_group = QGroupBox(_("Radio Type"))
            type_form = QFormLayout(type_group)
            self._radio_type_combo = QComboBox()
            self._radio_type_combo.addItem(
                _("Duplex — Main: Downlink (RX) / Sub: Uplink (TX)"), "full_duplex"
            )
            self._radio_type_combo.addItem(_("Simplex — Downlink (RX) only"), "rx_only")
            self._radio_type_combo.addItem(_("Simplex — Uplink (TX) only"), "tx_only")
            type_form.addRow(_("Radio Type:"), self._radio_type_combo)
            form.addWidget(type_group)
        else:
            # Rig 2 enabled: describe how the two rigs share DL/UL duties.
            # The selection automatically sets radio_type for both rigs when saving.
            split_group = QGroupBox(_("Split Mode"))
            split_form = QFormLayout(split_group)
            self._split_mode_combo = QComboBox()
            self._split_mode_combo.addItem(
                _("Rig 1: Downlink (RX only) / Rig 2: Uplink (TX only)"),
                "rig1_dl_rig2_ul",
            )
            self._split_mode_combo.addItem(
                _("Rig 1: Uplink (TX only) / Rig 2: Downlink (RX only)"),
                "rig1_ul_rig2_dl",
            )
            split_form.addRow(_("Split Mode:"), self._split_mode_combo)
            form.addWidget(split_group)

        # --- CTCSS Tone Settings (NET mode only) ---
        ctcss_group = QGroupBox(_("CTCSS Tone Settings (NET Mode)"))
        self._ctcss_group = ctcss_group
        self._ctcss_form = QFormLayout(ctcss_group)
        ctcss_form = self._ctcss_form
        self._icom_satmode_cb = QCheckBox(_("Icom SAT mode rig (IC-9100/9700/910H/821H)"))
        self._icom_satmode_cb.toggled.connect(self._on_icom_satmode_toggled)
        ctcss_form.addRow("", self._icom_satmode_cb)
        self._ctcss_method_combo = QComboBox()
        self._ctcss_method_combo.addItem(_("Hamlib standard"), "hamlib")
        self._ctcss_method_combo.addItem(_("FTX-1 (Custom CAT)"), "ftx1")
        self._ctcss_method_combo.addItem(_("FT-991 (Custom CAT)"), "ft991")
        self._ctcss_method_combo.addItem(_("Custom CAT command"), "custom_cat")
        self._ctcss_method_combo.currentIndexChanged.connect(self._on_ctcss_method_changed)
        ctcss_form.addRow(_("CTCSS Method:"), self._ctcss_method_combo)
        self._ctcss_cat_on_edit = QLineEdit()
        self._ctcss_cat_on_edit.setPlaceholderText(_("e.g. CN1{tone:03d};CT11;"))
        ctcss_form.addRow(_("CAT ON command:"), self._ctcss_cat_on_edit)
        self._ctcss_cat_off_edit = QLineEdit()
        self._ctcss_cat_off_edit.setPlaceholderText(_("e.g. CT10;"))
        ctcss_form.addRow(_("CAT OFF command:"), self._ctcss_cat_off_edit)
        form.addWidget(ctcss_group)
        ctcss_group.setEnabled(False)  # disabled by default; enabled when NET mode is selected

        # Status label (port-scan / model-search results)
        self._status_label = QLabel("")
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        form.addWidget(self._status_label)
        form.addStretch()

        # Rig 2 starts disabled until the checkbox is checked
        if self._rig_index == 2:
            self._form_widget.setEnabled(False)

    # ------------------------------------------------------------------ #
    # Slot handlers
    # ------------------------------------------------------------------ #

    def _on_enable_toggled(self, checked: bool) -> None:
        """Enable or disable the entire form based on the Rig 2 checkbox."""
        self._form_widget.setEnabled(checked)

    def _on_mode_toggled(self, _checked: bool = False) -> None:
        is_sdr = self._radio_sdr.isChecked()
        is_direct = self._radio_direct.isChecked()
        self._direct_group.setVisible(is_direct and not is_sdr)
        self._net_group.setVisible(not is_direct and not is_sdr)
        # The status line reports port scans and model search — Direct-mode
        # matters that mean nothing once NET is selected.
        if hasattr(self, "_status_label"):
            self._status_label.setVisible(is_direct)
        # Gray out Hamlib-specific groups when SDR is selected
        for grp in (self._direct_group, self._net_group):
            grp.setEnabled(not is_sdr)
        # CTCSS Method only applies in NET mode; also grey out for SDR.
        # Must be set after the loop above — it previously overwrote this
        # with setEnabled(not is_sdr), silently re-enabling the group
        # whenever SDR wasn't selected (i.e. always enabled in Direct mode).
        self._ctcss_group.setEnabled(not is_direct and not is_sdr)
        self.sdr_mode_changed.emit(is_sdr)

    def _on_scan_ports(self) -> None:
        """Scan serial ports and update the COM port combo box."""
        current = self._port_combo.currentText()
        ports = _scan_serial_ports()
        self._port_combo.clear()
        if ports:
            self._port_combo.addItems(ports)
            self._status_label.setText(_("{n} port(s) found").format(n=len(ports)))
        else:
            self._status_label.setText(_("No serial ports found"))
        if current:
            idx = self._port_combo.findText(current)
            if idx >= 0:
                self._port_combo.setCurrentIndex(idx)
            else:
                self._port_combo.setEditText(current)

    def _on_baud_test(self) -> None:
        """Test the Hamlib Direct baud rate using the appropriate command for the rig."""
        port = self._port_combo.currentText()
        baud = int(self._baud_combo.currentText())
        model_id: int = self._model_combo.currentData() or 0
        test_type = _baud_test_type(model_id, self._all_models) or "if"
        # For CI-V, use address from the CI-V Address field (or 0x00 as broadcast fallback).
        civ_text = self._civ_addr_edit.text().strip()
        try:
            civ_addr = int(normalize_civ_addr(civ_text), 16) if civ_text else 0
        except ValueError:
            self._baud_test_btn.setText(_("Bad address"))
            self._baud_test_btn.setStyleSheet("color: orange;")
            return
        self._run_baud_test(port, baud, self._baud_test_btn, test_type, civ_addr)

    def _run_baud_test(
        self,
        port: str,
        baud: int,
        btn: QPushButton,
        test_type: str = "if",
        civ_addr: int = 0,
    ) -> None:
        """Open *port* at *baud* and verify the rig responds.

        test_type ``"if"``  — send ``IF;`` (Yaesu / Kenwood CAT)
        test_type ``"civ"`` — send CI-V frequency read to *civ_addr*
                              (0x00 = broadcast, responds regardless of address)

        Updates *btn* to green "✓ OK" on success or red "✗ Failed" on timeout.
        "Testing…" state while in-flight prevents double-clicks.
        """
        import threading

        if not port:
            btn.setText(_("No port"))
            btn.setStyleSheet("color: orange;")
            return

        btn.setText(_("Testing…"))
        btn.setEnabled(False)
        btn.setStyleSheet("")

        # Keep notifier on self so it isn't garbage-collected before the
        # background thread fires the signal.
        self._baud_notifier = _BaudTestNotifier()

        def _apply(ok: bool) -> None:
            btn.setEnabled(True)
            if ok:
                btn.setText("✓ OK")
                btn.setStyleSheet("background-color: #27ae60; color: white; font-weight: bold;")
            else:
                btn.setText("✗ Failed")
                btn.setStyleSheet("background-color: #c0392b; color: white; font-weight: bold;")

        self._baud_notifier.done.connect(_apply)

        def _test() -> None:
            ok = False
            try:
                import serial  # pyserial

                with serial.Serial(port, baud, timeout=0.4) as ser:
                    ser.reset_input_buffer()
                    if test_type == "civ":
                        # CI-V read frequency command; civ_addr=0x00 acts as broadcast
                        addr = civ_addr & 0xFF
                        frame = bytes([0xFE, 0xFE, addr, 0xE0, 0x03, 0xFD])
                        ser.write(frame)
                        # Expect FE FE prefix in response
                        response = ser.read(20)
                        ok = response[:2] == b"\xfe\xfe"
                    else:
                        ser.write(b"IF;")
                        response = ser.read(50)
                        ok = len(response) > 0
            except Exception:
                ok = False
            self._baud_notifier.done.emit(ok)

        threading.Thread(target=_test, daemon=True).start()

    def _on_icom_satmode_toggled(self, checked: bool) -> None:
        """Lock CTCSS method to Hamlib standard when Icom SAT mode is selected."""
        if checked:
            # Force Hamlib standard and grey out everything below the checkbox
            for i in range(self._ctcss_method_combo.count()):
                if self._ctcss_method_combo.itemData(i) == "hamlib":
                    self._ctcss_method_combo.setCurrentIndex(i)
                    break
        self._ctcss_method_combo.setEnabled(not checked)
        self._ctcss_cat_on_edit.setEnabled(False)
        self._ctcss_cat_off_edit.setEnabled(False)
        if not checked:
            self._on_ctcss_method_changed()

    def _on_ctcss_method_changed(self) -> None:
        """Show/hide CAT fields based on the selected CTCSS method."""
        method = self._ctcss_method_combo.currentData()

        self._ctcss_form.setRowVisible(self._ctcss_cat_on_edit, True)
        self._ctcss_form.setRowVisible(self._ctcss_cat_off_edit, True)

        if method in CTCSS_PRESET_TEMPLATES:
            on_cmd, off_cmd = CTCSS_PRESET_TEMPLATES[method]
            self._ctcss_cat_on_edit.setText(on_cmd)
            self._ctcss_cat_off_edit.setText(off_cmd)
            self._ctcss_cat_on_edit.setEnabled(False)
            self._ctcss_cat_off_edit.setEnabled(False)
        elif method == "custom_cat":
            self._ctcss_cat_on_edit.setEnabled(True)
            self._ctcss_cat_off_edit.setEnabled(True)
        else:  # "hamlib"
            self._ctcss_cat_on_edit.setText("")
            self._ctcss_cat_off_edit.setText("")
            self._ctcss_cat_on_edit.setEnabled(False)
            self._ctcss_cat_off_edit.setEnabled(False)

    def _on_model_changed(self, _index: int) -> None:
        """Enable CI-V Address field only for Icom rigs; show/hide baud Test button."""
        model_id: int = self._model_combo.currentData() or 0
        is_icom = any(
            mid == model_id and mfg.lower() == "icom" for mid, mfg, _name in self._all_models
        )
        self._civ_addr_edit.setEnabled(is_icom)
        if is_icom:
            default = _get_icom_default_civ(model_id)
            if default:
                self._civ_addr_edit.setPlaceholderText(
                    _("default: {addr}  (blank = use default)").format(addr=default)
                )
            else:
                self._civ_addr_edit.setPlaceholderText(
                    _("e.g. 65  (hex as shown on rig menu, blank = default)")
                )
        else:
            self._civ_addr_edit.setPlaceholderText(_("N/A"))

        # Show Test button only for rigs with a known CAT/CI-V test command.
        test_type = _baud_test_type(model_id, self._all_models)
        self._baud_test_btn.setVisible(test_type is not None)
        # Reset button appearance when the model changes.
        self._baud_test_btn.setText(_("Test"))
        self._baud_test_btn.setStyleSheet("")
        self._baud_test_btn.setEnabled(True)

    def _on_model_search(self, text: str) -> None:
        """Filter the Hamlib model list as the user types."""
        query = text.lower().strip()
        if not query:
            self._populate_model_combo(self._all_models)
            self._status_label.setText(
                _("{n} rig models available").format(n=len(self._all_models))
            )
        else:
            filtered = [
                (mid, mfg, name)
                for mid, mfg, name in self._all_models
                if query in mfg.lower() or query in name.lower() or query in str(mid)
            ]
            self._populate_model_combo(filtered)
            if len(filtered) == 1:
                self._model_combo.setCurrentIndex(0)
            self._status_label.setText(
                _("Showing {n} / {total} models").format(
                    n=len(filtered), total=len(self._all_models)
                )
            )

    # ------------------------------------------------------------------ #
    # Model combo helpers
    # ------------------------------------------------------------------ #

    def _populate_model_combo(self, models: list[tuple[int, str, str]]) -> None:
        """Populate the model combo box, preserving the current selection if possible."""
        current_id: int | None = self._model_combo.currentData()
        self._model_combo.clear()
        for mid, mfg, name in models:
            label = f"{mfg} — {name} (#{mid})" if mfg else f"{name} (#{mid})"
            self._model_combo.addItem(label, mid)
        for i in range(self._model_combo.count()):
            if self._model_combo.itemData(i) == current_id:
                self._model_combo.setCurrentIndex(i)
                break

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def is_enabled(self) -> bool:
        """Return True when this rig should be activated.

        Rig 1 is always enabled.  Rig 2 is enabled only when its checkbox
        is checked.
        """
        if self._enable_cb is None:
            return True
        return self._enable_cb.isChecked()

    def load(self, s: dict[str, Any]) -> None:
        """Restore form fields from a saved settings dictionary.

        Args:
            s: dict produced by :meth:`save` (may be a legacy ``rig_settings`` dict).
        """
        # Enable checkbox (Rig 2 only)
        if self._enable_cb is not None:
            checked = bool(s.get("enabled", False))
            self._enable_cb.blockSignals(True)
            self._enable_cb.setChecked(checked)
            self._enable_cb.blockSignals(False)
            self._form_widget.setEnabled(checked)

        # Connection mode
        if s.get("mode") == "sdr":
            self._radio_sdr.setChecked(True)
        elif s.get("mode") == "net":
            self._radio_net.setChecked(True)
        else:
            self._radio_direct.setChecked(True)

        # COM port
        port = str(s.get("port", ""))
        if port:
            idx = self._port_combo.findText(port)
            if idx >= 0:
                self._port_combo.setCurrentIndex(idx)
            else:
                self._port_combo.setEditText(port)

        # Baud rate
        baud = str(s.get("baud_rate", 9600))
        idx = self._baud_combo.findText(baud)
        if idx >= 0:
            self._baud_combo.setCurrentIndex(idx)

        # Rig model
        model_id = int(s.get("model_id", 1))
        for i in range(self._model_combo.count()):
            if self._model_combo.itemData(i) == model_id:
                self._model_combo.setCurrentIndex(i)
                break

        # NET settings
        self._host_edit.setText(str(s.get("host", "localhost")))
        self._net_port_spin.setValue(int(s.get("net_port", 4532 if self._rig_index == 1 else 4533)))

        # Radio Type (Rig 1) or Split Mode (Rig 2)
        if self._rig_index == 1 and self._radio_type_combo is not None:
            radio_type = str(s.get("radio_type", "full_duplex"))
            for i in range(self._radio_type_combo.count()):
                if self._radio_type_combo.itemData(i) == radio_type:
                    self._radio_type_combo.setCurrentIndex(i)
                    break
        elif self._rig_index == 2 and self._split_mode_combo is not None:
            split_mode = str(s.get("split_mode", "rig1_dl_rig2_ul"))
            for i in range(self._split_mode_combo.count()):
                if self._split_mode_combo.itemData(i) == split_mode:
                    self._split_mode_combo.setCurrentIndex(i)
                    break

        # CTCSS — migrate legacy "icom_civ" method to "hamlib" + satmode checkbox
        ctcss_method = str(s.get("ctcss_method", "hamlib"))
        if ctcss_method == "icom_civ":
            ctcss_method = "hamlib"
            self._icom_satmode_cb.setChecked(True)
        for i in range(self._ctcss_method_combo.count()):
            if self._ctcss_method_combo.itemData(i) == ctcss_method:
                self._ctcss_method_combo.setCurrentIndex(i)
                break
        self._ctcss_cat_on_edit.setText(str(s.get("ctcss_cat_on", "")))
        self._ctcss_cat_off_edit.setText(str(s.get("ctcss_cat_off", "")))
        self._icom_satmode_cb.setChecked(bool(s.get("icom_satmode_rig", False)))

        self._civ_addr_edit.setText(str(s.get("civ_addr", "")))
        self._on_ctcss_method_changed()
        self._on_model_changed(0)

    def save(self) -> dict[str, Any]:
        """Return the current form state as a settings dictionary.

        Returns:
            dict with all rig parameters.  Rig 2 dicts include an ``'enabled'``
            key set to the checkbox state.
        """
        model_id: int = self._model_combo.currentData() or 1
        if self._radio_sdr.isChecked():
            _mode = "sdr"
        elif self._radio_net.isChecked():
            _mode = "net"
        else:
            _mode = "direct"
        s: dict[str, Any] = {
            "mode": _mode,
            "port": self._port_combo.currentText(),
            "baud_rate": int(self._baud_combo.currentText()),
            "model_id": model_id,
            "host": self._host_edit.text(),
            "net_port": self._net_port_spin.value(),
            "civ_addr": self._civ_addr_edit.text().strip(),
            "ctcss_method": self._ctcss_method_combo.currentData() or "hamlib",
            "ctcss_cat_on": self._ctcss_cat_on_edit.text(),
            "ctcss_cat_off": self._ctcss_cat_off_edit.text(),
            "icom_satmode_rig": self._icom_satmode_cb.isChecked(),
        }
        # Rig 1: store its own radio_type (used when Rig 2 is disabled)
        if self._rig_index == 1 and self._radio_type_combo is not None:
            s["radio_type"] = self._radio_type_combo.currentData() or "full_duplex"
        # Rig 2: store split_mode; radio_type is derived by RigSettingsDialog._save_settings()
        if self._rig_index == 2 and self._split_mode_combo is not None:
            s["split_mode"] = self._split_mode_combo.currentData() or "rig1_dl_rig2_ul"
        if self._enable_cb is not None:
            s["enabled"] = self._enable_cb.isChecked()
        return s


class _AddRemoteHostDialog(QDialog):
    """Dialog for connecting to a SoapyRemote server ("Add Remote Host…").

    Lets the user manually specify a SoapySDRServer host/port when LAN
    broadcast auto-discovery doesn't reach it (e.g. a receiver on a separate
    network segment or reachable only over VPN).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("Add Remote Host"))
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self._host_edit = QLineEdit()
        self._host_edit.setPlaceholderText(_("e.g. 192.168.1.50 or shed.local"))
        form.addRow(_("Host:"), self._host_edit)

        self._port_spin = QSpinBox()
        self._port_spin.setRange(1, 65535)
        self._port_spin.setValue(55132)  # SoapySDRServer default
        form.addRow(_("Port:"), self._port_spin)

        self._driver_edit = QLineEdit()
        self._driver_edit.setPlaceholderText(_("optional, e.g. rtlsdr — auto-detect if blank"))
        form.addRow(_("Remote driver:"), self._driver_edit)

        self._label_edit = QLineEdit()
        self._label_edit.setPlaceholderText(_("optional display name"))
        form.addRow(_("Label:"), self._label_edit)

        layout.addLayout(form)

        info = QLabel(
            _(
                "The remote machine must be running SoapySDRServer (SoapyRemote)\n"
                "with the SDR's own SoapySDR module installed."
            )
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: gray;")
        layout.addWidget(info)

        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        bb.accepted.connect(self._on_accept)
        bb.rejected.connect(self.reject)
        layout.addWidget(bb)

    def _on_accept(self) -> None:
        if not self._host_edit.text().strip():
            self._host_edit.setFocus()
            return
        self.accept()

    def result_entry(self) -> dict[str, str]:
        """Return the entered host as a plain dict suitable for persistence."""
        return {
            "host": self._host_edit.text().strip(),
            "port": str(self._port_spin.value()),
            "driver_hint": self._driver_edit.text().strip(),
            "label": self._label_edit.text().strip(),
        }


# ---------------------------------------------------------------------------
# RigSettingsDialog
# ---------------------------------------------------------------------------


class _SdrSettingsPanel(QWidget):
    """SDR Settings tab panel.

    Allows the user to enumerate SoapySDR devices, configure the selected
    device, and assign it to Rig 1 or Rig 2.

    When SoapySDR is not installed, the panel shows an install prompt instead.
    """

    # Emitted when the assigned rig slot changes: value is 1, 2, or None.
    assigned_rig_changed = Signal(object)
    # Emitted from background thread when enumerate() completes. Second arg
    # is False for the local-hardware-only interim result (remote host
    # queries are still running) and True once that thread's whole cycle,
    # remote hosts included, has finished.
    _enumerate_done = Signal(object, bool)

    # Sample rates offered in the dropdown (Hz)
    _SAMPLE_RATES: list[tuple[str, float]] = [
        ("250 kHz", 250_000),
        ("1.0 MHz", 1_000_000),
        ("1.4 MHz", 1_400_000),
        ("1.8 MHz", 1_800_000),
        ("2.0 MHz", 2_000_000),
        ("2.4 MHz", 2_400_000),
        ("3.2 MHz", 3_200_000),
        ("4.0 MHz", 4_000_000),
    ]

    # Overall RX gain ceiling (dB) for drivers whose real range exceeds the
    # historical fixed QSpinBox max of 80.  HackRF has three independent
    # gain stages -- LNA 0-40, VGA 0-62, AMP (front-end preamp) 0/14 --
    # totalling 116 dB; the old fixed 0-80 range silently capped users out
    # of the top ~36 dB *and* the preamp entirely.  Measured impact: at the
    # UI's old default of 40 dB, SoapySDR's generic gain distribution left
    # AMP at 0 and VGA at only 12/62 -- driving all three stages to their
    # real maximum measured ~61x higher received amplitude on the same
    # signal.  RTL-SDR's own max (49.6 dB, single gain element -- no
    # AMP/VGA split) already fit the old range, so it is listed only for
    # clarity / to document the real ceiling.
    _GAIN_MAX_DB: dict[str, int] = {
        "hackrf": 116,
        "rtlsdr": 50,
    }
    _DEFAULT_GAIN_MAX_DB = 80  # unknown/other drivers: keep the old behavior

    # Whether a driver has real hardware AGC (SoapySDR hasGainMode()==True).
    # HackRF has none -- its "Auto" radio used to silently do nothing
    # (setGainMode() fails quietly, and the manual value is never sent
    # either since the pipeline only calls set_gain_db() in Manual mode --
    # see rig/controller.py SdrRigAdapter.connect()), leaving the real
    # hardware gain in whatever undefined state it was last in. Unknown
    # drivers default to True (Auto left selectable) so a device we simply
    # haven't hardcoded here isn't wrongly blocked from using AGC it may
    # genuinely support.
    _SUPPORTS_AGC: dict[str, bool] = {
        "rtlsdr": True,
        "hackrf": False,
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._devices: list[SdrDeviceInfo] = []
        # Devices returned by SdrDevice.enumerate() (real hardware / LAN-
        # broadcast-discovered SoapyRemote servers only). self._devices is
        # rebuilt from this plus self._remote_hosts on every change.
        self._hw_devices: list[SdrDeviceInfo] = []
        self._enum_running: bool = False
        # Manually-added SoapyRemote hosts (see "Add Remote Host…"), persisted
        # as part of sdr_settings so they survive restarts even when the
        # remote server isn't reachable via LAN broadcast discovery.
        self._remote_hosts: list[dict[str, str]] = []
        # host:port -> SdrDeviceInfo list, filled by the enumerate worker from a
        # direct query to each saved remote host (carries the real serial).
        self._remote_query_results: dict[str, list[SdrDeviceInfo]] = {}
        # Identity of the device _on_device_selected() last saw (see
        # _device_identity()) -- lets it tell "the user just picked a
        # different device" (default RF Gain to its max) apart from "the
        # same device got re-selected because enumerate() re-ran" (leave
        # whatever gain the user already dialed in alone).
        self._last_selected_identity: tuple[str, str] | None = None
        # Device identity load() is trying to get back to, set only from
        # saved settings and cleared once _rebuild_combo() actually finds a
        # matching device in self._devices. Separate from
        # _last_selected_identity because hardware enumeration is async:
        # load() calls _rebuild_combo() before it has run even once, so the
        # combo is briefly populated with only saved remote hosts and a
        # provisional selection has to be shown. That provisional pick must
        # not be treated as a real one (see the `provisional` parameter of
        # _on_device_selected()) -- otherwise it both overwrites
        # _last_selected_identity (permanently losing the saved device, see
        # _rebuild_combo()) and forces RF Gain to the provisional device's
        # max (clobbering the gain load() just restored).
        self._pending_restore_identity: tuple[str, str] | None = None
        self._enumerate_done.connect(self._on_enumerate)
        self._ppm_worker: PpmMeasureWorker | None = None
        self._ppm_progress: QProgressDialog | None = None
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        if not SOAPY_AVAILABLE:
            msg = QLabel(
                _(  # noqa: F823
                    "SoapySDR is not installed.\n"
                    "Use Help > SDR Device Installation to set up your device."
                )
            )
            msg.setWordWrap(True)
            msg.setStyleSheet("color: orange; font-weight: bold;")
            layout.addWidget(msg)
            layout.addStretch()
            return

        # -- Device selection row --
        dev_group = QGroupBox(_("SDR Device"))
        dev_form = self._dev_form = QFormLayout(dev_group)

        dev_row = QHBoxLayout()
        self._dev_combo = QComboBox()
        self._dev_combo.setMinimumWidth(260)
        # Connected once, for the lifetime of the panel. _rebuild_combo() uses
        # blockSignals() around clear()/repopulate instead of disconnecting and
        # reconnecting this on every call — disconnecting a bound method is
        # unreliable in PySide6 (silently fails, see _rebuild_combo), and
        # repeated failed-disconnect + reconnect cycles pile up duplicate
        # connections that can crash the interpreter at shutdown.
        self._dev_combo.currentIndexChanged.connect(self._on_device_selected)
        self._enum_btn = QPushButton(_("Enumerate"))
        self._enum_btn.clicked.connect(lambda: self._start_enumerate(force=True))
        dev_row.addWidget(self._dev_combo)
        dev_row.addWidget(self._enum_btn)
        dev_form.addRow(_("Device:"), dev_row)

        self._remote_discovery_chk = QCheckBox(_("Enable Remote SDR discovery"))
        self._remote_discovery_chk.setChecked(True)
        self._remote_discovery_chk.setToolTip(
            _(
                "Search the LAN for SoapySDR servers (SSDP / Bonjour) and allow\n"
                "connecting to Remote SDR hosts. SoapySDR runs this search on\n"
                "every SDR connection, local devices included — if a reachable\n"
                "server on your network never answers properly, that search can\n"
                "hang every SDR connection indefinitely. Turn this off if that\n"
                "happens; Remote SDR (including any added hosts below) will be\n"
                "unavailable until it is turned back on.\n"
                "Takes effect after restarting the app."
            )
        )
        dev_form.addRow("", self._remote_discovery_chk)
        _remote_discovery_hint = QLabel(_("(takes effect after restarting the app)"))
        _remote_discovery_hint.setStyleSheet("color: gray; font-size: 10px;")
        dev_form.addRow("", _remote_discovery_hint)

        remote_row = QHBoxLayout()
        self._add_remote_btn = QPushButton(_("Add Remote Host…"))
        self._add_remote_btn.setToolTip(
            _(
                "Connect to an SDR on another machine running SoapySDRServer\n"
                "(SoapyRemote), e.g. a receiver in a separate location."
            )
        )
        self._add_remote_btn.clicked.connect(self._on_add_remote_host)
        self._remove_remote_btn = QPushButton(_("Remove"))
        self._remove_remote_btn.setEnabled(False)
        self._remove_remote_btn.clicked.connect(self._on_remove_remote_host)
        remote_row.addWidget(self._add_remote_btn)
        remote_row.addWidget(self._remove_remote_btn)
        # The METEOR tab launches SatDump, which opens the SDR itself and
        # cannot reach SoapyRemote hosts, so warn here where they are added.
        _remote_meteor_note = QLabel(_("Remote SDRs cannot be used in the METEOR tab."))
        _remote_meteor_note.setStyleSheet("color: gray; font-size: 10px;")
        remote_row.addWidget(_remote_meteor_note)
        remote_row.addStretch()
        dev_form.addRow("", remote_row)

        self._driver_label = QLabel("—")
        dev_form.addRow(_("Driver:"), self._driver_label)

        self._serial_label = QLabel("—")
        dev_form.addRow(_("Serial:"), self._serial_label)
        # On Windows the row starts hidden and is revealed only for devices
        # that actually report a serial — see _update_serial_row().
        self._update_serial_row("")

        layout.addWidget(dev_group)

        # -- Configuration --
        cfg_group = QGroupBox(_("Configuration"))
        cfg_form = QFormLayout(cfg_group)

        self._rate_combo = QComboBox()
        for label, _hz in self._SAMPLE_RATES:
            self._rate_combo.addItem(label)
        self._rate_combo.setCurrentIndex(5)  # default 2.4 MHz
        cfg_form.addRow(_("Sample Rate:"), self._rate_combo)

        ppm_row = QHBoxLayout()
        self._ppm_spin = QSpinBox()
        self._ppm_spin.setRange(-200, 200)
        self._ppm_spin.setValue(0)
        self._ppm_spin.setSuffix(" ppm")
        ppm_row.addWidget(self._ppm_spin)
        self._ppm_measure_btn: QPushButton | None = None
        # Not offered on Windows: RtlSdrDirectDevice (the ctypes bypass used
        # there instead of SoapySDR, see device.py) reads via the
        # synchronous rtlsdr_read_sync() rather than an async callback
        # queue, which measurably showed ~25ms of dead time per 262144-
        # sample chunk between calls in testing -- producing a consistent
        # ~-23000ppm "measurement" that isn't a real clock error (crystal
        # oscillators don't deviate by 2%). Fixing that would mean
        # rewriting RtlSdrDirectDevice's read path to use
        # rtlsdr_read_async() (the way HackRfDirectDevice already does),
        # which is out of scope for this feature.
        if sys.platform != "win32":
            self._ppm_measure_btn = QPushButton(_("Measure…"))
            self._ppm_measure_btn.setToolTip(
                _(
                    "Automatically estimate the device's clock drift by comparing\n"
                    "actual samples received against the configured sample rate over\n"
                    "~65 seconds. No reference signal needed — same principle as the\n"
                    "standard rtl_test -p tool, but built in and works for any device."
                )
            )
            self._ppm_measure_btn.clicked.connect(self._on_measure_ppm)
            ppm_row.addWidget(self._ppm_measure_btn)
        cfg_form.addRow(_("PPM Correction:"), ppm_row)

        gain_row = QHBoxLayout()
        self._gain_auto_rb = QRadioButton(_("Auto"))
        self._gain_manual_rb = QRadioButton(_("Manual"))
        self._gain_auto_rb.setChecked(True)
        self._gain_spin = QSpinBox()
        self._gain_spin.setRange(0, 80)
        self._gain_spin.setValue(40)
        self._gain_spin.setSuffix(" dB")
        self._gain_spin.setEnabled(False)
        self._gain_auto_rb.toggled.connect(lambda on: self._gain_spin.setDisabled(on))
        gain_row.addWidget(self._gain_auto_rb)
        gain_row.addWidget(self._gain_manual_rb)
        gain_row.addWidget(self._gain_spin)
        cfg_form.addRow(_("RF Gain:"), gain_row)

        self._bias_tee_chk = QCheckBox(_("Enable Bias-T (powers external LNA via antenna port)"))
        cfg_form.addRow("", self._bias_tee_chk)

        self._lo_offset_spin = QSpinBox()
        self._lo_offset_spin.setRange(-2000, 2000)
        self._lo_offset_spin.setSingleStep(50)
        self._lo_offset_spin.setValue(0)
        self._lo_offset_spin.setSuffix(" kHz")
        self._lo_offset_spin.setToolTip(
            _(
                "Parks the receiver's local oscillator this far from the tracked signal, so its\n"
                "own LO-leakage spike (strong on zero-IF SDRs such as HackRF) lands away from the\n"
                "signal instead of on it. Used while Autotrack / Doppler tracking is active.\n"
                "Needs a sample rate high enough to hold the signal: keep |offset| below\n"
                "0.45 x sample rate (e.g. 700 kHz at 4.0 MHz). 0 = off."
            )
        )
        cfg_form.addRow(_("LO Offset:"), self._lo_offset_spin)

        layout.addWidget(cfg_group)

        # -- Rig slot assignment --
        assign_group = QGroupBox(_("Assign as"))
        assign_layout = QHBoxLayout(assign_group)
        self._rig1_rb = QRadioButton(_("Rig 1"))
        self._rig2_rb = QRadioButton(_("Rig 2"))
        self._rig_none_rb = QRadioButton(_("Not assigned"))
        self._rig_none_rb.setChecked(True)
        self._rig1_rb.toggled.connect(self._on_assignment_changed)
        self._rig2_rb.toggled.connect(self._on_assignment_changed)
        self._rig_none_rb.toggled.connect(self._on_assignment_changed)
        assign_layout.addWidget(self._rig1_rb)
        assign_layout.addWidget(self._rig2_rb)
        assign_layout.addWidget(self._rig_none_rb)
        layout.addWidget(assign_group)

        layout.addStretch()

        # Enumerate on first show (in background to avoid UI freeze on Windows)
        self._start_enumerate()

    # ------------------------------------------------------------------ #

    def _start_enumerate(self, force: bool = False) -> None:
        """Run SdrDevice.enumerate() in a background thread to avoid UI freeze.

        force=True bypasses the process-level cache (used when the user
        explicitly clicks the Enumerate button after plugging in a new device).
        """
        if not SOAPY_AVAILABLE:
            return
        if self._enum_running:
            return
        self._enum_running = True
        if hasattr(self, "_enum_btn"):
            self._enum_btn.setEnabled(False)

        import threading

        def _run() -> None:
            try:
                from sdr.device import SdrDevice

                devices = SdrDevice.enumerate(force=force)
            except Exception:
                devices = []
            # Report local hardware immediately -- before querying any
            # saved remote hosts below -- so the combo shows real devices
            # right away instead of only updating once at the very end of
            # this whole function. Each remote host query is now bounded to
            # ~2s by query_remote_host()'s own reachability pre-check, but
            # with several saved hosts (or before that fix landed) this
            # emit was the only one, and a single stale/unreachable host
            # made "opening SDR Settings" and "seeing the local RTL-SDR"
            # feel like completely unrelated events, 10+ seconds apart.
            # final=False: remote host queries are still pending below, so
            # leave _enum_running/the Enumerate button alone for now.
            self._enumerate_done.emit(devices, False)

            # Query each manually-added remote host directly (one targeted
            # request per host, no SSDP) so its real serial / hardware come
            # back instead of a blank placeholder. Keep the last successful
            # result for a host when this cycle's query comes back empty (a
            # transient network hiccup, or the server briefly unreachable):
            # unconditionally overwriting a known-good resolution with
            # "unknown" on every re-enumerate is what let the RF Gain range
            # (and driver/serial display) flip back to the un-resolved
            # default moments after the user had just seen the real device
            # and configured it.
            rq: dict[str, list[SdrDeviceInfo]] = dict(self._remote_query_results)
            for h in list(self._remote_hosts):
                key = self._remote_key(h)
                try:
                    from sdr.device import SdrDevice as _SD

                    result = _SD.query_remote_host(
                        h.get("host", ""),
                        h.get("port", "") or "55132",
                        h.get("driver_hint", ""),
                    )
                except Exception:
                    result = []
                if result or key not in rq:
                    rq[key] = result
            self._remote_query_results = rq
            # Re-deliver (same device list, refreshed remote host info) so
            # _rebuild_combo() picks up resolved remote labels/serials too.
            # final=True: the whole cycle is done now, re-enable Enumerate.
            self._enumerate_done.emit(devices, True)

        t = threading.Thread(target=_run, daemon=True)
        t.start()

    def _on_enumerate(self, devices: list[SdrDeviceInfo] | None = None, final: bool = True) -> None:
        """Apply an enumerate result to the combo.

        `final=False` marks the local-hardware-only interim result _run()
        emits before it has finished querying saved remote hosts (see
        _start_enumerate()) -- the combo still gets updated with real local
        devices right away, but _enum_running/the Enumerate button are left
        alone until the *actual* final=True result (remote queries done)
        arrives, so a second click mid-cycle can't race the same thread.
        """
        if final:
            self._enum_running = False
            if hasattr(self, "_enum_btn"):
                self._enum_btn.setEnabled(True)

        if devices is not None:
            self._hw_devices = devices
        if not SOAPY_AVAILABLE and devices is None:
            return
        self._rebuild_combo()

    def _rebuild_combo(self) -> None:
        """Recompute self._devices (hardware + saved remote hosts) and repopulate the combo."""
        # Remember the current selection before the list is replaced, so it can
        # be restored even when a remote host's label changes (placeholder ->
        # real device name after query_remote_host).
        _prev_idx = self._dev_combo.currentIndex() if hasattr(self, "_dev_combo") else -1
        _prev_dev = self._devices[_prev_idx] if 0 <= _prev_idx < len(self._devices) else None

        remote_infos: list[SdrDeviceInfo] = []
        for h in self._remote_hosts:
            queried = self._remote_query_results.get(self._remote_key(h)) or []
            # Fall back to the static placeholder when the host has not been
            # queried yet or was unreachable, so it can still be selected.
            remote_infos.extend(queried if queried else [self._remote_host_info(h)])
        self._devices = list(self._hw_devices) + remote_infos

        if not hasattr(self, "_dev_combo"):
            return

        def _same_device(a: SdrDeviceInfo, b: SdrDeviceInfo) -> bool:
            if a.display_name == b.display_name:
                return True
            ra = str(a.args.get("remote", "")).replace("tcp://", "")
            rb = str(b.args.get("remote", "")).replace("tcp://", "")
            return bool(ra) and ra == rb

        # Block signals instead of disconnect/reconnect around clear()+repopulate:
        # disconnecting a bound method is unreliable in PySide6 (see the
        # currentIndexChanged.connect() call in _setup_ui()), and clear() would
        # otherwise fire spurious currentIndexChanged events mid-rebuild.
        self._dev_combo.blockSignals(True)
        self._dev_combo.clear()
        if not self._devices:
            self._dev_combo.addItem(_("(no devices found)"))
        else:
            for d in self._devices:
                self._dev_combo.addItem(d.display_name)
        self._dev_combo.blockSignals(False)

        if not self._devices:
            self._driver_label.setText("—")
            self._serial_label.setText("—")
            self._update_serial_row("")
            if hasattr(self, "_remove_remote_btn"):
                self._remove_remote_btn.setEnabled(False)
        else:
            restored = 0
            # self._pending_restore_identity (set only by load(), from saved
            # settings) takes absolute priority over _prev_dev, which is
            # only the combo's *current* index at this exact moment. On
            # dialog open/settings load, hardware enumeration is async:
            # this method runs once right away with self._hw_devices still
            # empty (only saved remote hosts populate the combo, so a saved
            # local RTL-SDR/HackRF selection can't be found yet and index 0
            # -- a remote host -- would otherwise get picked), then again
            # once the real hardware list arrives. Reported live: RTL-SDR
            # selected and saved in SDR Settings, but reopening the dialog
            # showed a long-stale saved remote host instead, with RF Gain
            # reset to a generic 116dB -- caused by exactly this first,
            # premature pass being treated as a real selection (see the
            # `provisional` handling below and in _on_device_selected()).
            provisional = False
            if self._pending_restore_identity is not None:
                match = next(
                    (
                        i
                        for i, d in enumerate(self._devices)
                        if self._device_identity(d) == self._pending_restore_identity
                    ),
                    None,
                )
                if match is not None:
                    restored = match
                    self._pending_restore_identity = None
                else:
                    # Not found yet (hardware not enumerated on this pass) --
                    # show *something* for now via the ordinary _prev_dev
                    # heuristic, but keep self._pending_restore_identity set
                    # so the next _rebuild_combo() call (e.g. once real
                    # hardware enumerates) tries again, and mark this pick
                    # as provisional so it isn't mistaken for a real one.
                    provisional = True
                    if _prev_dev is not None:
                        restored = next(
                            (i for i, d in enumerate(self._devices) if _same_device(d, _prev_dev)),
                            0,
                        )
            elif _prev_dev is not None:
                restored = next(
                    (i for i, d in enumerate(self._devices) if _same_device(d, _prev_dev)),
                    0,
                )
            if restored != self._dev_combo.currentIndex():
                self._dev_combo.blockSignals(True)
                self._dev_combo.setCurrentIndex(restored)
                self._dev_combo.blockSignals(False)
            self._on_device_selected(restored, provisional=provisional)

    def _update_serial_row(self, serial: str) -> None:
        """Show or hide the Serial row for the selected device (Windows only).

        Windows RTL-SDR and HackRF bypass SoapySDR::Device::make() and drive
        the DLL through ctypes, and the patched findRTLSDR behind the WinUSB
        fix returns a bare device_index=0 entry without querying the dongle
        (see SdrDevice._win_filter_rtlsdr_by_count), so no serial ever
        reaches SdrDeviceInfo.  The resulting permanent "Serial: —" reads as
        a malfunction and has been reported as one.  A SoapyRemote device
        does carry the serial forwarded from the server, though, so key the
        row on whether a value actually arrived rather than on the driver.

        Other platforms always show the row, blank or not, as before.
        """
        if sys.platform != "win32":
            return
        self._dev_form.setRowVisible(self._serial_label, bool(serial))

    @classmethod
    def _gain_max_for_args(cls, args: dict[str, str]) -> int:
        """Real overall RX gain ceiling (dB) for a device's SoapySDR args.

        For a remote device the driver actually doing the receiving is
        `remote:driver`, not the literal "remote" in `driver`. A remote host
        whose driver isn't known *yet* -- the static placeholder shown before
        query_remote_host() resolves it, or an "Add Remote Host" entry whose
        driver-hint field was left blank -- defaults to the highest ceiling
        we know of rather than falling through to the flat 80 default.
        _rebuild_combo() re-runs _on_device_selected() on every enumerate
        cycle (dialog open, Enumerate press, adding a host, ...), so a
        transient query failure would otherwise narrow the range back to 80
        and QSpinBox.setValue()'s silent clamping would throw away a value
        the user had just set to e.g. 116 for a HackRF, moments later and
        with no warning. Too wide is harmless here -- SoapySDR clamps to the
        real device's own range when the gain is actually applied -- but too
        narrow silently destroys user input.
        """
        remote_drv = str(args.get("remote:driver") or "").lower()
        if remote_drv:
            return cls._GAIN_MAX_DB.get(remote_drv, cls._DEFAULT_GAIN_MAX_DB)
        if str(args.get("driver") or "").lower() == "remote":
            return max(cls._GAIN_MAX_DB.values())
        drv = str(args.get("driver") or "").lower()
        return cls._GAIN_MAX_DB.get(drv, cls._DEFAULT_GAIN_MAX_DB)

    @classmethod
    def _gain_max_for_device(cls, dev: SdrDeviceInfo) -> int:
        """Real overall RX gain ceiling (dB) for an enumerated device.

        Prefers `dev.gain_max_db` -- read straight from the device's own
        getGainRange() by query_remote_host() -- over the driver-name table
        in _gain_max_for_args(), so any SoapySDR-supported remote SDR gets
        its correct ceiling automatically, not just the handful of drivers
        (HackRF, RTL-SDR) we have hardcoded, verified values for. The table
        is still the fallback: local devices and not-yet-queried remote
        placeholders carry no gain_max_db.
        """
        if dev.gain_max_db is not None and dev.gain_max_db > 0:
            import math

            return max(1, math.ceil(dev.gain_max_db))
        return cls._gain_max_for_args(dev.args)

    @classmethod
    def _supports_agc_for_args(cls, args: dict[str, str]) -> bool:
        """Whether a device's SoapySDR args point at a driver with real AGC.

        Mirrors _gain_max_for_args(): the driver actually doing the
        receiving behind a remote host is `remote:driver`, and an
        unresolved remote (no driver hint yet) defaults to True (Auto left
        selectable) rather than guessing it unsupported -- same "don't
        narrow before we actually know" reasoning as the gain-range default.
        """
        remote_drv = str(args.get("remote:driver") or "").lower()
        if remote_drv:
            return cls._SUPPORTS_AGC.get(remote_drv, True)
        if str(args.get("driver") or "").lower() == "remote":
            return True
        drv = str(args.get("driver") or "").lower()
        return cls._SUPPORTS_AGC.get(drv, True)

    @classmethod
    def _supports_agc_for_device(cls, dev: SdrDeviceInfo) -> bool:
        """Whether an enumerated device has real hardware AGC.

        Prefers `dev.supports_agc` -- read straight from the device's own
        hasGainMode() by query_remote_host() -- over the driver-name table,
        so any SoapySDR-supported remote SDR is judged by what it actually
        reports rather than only the drivers hardcoded in _SUPPORTS_AGC.
        """
        if dev.supports_agc is not None:
            return dev.supports_agc
        return cls._supports_agc_for_args(dev.args)

    @staticmethod
    def _device_identity(d: SdrDeviceInfo) -> tuple[str, str]:
        """Stable "is this the same physical device as before" key.

        Prefers the hardware serial (present once a local device or a
        resolved remote one is identified) over a remote host's network
        address, which is *not* stable across a DHCP renewal, Wi-Fi roam,
        or the user typing a new hostname for the same box -- see
        _resolve_ipv4_host()/54c2e93. Falls back to the remote address only
        while a host is still an unresolved placeholder (no serial yet).
        """
        if d.serial:
            return (d.driver or "", d.serial)
        if (d.driver or "").lower() == "remote":
            return ("remote", str(d.args.get("remote", "")).replace("tcp://", ""))
        return (d.driver or "", "")

    def _on_device_selected(self, idx: int, provisional: bool = False) -> None:
        """Apply the device at `idx` to the driver/serial/gain UI.

        `provisional=True` marks a pick _rebuild_combo() made only because
        hardware enumeration hadn't returned yet when trying to restore a
        saved device (see self._pending_restore_identity) -- it must not be
        mistaken for a real selection: skips updating
        self._last_selected_identity and the RF-Gain-to-max reset below, so
        the saved gain isn't clobbered before the actually-saved device has
        even had a chance to be found on a later rebuild. The combo's own
        currentIndexChanged signal (a genuine user pick) never passes this.
        """
        if not self._devices or idx < 0 or idx >= len(self._devices):
            return
        d = self._devices[idx]
        self._driver_label.setText(d.driver or "—")
        self._serial_label.setText(d.serial or "—")
        self._update_serial_row(d.serial or "")
        if hasattr(self, "_gain_spin"):
            gain_max = self._gain_max_for_device(d)
            self._gain_spin.setRange(0, gain_max)
            if not provisional:
                # Any confirmed selection -- whether this is _rebuild_combo()
                # fulfilling the restore or a genuine user pick from the
                # combo -- means there's nothing left to keep chasing.
                # Without this, a user picking a different device before a
                # stuck/never-found pending restore target gave up (e.g. the
                # saved device was unplugged) would have that stale target
                # win again on the next Enumerate press.
                self._pending_restore_identity = None
                identity = self._device_identity(d)
                if identity != self._last_selected_identity:
                    # A genuinely different device from what was selected before
                    # (including the very first pick ever) -- default RF Gain to
                    # its real maximum. Guessing a "reasonable" manual gain by
                    # hand is close to impossible without knowing the specific
                    # hardware's actual range (see 2014e1a: HackRF's old 40 dB
                    # default left its front-end preamp off entirely, ~61x
                    # under real sensitivity). Start at max and let the user
                    # narrow it if a strong signal overloads, not the other way
                    # around. Re-selecting the *same* device across an
                    # enumerate refresh must not do this, or it would keep
                    # stomping on a gain the user deliberately dialed down.
                    self._gain_spin.setValue(gain_max)
                self._last_selected_identity = identity
        if hasattr(self, "_gain_auto_rb"):
            if self._supports_agc_for_device(d):
                self._gain_auto_rb.setToolTip(_("Uses the device's own hardware AGC."))
            else:
                # No real hardware AGC on this device (e.g. HackRF) -- Auto
                # instead runs a software AGC loop that watches for ADC
                # clipping and backs the gain off automatically. Surfaced as
                # a tooltip rather than a label change so the control itself
                # stays simple; see SdrDevice._sw_agc_step().
                self._gain_auto_rb.setToolTip(
                    _(
                        "This device has no hardware AGC. Auto uses a software\n"
                        "AGC instead: it starts at maximum gain and backs off\n"
                        "automatically if a strong signal saturates the receiver."
                    )
                )
        if hasattr(self, "_remove_remote_btn"):
            is_saved_remote = any(self._device_belongs_to_host(d, h) for h in self._remote_hosts)
            self._remove_remote_btn.setEnabled(is_saved_remote)

    # ------------------------------------------------------------------ #
    # SoapyRemote (remote SDR host) management
    # ------------------------------------------------------------------ #

    @staticmethod
    def _remote_key(entry: dict[str, str]) -> str:
        """`host:port` identity of a saved remote-host entry."""
        return f"{entry.get('host', '')}:{entry.get('port', '') or '55132'}"

    @classmethod
    def _device_belongs_to_host(cls, dev: SdrDeviceInfo, entry: dict[str, str]) -> bool:
        """True if `dev` was produced by (or is the placeholder for) `entry`.

        Matched on the remote address rather than an exact args comparison,
        because a queried device carries extra keys (serial, hardware, …) the
        static placeholder does not.
        """
        if (dev.driver or "").lower() != "remote":
            return False
        rem = str(dev.args.get("remote", "")).replace("tcp://", "")
        return rem == cls._remote_key(entry)

    @staticmethod
    def _remote_host_info(entry: dict[str, str]) -> SdrDeviceInfo:
        """Build a placeholder SdrDeviceInfo for a saved SoapyRemote host entry.

        Used before the host has been queried (or when it is unreachable); a
        successful query_remote_host() replaces it with the real device(s).
        """
        host = entry.get("host", "")
        port = entry.get("port", "") or "55132"
        driver_hint = entry.get("driver_hint", "")
        label = entry.get("label") or _("Remote: {host}").format(host=host)
        args: dict[str, str] = {"driver": "remote", "remote": f"{host}:{port}"}
        if driver_hint:
            args["remote:driver"] = driver_hint
        return SdrDeviceInfo(driver="remote", label=label, serial="", hardware="", args=args)

    def _on_add_remote_host(self) -> None:
        dlg = _AddRemoteHostDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._remote_hosts.append(dlg.result_entry())
        self._rebuild_combo()
        if hasattr(self, "_dev_combo") and self._dev_combo.count() > 0:
            self._dev_combo.setCurrentIndex(self._dev_combo.count() - 1)
        # Query the new host directly so its serial / hardware fill in.
        self._start_enumerate(force=True)

    def _on_remove_remote_host(self) -> None:
        idx = self._dev_combo.currentIndex()
        if not (0 <= idx < len(self._devices)):
            return
        d = self._devices[idx]
        if d.driver != "remote":
            return
        removed = [h for h in self._remote_hosts if self._device_belongs_to_host(d, h)]
        self._remote_hosts = [
            h for h in self._remote_hosts if not self._device_belongs_to_host(d, h)
        ]
        for h in removed:
            self._remote_query_results.pop(self._remote_key(h), None)
        self._rebuild_combo()

    def _on_assignment_changed(self, _checked: bool = False) -> None:
        """Emit assigned_rig_changed whenever the rig-slot radio buttons change."""
        if not hasattr(self, "_rig1_rb"):
            return
        if self._rig1_rb.isChecked():
            self.assigned_rig_changed.emit(1)
        elif self._rig2_rb.isChecked():
            self.assigned_rig_changed.emit(2)
        else:
            self.assigned_rig_changed.emit(None)

    def set_assigned_rig(self, rig: int | None) -> None:
        """Set the assigned rig slot programmatically (without triggering loops).

        Called by RigSettingsDialog when the user toggles the SDR button on a
        Rig tab so that this panel stays in sync.
        """
        if not hasattr(self, "_rig1_rb"):
            return
        for rb in (self._rig1_rb, self._rig2_rb, self._rig_none_rb):
            rb.blockSignals(True)
        if rig == 1:
            self._rig1_rb.setChecked(True)
        elif rig == 2:
            self._rig2_rb.setChecked(True)
        else:
            self._rig_none_rb.setChecked(True)
        for rb in (self._rig1_rb, self._rig2_rb, self._rig_none_rb):
            rb.blockSignals(False)

    def _on_measure_ppm(self) -> None:
        """Run PpmMeasureWorker against the currently selected device/rate."""
        idx = self._dev_combo.currentIndex()
        if not self._devices or not (0 <= idx < len(self._devices)):
            QMessageBox.warning(self, _("Measure PPM"), _("Select an SDR device first."))
            return

        info = self._devices[idx]
        rate_idx = self._rate_combo.currentIndex()
        rate_hz = (
            self._SAMPLE_RATES[rate_idx][1]
            if 0 <= rate_idx < len(self._SAMPLE_RATES)
            else 2_400_000
        )

        duration_s = 60.0
        if self._ppm_measure_btn is not None:
            self._ppm_measure_btn.setEnabled(False)
        progress = QProgressDialog(
            _("Measuring clock drift ({sec:.0f}s)…").format(sec=duration_s),
            _("Cancel"),
            0,
            100,
            self,
        )
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        progress.canceled.connect(self._on_cancel_measure_ppm)
        self._ppm_progress = progress

        worker = PpmMeasureWorker(info, rate_hz, duration_s=duration_s, parent=self)
        worker.progress.connect(self._on_ppm_measure_progress)
        worker.finished_ok.connect(self._on_ppm_measure_ok)
        worker.finished_err.connect(self._on_ppm_measure_err)
        self._ppm_worker = worker
        worker.start()

    def _on_cancel_measure_ppm(self) -> None:
        if self._ppm_worker is not None:
            self._ppm_worker.requestInterruption()

    def _on_ppm_measure_progress(self, fraction: float) -> None:
        if self._ppm_progress is not None:
            self._ppm_progress.setValue(int(fraction * 100))

    def _on_ppm_measure_ok(self, ppm: float) -> None:
        if self._ppm_measure_btn is not None:
            self._ppm_measure_btn.setEnabled(True)
        if self._ppm_progress is not None:
            self._ppm_progress.close()
            self._ppm_progress = None
        self._ppm_spin.setValue(round(ppm))
        QMessageBox.information(
            self,
            _("Measure PPM"),
            _("Measured clock drift: {ppm:.1f} ppm (set to {rounded}).").format(
                ppm=ppm, rounded=round(ppm)
            ),
        )

    def _on_ppm_measure_err(self, message: str) -> None:
        if self._ppm_measure_btn is not None:
            self._ppm_measure_btn.setEnabled(True)
        if self._ppm_progress is not None:
            self._ppm_progress.close()
            self._ppm_progress = None
        QMessageBox.warning(self, _("Measure PPM"), message)

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #

    def save(self) -> dict[str, object]:
        """Return a JSON-serialisable dict of current settings."""
        if not SOAPY_AVAILABLE or not hasattr(self, "_dev_combo"):
            return {"enabled": False}

        idx = self._dev_combo.currentIndex()
        device_args: dict[str, str] = {}
        gain_max_db: float | None = None
        device_identity: list[str] = []
        if self._devices and 0 <= idx < len(self._devices):
            device_args = dict(self._devices[idx].args)
            gain_max_db = self._devices[idx].gain_max_db
            device_identity = list(self._device_identity(self._devices[idx]))

        rate_idx = self._rate_combo.currentIndex() if hasattr(self, "_rate_combo") else 5
        rate_hz = (
            self._SAMPLE_RATES[rate_idx][1]
            if 0 <= rate_idx < len(self._SAMPLE_RATES)
            else 2_400_000
        )

        assigned: int | None = None
        if hasattr(self, "_rig1_rb") and self._rig1_rb.isChecked():
            assigned = 1
        elif hasattr(self, "_rig2_rb") and self._rig2_rb.isChecked():
            assigned = 2

        return {
            "enabled": assigned is not None,
            "assigned_rig": assigned,
            "device_args": device_args,
            "device_label": self._dev_combo.currentText(),
            "sample_rate_hz": rate_hz,
            "ppm": self._ppm_spin.value() if hasattr(self, "_ppm_spin") else 0,
            "lo_offset_hz": (
                self._lo_offset_spin.value() * 1000 if hasattr(self, "_lo_offset_spin") else 0
            ),
            "gain_auto": self._gain_auto_rb.isChecked() if hasattr(self, "_gain_auto_rb") else True,
            "gain_db": self._gain_spin.value() if hasattr(self, "_gain_spin") else 40,
            # The device's own real gain ceiling, if query_remote_host()
            # discovered one for it -- lets load() size the RF Gain spinbox
            # correctly at startup, before the async re-enumerate that would
            # otherwise rediscover it completes. See _gain_max_for_device().
            "gain_max_db": gain_max_db,
            # See _device_identity(): lets load() tell "this is the same
            # device the saved gain_db belongs to" from "a different device
            # got selected", so re-enumerating on startup doesn't itself
            # look like a fresh pick and reset gain_db back to the max.
            "device_identity": device_identity,
            "bias_tee": self._bias_tee_chk.isChecked() if hasattr(self, "_bias_tee_chk") else False,
            "remote_hosts": self._remote_hosts,
            "enable_remote_discovery": (
                self._remote_discovery_chk.isChecked()
                if hasattr(self, "_remote_discovery_chk")
                else True
            ),
        }

    def load(self, data: dict[str, object]) -> None:
        """Restore settings from a previously saved dict."""
        if not SOAPY_AVAILABLE or not hasattr(self, "_dev_combo"):
            return

        rate_hz = float(data.get("sample_rate_hz") or 2_400_000)  # type: ignore[arg-type]
        for i, (_lbl, r) in enumerate(self._SAMPLE_RATES):
            if abs(r - rate_hz) < 1:
                self._rate_combo.setCurrentIndex(i)
                break

        self._ppm_spin.setValue(int(data.get("ppm") or 0))  # type: ignore[call-overload]
        self._lo_offset_spin.setValue(
            round(float(data.get("lo_offset_hz") or 0) / 1000)  # type: ignore[arg-type]
        )

        gain_auto = bool(data.get("gain_auto", True))
        # setChecked(True) on the button that should end up checked, not
        # setChecked(False) on the other one -- Qt radio buttons in an
        # (implicit) exclusive group silently ignore setChecked(False) on
        # whichever one is currently the sole checked member, so calling
        # self._gain_auto_rb.setChecked(gain_auto) with gain_auto=False left
        # "Auto" checked (and the spin box disabled) even though gain_db
        # was correctly restored underneath.
        if gain_auto:
            self._gain_auto_rb.setChecked(True)
        else:
            self._gain_manual_rb.setChecked(True)
        # Set the range for the saved device *before* the value: enumerate()
        # runs async and _on_device_selected may not have widened it yet for
        # this device, and QSpinBox.setValue() silently clamps to whatever
        # range is current -- a saved HackRF gain above the old fixed 0-80
        # max would otherwise be clipped back down on every restart.
        saved_gain_max = data.get("gain_max_db")
        saved_args = data.get("device_args")
        if isinstance(saved_gain_max, (int, float)) and saved_gain_max > 0:
            import math

            self._gain_spin.setRange(0, max(1, math.ceil(saved_gain_max)))
        elif isinstance(saved_args, dict):
            self._gain_spin.setRange(0, self._gain_max_for_args(saved_args))
        self._gain_spin.setValue(int(data.get("gain_db") or 40))  # type: ignore[call-overload]
        # Remember which device gain_db belongs to (see _device_identity()):
        # _on_device_selected() defaults RF Gain to the device's max only when
        # the selection is a genuinely *different* device from this one, so
        # the async re-enumerate that follows startup restoring the same
        # saved device does not stomp on the value just set above.
        saved_identity = data.get("device_identity")
        if (
            isinstance(saved_identity, list)
            and len(saved_identity) == 2
            and all(isinstance(x, str) for x in saved_identity)
        ):
            self._last_selected_identity = (saved_identity[0], saved_identity[1])
            self._pending_restore_identity = self._last_selected_identity
        else:
            self._last_selected_identity = None
            self._pending_restore_identity = None
        self._bias_tee_chk.setChecked(bool(data.get("bias_tee", False)))

        assigned = data.get("assigned_rig")
        if assigned == 1:
            self._rig1_rb.setChecked(True)
        elif assigned == 2:
            self._rig2_rb.setChecked(True)
        else:
            self._rig_none_rb.setChecked(True)

        raw_remote_hosts = data.get("remote_hosts") or []
        if isinstance(raw_remote_hosts, list):
            self._remote_hosts = [dict(h) for h in raw_remote_hosts if isinstance(h, dict)]
            self._rebuild_combo()

        self._remote_discovery_chk.setChecked(bool(data.get("enable_remote_discovery", True)))


def _list_pactl_targets(kind: str) -> list[tuple[str, str]]:
    """Enumerate PipeWire/PulseAudio sinks or sources as (name, description).

    `kind` is "sinks" or "sources". Returns [] on non-Linux, when `pactl`
    is unavailable, or on any error. Monitor sources (".monitor" — a mirror
    of what a sink is playing, not a real capture device) are excluded.
    """
    if sys.platform != "linux" or shutil.which("pactl") is None:
        return []
    try:
        result = subprocess.run(
            ["pactl", "-f", "json", "list", kind],
            capture_output=True,
            text=True,
            timeout=3,
        )
        items = json.loads(result.stdout)
        out: list[tuple[str, str]] = []
        for item in items:
            name = item.get("name", "")
            if not name or name.endswith(".monitor"):
                continue
            out.append((name, item.get("description", name)))
        return out
    except Exception:
        return []


class _SoundCardPanel(QWidget):
    """Sound Card tab panel (4th tab in Rig Settings).

    Configures audio input/output devices for Communications features
    (APRS, Telemetry, future FT4/SSTV).  Uses :mod:`sounddevice` to
    enumerate host audio devices; falls back gracefully when the library
    is not installed.

    On Linux, also offers an explicit PipeWire sink/source pin (see
    ``src/comms/audio_device_manager.py`` module docstring) since the
    generic ``pipewire`` ALSA device otherwise silently follows whatever
    PipeWire currently considers the default — which changes when other USB
    audio devices are plugged in or removed.

    DB key written on OK: ``soundcard_settings`` — JSON dict.
    """

    #: Emitted from the shared-input audio callback thread with the current
    #: chunk's peak level in dBFS; Qt auto-queues this to the UI thread.
    level_updated = Signal(float)

    _METER_OWNER = "RigSettings/Meter"
    _METER_SAMPLE_RATE = 8_000  # plenty for a level meter, keeps resampling cheap
    _METER_MIN_INTERVAL_S = 0.05  # ~20fps UI update cap

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._meter_active = False
        self._last_meter_emit = 0.0
        self._setup_ui()
        self.level_updated.connect(self._on_level_updated)

    # ------------------------------------------------------------------ #
    # UI construction
    # ------------------------------------------------------------------ #

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        try:
            import sounddevice as sd

            self._sd = sd
            self._sd_available = True
        except ImportError:
            self._sd_available = False

        if not self._sd_available:
            msg = QLabel(
                _("sounddevice is not installed.\nInstall it with:  pip install sounddevice")
            )
            msg.setWordWrap(True)
            msg.setStyleSheet("color: orange; font-weight: bold;")
            layout.addWidget(msg)
            layout.addStretch()
            return

        # -- Device selection group --
        dev_group = QGroupBox(_("Audio Devices"))
        dev_form = QFormLayout(dev_group)

        # Input device row
        in_row = QHBoxLayout()
        self._in_combo = QComboBox()
        self._in_combo.setMinimumWidth(280)
        in_row.addWidget(self._in_combo)
        dev_form.addRow(_("Input device:"), in_row)
        self._in_combo.currentIndexChanged.connect(self._on_input_device_changed)

        # RX level meter — live while this tab/dialog is visible
        level_row = QHBoxLayout()
        self._level_bar = QProgressBar()
        self._level_bar.setRange(0, 100)
        self._level_bar.setValue(0)
        self._level_bar.setTextVisible(False)
        self._level_bar.setFixedHeight(14)
        level_row.addWidget(self._level_bar)
        self._level_label = QLabel(_("-- dBFS"))
        self._level_label.setMinimumWidth(70)
        level_row.addWidget(self._level_label)
        dev_form.addRow(_("RX Level:"), level_row)

        # Output device row
        out_row = QHBoxLayout()
        self._out_combo = QComboBox()
        self._out_combo.setMinimumWidth(280)
        out_row.addWidget(self._out_combo)
        dev_form.addRow(_("Output device:"), out_row)

        # Enumerate / Test row
        btn_row = QHBoxLayout()
        self._enum_btn = QPushButton(_("Refresh Devices"))
        self._enum_btn.clicked.connect(self._on_enumerate)
        btn_row.addWidget(self._enum_btn)
        self._test_btn = QPushButton(_("Test (loopback)"))
        self._test_btn.clicked.connect(self._on_test)
        btn_row.addWidget(self._test_btn)
        btn_row.addStretch()
        dev_form.addRow("", btn_row)

        layout.addWidget(dev_group)

        # -- Linux/PipeWire explicit pin group (hidden elsewhere / when pactl
        #    is unavailable) --
        self._pactl_ok = sys.platform == "linux" and shutil.which("pactl") is not None
        self._pin_in_combo: QComboBox | None = None
        self._pin_out_combo: QComboBox | None = None
        if self._pactl_ok:
            pin_group = QGroupBox(_("Pin to Device (Linux)"))
            pin_form = QFormLayout(pin_group)

            pin_note = QLabel(
                _(
                    "The devices above follow PipeWire's current default, which can "
                    "silently change when other USB audio devices are plugged in. "
                    "Pick a specific device below to always route to it."
                )
            )
            pin_note.setWordWrap(True)
            pin_note.setStyleSheet("color: #aaa;")
            pin_form.addRow(pin_note)

            self._pin_in_combo = QComboBox()
            self._pin_in_combo.setMinimumWidth(280)
            pin_form.addRow(_("Pin input to:"), self._pin_in_combo)

            self._pin_out_combo = QComboBox()
            self._pin_out_combo.setMinimumWidth(280)
            pin_form.addRow(_("Pin output to:"), self._pin_out_combo)

            layout.addWidget(pin_group)

        # -- Sample rate (fixed at 48000 for Direwolf compatibility) --
        rate_group = QGroupBox(_("Sample Rate"))
        rate_form = QFormLayout(rate_group)
        rate_label = QLabel("48000 Hz  " + _("(fixed — required by Direwolf)"))
        rate_label.setStyleSheet("color: #aaa;")
        rate_form.addRow(_("Rate:"), rate_label)
        layout.addWidget(rate_group)

        # -- Status row --
        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        layout.addWidget(self._status_label)

        layout.addStretch()

        # Populate on first open
        self._on_enumerate()

    # ------------------------------------------------------------------ #
    # Slots
    # ------------------------------------------------------------------ #

    def _on_enumerate(self) -> None:
        """Refresh input/output device lists from sounddevice."""
        if not self._sd_available:
            return

        # query_devices() only reports the list PortAudio built at start-up, so a
        # device that was replugged since looks unchanged. Rebuild the list first.
        from comms.audio_device_manager import get_audio_device_manager

        get_audio_device_manager().reinitialize_portaudio()
        try:
            devices = self._sd.query_devices()
        except Exception as exc:  # noqa: BLE001
            self._status_label.setText(_("Failed to query devices: {e}").format(e=exc))
            self._status_label.setStyleSheet("color: orange;")
            return

        default_in = self._sd.default.device[0]
        default_out = self._sd.default.device[1]
        try:
            host_names = [str(h["name"]) for h in self._sd.query_hostapis()]
        except Exception:  # noqa: BLE001
            host_names = []

        self._in_combo.clear()
        self._out_combo.clear()

        in_default_idx = 0
        out_default_idx = 0

        for idx, dev in enumerate(devices):
            name = f"{idx}: {dev['name']}"
            host = int(dev.get("hostapi", -1))
            if 0 <= host < len(host_names):
                # The same device is listed once per host API; show which one.
                name += f" [{host_names[host]}]"
            if dev["max_input_channels"] > 0:
                self._in_combo.addItem(name, idx)
                if idx == default_in:
                    in_default_idx = self._in_combo.count() - 1
            if dev["max_output_channels"] > 0:
                self._out_combo.addItem(name, idx)
                if idx == default_out:
                    out_default_idx = self._out_combo.count() - 1

        self._in_combo.setCurrentIndex(in_default_idx)
        self._out_combo.setCurrentIndex(out_default_idx)
        self._status_label.setText(_("{n} devices found.").format(n=len(devices)))
        self._status_label.setStyleSheet("color: #7bed9f;")

        if self._pactl_ok:
            self._populate_pin_combo(self._pin_in_combo, "sources")
            self._populate_pin_combo(self._pin_out_combo, "sinks")

    @staticmethod
    def _populate_pin_combo(combo: QComboBox | None, kind: str) -> None:
        if combo is None:
            return
        current = combo.currentData()
        combo.clear()
        combo.addItem(_("Auto (follow PipeWire default)"), None)
        for name, description in _list_pactl_targets(kind):
            combo.addItem(description, name)
        if current is not None:
            for i in range(combo.count()):
                if combo.itemData(i) == current:
                    combo.setCurrentIndex(i)
                    break

    # ------------------------------------------------------------------ #
    # RX level meter
    # ------------------------------------------------------------------ #

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._start_meter()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._stop_meter()

    def _on_input_device_changed(self) -> None:
        if self._meter_active:
            self._stop_meter()
            self._start_meter()

    def _start_meter(self) -> None:
        if not self._sd_available or self._meter_active:
            return
        try:
            from comms.audio_device_manager import get_audio_device_manager

            device = self._in_combo.currentData()
            get_audio_device_manager().acquire_input(
                self._METER_OWNER, device, self._METER_SAMPLE_RATE, self._on_audio_chunk
            )
            self._meter_active = True
        except Exception:  # noqa: BLE001
            pass

    def _stop_meter(self) -> None:
        if not self._meter_active:
            return
        from comms.audio_device_manager import get_audio_device_manager

        device = self._in_combo.currentData()
        get_audio_device_manager().release_input(self._METER_OWNER, device)
        self._meter_active = False
        self._level_bar.setValue(0)
        self._level_label.setText(_("-- dBFS"))

    def _on_audio_chunk(self, chunk: NDArray[np.float32]) -> None:
        """Runs on the shared audio callback thread — keep this fast."""
        if len(chunk) == 0:
            return
        now = time.monotonic()
        if now - self._last_meter_emit < self._METER_MIN_INTERVAL_S:
            return
        self._last_meter_emit = now
        peak = float(np.max(np.abs(chunk)))
        dbfs = 20.0 * math.log10(max(peak, 1e-6))
        self.level_updated.emit(dbfs)

    def _on_level_updated(self, dbfs: float) -> None:
        pct = max(0.0, min(100.0, (dbfs + 60.0) / 60.0 * 100.0))
        self._level_bar.setValue(int(pct))
        color = "#2ecc71" if dbfs < -12.0 else ("#f1c40f" if dbfs < -3.0 else "#e74c3c")
        self._level_bar.setStyleSheet(f"QProgressBar::chunk {{ background-color: {color}; }}")
        self._level_label.setText(_("{db:.0f} dBFS").format(db=dbfs))

    def _on_test(self) -> None:
        """Play a short 1 kHz tone through the selected output device."""
        if not self._sd_available:
            return

        out_idx = self._out_combo.currentData()
        if out_idx is None:
            return

        pin_target = self._pin_out_combo.currentData() if self._pin_out_combo is not None else None

        try:
            import numpy as np

            from comms.audio_device_manager import (
                get_audio_device_manager,
                pin_output_stream,
                snapshot_output_streams,
            )

            sr = 48000
            t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False)
            tone = (0.3 * np.sin(2 * math.pi * 1000 * t)).astype(np.float32)
            before = snapshot_output_streams() if pin_target else None
            get_audio_device_manager().ensure_output_ready(out_idx, sr)
            self._sd.play(tone, samplerate=sr, device=out_idx, blocking=False)
            if pin_target and before is not None:
                pin_output_stream(pin_target, before)
            self._status_label.setText(_("Playing 1 kHz test tone…"))
            self._status_label.setStyleSheet("color: #4a9eff;")
        except Exception as exc:  # noqa: BLE001
            self._status_label.setText(_("Test failed: {e}").format(e=exc))
            self._status_label.setStyleSheet("color: orange;")

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #

    def save(self) -> dict[str, object]:
        """Return a JSON-serialisable dict of current settings."""
        if not self._sd_available or not hasattr(self, "_in_combo"):
            return {"configured": False}

        from comms.audio_device_manager import describe_device

        in_name, in_api = describe_device(self._in_combo.currentData(), self._sd)
        out_name, out_api = describe_device(self._out_combo.currentData(), self._sd)
        return {
            "configured": True,
            "input_device_index": self._in_combo.currentData(),
            "input_device_label": self._in_combo.currentText(),
            "output_device_index": self._out_combo.currentData(),
            "output_device_label": self._out_combo.currentText(),
            # The index alone is only a position in PortAudio's list and moves
            # when USB audio devices come and go; the name identifies the device.
            "input_device_name": in_name,
            "input_device_hostapi": in_api,
            "output_device_name": out_name,
            "output_device_hostapi": out_api,
            "sample_rate_hz": 48000,
            "input_source_name": (
                self._pin_in_combo.currentData() if self._pin_in_combo is not None else None
            ),
            "output_sink_name": (
                self._pin_out_combo.currentData() if self._pin_out_combo is not None else None
            ),
        }

    def show_missing_devices(self, kinds: list[str]) -> None:
        """Warn that the saved input/output device is no longer present."""
        if not kinds or not hasattr(self, "_status_label"):
            return
        names = " / ".join(_("input") if k == "input" else _("output") for k in kinds)
        self._status_label.setText(
            _(
                "The previously selected Sound Card {names} device was not found. "
                "Select the device again, then press OK."
            ).format(names=names)
        )
        self._status_label.setStyleSheet("color: orange;")

    def load(self, data: dict[str, object]) -> None:
        """Restore settings from a previously saved dict."""
        if not self._sd_available or not hasattr(self, "_in_combo"):
            return

        in_idx = data.get("input_device_index")
        out_idx = data.get("output_device_index")

        if in_idx is not None:
            for i in range(self._in_combo.count()):
                if self._in_combo.itemData(i) == in_idx:
                    self._in_combo.setCurrentIndex(i)
                    break

        if out_idx is not None:
            for i in range(self._out_combo.count()):
                if self._out_combo.itemData(i) == out_idx:
                    self._out_combo.setCurrentIndex(i)
                    break

        in_source = data.get("input_source_name")
        if in_source is not None and self._pin_in_combo is not None:
            for i in range(self._pin_in_combo.count()):
                if self._pin_in_combo.itemData(i) == in_source:
                    self._pin_in_combo.setCurrentIndex(i)
                    break

        out_sink = data.get("output_sink_name")
        if out_sink is not None and self._pin_out_combo is not None:
            for i in range(self._pin_out_combo.count()):
                if self._pin_out_combo.itemData(i) == out_sink:
                    self._pin_out_combo.setCurrentIndex(i)
                    break


class RigSettingsDialog(QDialog):
    """Radio > Rig Settings dialog.

    Five tabs — Rig 1, Rig 2, SDR Settings, Sound Card and PTT — each backed
    by its panel.  Hamlib models are loaded once and shared between both
    rig panels.

    DB keys written on OK:
        ``rig1_settings``      — Rig 1 JSON dict
        ``rig2_settings``      — Rig 2 JSON dict (includes ``"enabled": bool``)
        ``sdr_settings``       — SDR JSON dict
        ``soundcard_settings`` — Sound Card JSON dict
    """

    def __init__(self, conn: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn = conn
        self.setWindowTitle(_("Rig Settings"))

        # Load models once; share between both panels to avoid double Hamlib scan
        self._all_models = _load_hamlib_models()
        self._panel1 = _RigPanel(1, self._all_models)
        self._panel2 = _RigPanel(2, self._all_models)
        self._sdr_panel = _SdrSettingsPanel()
        self._soundcard_panel = _SoundCardPanel()
        self._ptt_panel = PttPanel(_scan_serial_ports)

        # Snapshot of "Enable Remote SDR discovery" as loaded, compared against
        # the saved value in _save_settings() -- the setting only takes effect
        # on the next launch (SoapySDR never re-scans its plugin path
        # mid-process), so the caller (MainWindow._on_rig_settings()) restarts
        # the app when this flips instead of leaving the change silently
        # pending until the user happens to quit and relaunch on their own.
        self._initial_remote_discovery: bool = True
        self.remote_discovery_changed: bool = False

        self._setup_ui()
        self._load_settings()

        # Size from actual content instead of a stale fixed guess: a static
        # resize() call here drifts out of date as translations/combo
        # options grow (reported on macOS — the SDR-mode "Rig Type" combo's
        # longest option and the SDR radio's own label were both clipped at
        # an old fixed 560px width, with essentially zero margin once
        # measured against this dialog's real sizeHint()). The margin added
        # on top of sizeHint() covers native widget metrics (fonts, combo
        # box chrome) varying enough across platforms that the bare
        # sizeHint sometimes still clips by a few pixels on macOS
        # specifically. The floor keeps the previous 560x620 as a lower
        # bound so the dialog never gets smaller than before.
        hint = self.sizeHint()
        self.resize(max(hint.width() + 40, 560), max(hint.height() + 20, 620))

    # ------------------------------------------------------------------ #
    # UI construction
    # ------------------------------------------------------------------ #

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)

        self._tabs = QTabWidget()
        self._tabs.addTab(self._panel1, _("Rig 1"))
        self._tabs.addTab(self._panel2, _("Rig 2"))
        self._tabs.addTab(self._sdr_panel, _("SDR Settings"))
        self._tabs.addTab(self._soundcard_panel, _("Sound Card"))
        self._tabs.addTab(self._ptt_panel, _("PTT"))
        layout.addWidget(self._tabs)

        # Bidirectional sync: SDR tab ↔ Rig tabs
        self._sdr_panel.assigned_rig_changed.connect(self._on_sdr_assignment_changed)
        self._panel1.sdr_mode_changed.connect(lambda on: self._on_rig_sdr_toggled(1, on))
        self._panel2.sdr_mode_changed.connect(lambda on: self._on_rig_sdr_toggled(2, on))
        # PTT tab: an SDR rig / a disabled Rig 2 has nothing to configure
        self._panel1.sdr_mode_changed.connect(lambda _on: self._sync_ptt_panel())
        self._panel2.sdr_mode_changed.connect(lambda _on: self._sync_ptt_panel())
        if self._panel2._enable_cb is not None:
            self._panel2._enable_cb.toggled.connect(lambda _on: self._sync_ptt_panel())

        # Hamlib info row: shown only on Rig 1 / Rig 2 tabs, hidden on SDR tab
        from PySide6.QtWidgets import QWidget as _QWidget

        from core.hamlib_info import get_hamlib_version

        n = len(self._all_models)
        hamlib_ver = get_hamlib_version()
        self._hamlib_info_widget = _QWidget()
        info_row = QHBoxLayout(self._hamlib_info_widget)
        info_row.setContentsMargins(0, 0, 0, 0)
        self._status_label = QLabel(
            _("{n} rig models available  |  Hamlib {ver}").format(n=n, ver=hamlib_ver)
        )
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        info_row.addWidget(self._status_label)
        info_row.addStretch()
        hamlib_update_btn = QPushButton(_("Hamlib Update…"))
        hamlib_update_btn.setFlat(True)
        hamlib_update_btn.setStyleSheet("color: #3498db; text-decoration: underline;")
        hamlib_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        hamlib_update_btn.clicked.connect(self._on_hamlib_update)
        info_row.addWidget(hamlib_update_btn)
        layout.addWidget(self._hamlib_info_widget)

        # Hide Hamlib info row when the SDR tab (index 2) is active
        self._tabs.currentChanged.connect(self._on_tab_changed)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save_settings)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ------------------------------------------------------------------ #
    # Settings persistence
    # ------------------------------------------------------------------ #

    def _on_hamlib_update(self) -> None:
        from ui.hamlib_update_dialog import HamlibUpdateDialog

        HamlibUpdateDialog(self).exec()

    def _on_tab_changed(self, index: int) -> None:
        """Show Hamlib info row only on Rig 1 / Rig 2 tabs (not SDR or Sound Card tab)."""
        # Tab 0=Rig1, 1=Rig2, 2=SDR Settings, 3=Sound Card, 4=PTT
        self._hamlib_info_widget.setVisible(index < 2)

    def _sync_ptt_panel(self) -> None:
        """Push each Rig tab's SDR / enabled state into the PTT tab."""
        for idx, panel in ((1, self._panel1), (2, self._panel2)):
            self._ptt_panel.set_rig_state(idx, panel._radio_sdr.isChecked(), panel.is_enabled())

    def done(self, result: int) -> None:
        """Never leave a PTT test keying the transmitter when the dialog closes."""
        self._ptt_panel.release_all()
        super().done(result)

    def _on_sdr_assignment_changed(self, assigned_rig: object) -> None:
        """Sync Rig tab SDR radio buttons when the SDR panel assignment changes."""
        # Update Rig 1 tab without re-triggering the loop
        panel1_is_sdr = assigned_rig == 1
        if self._panel1._radio_sdr.isChecked() != panel1_is_sdr:
            self._panel1._radio_sdr.blockSignals(True)
            if panel1_is_sdr:
                self._panel1._radio_sdr.setChecked(True)
            elif self._panel1._radio_sdr.isChecked():
                self._panel1._radio_direct.setChecked(True)
            self._panel1._radio_sdr.blockSignals(False)
            self._panel1._on_mode_toggled()

        panel2_is_sdr = assigned_rig == 2
        if self._panel2._radio_sdr.isChecked() != panel2_is_sdr:
            self._panel2._radio_sdr.blockSignals(True)
            if panel2_is_sdr:
                self._panel2._radio_sdr.setChecked(True)
            elif self._panel2._radio_sdr.isChecked():
                self._panel2._radio_direct.setChecked(True)
            self._panel2._radio_sdr.blockSignals(False)
            self._panel2._on_mode_toggled()

    def _on_rig_sdr_toggled(self, rig_index: int, sdr_on: bool) -> None:
        """Sync the SDR panel assignment when a Rig tab SDR button is toggled."""
        if sdr_on:
            self._sdr_panel.set_assigned_rig(rig_index)
        else:
            # Only clear if this rig was the one assigned
            current = None
            if hasattr(self._sdr_panel, "_rig1_rb") and self._sdr_panel._rig1_rb.isChecked():
                current = 1
            elif hasattr(self._sdr_panel, "_rig2_rb") and self._sdr_panel._rig2_rb.isChecked():
                current = 2
            if current == rig_index:
                self._sdr_panel.set_assigned_rig(None)

    def _load_settings(self) -> None:
        """Load Rig 1 and Rig 2 settings from the DB.

        Migrates the legacy ``rig_settings`` key to ``rig1_settings`` on first
        open so existing configurations are not lost.
        """
        if not hasattr(self._conn, "execute"):
            return

        # --- Rig 1: migrate legacy 'rig_settings' → 'rig1_settings' ---
        row1 = self._conn.execute(
            "SELECT value FROM app_settings WHERE key = 'rig1_settings'"
        ).fetchone()
        if row1 is None:
            row_old = self._conn.execute(
                "SELECT value FROM app_settings WHERE key = 'rig_settings'"
            ).fetchone()
            if row_old and row_old["value"]:
                self._conn.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
                    "VALUES ('rig1_settings', ?, CURRENT_TIMESTAMP)",
                    (row_old["value"],),
                )
                self._conn.commit()
                row1 = self._conn.execute(
                    "SELECT value FROM app_settings WHERE key = 'rig1_settings'"
                ).fetchone()

        if row1 and row1["value"]:
            with contextlib.suppress(json.JSONDecodeError, TypeError):
                s1_loaded = json.loads(row1["value"])
                self._panel1.load(s1_loaded)
                self._ptt_panel.load(1, s1_loaded)

        # --- Rig 2 ---
        row2 = self._conn.execute(
            "SELECT value FROM app_settings WHERE key = 'rig2_settings'"
        ).fetchone()
        if row2 and row2["value"]:
            with contextlib.suppress(json.JSONDecodeError, TypeError):
                s2_loaded = json.loads(row2["value"])
                self._panel2.load(s2_loaded)
                self._ptt_panel.load(2, s2_loaded)

        # --- SDR ---
        row_sdr = self._conn.execute(
            "SELECT value FROM app_settings WHERE key = 'sdr_settings'"
        ).fetchone()
        if row_sdr and row_sdr["value"]:
            with contextlib.suppress(json.JSONDecodeError, TypeError):
                sdr_cfg = json.loads(row_sdr["value"])
                self._sdr_panel.load(sdr_cfg)
                self._initial_remote_discovery = bool(sdr_cfg.get("enable_remote_discovery", True))

        # Sync initial state: fire assignment signal so Rig tabs reflect loaded SDR setting
        self._sdr_panel._on_assignment_changed()
        # Also restore SDR radio button state on Rig panels from their own saved mode
        self._panel1._on_mode_toggled()
        self._panel2._on_mode_toggled()
        self._sync_ptt_panel()

        # --- Sound Card ---
        # Re-point the saved device numbers at the devices picked earlier before
        # they are shown (PortAudio numbers move when USB audio devices come and go).
        from comms.audio_device_manager import heal_soundcard_settings

        missing_sc = heal_soundcard_settings(self._conn)
        row_sc = self._conn.execute(
            "SELECT value FROM app_settings WHERE key = 'soundcard_settings'"
        ).fetchone()
        if row_sc and row_sc["value"]:
            with contextlib.suppress(json.JSONDecodeError, TypeError):
                sc_loaded = json.loads(row_sc["value"])
                for kind in missing_sc:
                    # Do not select whatever other device now has the old number.
                    sc_loaded.pop(f"{kind}_device_index", None)
                self._soundcard_panel.load(sc_loaded)
                self._soundcard_panel.show_missing_devices(missing_sc)

    def _save_settings(self) -> None:
        """Save Rig 1 and Rig 2 settings to the DB.

        When Rig 2 is enabled, ``radio_type`` for both rigs is derived
        automatically from Rig 2's split_mode selection so the caller
        never has to set both manually:

        * ``rig1_dl_rig2_ul`` → Rig 1 = rx_only, Rig 2 = tx_only
        * ``rig1_ul_rig2_dl`` → Rig 1 = tx_only, Rig 2 = rx_only
        """
        if not hasattr(self._conn, "execute"):
            return

        s1 = self._panel1.save()
        s2 = self._panel2.save()
        s1.update(self._ptt_panel.save(1))
        s2.update(self._ptt_panel.save(2))

        # Derive radio_type for both rigs from the split-mode combo when Rig 2 is active
        if s2.get("enabled", False):
            split_mode = str(s2.get("split_mode", "rig1_dl_rig2_ul"))
            if split_mode == "rig1_dl_rig2_ul":
                s1["radio_type"] = "rx_only"
                s2["radio_type"] = "tx_only"
            else:  # rig1_ul_rig2_dl
                s1["radio_type"] = "tx_only"
                s2["radio_type"] = "rx_only"
        # When Rig 2 is disabled, s1["radio_type"] comes from the Rig 1 panel as-is

        self._conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
            "VALUES ('rig1_settings', ?, CURRENT_TIMESTAMP)",
            (json.dumps(s1),),
        )
        self._conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
            "VALUES ('rig2_settings', ?, CURRENT_TIMESTAMP)",
            (json.dumps(s2),),
        )
        s_sdr = self._sdr_panel.save()
        self.remote_discovery_changed = (
            bool(s_sdr.get("enable_remote_discovery", True)) != self._initial_remote_discovery
        )
        self._conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
            "VALUES ('sdr_settings', ?, CURRENT_TIMESTAMP)",
            (json.dumps(s_sdr),),
        )
        s_sc = self._soundcard_panel.save()
        self._conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
            "VALUES ('soundcard_settings', ?, CURRENT_TIMESTAMP)",
            (json.dumps(s_sc),),
        )
        self._conn.commit()
