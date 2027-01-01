"""Iridium tab: wideband raw I/Q recording of the Iridium L-band (HackRF).

Opened from Communications > Iridium.  It records the whole Iridium downlink
band (1616-1626.5 MHz) as raw interleaved int8 I/Q ("ci8", the HackRF native
format and gr-iridium's input format) so the recording can be decoded offline.

The recording contains every signal in the band, including traffic that is not
public.  Keep the files local and do not share them.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from comms.acars_log.store import AcarsLog
from comms.iridium.acars import IridiumAcarsMessage
from comms.iridium.live import LiveReceiver, parse_decoded_total
from comms.iridium.pipeline import IridiumAcarsPipeline, build_stage_commands
from comms.iridium.tools import find_tools
from i18n import _
from sdr.device import SdrDeviceInfo
from sdr.raw_recorder import RawIqRecorder, estimate_bytes
from ui.acars_table import AcarsTable
from ui.aircraft_log_window import show_aircraft_log
from ui.iq_waterfall import IqWaterfallDialog
from ui.iridium_overlay import IridiumRadarOverlay

IRIDIUM_CENTER_HZ = 1_622_000_000
# (label, sample rate in Hz).  10 Msps covers the whole downlink band.
SAMPLE_RATE_CHOICES: list[tuple[str, int]] = [
    ("10 Msps (whole band)", 10_000_000),
    ("5 Msps (half band, half the size)", 5_000_000),
]
DEFAULT_GAIN_DB = 70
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


def recording_parameters(
    path: Path, default_center_hz: float, default_rate_hz: float
) -> tuple[int, int, float]:
    """Return (centre Hz, sample rate Hz, start Unix time) of a ci8 recording.

    Read from the ``.json`` file written next to the recording, else from the
    file name, else from the defaults.
    """
    center, rate, start = default_center_hz, default_rate_hz, 0.0
    m = re.search(r"_(\d+(?:\.\d+)?)M_(\d+(?:\.\d+)?)Msps", path.name)
    if m:
        center, rate = float(m.group(1)) * 1e6, float(m.group(2)) * 1e6
    try:
        meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        center = float(meta.get("center_hz", center))
        rate = float(meta.get("sample_rate_hz", rate))
        start = datetime.fromisoformat(str(meta["start_utc"])).timestamp()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    if start <= 0:
        stat = path.stat()
        start = stat.st_mtime - stat.st_size / (2 * rate)
    return round(center), round(rate), start


class IridiumTab(QWidget):
    """Non-resident tab opened from Communications > Iridium."""

    # Emitted from the decoder's reader threads.
    _message_received = Signal(object)
    _decoder_status = Signal(str)
    _decoder_finished = Signal()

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
        self._pipeline: IridiumAcarsPipeline | None = None
        self._last_decoder_lines: list[str] = []
        self._live: LiveReceiver | None = None
        self._overlay: IridiumRadarOverlay | None = None
        self._decoded_total = 0
        self._log = AcarsLog()
        self._build_ui()
        self._apply_mode()
        self._waterfall = IqWaterfallDialog(
            _("Iridium Waterfall"),
            _(
                "Bursts appear as short marks. The picture moves during live "
                "reception and recording."
            ),
            fft_size=1024,
            peak=True,
            parent=self,
        )
        self._message_received.connect(self._add_message)
        self._decoder_status.connect(self._on_decoder_status)
        self._decoder_finished.connect(self._on_decode_done)
        self._live_timer = QTimer(self)
        self._live_timer.setInterval(1000)
        self._live_timer.timeout.connect(self._refresh_live)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._refresh)
        self._update_estimate()
        self._update_device_label()

    # -- UI ---------------------------------------------------------------

    def attach_overlay(self, overlay: IridiumRadarOverlay) -> None:
        """Show the satellites overhead on the radars until this tab closes."""
        self._overlay = overlay
        overlay.setParent(self)
        overlay.start()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        modes = QHBoxLayout()
        self._btn_mode_live = QPushButton(_("Live Mode"))
        self._btn_mode_record = QPushButton(_("Recording Mode"))
        self._mode_group = QButtonGroup(self)
        for btn in (self._btn_mode_live, self._btn_mode_record):
            btn.setCheckable(True)
            # A checked button must stand out in both light and dark themes.
            btn.setStyleSheet("QPushButton:checked { background: #2d6cdf; color: white; }")
            self._mode_group.addButton(btn)
            modes.addWidget(btn)
        self._btn_mode_live.setChecked(True)
        self._btn_mode_live.toggled.connect(self._apply_mode)
        modes.addStretch(1)
        btn_waterfall = QPushButton(_("Waterfall"))
        btn_waterfall.setAutoDefault(False)
        btn_waterfall.clicked.connect(self._on_waterfall)
        modes.addWidget(btn_waterfall)
        root.addLayout(modes)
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
        self._spin_minutes.setSuffix(_(" minutes"))
        self._spin_minutes.setValue(DEFAULT_MINUTES)
        self._chk_bias = QCheckBox(_("Bias-T (powers an external LNA)"))
        # On by default: the usual L-band antennas are active ones.
        self._chk_bias.setChecked(True)
        grid.addWidget(QLabel(_("Center:")), 0, 0)
        grid.addWidget(self._spin_center, 0, 1)
        grid.addWidget(QLabel(_("Sample rate:")), 0, 2)
        grid.addWidget(self._combo_rate, 0, 3)
        grid.addWidget(QLabel(_("RF gain:")), 1, 0)
        grid.addWidget(self._spin_gain, 1, 1)
        self._lbl_length = QLabel(_("Length:"))
        grid.addWidget(self._lbl_length, 1, 2)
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
        self._lbl_note = QLabel(
            _(
                "The recording holds every signal in the band, including traffic that is "
                "not public. Keep the file on this computer and do not share it."
            )
        )
        self._lbl_note.setWordWrap(True)
        root.addWidget(self._lbl_note)

        decode = QHBoxLayout()
        self._btn_live = QPushButton(_("▶ Start Live"))
        self._btn_live_stop = QPushButton(_("■ Stop Live"))
        self._btn_live_stop.setEnabled(False)
        decode.addWidget(self._btn_live)
        decode.addWidget(self._btn_live_stop)
        self._btn_decode = QPushButton(_("📂 Decode Recording…"))
        self._btn_decode_stop = QPushButton(_("■ Stop Decoding"))
        self._btn_decode_stop.setEnabled(False)
        decode.addWidget(self._btn_decode)
        decode.addWidget(self._btn_decode_stop)
        btn_log = QPushButton(_("Aircraft Log"))
        btn_log.clicked.connect(lambda: show_aircraft_log(self))
        decode.addWidget(btn_log)
        decode.addStretch(1)
        root.addLayout(decode)
        self._lbl_decode = QLabel(_("Only public ACARS messages are shown; nothing else."))
        self._lbl_decode.setWordWrap(True)
        self._table = AcarsTable()
        status_row = QHBoxLayout()
        status_row.addWidget(self._lbl_decode, 1)
        status_row.addWidget(self._table.chk_hide_acks)
        root.addLayout(status_row)
        root.addWidget(self._table, 1)
        self._btn_live.clicked.connect(self._on_live_start)
        self._btn_live_stop.clicked.connect(self._on_live_stop)
        self._btn_decode.clicked.connect(self._on_decode)
        self._btn_decode_stop.clicked.connect(self._on_decode_stop)

        self._btn_rec.clicked.connect(self._on_record)
        self._btn_stop.clicked.connect(self._on_stop)
        self._btn_folder.clicked.connect(self._on_open_folder)
        self._combo_rate.currentIndexChanged.connect(self._update_estimate)
        self._spin_minutes.valueChanged.connect(self._update_estimate)

    def _on_waterfall(self) -> None:
        self._waterfall.show()
        self._waterfall.raise_()

    def _apply_mode(self) -> None:
        """Show only the controls that belong to the selected mode."""
        live = self._btn_mode_live.isChecked()
        for btn in (self._btn_live, self._btn_live_stop):
            btn.setVisible(live)
        for w in (
            self._lbl_length,
            self._spin_minutes,
            self._lbl_estimate,
            self._btn_rec,
            self._btn_stop,
            self._btn_folder,
            self._bar,
            self._lbl_status,
            self._lbl_note,
            self._btn_decode,
            self._btn_decode_stop,
        ):
            w.setVisible(not live)

    def _set_mode_enabled(self, enabled: bool) -> None:
        """Lock the mode while something is running, so its Stop button stays visible."""
        self._btn_mode_live.setEnabled(enabled)
        self._btn_mode_record.setEnabled(enabled)

    def _update_device_label(self) -> None:
        info = device_info_from_settings(load_sdr_settings())
        if info is None:
            self._lbl_device.setText(
                _("⚠  No SDR configured.  Open Radio > Rig Settings > SDR Settings.")
            )
        elif info.hardware_driver != "hackrf":
            self._lbl_device.setText(
                _("⚠  {label}: this tab needs a HackRF.").format(label=info.label)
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
        if info is None or info.hardware_driver != "hackrf":
            self._lbl_status.setText(_("Select a HackRF in Radio > Rig Settings > SDR Settings."))
            return
        self._disconnect_sdr()
        center_hz = self._spin_center.value() * 1e6
        rate = float(self._selected_rate())
        path = self._ensure_dir() / recording_filename(center_hz, rate, datetime.now(UTC))
        rec = RawIqRecorder(info)
        self._waterfall.set_tuning(center_hz, rate)
        ok = rec.start(
            path,
            center_hz=center_hz,
            sample_rate_hz=rate,
            gain_db=float(self._spin_gain.value()),
            duration_s=self._spin_minutes.value() * 60.0,
            bias_tee=self._chk_bias.isChecked(),
            tap=self._waterfall.push_iq,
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

    # -- decoding ---------------------------------------------------------

    def _on_decode(self) -> None:
        name, _filter = QFileDialog.getOpenFileName(
            self,
            _("Decode Recording"),
            str(self._ensure_dir()),
            _("Iridium recordings (*.ci8)"),
        )
        if name:
            self.decode_file(Path(name))

    # -- live reception ---------------------------------------------------

    def _on_live_start(self) -> None:
        if self._live is not None or self._pipeline is not None:
            return
        self._update_device_label()
        info = device_info_from_settings(load_sdr_settings())
        if info is None or info.hardware_driver != "hackrf":
            self._lbl_decode.setText(_("Select a HackRF in Radio > Rig Settings > SDR Settings."))
            return
        tools = find_tools()
        if tools is None:
            self._lbl_decode.setText(
                _("The Iridium decoder (gr-iridium and iridium-toolkit) is not installed.")
            )
            return
        center_hz = round(self._spin_center.value() * 1e6)
        rate = self._selected_rate()
        stages = build_stage_commands(
            tools.extractor,
            tools.toolkit_dir,
            tools.python,
            center_hz=center_hz,
            sample_rate_hz=rate,
        )
        pipeline = IridiumAcarsPipeline(
            stages,
            self._message_received.emit,
            self._decoder_status.emit,
            lambda _rc: self._decoder_finished.emit(),
        )
        try:
            pipeline.start()
        except OSError as exc:
            self._lbl_decode.setText(_("Could not start the decoder: {error}").format(error=exc))
            return
        self._disconnect_sdr()
        self._waterfall.set_tuning(center_hz, rate)
        live = LiveReceiver(info, pipeline, tap=self._waterfall.push_iq)
        if not live.start(
            center_hz=center_hz,
            sample_rate_hz=rate,
            gain_db=float(self._spin_gain.value()),
            bias_tee=self._chk_bias.isChecked(),
        ):
            pipeline.stop()
            self._reenable_sdr_tab()
            self._lbl_decode.setText(live.error)
            return
        self._pipeline = pipeline
        self._live = live
        self._decoded_total = 0
        self._last_decoder_lines = []
        self._table.setRowCount(0)
        self._set_live_ui(True)
        self._live_timer.start()
        self._refresh_live()

    def _live_summary(self, live: LiveReceiver) -> str:
        return _(
            "{sec:.0f} s   bursts decoded: {bursts}   data frames (IDA): {ida}   "
            "ACARS: {acars}   received: {pct:.0f}%   overflows: {ov}   dropped: {drop}"
        ).format(
            sec=live.elapsed_s,
            bursts=self._decoded_total,
            ida=self._pipeline.ida_frames if self._pipeline is not None else 0,
            acars=self._table.rowCount(),
            pct=100 * live.received_fraction,
            ov=live.overflows,
            drop=live.dropped_blocks,
        )

    def _refresh_live(self) -> None:
        live = self._live
        if live is None:
            return
        if live.error:
            self._finish_live(live.error)
            return
        self._lbl_decode.setText(_("Live: ") + self._live_summary(live))

    def _on_live_stop(self) -> None:
        if self._live is not None:
            self._finish_live(_("Stopped. ") + self._live_summary(self._live))

    def _finish_live(self, text: str) -> None:
        live, pipeline = self._live, self._pipeline
        if live is None:
            return
        self._live_timer.stop()
        self._live = None
        live.stop()
        if pipeline is not None:
            pipeline.stop()
        self._pipeline = None
        self._set_live_ui(False)
        self._reenable_sdr_tab()
        self._lbl_decode.setText(text)

    def _set_live_ui(self, live: bool) -> None:
        self._set_mode_enabled(not live)
        self._btn_live.setEnabled(not live)
        self._btn_live_stop.setEnabled(live)
        for w in (
            self._btn_rec,
            self._btn_decode,
            self._spin_center,
            self._combo_rate,
            self._spin_gain,
            self._chk_bias,
        ):
            w.setEnabled(not live)

    # -- file decoding ----------------------------------------------------

    def decode_file(self, path: Path) -> bool:
        """Start decoding a recording; return False (with a status message) on failure."""
        if self._pipeline is not None:
            return False
        tools = find_tools()
        if tools is None:
            self._lbl_decode.setText(
                _("The Iridium decoder (gr-iridium and iridium-toolkit) is not installed.")
            )
            return False
        try:
            center, rate, start = recording_parameters(
                path, self._spin_center.value() * 1e6, self._selected_rate()
            )
            stages = build_stage_commands(
                tools.extractor,
                tools.toolkit_dir,
                tools.python,
                center_hz=center,
                sample_rate_hz=rate,
                start_time=start,
                input_file=path,
            )
            pipeline = IridiumAcarsPipeline(
                stages,
                self._message_received.emit,
                self._decoder_status.emit,
                lambda _rc: self._decoder_finished.emit(),
            )
            pipeline.start()
        except OSError as exc:
            self._lbl_decode.setText(_("Could not start the decoder: {error}").format(error=exc))
            return False
        pipeline.close_input()
        self._pipeline = pipeline
        self._last_decoder_lines = []
        self._table.setRowCount(0)
        self._set_decoding_ui(True)
        self._lbl_decode.setText(_("Decoding {name}…").format(name=path.name))
        return True

    def _add_message(self, msg: IridiumAcarsMessage) -> None:
        self._table.add_message(
            msg.timestamp, msg.direction, msg.registration, msg.flight, msg.label, msg.text
        )
        self._log.add(
            "iridium",
            msg.timestamp,
            msg.direction,
            msg.registration,
            msg.flight,
            msg.label,
            msg.text,
        )

    def _on_decoder_status(self, line: str) -> None:
        self._last_decoder_lines = [*self._last_decoder_lines[-4:], line]
        total = parse_decoded_total(line)
        if total is not None:
            self._decoded_total = total

    def _on_decode_done(self) -> None:
        if self._live is not None:
            detail = self._last_decoder_lines[-1] if self._last_decoder_lines else ""
            self._finish_live(_("Decoding failed: {detail}").format(detail=detail))
            return
        pipeline = self._pipeline
        if pipeline is None:
            return
        pipeline.stop()
        self._pipeline = None
        self._set_decoding_ui(False)
        if any(pipeline.return_codes):
            detail = self._last_decoder_lines[-1] if self._last_decoder_lines else ""
            self._lbl_decode.setText(
                _("Decoding failed: {detail}").format(detail=detail or pipeline.return_codes)
            )
        else:
            self._lbl_decode.setText(
                _("Decoding finished: {n} ACARS messages ({ida} IDA data frames).").format(
                    n=self._table.rowCount(), ida=pipeline.ida_frames
                )
            )

    def _on_decode_stop(self) -> None:
        if self._pipeline is None or self._live is not None:
            return
        self._pipeline.stop()
        self._pipeline = None
        self._set_decoding_ui(False)
        self._lbl_decode.setText(_("Decoding stopped."))

    def _set_decoding_ui(self, decoding: bool) -> None:
        self._set_mode_enabled(not decoding)
        self._btn_decode.setEnabled(not decoding)
        self._btn_decode_stop.setEnabled(decoding)
        self._btn_rec.setEnabled(not decoding)
        self._btn_live.setEnabled(not decoding)

    def _set_recording_ui(self, recording: bool) -> None:
        self._set_mode_enabled(not recording)
        self._btn_decode.setEnabled(not recording)
        self._btn_live.setEnabled(not recording)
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
        """Stop a running recording or decoding and give the SDR back."""
        if self._overlay is not None:
            self._overlay.stop()
        self._waterfall.close()
        self._on_live_stop()
        self._on_decode_stop()
        self._timer.stop()
        if self._recorder is not None:
            self._recorder.stop()
            self._recorder = None
        self._reenable_sdr_tab()
        super().closeEvent(event)
