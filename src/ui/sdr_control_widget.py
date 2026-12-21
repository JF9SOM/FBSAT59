"""
SDR Control tab widget.

SdrControlWidget — Active only when an SDR device is connected (Rig 1 or Rig 2).
Contains three panels:
  - Spectrum display  (real-time FFT via QtCharts QLineSeries)
  - Demodulator       (mode / filter / volume / AGC / start-stop audio)
  - IQ Recorder       (bandwidth / record / stop / elapsed time)

The widget is notified of transponder changes from RadioControlWidget so it
can auto-select the correct demodulation mode.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCharts import QChart, QChartView, QLineSeries, QValueAxis
from PySide6.QtCore import (
    QDate,
    QDateTime,
    QPointF,
    Qt,
    QTime,
    QTimer,
    QTimeZone,
    Signal,
    Slot,
)
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core.data_paths import KIND_IQ, get_dir
from i18n import _
from sdr import SOAPY_AVAILABLE
from sdr.overview import MODE_STANDARD
from sdr.recorder import CLIP_WARN_FRACTION
from sdr.spikes import suppress_spikes
from ui.sdr_overview_dialog import CLICK_TIME_AND_OFFSET, SdrOverviewDialog
from ui.sdr_waterfall_dialog import SdrWaterfallDialog

if SOAPY_AVAILABLE:
    from sdr.demodulator import DemodMode

logger = logging.getLogger(__name__)

_CLIP_ALERT_AFTER_S = 10  # sustained clipping before the first alert
_CLIP_REPEAT_S = 60  # re-alert interval while it continues
_CLIP_RED_FRACTION = 0.05

# Spectrum chart Y-axis range (dBFS). The axis follows the noise floor:
# [floor - _SPECTRUM_BELOW_DB, floor + _SPECTRUM_SPAN_DB]; the fixed values
# are only the initial range before the first spectrum arrives.
_SPECTRUM_YMIN: float = -90.0
_SPECTRUM_YMAX: float = 0.0
_SPECTRUM_FLOOR_PERCENTILE: float = 10.0
_SPECTRUM_BELOW_DB: float = 5.0
_SPECTRUM_SPAN_DB: float = 40.0
# Exponential smoothing per frame (spectrum_ready is ~10 fps): ~0.4 s time
# constant for the trace, slower for the floor so the axis does not jitter.
_SPECTRUM_AVG_ALPHA: float = 0.22
_SPECTRUM_FLOOR_ALPHA: float = 0.1
_SPECTRUM_AXIS_STEP_DB: float = 5.0

# Passband tune step options (label, Hz)
_TUNE_STEPS: list[tuple[str, int]] = [
    ("100 Hz", 100),
    ("500 Hz", 500),
    ("1 kHz", 1_000),
    ("5 kHz", 5_000),
    ("10 kHz", 10_000),
]

# IQ recording bandwidths offered in the dropdown
_REC_BANDWIDTHS: list[tuple[str, int]] = [
    ("50 kHz", 50_000),
    ("100 kHz", 100_000),
    ("250 kHz", 250_000),
    ("500 kHz", 500_000),
    ("1 MHz", 1_000_000),
    ("2 MHz", 2_000_000),
    ("4 MHz", 4_000_000),
]


_REC_BW_SETTING_KEY = "sdr_rec_bw_hz"


def _load_rec_bw_index() -> int:
    """Index into _REC_BANDWIDTHS saved by the user, or the 250 kHz default."""
    default = 2
    try:
        from data.database import get_db_path

        db_path = get_db_path()
        if not db_path.exists():
            return default
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = ?", (_REC_BW_SETTING_KEY,)
            ).fetchone()
        finally:
            conn.close()
        if row and row[0]:
            saved_hz = int(row[0])
            for i, (_label, hz) in enumerate(_REC_BANDWIDTHS):
                if hz == saved_hz:
                    return i
    except Exception:
        logger.debug("Could not load saved IQ record bandwidth", exc_info=True)
    return default


def _save_rec_bw_hz(bw_hz: int) -> None:
    """Persist the IQ recording bandwidth so Autotrack recordings reuse it."""
    try:
        from data.database import get_db_path

        db_path = get_db_path()
        if not db_path.exists():
            return
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                (_REC_BW_SETTING_KEY, str(bw_hz)),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.debug("Could not save IQ record bandwidth", exc_info=True)


def _format_mmss(seconds: float) -> str:
    """Format a duration in seconds as MM:SS for the playback position slider."""
    total = max(0, int(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


class SdrControlWidget(QWidget):
    """
    SDR Control panel.

    Call set_pipeline(pipeline) when an SDR connects.
    Call set_pipeline(None) when it disconnects.
    """

    # Emitted when the user tunes within the transponder passband.
    # Value is the cumulative offset in Hz from the Doppler-corrected centre.
    tune_offset_changed: Signal = Signal(float)

    # Emitted when the SDR Lock button is toggled. Independent of Radio
    # Control's own Lock ("L") button/_trsp_lock, which is for CAT-rig dial
    # feedback and Rig1<->Rig2 TX mirroring — this one only ever affects
    # whichever rig slot is the SDR.
    sdr_lock_changed: Signal = Signal(bool)

    # Emitted when the Freq box is manually edited (editingFinished) while a
    # transponder is selected. Value is the requested absolute frequency in
    # Hz. MainWindow (not this widget) knows the Doppler-corrected centre
    # needed to fold this into _sdr_tune_offset — see
    # MainWindow._on_sdr_manual_freq_requested(). With no transponder
    # selected, _on_freq_edited() instead retunes the device directly and
    # this signal is not emitted at all.
    manual_freq_requested: Signal = Signal(float)

    # Emitted when the user picks a .iq.wav file via the "▶ Play…" button.
    # MainWindow owns the actual RigController, so it -- not this widget --
    # calls SdrRigAdapter.connect_from_file() and re-runs the same
    # pipeline-attach/notify path a live connect uses
    # (_on_rig_slot_connected()). Pause/resume/seek/offset changes during
    # an already-loaded playback are handled locally in this widget
    # instead (see _on_stop_play_clicked() etc.) -- they only touch
    # self._pipeline / self._pipeline._device, the same objects
    # set_pipeline() already handed this widget, so no round trip through
    # MainWindow is needed for those.
    play_recording_requested: Signal = Signal(str)
    # A click on the recording overview moved the playback to this position (seconds).
    overview_seek_done: Signal = Signal(float)
    # IQ recording input is overloaded (fraction 0..1): emitted once the
    # clipping has lasted _CLIP_ALERT_AFTER_S seconds, then every
    # _CLIP_REPEAT_S seconds while it continues.
    clipping_alert: Signal = Signal(float)
    clipping_cleared: Signal = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pipeline: Any = None  # SDRPipeline | None
        self._waterfall_dialog: SdrWaterfallDialog | None = None
        self._recording = False
        # The IQRecorder that _start_recording() actually started. Kept
        # separately from self._pipeline because the pipeline can be swapped
        # or detached mid-recording (Rig Settings OK reconnects the SDR), and
        # stop must reach the recorder that is running, not the new pipeline's.
        self._active_recorder: Any = None
        self._clip_bad_ticks = 0
        self._clip_alerted = False
        self._tune_offset_hz: float = 0.0  # cumulative passband tune offset
        # Whether Radio Control currently has a transponder selected — see
        # set_transponder_active().
        self._transponder_active: bool = False
        # Spectrogram window of the recording last opened with "Open…" (or None).
        self._overview_dialog: SdrOverviewDialog | None = None
        # The overview's "On click" menu, kept for the windows opened later.
        self._overview_click_mode: int = CLICK_TIME_AND_OFFSET
        # Set only while play_recording_requested is being emitted.
        self._start_paused_next: bool = False
        # True while self._pipeline is backed by a recorded .iq.wav file
        # rather than live hardware -- see set_pipeline()'s is_replay param.
        self._is_replay: bool = False
        # UTC vs local time for the waterfall's live burst times, see set_use_utc().
        self._use_utc: bool = True
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1_000)
        self._status_timer.timeout.connect(self._update_rec_status)
        self._gain_timer = QTimer(self)
        self._gain_timer.setInterval(1_000)
        self._gain_timer.timeout.connect(self._update_gain_label)
        # True while _update_playback_position() moves the slider itself, so
        # _on_playback_slider_changed() can tell that apart from the user.
        self._updating_playback_slider: bool = False
        self._playback_timer = QTimer(self)
        self._playback_timer.setInterval(250)
        self._playback_timer.timeout.connect(self._update_playback_position)
        self._setup_ui()
        self._set_sdr_connected(False)  # grey out until SDR connects

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def _set_sdr_connected(self, connected: bool) -> None:
        """Enable/disable controls except the file-manager buttons.

        Panels are kept enabled so Qt parent-disables don't block child widgets.
        Instead, each child widget is enabled/disabled individually, skipping
        the two file-manager buttons which must remain accessible at all times.
        """
        self._waterfall_btn.setEnabled(connected)
        # "📂 Open…" must stay usable with no SDR connected at all -- that
        # is the whole point of file playback. Its own paired controls
        # (Play / Stop / Offset / seek slider) are gated separately by
        # _set_replay_controls_enabled(), driven by set_pipeline()'s
        # is_replay flag rather than plain connected-ness.
        _always_enabled = {self._open_btn}
        for panel in (
            self._spectrum_panel,
            self._tune_panel,
            self._demod_panel,
            self._recorder_panel,
        ):
            for child in panel.findChildren(QWidget):
                if child not in _always_enabled:
                    child.setEnabled(connected)
            # Keep the group-box title/frame itself enabled so it renders normally
            # (disabling the QGroupBox would grey out the title text too, which is fine,
            # but more importantly it would re-disable our exempt children above).

    def set_use_utc(self, use_utc: bool) -> None:
        """Show live burst times in the waterfall in UTC or local time (View > Time Zone)."""
        self._use_utc = use_utc
        if self._waterfall_dialog is not None:
            self._waterfall_dialog.set_use_utc(use_utc)

    def set_pipeline(self, pipeline: Any, is_replay: bool = False) -> None:  # SDRPipeline | None
        """Attach or detach the active SDRPipeline.

        *is_replay* marks *pipeline* as backed by a recorded .iq.wav file
        (SdrRigAdapter.is_replay) rather than live hardware -- set by
        MainWindow's IQ-recording-playback handler right after
        connect_from_file() + _on_rig_slot_connected(). It gates the
        Stop/Offset/seek-slider controls (meaningless for a live device)
        and switches the waterfall's frequency axis to relative Hz (see
        SdrWaterfallDialog.set_pipeline()).
        """
        if self._waterfall_dialog is not None:
            self._waterfall_dialog.set_pipeline(pipeline, is_replay)
        # A recording belongs to the pipeline that produced it: finalise it
        # before that pipeline is replaced or detached, so the file is closed
        # instead of being left open (and unwritten) when the pipeline goes.
        resume_recording = False
        if self._recording and pipeline is not self._pipeline:
            self._stop_recording()
            # Swapped for another live pipeline (e.g. SDR settings changed):
            # carry on recording into a new file. Detaching (None, LOS,
            # manual disconnect) or switching to file playback ends it.
            resume_recording = pipeline is not None and not is_replay
        # Detach old pipeline
        if self._pipeline is not None:
            try:
                self._pipeline.spectrum_ready.disconnect(self._on_spectrum)
                self._pipeline.center_freq_changed.disconnect(self._on_center_freq)
                self._pipeline.status_changed.disconnect(self._on_status)
            except Exception:
                pass

        self._pipeline = pipeline
        self._is_replay = is_replay
        if pipeline is not None:
            # A fresh pipeline starts with speaker output off; keep the toggle in step.
            self._audio_on = False
            self._refresh_audio_toggle_btn()
        if pipeline is not None and not is_replay:
            self._gain_timer.start()
        else:
            self._gain_timer.stop()
        self._update_gain_label()
        self._set_sdr_connected(pipeline is not None)
        self._set_replay_controls_enabled(pipeline is not None and is_replay)
        if pipeline is not None and is_replay:
            self._load_playback_start_time()
            self._playback_timer.start()
            self._update_playback_position()
        else:
            self._playback_timer.stop()

        if pipeline is not None:
            pipeline.spectrum_ready.connect(self._on_spectrum)
            pipeline.center_freq_changed.connect(self._on_center_freq)
            pipeline.status_changed.connect(self._on_status)
            self._status_label.setText(_("SDR Connected"))
            # Apply the currently selected demod mode to the new pipeline.
            # Without this, switching satellites before Connect leaves the
            # pipeline in its default mode (USB) regardless of what the
            # combo box shows.
            self._on_mode_changed(self._mode_combo.currentIndex())
            # Reflect whatever the device is already tuned to (e.g. the
            # Doppler-corrected transponder frequency, or the device's
            # power-on default) so the manual tune field doesn't silently
            # retune the SDR the first time the user presses Tune.
            device = getattr(pipeline, "_device", None)
            if device is not None:
                self._manual_freq_spin.blockSignals(True)
                self._manual_freq_spin.setValue(device.center_freq / 1e6)
                self._manual_freq_spin.blockSignals(False)
        else:
            self._status_label.setText(_("SDR Disconnected"))
            self._set_audio(False)
            self._stop_recording()

        if resume_recording:
            try:
                self._start_recording()
                logger.info("IQ recording resumed in a new file after the SDR pipeline changed")
            except Exception:
                logger.exception("Could not resume IQ recording after the SDR pipeline changed")

    def set_transponder_mode(self, satnogs_mode: str) -> None:
        """Auto-select demodulator mode from a SATNOGS transponder mode string."""
        if not SOAPY_AVAILABLE:
            return
        mode = DemodMode.from_satnogs(satnogs_mode)
        mode_map = {
            DemodMode.NFM: 0,
            DemodMode.USB: 1,
            DemodMode.LSB: 2,
            DemodMode.CW: 3,
        }
        idx = mode_map.get(mode, 1)
        self._mode_combo.setCurrentIndex(idx)

    def reset_tune_offset(self) -> None:
        """Reset the passband tune offset to zero.

        Called on transponder change, and by the "T" button — which now
        means "reset to the transponder's Doppler-corrected centre
        frequency", matching Radio Control's own "T" — to return the SDR
        there after using the arrows/Freq box to explore its passband.
        The "T" button is disabled whenever no transponder is selected
        (see set_transponder_active()), so this only ever fires with one
        selected.
        """
        self._tune_offset_hz = 0.0
        self.tune_offset_changed.emit(0.0)

    def set_transponder_active(self, active: bool) -> None:
        """Track whether Radio Control currently has a transponder selected.

        Gates the "T" button — there is no Doppler-corrected centre to
        reset to without one — and switches the arrows/Freq box between
        offset-based tuning (persists through MainWindow's
        dl_rig1 = dl_corr + _sdr_tune_offset write, regardless of SDR
        Lock state) and tuning the device directly. The latter is needed
        because MainWindow._doppler_cycle() returns immediately without a
        transponder selected, so nothing would ever consume an
        accumulated offset in that state.
        """
        self._transponder_active = active
        self._tune_btn.setEnabled(active)

    def start_iq_recording_for_autotrack(self) -> None:
        """Start IQ recording (called by Autotrack on AOS)."""
        if self._pipeline is not None and not self._recording:
            self._start_recording()

    def stop_iq_recording_for_autotrack(self) -> None:
        """Stop IQ recording (called by Autotrack on LOS)."""
        if self._recording:
            self._stop_recording()

    def set_satellite_info(self, norad: int, name: str) -> None:
        """Store satellite info used to name IQ recordings."""
        self._sat_norad = norad
        self._sat_name = name

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _setup_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setSpacing(6)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setSpacing(8)
        scroll.setWidget(inner)
        outer.addWidget(scroll)

        # Status bar + Waterfall popup button (right side of the same row —
        # keeping it out of the Spectrum group box below so that panel
        # doesn't grow taller just to host it).
        status_row = QHBoxLayout()
        self._status_label = QLabel(_("SDR Disconnected"))
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status_label.setStyleSheet("color: gray; font-weight: bold;")
        status_row.addWidget(self._status_label, stretch=1)
        self._gain_label = QLabel("")
        self._gain_label.setStyleSheet("color: gray;")
        self._gain_label.setToolTip(
            _("Total RX gain now applied. In Auto, HackRF's software AGC changes it in 6 dB steps.")
        )
        status_row.addWidget(self._gain_label)
        self._waterfall_btn = QPushButton(_("🌊 Waterfall"))
        self._waterfall_btn.setToolTip(
            _("Open a scrolling spectrum + waterfall popup for this SDR")
        )
        self._waterfall_btn.clicked.connect(self._on_show_waterfall)
        status_row.addWidget(self._waterfall_btn)
        layout.addLayout(status_row)

        # Spectrum
        self._spectrum_panel = self._build_spectrum_panel()
        layout.addWidget(self._spectrum_panel)
        # Passband tuning (also hosts the manual absolute-frequency field)
        self._tune_panel = self._build_tune_panel()
        layout.addWidget(self._tune_panel)
        # Demodulator
        self._demod_panel = self._build_demod_panel()
        layout.addWidget(self._demod_panel)
        # IQ recorder
        self._recorder_panel = self._build_recorder_panel()
        layout.addWidget(self._recorder_panel)
        layout.addStretch()

        # Private state
        self._sat_norad = 0
        self._sat_name = "unknown"

    def _build_spectrum_panel(self) -> QGroupBox:
        grp = QGroupBox(_("Spectrum"))
        v = QVBoxLayout(grp)

        # QtCharts spectrum display
        # Smoothing state (see _on_spectrum): linear-power running average,
        # smoothed noise floor, current Y range and tuned centre in MHz.
        self._spec_avg: np.ndarray | None = None
        self._spec_floor_db: float | None = None
        self._spec_ymin: float = _SPECTRUM_YMIN
        self._spec_ymax: float = _SPECTRUM_YMAX
        self._center_marker_mhz: float | None = None
        self._spectrum_series = QLineSeries()
        pen = QPen(QColor("#00dcff"))
        pen.setWidth(1)
        self._spectrum_series.setPen(pen)

        # Centre-frequency marker — a vertical dashed line at the SDR's
        # actual tuned frequency, drawn on top of the trace. The FFT data
        # (SDRPipeline._compute_fft()) is already centred on center_freq,
        # so this mostly reinforces that visually, but it also gives an
        # explicit "this is where you're tuned" reference point regardless
        # of where a signal peak happens to fall — there was previously no
        # visual indicator of the tuned frequency on the chart at all
        # (GitHub Issue #12 follow-up: "Would be nice if this was centered
        # or a mark that the tune is at").
        self._center_marker_series = QLineSeries()
        marker_pen = QPen(QColor("#ff3b30"))
        marker_pen.setWidth(1)
        marker_pen.setStyle(Qt.PenStyle.DashLine)
        self._center_marker_series.setPen(marker_pen)

        self._spectrum_chart = QChart()
        self._spectrum_chart.addSeries(self._spectrum_series)
        self._spectrum_chart.addSeries(self._center_marker_series)
        self._spectrum_chart.setBackgroundBrush(QColor("#1a1a2e"))
        self._spectrum_chart.legend().hide()
        self._spectrum_chart.setMargins(
            __import__("PySide6.QtCore", fromlist=["QMargins"]).QMargins(4, 4, 4, 4)
        )

        # Axes
        self._freq_axis = QValueAxis()
        self._freq_axis.setTitleText(_("Frequency (MHz)"))
        self._freq_axis.setLabelFormat("%.3f")
        self._freq_axis.setLabelsColor(QColor("#cccccc"))
        self._freq_axis.setGridLineColor(QColor("#333355"))

        self._pwr_axis = QValueAxis()
        self._pwr_axis.setTitleText(_("Power (dBFS)"))
        self._pwr_axis.setRange(_SPECTRUM_YMIN, _SPECTRUM_YMAX)
        self._pwr_axis.setLabelsColor(QColor("#cccccc"))
        self._pwr_axis.setGridLineColor(QColor("#333355"))

        self._spectrum_chart.addAxis(self._freq_axis, Qt.AlignmentFlag.AlignBottom)
        self._spectrum_chart.addAxis(self._pwr_axis, Qt.AlignmentFlag.AlignLeft)
        self._spectrum_series.attachAxis(self._freq_axis)
        self._spectrum_series.attachAxis(self._pwr_axis)
        self._center_marker_series.attachAxis(self._freq_axis)
        self._center_marker_series.attachAxis(self._pwr_axis)

        chart_view = QChartView(self._spectrum_chart)
        chart_view.setMinimumHeight(160)
        chart_view.setRenderHint(
            __import__("PySide6.QtGui", fromlist=["QPainter"]).QPainter.RenderHint.Antialiasing,
            False,
        )

        # No centre-frequency label here: the Passband Tune "Freq:" field
        # already shows the same live value (both were driven by the same
        # _on_center_freq() tick), and the tab is short on vertical space.
        v.addWidget(chart_view)
        self._spike_check = QCheckBox(_("Hide strong spikes"))
        self._spike_check.setToolTip(
            _(
                "Hide very strong, narrow lines such as the SDR's own LO spike in this\n"
                "display. The signal itself, recordings and decoders are unchanged."
            )
        )
        v.addWidget(self._spike_check)
        return grp

    def _on_freq_edited(self) -> None:
        """Apply a manually typed absolute frequency (Freq box committed).

        With a transponder selected, this is routed to MainWindow (via
        manual_freq_requested) so it can be folded into the same
        persistent _sdr_tune_offset the arrow buttons use — surviving
        regardless of SDR Lock state — instead of being written straight
        to the hardware, where the very next Doppler cycle would silently
        revert it (the root confusion behind GitHub Issue #12: the old
        "Freq:" field bypassed the offset mechanism entirely). With no
        transponder selected there is no Doppler cycle running to revert
        anything (_doppler_cycle() returns immediately without one), so
        the SDR is retuned directly, preserving the original free-entry
        use case this field was added for (2026-07-11) — e.g. listening
        to an unrelated terrestrial reference signal.
        """
        if self._transponder_active:
            self.manual_freq_requested.emit(self._manual_freq_spin.value() * 1e6)
            return
        if self._pipeline is None:
            return
        self._pipeline.tune_free(self._manual_freq_spin.value() * 1e6)

    def _build_tune_panel(self) -> QGroupBox:
        """Build the Passband Tune group box.

        The Freq: field always shows the SDR's actual live frequency
        (kept in sync via _on_center_freq() below whenever it isn't
        focused). When a transponder is selected, the arrows and typing a
        new value both move a persistent offset from its Doppler-
        corrected centre (see _apply_tune()/_on_freq_edited() and
        MainWindow's dl_rig1 = dl_corr + _sdr_tune_offset write, which
        applies regardless of SDR Lock state). With no transponder
        selected there is no Doppler cycle to carry that offset at all,
        so both controls instead retune the SDR directly — preserving the
        field's original free-entry purpose.
        """
        grp = QGroupBox(_("Passband Tune"))
        row = QHBoxLayout(grp)
        row.setSpacing(4)

        # Step size selector
        row.addWidget(QLabel(_("Step:")))
        self._tune_step_combo = QComboBox()
        for label, _hz in _TUNE_STEPS:
            self._tune_step_combo.addItem(label)
        self._tune_step_combo.setCurrentIndex(2)  # 1 kHz default
        self._tune_step_combo.setFixedWidth(80)
        row.addWidget(self._tune_step_combo)

        row.addSpacing(8)

        # Large-step down (×10)
        btn_dd = QPushButton("◀◀")
        btn_dd.setFixedWidth(36)
        btn_dd.setToolTip(_("Tune down ×10 step"))
        btn_dd.clicked.connect(lambda: self._apply_tune(-10))
        row.addWidget(btn_dd)

        # Single-step down
        btn_d = QPushButton("◀")
        btn_d.setFixedWidth(30)
        btn_d.setToolTip(_("Tune down"))
        btn_d.clicked.connect(lambda: self._apply_tune(-1))
        row.addWidget(btn_d)

        freq_hint = _(
            "Freq: while a transponder is selected, tracks its Doppler-"
            "corrected centre frequency — use the arrows or type a value "
            "to move within its passband (kept regardless of SDR Lock "
            "state). With no transponder selected, tune the SDR to any "
            "frequency directly."
        )
        row.addWidget(QLabel(_("Freq:")))
        self._manual_freq_spin = QDoubleSpinBox()
        self._manual_freq_spin.setDecimals(6)
        self._manual_freq_spin.setRange(0.1, 6000.0)
        self._manual_freq_spin.setSingleStep(0.001)
        self._manual_freq_spin.setSuffix(" MHz")
        self._manual_freq_spin.setValue(435.0)
        self._manual_freq_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._manual_freq_spin.setToolTip(freq_hint)
        self._manual_freq_spin.editingFinished.connect(self._on_freq_edited)
        row.addWidget(self._manual_freq_spin)

        # Single-step up
        btn_u = QPushButton("▶")
        btn_u.setFixedWidth(30)
        btn_u.setToolTip(_("Tune up"))
        btn_u.clicked.connect(lambda: self._apply_tune(+1))
        row.addWidget(btn_u)

        # Large-step up (×10)
        btn_uu = QPushButton("▶▶")
        btn_uu.setFixedWidth(36)
        btn_uu.setToolTip(_("Tune up ×10 step"))
        btn_uu.clicked.connect(lambda: self._apply_tune(+10))
        row.addWidget(btn_uu)

        row.addSpacing(8)

        # "T" — reset to the transponder's Doppler-corrected centre
        # frequency, matching Radio Control's own "T". Disabled while no
        # transponder is selected (see set_transponder_active()): there is
        # no "centre" to reset to in that state.
        self._tune_btn = QPushButton(_("T"))
        self._tune_btn.setFixedWidth(56)
        self._tune_btn.setToolTip(
            _(
                "T: reset to the transponder's Doppler-corrected centre "
                "frequency. Disabled when no transponder is selected."
            )
        )
        self._tune_btn.clicked.connect(self.reset_tune_offset)
        self._tune_btn.setEnabled(False)
        row.addWidget(self._tune_btn)

        self._sdr_lock_btn = QPushButton(_("L"))
        self._sdr_lock_btn.setFixedWidth(56)
        self._sdr_lock_btn.setToolTip(
            _(
                "SDR Lock: while on, Doppler correction stops retuning the SDR "
                "so you can freely use Passband Tune / Freq above; Doppler "
                "correction resumes from wherever you leave it once turned off"
            )
        )
        self._sdr_lock_btn.setCheckable(True)
        self._sdr_lock_btn.setStyleSheet(
            "QPushButton:checked { background-color: #f1c40f; color: #000; font-weight: bold; }"
        )
        self._sdr_lock_btn.toggled.connect(self.sdr_lock_changed.emit)
        row.addWidget(self._sdr_lock_btn)

        row.addStretch()

        return grp

    def sync_tune_offset(self, offset_hz: float) -> None:
        """Keep the internal offset bookkeeping in sync, without re-emitting tune_offset_changed.

        Called by MainWindow whenever it updates _sdr_tune_offset from a
        source other than the ◀◀/◀/▶/▶▶ buttons — SDR Lock's per-cycle
        recompute, or a manually typed absolute frequency via the Freq box
        (_on_freq_edited() → MainWindow._on_sdr_manual_freq_requested())
        — so the buttons keep stepping from the correct baseline
        afterward instead of a stale accumulated value. The Freq box's
        on-screen value needs no explicit update here: it is kept live-
        synced to the SDR's actual frequency via _on_center_freq()
        regardless of how that frequency was set.
        """
        self._tune_offset_hz = offset_hz

    def _apply_tune(self, multiplier: int) -> None:
        """Shift the tuned frequency by multiplier × the current step size.

        With a transponder selected, this accumulates a persistent offset
        from the Doppler-corrected centre frequency (kept alive by
        MainWindow's dl_rig1 = dl_corr + _sdr_tune_offset write regardless
        of SDR Lock state). With no transponder selected there is no
        Doppler cycle running to consume that offset at all
        (_doppler_cycle() returns immediately without one selected), so
        the SDR is retuned directly instead.
        """
        idx = self._tune_step_combo.currentIndex()
        step_hz = _TUNE_STEPS[idx][1] if 0 <= idx < len(_TUNE_STEPS) else 1_000
        delta_hz = float(multiplier * step_hz)
        if self._transponder_active:
            self._tune_offset_hz += delta_hz
            # Nudge the display immediately for responsive feedback; the
            # next center_freq_changed tick (~100ms) reconciles it with
            # the exact device value regardless.
            self._manual_freq_spin.blockSignals(True)
            self._manual_freq_spin.setValue(self._manual_freq_spin.value() + delta_hz / 1e6)
            self._manual_freq_spin.blockSignals(False)
            self.tune_offset_changed.emit(self._tune_offset_hz)
            return
        if self._pipeline is None:
            return
        new_freq_hz = self._manual_freq_spin.value() * 1e6 + delta_hz
        self._pipeline.tune_free(new_freq_hz)
        self._manual_freq_spin.blockSignals(True)
        self._manual_freq_spin.setValue(new_freq_hz / 1e6)
        self._manual_freq_spin.blockSignals(False)

    def _build_demod_panel(self) -> QGroupBox:
        grp = QGroupBox(_("Demodulator"))
        form = QVBoxLayout(grp)

        # Mode row
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel(_("Mode:")))
        self._mode_combo = QComboBox()
        for m in ("NFM", "USB", "LSB", "CW"):
            self._mode_combo.addItem(m)
        self._mode_combo.setCurrentIndex(1)  # USB default
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self._mode_combo)
        # Roughly two half-width characters of breathing room before the AGC buttons.
        mode_row.addSpacing(self.fontMetrics().horizontalAdvance("00"))
        self._agc_rb_on = QRadioButton(_("AGC On"))
        self._agc_rb_on.setChecked(True)
        self._agc_rb_off = QRadioButton(_("AGC Off"))
        self._agc_rb_on.toggled.connect(self._on_agc_changed)
        mode_row.addWidget(self._agc_rb_on)
        mode_row.addWidget(self._agc_rb_off)
        mode_row.addStretch()
        form.addLayout(mode_row)

        # Volume slider
        vol_row = QHBoxLayout()
        vol_row.addWidget(QLabel(_("Volume:")))
        self._vol_slider = QSlider(Qt.Orientation.Horizontal)
        self._vol_slider.setRange(0, 100)
        self._vol_slider.setValue(70)
        self._vol_slider.valueChanged.connect(self._on_volume_changed)
        self._vol_label = QLabel("70%")
        vol_row.addWidget(self._vol_slider)
        vol_row.addWidget(self._vol_label)
        # One toggle for speaker output: the label names the action a click performs.
        self._audio_on = False
        self._audio_toggle_btn = QPushButton()
        self._audio_toggle_btn.setToolTip(_("Speaker output"))
        self._audio_toggle_btn.clicked.connect(self._toggle_audio)
        self._refresh_audio_toggle_btn()
        # Reserve room for the wider label so the row does not shift when it flips.
        widest = 0
        for on in (False, True):
            self._audio_on = on
            self._refresh_audio_toggle_btn()
            widest = max(widest, self._audio_toggle_btn.sizeHint().width())
        self._audio_on = False
        self._refresh_audio_toggle_btn()
        self._audio_toggle_btn.setMinimumWidth(widest)
        vol_row.addWidget(self._audio_toggle_btn)
        form.addLayout(vol_row)
        return grp

    def _build_recorder_panel(self) -> QGroupBox:
        grp = QGroupBox(_("IQ Recorder"))  # noqa: F823
        v = QVBoxLayout(grp)

        bw_row = QHBoxLayout()
        bw_row.addWidget(QLabel(_("Record BW:")))
        self._rec_bw_combo = QComboBox()
        for label, _bw in _REC_BANDWIDTHS:
            self._rec_bw_combo.addItem(label)
        self._rec_bw_combo.setCurrentIndex(_load_rec_bw_index())
        self._rec_bw_combo.currentIndexChanged.connect(self._on_rec_bw_changed)
        bw_row.addWidget(self._rec_bw_combo)
        bw_row.addStretch()
        v.addLayout(bw_row)

        file_row = QHBoxLayout()
        file_row.addWidget(QLabel(_("File:")))
        self._rec_file_label = QLabel("—")
        self._rec_file_label.setStyleSheet("color: gray; font-size: 10px;")
        file_row.addWidget(self._rec_file_label)
        v.addLayout(file_row)

        ctrl_row = QHBoxLayout()
        self._rec_btn = QPushButton(_("● REC"))
        self._rec_btn.setStyleSheet("color: red; font-weight: bold;")
        self._stop_rec_btn = QPushButton(_("■ STOP"))
        self._stop_rec_btn.setEnabled(False)
        self._rec_status_label = QLabel("00:00:00  0 MB")
        self._rec_btn.clicked.connect(self._start_recording)
        self._stop_rec_btn.clicked.connect(self._stop_recording)
        ctrl_row.addWidget(self._rec_btn)
        ctrl_row.addWidget(self._stop_rec_btn)
        ctrl_row.addWidget(self._rec_status_label)
        self._rec_clip_label = QLabel("")
        self._rec_clip_label.setToolTip(
            _("The SDR input is at full scale, so weak signals are distorted or lost.")
        )
        ctrl_row.addWidget(self._rec_clip_label)
        ctrl_row.addStretch()
        v.addLayout(ctrl_row)

        play_row = QHBoxLayout()
        self._open_btn = QPushButton(_("📂 Open…"))
        self._open_btn.setToolTip(_("Choose a recorded .iq.wav file and start playing it"))
        self._open_btn.clicked.connect(self._on_open_clicked)
        self._play_btn = QPushButton(_("▶ Play"))
        self._play_btn.setToolTip(
            _(
                "Play the loaded recording again from where it stopped\n"
                "(from the start if it had reached the end)"
            )
        )
        self._play_btn.setEnabled(False)
        self._play_btn.clicked.connect(self._on_play_clicked)
        self._stop_play_btn = QPushButton(_("■ Stop"))
        self._stop_play_btn.setEnabled(False)
        self._stop_play_btn.clicked.connect(self._on_stop_play_clicked)
        play_row.addWidget(self._open_btn)
        play_row.addWidget(self._play_btn)
        play_row.addWidget(self._stop_play_btn)
        play_row.addSpacing(8)
        play_row.addWidget(QLabel(_("Offset:")))
        self._playback_offset_spin = QSpinBox()
        self._playback_offset_spin.setRange(-100_000, 100_000)
        self._playback_offset_spin.setSingleStep(100)
        self._playback_offset_spin.setSuffix(" Hz")
        self._playback_offset_spin.setFixedWidth(110)
        self._playback_offset_spin.valueChanged.connect(self._on_playback_offset_changed)
        play_row.addWidget(self._playback_offset_spin)
        play_row.addSpacing(8)
        play_row.addWidget(QLabel(_("Start (UTC):")))
        self._playback_start_edit = QDateTimeEdit()
        self._playback_start_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        # The field holds a UTC time (its date/time parts are read back as they are shown).
        # setTimeZone() needs Qt 6.7; setTimeSpec() is its deprecated predecessor.
        if hasattr(self._playback_start_edit, "setTimeZone"):
            self._playback_start_edit.setTimeZone(QTimeZone.utc())
        else:
            self._playback_start_edit.setTimeSpec(Qt.TimeSpec.UTC)
        self._playback_start_edit.setToolTip(
            _(
                "UTC time of the recording's first sample. Read from the file name\n"
                "when it has one; otherwise it shows 00:00 and can be entered here.\n"
                "Decoded data (CW TLM) is time-stamped with this time plus the\n"
                "playback position."
            )
        )
        self._playback_start_edit.dateTimeChanged.connect(self._on_playback_start_changed)
        play_row.addWidget(self._playback_start_edit)
        play_row.addStretch()
        v.addLayout(play_row)

        slider_row = QHBoxLayout()
        self._playback_pos_label = QLabel("00:00")
        self._playback_pos_label.setStyleSheet("color: gray; font-size: 10px;")
        slider_row.addWidget(self._playback_pos_label)
        self._playback_slider = QSlider(Qt.Orientation.Horizontal)
        self._playback_slider.setRange(0, 0)
        self._playback_slider.valueChanged.connect(self._on_playback_slider_changed)
        slider_row.addWidget(self._playback_slider)
        self._playback_dur_label = QLabel("00:00")
        self._playback_dur_label.setStyleSheet("color: gray; font-size: 10px;")
        slider_row.addWidget(self._playback_dur_label)
        v.addLayout(slider_row)
        return grp

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    def _on_show_waterfall(self) -> None:
        if self._waterfall_dialog is None:
            self._waterfall_dialog = SdrWaterfallDialog(self)
            self._waterfall_dialog.set_use_utc(self._use_utc)
            self._waterfall_dialog.set_pipeline(self._pipeline, self._is_replay)
        self._waterfall_dialog.show()
        self._waterfall_dialog.raise_()
        self._waterfall_dialog.activateWindow()

    @Slot(list)
    def _on_spectrum(self, points: list[tuple[float, float]]) -> None:
        """Update the spectrum chart with new FFT data."""
        if not points:
            return
        freqs_hz = np.fromiter((f for f, _p in points), dtype=np.float64, count=len(points))
        power_db = np.fromiter((p for _f, p in points), dtype=np.float64, count=len(points))
        # Average in the linear power domain so noise flattens out while a
        # real signal keeps its true height; a single FFT scatters the noise
        # floor by several dB and buries weak peaks.
        if self._spike_check.isChecked():
            power_db = suppress_spikes(power_db).astype(np.float64)
        linear = np.power(10.0, power_db / 10.0)
        if self._spec_avg is None or self._spec_avg.shape != linear.shape:
            self._spec_avg = linear
        else:
            self._spec_avg += _SPECTRUM_AVG_ALPHA * (linear - self._spec_avg)
        smooth_db = 10.0 * np.log10(self._spec_avg + 1e-20)

        # Noise-floor-relative Y axis (same idea as the waterfall's Auto Range).
        floor = float(np.percentile(smooth_db, _SPECTRUM_FLOOR_PERCENTILE))
        if self._spec_floor_db is None:
            self._spec_floor_db = floor
        else:
            self._spec_floor_db += _SPECTRUM_FLOOR_ALPHA * (floor - self._spec_floor_db)
        step = _SPECTRUM_AXIS_STEP_DB
        ymin = round((self._spec_floor_db - _SPECTRUM_BELOW_DB) / step) * step
        ymax = ymin + _SPECTRUM_SPAN_DB + _SPECTRUM_BELOW_DB
        if (ymin, ymax) != (self._spec_ymin, self._spec_ymax):
            self._spec_ymin, self._spec_ymax = ymin, ymax
            self._pwr_axis.setRange(ymin, ymax)
            self._update_center_marker()

        mhz = freqs_hz / 1e6
        self._spectrum_series.replace(
            [QPointF(float(f), float(p)) for f, p in zip(mhz, smooth_db, strict=True)]
        )
        self._freq_axis.setRange(float(mhz.min()), float(mhz.max()))

    def _update_center_marker(self) -> None:
        """Redraw the tuned-frequency marker across the current Y range."""
        if self._center_marker_mhz is None:
            return
        mhz = self._center_marker_mhz
        self._center_marker_series.replace(
            [QPointF(mhz, self._spec_ymin), QPointF(mhz, self._spec_ymax)]
        )

    @Slot(float)
    def _on_center_freq(self, freq_hz: float) -> None:
        """Update the spectrum centre marker and the manual tune field.

        Keeps _manual_freq_spin showing the SDR's actual live frequency
        instead of whatever value it was last set to — it previously only
        reflected the device's frequency at connect time and then went
        stale, so a manual Tune press while a transponder was selected
        looked like it "reverted" to a wrong frequency when it was really
        just an outdated display never catching up with the Doppler
        correction loop overwriting the real frequency underneath it
        (GitHub Issue #12 follow-up).
        """
        mhz = freq_hz / 1e6
        self._center_marker_mhz = mhz
        self._update_center_marker()
        # Skip while the user has the field focused (mid-edit): this fires at
        # ~10fps, so overwriting it unconditionally clobbered every keystroke
        # of a manual retune before editingFinished could ever see the typed
        # value, making it impossible to enter a new frequency at all
        # (regression found right after the fix above shipped, Issue #12).
        if not self._manual_freq_spin.hasFocus():
            self._manual_freq_spin.blockSignals(True)
            self._manual_freq_spin.setValue(mhz)
            self._manual_freq_spin.blockSignals(False)

    @Slot(str)
    def _on_status(self, msg: str) -> None:
        self._status_label.setText(msg)
        self._status_label.setStyleSheet(
            "color: #00dcff; font-weight: bold;"
            if "stream" in msg.lower()
            else "color: gray; font-weight: bold;"
        )

    def _on_mode_changed(self, idx: int) -> None:
        if self._pipeline is None or not SOAPY_AVAILABLE:
            return
        modes = [DemodMode.NFM, DemodMode.USB, DemodMode.LSB, DemodMode.CW]
        if 0 <= idx < len(modes):
            self._pipeline.set_demod_mode(modes[idx])

    def _on_volume_changed(self, value: int) -> None:
        self._vol_label.setText(f"{value}%")
        if self._pipeline is not None:
            self._pipeline.set_audio_gain(value / 100.0)

    def _on_agc_changed(self, on: bool) -> None:
        if self._pipeline is not None:
            self._pipeline.set_agc(on)

    def _refresh_audio_toggle_btn(self) -> None:
        """Show the action a click performs: Mute while audible, Unmute while muted."""
        self._audio_toggle_btn.setText(_("🔇 Mute") if self._audio_on else _("🔊 Unmute"))

    def _set_audio(self, enabled: bool) -> None:
        if enabled and self._pipeline is None:
            return
        if self._pipeline is not None:
            self._pipeline.set_audio_enabled(enabled)
        self._audio_on = enabled
        self._refresh_audio_toggle_btn()

    def _toggle_audio(self) -> None:
        self._set_audio(not self._audio_on)

    def _on_rec_bw_changed(self, idx: int) -> None:
        """Remember the chosen recording bandwidth across restarts."""
        if 0 <= idx < len(_REC_BANDWIDTHS):
            _save_rec_bw_hz(_REC_BANDWIDTHS[idx][1])

    def _start_recording(self) -> None:
        if self._pipeline is None or self._recording:
            return
        idx = self._rec_bw_combo.currentIndex()
        bw_hz = _REC_BANDWIDTHS[idx][1] if 0 <= idx < len(_REC_BANDWIDTHS) else 250_000

        # The SDR keeps running at its own rate (changing it live left the
        # demodulator on the old rate and broke the audio); the recorder
        # filters and decimates down to the requested bandwidth instead.
        device = getattr(self._pipeline, "_device", None)
        device_rate = getattr(device, "sample_rate", None)
        input_rate = float(device_rate) if isinstance(device_rate, int | float) else None

        self._active_recorder = self._pipeline.recorder
        file_path = self._pipeline.recorder.start(
            sample_rate=bw_hz,
            norad=self._sat_norad,
            sat_name=self._sat_name,
            input_rate=input_rate,
        )
        self._recording = True
        self._rec_file_label.setText(file_path.name)
        self._rec_btn.setEnabled(False)
        self._stop_rec_btn.setEnabled(True)
        self._status_timer.start()
        logger.info("IQ recording: SDR %s", self._gain_text() or "gain unknown")

    def _stop_recording(self) -> None:
        if not self._recording:
            return
        self._recording = False
        self._status_timer.stop()
        recorder, self._active_recorder = self._active_recorder, None
        if recorder is not None:
            logger.info("IQ recording ending: SDR %s", self._gain_text() or "gain unknown")
            recorder.stop()
        self._rec_btn.setEnabled(True)
        self._stop_rec_btn.setEnabled(False)
        self._rec_status_label.setText("00:00:00  0 MB")
        self._reset_clip_warning()

    # ------------------------------------------------------------------
    # IQ recording playback
    # ------------------------------------------------------------------

    def _set_replay_controls_enabled(self, enabled: bool) -> None:
        """Gate Offset/Start/slider and Play/Stop -- meaningless without a loaded recording."""
        self._playback_offset_spin.setEnabled(enabled)
        self._playback_start_edit.setEnabled(enabled)
        self._playback_slider.setEnabled(enabled)
        self._update_playback_buttons()

    def open_recording(self, overview_mode: str = MODE_STANDARD) -> None:
        """The "📂 Open…" button's action, for other tabs (the SSTV/SSDV tab's IQ decode button).

        *overview_mode* is the display mode the spectrogram window starts in.
        """
        self._pick_and_open(start_paused=False, overview_mode=overview_mode)

    def show_recording_overview(self, path: str, overview_mode: str = MODE_STANDARD) -> None:
        """Show the spectrogram of *path* without playing it (a tab decoding the file itself)."""
        self._show_overview(path, overview_mode=overview_mode, seekable=False)

    def consume_start_paused(self) -> bool:
        """True once if the recording being loaded must wait for a click before playing."""
        paused, self._start_paused_next = self._start_paused_next, False
        return paused

    def _on_open_clicked(self) -> None:
        """The Open button: the recording waits for a click on the spectrogram."""
        self._pick_and_open(start_paused=True)

    def _pick_and_open(self, start_paused: bool, overview_mode: str = MODE_STANDARD) -> None:
        """Pick a .iq.wav file and ask MainWindow to load it and start playing it.

        The recording's whole-recording spectrogram opens in its own window at the
        same time; clicking it jumps the playback there.
        A fresh load always starts at position 0. Playing the *same* recording
        again after a stop needs no file picker: that is _on_play_clicked().
        """
        path, _filter = QFileDialog.getOpenFileName(
            self,
            _("Play IQ Recording"),
            str(get_dir(KIND_IQ)),
            _("IQ recordings (*.iq.wav);;All files (*)"),
        )
        if path:
            self._start_paused_next = start_paused
            self.play_recording_requested.emit(path)
            self._start_paused_next = False
            self._show_overview(path, show_play_hint=start_paused, overview_mode=overview_mode)

    def _show_overview(
        self,
        path: str,
        show_play_hint: bool = False,
        overview_mode: str = MODE_STANDARD,
        seekable: bool = True,
    ) -> None:
        """Show the whole-recording spectrogram of *path*; clicking it seeks the playback."""
        if self._overview_dialog is not None:
            self._overview_dialog.close()
        dlg = SdrOverviewDialog(
            Path(path),
            self,
            self._overview_click_mode,
            show_play_hint,
            mode=overview_mode,
            seekable=seekable,
        )
        dlg.seek_requested.connect(self._on_overview_seek)
        dlg.click_mode_changed.connect(lambda m: setattr(self, "_overview_click_mode", m))
        dlg.destroyed.connect(lambda *_a: setattr(self, "_overview_dialog", None))
        self._overview_dialog = dlg
        dlg.show()

    def _on_overview_seek(
        self, position_s: float, offset_hz: float = 0.0, with_offset: bool = False
    ) -> None:
        """Jump the loaded recording to the position clicked in the overview.

        With *with_offset* the clicked frequency is also put into the Offset box
        (clamped to its range), so the signal under the click is the one demodulated.
        """
        device = self._playback_device() if self._is_replay else None
        seek = getattr(device, "seek", None)
        if seek is not None:
            if with_offset:
                lo, hi = self._playback_offset_spin.minimum(), self._playback_offset_spin.maximum()
                self._playback_offset_spin.setValue(max(lo, min(hi, round(offset_hz))))
            # A click always plays on from there (also after Stop or at the end).
            seek(float(position_s))
            self._playback_pos_label.setText(_format_mmss(position_s))
            start_stream = getattr(device, "start_stream", None)
            if start_stream is not None:
                start_stream()
            self._update_playback_buttons()
            self.overview_seek_done.emit(float(position_s))

    def _on_play_clicked(self) -> None:
        """Play the already loaded recording again, without asking for a file.

        Continues from where it was stopped; a recording that had played to its
        end starts over from the beginning. The pipeline's thread is still
        running (it just idles while the file device is stopped), so this only
        has to restart the file device -- no MainWindow round trip.
        """
        device = self._playback_device()
        if device is None:
            return
        if bool(getattr(device, "at_end", False)):
            seek = getattr(device, "seek", None)
            if seek is not None:
                seek(0.0)
        start_stream = getattr(device, "start_stream", None)
        if start_stream is not None:
            start_stream()
        self._update_playback_buttons()

    def _on_stop_play_clicked(self) -> None:
        """Pause playback in place -- the loaded file and position are kept.

        Playing again is ▶ Play (see _on_play_clicked()): as long as this rig
        slot has not been disconnected or reloaded with another file,
        self._pipeline._device is still the same SdrFileDevice.
        """
        device = getattr(self._pipeline, "_device", None)
        stop_stream = getattr(device, "stop_stream", None)
        if stop_stream is not None:
            stop_stream()
        self._update_playback_buttons()

    def _update_playback_buttons(self) -> None:
        """Play is usable while a loaded recording is not playing, Stop while it is."""
        device = self._playback_device() if self._is_replay else None
        loaded = device is not None
        playing = loaded and bool(getattr(device, "is_streaming", False))
        self._play_btn.setEnabled(loaded and not playing)
        self._stop_play_btn.setEnabled(loaded and playing)

    def _playback_device(self) -> Any:
        """The SdrFileDevice behind the attached replay pipeline, if any."""
        return getattr(self._pipeline, "_device", None)

    def _load_playback_start_time(self) -> None:
        """Show the loaded recording's start time in the Start (UTC) field.

        Uses the time the device read from the file name. When there is none
        the field shows 00:00 (of today, UTC) and that value is also handed to
        the device, so what is displayed is always what time-stamps the data
        until the user corrects it. It is handed over as *unconfirmed*: data
        stamped with it is never uploaded anywhere.
        """
        device = self._playback_device()
        start = getattr(device, "start_time_utc", None)
        if not isinstance(start, datetime):
            today = datetime.now(UTC)
            start = datetime(today.year, today.month, today.day, tzinfo=UTC)
            setter = getattr(device, "set_start_time_utc", None)
            if callable(setter):
                setter(start, confirmed=False)
        edit = self._playback_start_edit
        edit.blockSignals(True)
        edit.setDateTime(
            QDateTime(
                QDate(start.year, start.month, start.day),
                QTime(start.hour, start.minute, start.second),
                QTimeZone.utc(),
            )
        )
        edit.blockSignals(False)

    def _on_playback_start_changed(self, value: QDateTime) -> None:
        """The user corrected the recording's start time -- pass it to the device."""
        setter = getattr(self._playback_device(), "set_start_time_utc", None)
        if not callable(setter):
            return
        d, t = value.date(), value.time()
        setter(datetime(d.year(), d.month(), d.day(), t.hour(), t.minute(), t.second(), tzinfo=UTC))

    def _on_playback_offset_changed(self, value: int) -> None:
        """Drive SDRPipeline.set_doppler_target() directly.

        See play_recording_requested's docstring for why this doesn't
        need to go through MainWindow.
        """
        if self._pipeline is not None:
            self._pipeline.set_doppler_target(float(value))

    def _on_playback_slider_changed(self, value: int) -> None:
        """Seek -- any user-driven change of the position slider.

        Connected to valueChanged rather than sliderMoved: sliderMoved
        only fires while the handle is being dragged, so a plain click on
        the bar (which macOS's native style turns into an immediate jump
        of the handle) would move the handle without seeking, and the
        next _update_playback_position() tick would snap it back. Ignores
        the changes _update_playback_position() itself makes.
        """
        if self._updating_playback_slider:
            return
        device = getattr(self._pipeline, "_device", None)
        seek = getattr(device, "seek", None)
        if seek is not None:
            seek(float(value))
        self._playback_pos_label.setText(_format_mmss(value))

    def _update_playback_position(self) -> None:
        """Timer-driven: refresh the slider/labels, auto-pause at end-of-file.

        Skips updating the slider's own position while the user is
        actively dragging it (isSliderDown()) so this 250ms timer doesn't
        fight a manual seek in progress.
        """
        device = getattr(self._pipeline, "_device", None)
        if device is None:
            return
        duration_s = float(getattr(device, "duration_s", 0.0))
        position_s = float(getattr(device, "position_s", 0.0))
        at_end = bool(getattr(device, "at_end", False))
        self._updating_playback_slider = True
        try:
            self._playback_slider.setRange(0, int(duration_s))
            if not self._playback_slider.isSliderDown():
                self._playback_slider.setValue(int(position_s))
        finally:
            self._updating_playback_slider = False
        self._playback_dur_label.setText(_format_mmss(duration_s))
        if not self._playback_slider.isSliderDown():
            self._playback_pos_label.setText(_format_mmss(position_s))
        if at_end:
            stop_stream = getattr(device, "stop_stream", None)
            if stop_stream is not None:
                stop_stream()
        self._update_playback_buttons()

    def _update_rec_status(self) -> None:
        if self._pipeline is None:
            return
        rec = self._pipeline.recorder
        elapsed = int(rec.elapsed_seconds)
        h, rem = divmod(elapsed, 3600)
        m, s = divmod(rem, 60)
        mb = rec.bytes_written / 1e6
        self._rec_status_label.setText(f"{h:02d}:{m:02d}:{s:02d}  {mb:.1f} MB")
        self._update_clip_warning(rec.clip_fraction_recent)

    def _gain_text(self) -> str:
        """Current SDR gain as text ("Gain: 104 dB (auto)"), or "" when not applicable."""
        device = getattr(self._pipeline, "_device", None) if self._pipeline is not None else None
        if device is None or self._is_replay:
            return ""
        gain = getattr(device, "current_gain_db", None)
        is_auto = getattr(device, "gain_is_auto", False)
        if isinstance(gain, int | float):
            value = f"{gain:.0f} dB" + (" (auto)" if is_auto else "")
            return _("Gain: {value}").format(value=value)
        return _("Gain: auto (set by the tuner)") if is_auto else ""

    def _update_gain_label(self) -> None:
        self._gain_label.setText(self._gain_text())

    def _update_clip_warning(self, frac: float) -> None:
        """Show the input-overload label and raise/clear the alert (1 Hz)."""
        if frac >= CLIP_WARN_FRACTION:
            color = "#e74c3c" if frac >= _CLIP_RED_FRACTION else "#f0a500"
            self._rec_clip_label.setStyleSheet(f"color: {color}; font-weight: bold;")
            self._rec_clip_label.setText(
                _("⚠ Clipping {pct:.0f}% — lower the gain").format(pct=frac * 100)
            )
            self._clip_bad_ticks += 1
            n = self._clip_bad_ticks - _CLIP_ALERT_AFTER_S
            if n >= 0 and n % _CLIP_REPEAT_S == 0:
                self._clip_alerted = True
                self.clipping_alert.emit(frac)
        else:
            self._reset_clip_warning()

    def _reset_clip_warning(self) -> None:
        self._rec_clip_label.setText("")
        self._clip_bad_ticks = 0
        if self._clip_alerted:
            self._clip_alerted = False
            self.clipping_cleared.emit()
