"""Inmarsat tab: live reception of public Aero ACARS (HackRF).

Opened from Communications > Inmarsat ACARS.  The decoding is done by the
external inmarsat-sniffer program; only ACARS messages are shown.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from comms.acars_log.store import AcarsLog
from comms.inmarsat.acars import InmarsatAcarsMessage
from comms.inmarsat.receiver import (
    ACARS_CHANNELS_HZ,
    CENTER_HZ,
    SAMPLE_RATE_HZ,
    InmarsatReceiver,
    build_command,
    hackrf_gains,
)
from comms.inmarsat.tools import find_sniffer
from comms.iridium.live import LiveReceiver
from core.geostationary import best_satellite
from i18n import _
from ui.acars_table import AcarsTable
from ui.aircraft_log_window import show_aircraft_log
from ui.inmarsat_overlay import InmarsatRadarOverlay
from ui.iq_waterfall import IqWaterfallDialog
from ui.iridium_tab import device_info_from_settings, load_sdr_settings

DEFAULT_GAIN_DB = 76


class InmarsatTab(QWidget):
    """Non-resident tab opened from Communications > Inmarsat ACARS."""

    # Emitted from the decoder's reader threads.
    _message_received = Signal(object)
    _decoder_exited = Signal()

    def __init__(
        self,
        sdr_control_tab: QWidget | None = None,
        sdr_widget: Any | None = None,
        parent: QWidget | None = None,
        station: Callable[[], tuple[float, float, float] | None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._station = station or (lambda: None)
        self.overlay: InmarsatRadarOverlay | None = None
        self._sdr_control_tab = sdr_control_tab
        self._sdr_widget = sdr_widget
        self._receiver: InmarsatReceiver | None = None
        self._live: LiveReceiver | None = None
        self._log = AcarsLog()
        self._build_ui()
        self._waterfall = IqWaterfallDialog(
            _("Inmarsat Waterfall"),
            _(
                "Marks above the picture show the ACARS channels (yellow: 600/1200 bps, "
                "orange: 10500 bps). A channel in use is a steady vertical line below "
                "its mark. The line in the middle comes from the receiver itself."
            ),
            fft_size=8192,
            peak=False,
            parent=self,
        )
        self._message_received.connect(self._add_message)
        self._decoder_exited.connect(self._on_decoder_exited)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._refresh)
        self._update_device_label()
        self._update_satellite_label()

    def attach_overlay(self, overlay: InmarsatRadarOverlay) -> None:
        """Show the satellite on the radars until this tab closes."""
        self.overlay = overlay
        overlay.setParent(self)
        overlay.start()

    def _update_satellite_label(self) -> str:
        """Show the best satellite for the station and return its designator."""
        satellite, look = best_satellite(self._station())
        text = satellite.label
        if look is not None:
            text += "   " + _("azimuth {az:.0f}°, elevation {el:.0f}° (true north)").format(
                az=look.azimuth_deg, el=look.elevation_deg
            )
        self._lbl_satellite.setText(text)
        return satellite.designator

    # -- UI ---------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        self._lbl_device = QLabel()
        self._lbl_device.setWordWrap(True)
        top = QHBoxLayout()
        top.addWidget(self._lbl_device, 1)
        self._btn_waterfall = QPushButton(_("Waterfall"))
        self._btn_waterfall.setAutoDefault(False)
        self._btn_waterfall.clicked.connect(self._on_waterfall)
        top.addWidget(self._btn_waterfall)
        root.addLayout(top)

        grid = QGridLayout()
        self._spin_gain = QSpinBox()
        self._spin_gain.setRange(0, 102)
        self._spin_gain.setSuffix(" dB")
        self._spin_gain.setValue(DEFAULT_GAIN_DB)
        self._chk_bias = QCheckBox(_("Bias-T (powers an external LNA)"))
        # On by default: the usual L-band antennas are active ones.
        self._chk_bias.setChecked(True)
        grid.addWidget(QLabel(_("Satellite:")), 0, 0)
        self._lbl_satellite = QLabel()
        grid.addWidget(self._lbl_satellite, 0, 1)
        grid.addWidget(QLabel(_("RF gain:")), 1, 0)
        grid.addWidget(self._spin_gain, 1, 1)
        grid.addWidget(self._chk_bias, 2, 0, 1, 2)
        grid.setColumnStretch(2, 1)
        root.addLayout(grid)

        buttons = QHBoxLayout()
        self._btn_start = QPushButton(_("▶ Start Live"))
        self._btn_stop = QPushButton(_("■ Stop Live"))
        self._btn_stop.setEnabled(False)
        buttons.addWidget(self._btn_start)
        buttons.addWidget(self._btn_stop)
        btn_log = QPushButton(_("Aircraft Log"))
        btn_log.clicked.connect(lambda: show_aircraft_log(self))
        buttons.addWidget(btn_log)
        buttons.addStretch(1)
        root.addLayout(buttons)

        self._lbl_status = QLabel(_("Only public ACARS messages are shown; nothing else."))
        self._lbl_status.setWordWrap(True)
        self._table = AcarsTable()
        status_row = QHBoxLayout()
        status_row.addWidget(self._lbl_status, 1)
        status_row.addWidget(self._table.chk_hide_acks)
        root.addLayout(status_row)
        root.addWidget(self._table, 1)
        self._btn_start.clicked.connect(self._on_start)
        self._btn_stop.clicked.connect(self._on_stop)

    def _on_waterfall(self) -> None:
        self._waterfall.show()
        self._waterfall.raise_()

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

    # -- reception --------------------------------------------------------

    def _on_start(self) -> None:
        if self._receiver is not None:
            return
        self._update_device_label()
        info = device_info_from_settings(load_sdr_settings())
        if info is None or info.hardware_driver != "hackrf":
            self._lbl_status.setText(_("Select a HackRF in Radio > Rig Settings > SDR Settings."))
            return
        sniffer = find_sniffer()
        if sniffer is None:
            self._lbl_status.setText(_("The Inmarsat decoder (inmarsat-sniffer) is not installed."))
            return
        satellite = self._update_satellite_label()
        receiver = InmarsatReceiver(
            build_command(sniffer, satellite=satellite),
            self._message_received.emit,
            self._decoder_exited.emit,
        )
        try:
            receiver.start()
        except OSError as exc:
            self._lbl_status.setText(_("Could not start the decoder: {error}").format(error=exc))
            return
        self._disconnect_sdr()
        slow, fast = ACARS_CHANNELS_HZ[satellite]
        marks = [(hz, "#ffd000") for hz in slow] + [(hz, "#ff6a00") for hz in fast]
        self._waterfall.set_tuning(CENTER_HZ[satellite], SAMPLE_RATE_HZ, marks)
        live = LiveReceiver(info, receiver, tap=self._waterfall.push_iq)
        lna, vga = hackrf_gains(self._spin_gain.value())
        if not live.start(
            center_hz=CENTER_HZ[satellite],
            sample_rate_hz=SAMPLE_RATE_HZ,
            gain_db=float(self._spin_gain.value()),
            bias_tee=self._chk_bias.isChecked(),
            gain_elements={"AMP": 0, "LNA": lna, "VGA": vga},
            bias_off_on_stop=True,
        ):
            receiver.stop()
            self._reenable_sdr_tab()
            self._lbl_status.setText(live.error)
            return
        self._receiver = receiver
        self._live = live
        self._table.setRowCount(0)
        self._set_running(True)
        self._timer.start()
        self._refresh()

    def _summary(self, receiver: InmarsatReceiver) -> str:
        return _("{sec:.0f} s   ACARS: {acars}   dropped: {drop}").format(
            sec=receiver.elapsed_s,
            acars=self._table.rowCount(),
            drop=receiver.dropped + (self._live.dropped_blocks if self._live else 0),
        )

    def _refresh(self) -> None:
        if self._receiver is None:
            return
        if self._live is not None and self._live.error:
            self._finish(self._live.error)
            return
        self._lbl_status.setText(_("Live: ") + self._summary(self._receiver))

    def _on_stop(self) -> None:
        if self._receiver is not None:
            self._finish(_("Stopped. ") + self._summary(self._receiver))

    def _on_decoder_exited(self) -> None:
        if self._receiver is None:
            return
        detail = self._receiver.last_line
        self._finish(_("Decoding failed: {detail}").format(detail=detail))

    def _finish(self, text: str) -> None:
        receiver = self._receiver
        if receiver is None:
            return
        self._timer.stop()
        live, self._live = self._live, None
        self._receiver = None
        # The reader first (it releases the SDR), then the decoder.
        if live is not None:
            live.stop()
        receiver.stop()
        self._set_running(False)
        self._reenable_sdr_tab()
        self._lbl_status.setText(text)

    def _set_running(self, running: bool) -> None:
        self._btn_start.setEnabled(not running)
        self._btn_stop.setEnabled(running)
        self._spin_gain.setEnabled(not running)
        self._chk_bias.setEnabled(not running)

    def _add_message(self, msg: InmarsatAcarsMessage) -> None:
        self._table.add_message(
            msg.timestamp, msg.direction, msg.registration, msg.flight, msg.label, msg.text
        )
        self._log.add(
            "inmarsat",
            msg.timestamp,
            msg.direction,
            msg.registration,
            msg.flight,
            msg.label,
            msg.text,
            msg.icao,
        )

    # -- SDR sharing ------------------------------------------------------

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

    def _reenable_sdr_tab(self) -> None:
        if self._sdr_control_tab is not None:
            self._sdr_control_tab.setEnabled(True)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Stop the decoder and give the SDR back."""
        if self.overlay is not None:
            self.overlay.stop()
        self._on_stop()
        self._waterfall.close()
        super().closeEvent(event)
