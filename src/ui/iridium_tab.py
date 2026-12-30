"""Iridium tab: wideband raw I/Q recording of the Iridium L-band (HackRF).

Opened from Communications > Iridium.  It records the whole Iridium downlink
band (1616-1626.5 MHz) as raw interleaved int8 I/Q ("ci8", the HackRF native
format and gr-iridium's input format) so the recording can be decoded offline.

The recording contains every signal in the band, including traffic that is not
public.  Keep the files local and do not share them.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from i18n import _
from sdr.device import SdrDeviceInfo
from sdr.raw_recorder import RawIqRecorder, estimate_bytes

IRIDIUM_CENTER_HZ = 1_622_000_000
# (label, sample rate in Hz).  10 Msps covers the whole downlink band.
SAMPLE_RATE_CHOICES: list[tuple[str, int]] = [
    ("10 Msps (whole band)", 10_000_000),
    ("5 Msps (half band, half the size)", 5_000_000),
]
DEFAULT_GAIN_DB = 60
DEFAULT_MINUTES = 2


def default_recording_dir() -> Path:
    """Folder holding the recordings (shared with the other I/Q recordings)."""
    return Path.home() / "iq_recordings"


def recording_filename(center_hz: float, sample_rate_hz: float, when: datetime) -> str:
    """Build the file name, which records the centre frequency and sample rate."""
    stamp = when.strftime("%Y%m%d_%H%M%S")
    return f"iridium_{stamp}_{center_hz / 1e6:.3f}M_{sample_rate_hz / 1e6:g}Msps.ci8"


def load_sdr_settings() -> dict[str, Any]:
    """Load the SDR settings saved by Rig Settings > SDR Settings."""
    try:
        from data.database import get_db_path

        db_path = get_db_path()
        if not db_path.exists():
            return {}
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'sdr_settings'"
            ).fetchone()
        finally:
            conn.close()
        if row and row[0]:
            return dict(json.loads(row[0]))
    except Exception:
        pass
    return {}


def device_info_from_settings(sdr: dict[str, Any]) -> SdrDeviceInfo | None:
    """Build the device descriptor from the saved SDR settings, or None if not configured."""
    if not sdr or not sdr.get("enabled"):
        return None
    raw = sdr.get("device_args")
    args = {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    return SdrDeviceInfo(
        driver=args.get("driver"),
        label=str(sdr.get("device_label", "SDR")),
        serial=args.get("serial", ""),
        hardware=args.get("hardware", ""),
        args=args,
    )


class IridiumTab(QWidget):
    """Non-resident tab opened from Communications > Iridium."""

    def __init__(
        self,
        sdr_control_tab: QWidget | None = None,
        sdr_widget: Any | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._sdr_control_tab = sdr_control_tab
        self._sdr_widget = sdr_widget
        self._recorder: RawIqRecorder | None = None
        self._build_ui()
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._refresh)
        self._update_estimate()
        self._update_device_label()

    # -- UI ---------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self._lbl_device = QLabel()
        self._lbl_device.setWordWrap(True)
        root.addWidget(self._lbl_device)

        grid = QGridLayout()
        self._spin_center = QDoubleSpinBox()
        self._spin_center.setDecimals(3)
        self._spin_center.setRange(1000.0, 1800.0)
        self._spin_center.setSuffix(" MHz")
        self._spin_center.setValue(IRIDIUM_CENTER_HZ / 1e6)
        self._combo_rate = QComboBox()
        for label, hz in SAMPLE_RATE_CHOICES:
            self._combo_rate.addItem(label, hz)
        self._spin_gain = QSpinBox()
        self._spin_gain.setRange(0, 102)
        self._spin_gain.setSuffix(" dB")
        self._spin_gain.setValue(DEFAULT_GAIN_DB)
        self._spin_minutes = QSpinBox()
        self._spin_minutes.setRange(1, 60)
        self._spin_minutes.setSuffix(_(" min"))
        self._spin_minutes.setValue(DEFAULT_MINUTES)
        self._chk_bias = QCheckBox(_("Bias-T (powers an external LNA)"))
        grid.addWidget(QLabel(_("Center:")), 0, 0)
        grid.addWidget(self._spin_center, 0, 1)
        grid.addWidget(QLabel(_("Sample rate:")), 0, 2)
        grid.addWidget(self._combo_rate, 0, 3)
        grid.addWidget(QLabel(_("RF gain:")), 1, 0)
        grid.addWidget(self._spin_gain, 1, 1)
        grid.addWidget(QLabel(_("Length:")), 1, 2)
        grid.addWidget(self._spin_minutes, 1, 3)
        grid.addWidget(self._chk_bias, 2, 0, 1, 4)
        grid.setColumnStretch(4, 1)
        root.addLayout(grid)

        self._lbl_estimate = QLabel()
        root.addWidget(self._lbl_estimate)

        buttons = QHBoxLayout()
        self._btn_rec = QPushButton(_("● REC"))
        self._btn_stop = QPushButton(_("■ STOP"))
        self._btn_stop.setEnabled(False)
        self._btn_folder = QPushButton(_("📁 Open Folder"))
        buttons.addWidget(self._btn_rec)
        buttons.addWidget(self._btn_stop)
        buttons.addWidget(self._btn_folder)
        buttons.addStretch(1)
        root.addLayout(buttons)

        self._bar = QProgressBar()
        self._bar.setRange(0, 1000)
        root.addWidget(self._bar)
        self._lbl_status = QLabel(_("Ready."))
        self._lbl_status.setWordWrap(True)
        root.addWidget(self._lbl_status)
        note = QLabel(
            _(
                "The recording holds every signal in the band, including traffic that is "
                "not public. Keep the file on this computer and do not share it."
            )
        )
        note.setWordWrap(True)
        root.addWidget(note)
        root.addStretch(1)

        self._btn_rec.clicked.connect(self._on_record)
        self._btn_stop.clicked.connect(self._on_stop)
        self._btn_folder.clicked.connect(self._on_open_folder)
        self._combo_rate.currentIndexChanged.connect(self._update_estimate)
        self._spin_minutes.valueChanged.connect(self._update_estimate)

    def _update_device_label(self) -> None:
        info = device_info_from_settings(load_sdr_settings())
        if info is None:
            self._lbl_device.setText(
                _("⚠  No SDR configured.  Open Radio > Rig Settings > SDR Settings.")
            )
        elif (info.driver or "").lower() != "hackrf":
            self._lbl_device.setText(
                _("⚠  {label}: wideband recording needs a HackRF.").format(label=info.label)
            )
        else:
            self._lbl_device.setText(_("SDR: {label}").format(label=info.label))

    def _selected_rate(self) -> int:
        return int(self._combo_rate.currentData())

    def _update_estimate(self) -> None:
        size = estimate_bytes(self._selected_rate(), self._spin_minutes.value() * 60.0)
        free = shutil.disk_usage(self._ensure_dir()).free
        self._lbl_estimate.setText(
            _("File size: about {size:.1f} GB   (free disk space: {free:.0f} GB)").format(
                size=size / 1e9, free=free / 1e9
            )
        )

    @staticmethod
    def _ensure_dir() -> Path:
        d = default_recording_dir()
        d.mkdir(parents=True, exist_ok=True)
        return d

    # -- recording --------------------------------------------------------

    def _disconnect_sdr(self) -> None:
        """Release the SDR held by SDR Control and grey that tab out."""
        w = self._sdr_widget
        if w is not None:
            try:
                if hasattr(w, "disconnect_sdr"):
                    w.disconnect_sdr()
                elif hasattr(w, "_on_disconnect"):
                    w._on_disconnect()
            except Exception:
                pass
        if self._sdr_control_tab is not None:
            self._sdr_control_tab.setEnabled(False)

    def _on_record(self) -> None:
        self._update_device_label()
        info = device_info_from_settings(load_sdr_settings())
        if info is None or (info.driver or "").lower() != "hackrf":
            self._lbl_status.setText(_("Select a HackRF in Radio > Rig Settings > SDR Settings."))
            return
        self._disconnect_sdr()
        center_hz = self._spin_center.value() * 1e6
        rate = float(self._selected_rate())
        path = self._ensure_dir() / recording_filename(center_hz, rate, datetime.now(UTC))
        rec = RawIqRecorder(info)
        ok = rec.start(
            path,
            center_hz=center_hz,
            sample_rate_hz=rate,
            gain_db=float(self._spin_gain.value()),
            duration_s=self._spin_minutes.value() * 60.0,
            bias_tee=self._chk_bias.isChecked(),
        )
        if not ok:
            self._lbl_status.setText(rec.error)
            self._reenable_sdr_tab()
            return
        meta = {
            "format": "ci8",
            "center_hz": center_hz,
            "sample_rate_hz": rate,
            "gain_db": self._spin_gain.value(),
            "start_utc": datetime.now(UTC).isoformat(),
            "device": info.label,
        }
        path.with_suffix(".json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        self._recorder = rec
        self._set_recording_ui(True)
        self._timer.start()

    def _on_stop(self) -> None:
        if self._recorder is not None:
            self._recorder.stop()
        self._refresh()

    def _refresh(self) -> None:
        rec = self._recorder
        if rec is None:
            return
        total = estimate_bytes(rec._sample_rate_hz, rec._duration_s)
        self._bar.setValue(int(1000 * rec.bytes_written / total) if total else 0)
        text = _("Recording: {sec:.0f} s   {size:.2f} GB   overflows: {ov}").format(
            sec=rec.elapsed_s, size=rec.bytes_written / 1e9, ov=rec.overflows
        )
        if rec.finished:
            self._timer.stop()
            self._set_recording_ui(False)
            self._reenable_sdr_tab()
            if rec.error:
                text = rec.error
            else:
                text = _("Saved: {path}   ({size:.2f} GB, overflows: {ov})").format(
                    path=rec.path, size=rec.bytes_written / 1e9, ov=rec.overflows
                )
            self._recorder = None
            self._update_estimate()
        self._lbl_status.setText(text)

    def _set_recording_ui(self, recording: bool) -> None:
        self._btn_rec.setEnabled(not recording)
        self._btn_stop.setEnabled(recording)
        for w in (self._spin_center, self._combo_rate, self._spin_gain, self._spin_minutes):
            w.setEnabled(not recording)
        self._chk_bias.setEnabled(not recording)

    def _reenable_sdr_tab(self) -> None:
        if self._sdr_control_tab is not None:
            self._sdr_control_tab.setEnabled(True)

    def _on_open_folder(self) -> None:
        d = self._ensure_dir()
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(d)])
        elif sys.platform == "win32":
            subprocess.Popen(["explorer", str(d)])
        else:
            subprocess.Popen(["xdg-open", str(d)])

    def closeEvent(self, event: QCloseEvent) -> None:
        """Stop a running recording and give the SDR back."""
        self._timer.stop()
        if self._recorder is not None:
            self._recorder.stop()
            self._recorder = None
        self._reenable_sdr_tab()
        super().closeEvent(event)
