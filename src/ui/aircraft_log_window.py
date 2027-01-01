"""Aircraft log window: the aircraft heard over ACARS, their data and messages."""

from __future__ import annotations

import contextlib
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from comms.acars_log.aircraft_data import AircraftData, AircraftInfo, country_of
from comms.acars_log.store import AcarsLog, LoggedAircraft, data_dir
from i18n import _
from ui.acars_table import AcarsTable
from ui.aircraft_silhouette import classify, silhouette

_PICTURE_SIZE = 220


def photo_dir() -> Path:
    """Folder the user fills with photos named after the registration or ICAO address."""
    path = data_dir() / "aircraft_photos"
    path.mkdir(parents=True, exist_ok=True)
    return path


def find_photo(folder: Path, registration: str, icao: str) -> Path | None:
    """Return the user's photo of an aircraft, or None."""
    for name in (registration, icao):
        # Names come from received messages: never let one leave the folder.
        if not name or any(c in name for c in "/\\.*?"):
            continue
        for suffix in (".jpg", ".jpeg", ".png", ".webp"):
            path = folder / f"{name}{suffix}"
            if path.is_file():
                return path
    return None


class AircraftLogWindow(QDialog):
    """Non-modal window listing the aircraft heard so far."""

    # Emitted from the download thread: error text, or "" and the airframe count.
    _downloaded = Signal(str, int)

    def __init__(
        self,
        parent: QWidget | None = None,
        log: AcarsLog | None = None,
        data: AircraftData | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(_("Aircraft Log"))
        self.resize(1200, 700)
        self._log = log or AcarsLog()
        self._data = data or AircraftData()
        self._aircraft: list[LoggedAircraft] = []
        self._infos: dict[str, AircraftInfo | None] = {}
        self._revision: tuple[int, int] | None = None
        self._selected = ""
        self._build_ui()
        self._downloaded.connect(self._on_downloaded)
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    # -- UI ---------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        split = QSplitter()

        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        self._search = QLineEdit()
        self._search.setPlaceholderText(_("Search aircraft, type or operator…"))
        left_lay.addWidget(self._search)
        self._list = QTableWidget(0, 5)
        self._list.setHorizontalHeaderLabels(
            [_("Aircraft"), _("Type"), _("Operator"), _("Messages"), _("Last heard (UTC)")]
        )
        self._list.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._list.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._list.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._list.verticalHeader().setVisible(False)
        self._list.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        left_lay.addWidget(self._list, 1)
        split.addWidget(left)

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self._picture = QLabel()
        self._picture.setFixedSize(_PICTURE_SIZE + 60, _PICTURE_SIZE)
        self._picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(self._picture)
        form = QFormLayout()
        self._fields: dict[str, QLabel] = {}
        for key, title in (
            ("reg", _("Aircraft:")),
            ("icao", _("ICAO address:")),
            ("type", _("Type:")),
            ("operator", _("Operator:")),
            ("country", _("Country:")),
            ("year", _("Year built:")),
            ("count", _("Messages:")),
            ("first", _("First heard (UTC):")),
            ("last", _("Last heard (UTC):")),
        ):
            value = QLabel("—")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setTextFormat(Qt.TextFormat.PlainText)
            self._fields[key] = value
            form.addRow(title, value)
        top.addLayout(form, 1)
        right_lay.addLayout(top)
        self._messages = AcarsTable()
        self._messages.hideColumn(2)  # every row is the selected aircraft
        right_lay.addWidget(self._messages.chk_hide_acks, 0, Qt.AlignmentFlag.AlignRight)
        right_lay.addWidget(self._messages, 1)
        split.addWidget(right)
        split.setSizes([480, 720])
        root.addWidget(split, 1)

        buttons = QHBoxLayout()
        self._btn_data = QPushButton(_("Download Aircraft Data"))
        self._btn_photos = QPushButton(_("📁 Photo Folder"))
        self._btn_clear = QPushButton(_("Delete Log…"))
        buttons.addWidget(self._btn_data)
        buttons.addWidget(self._btn_photos)
        self._lbl_status = QLabel()
        self._lbl_status.setWordWrap(True)
        buttons.addWidget(self._lbl_status, 1)
        buttons.addWidget(self._btn_clear)
        root.addLayout(buttons)
        if not self._data.available:
            self._lbl_status.setText(
                _("Type, operator and year appear after downloading the aircraft data.")
            )

        self._search.textChanged.connect(self._apply_search)
        self._list.itemSelectionChanged.connect(self._on_selection)
        self._btn_data.clicked.connect(self._on_download)
        self._btn_photos.clicked.connect(self._on_open_photos)
        self._btn_clear.clicked.connect(self._on_clear)
        for btn in (self._btn_data, self._btn_photos, self._btn_clear):
            btn.setAutoDefault(False)  # Return in the search box must not press them

    # -- data -------------------------------------------------------------

    def _info(self, aircraft: LoggedAircraft) -> AircraftInfo | None:
        if aircraft.reg_key not in self._infos:
            info = None
            with contextlib.suppress(sqlite3.Error):
                info = self._data.lookup(aircraft.icao, aircraft.reg)
            self._infos[aircraft.reg_key] = info
        return self._infos[aircraft.reg_key]

    def refresh(self) -> None:
        """Reload the list when messages were added or deleted."""
        try:
            revision = self._log.revision()
            if revision == self._revision:
                return
            aircraft = self._log.aircraft()
        except sqlite3.Error as exc:
            self._lbl_status.setText(str(exc))
            return
        self._revision = revision
        self._aircraft = aircraft
        self._list.blockSignals(True)
        self._list.setRowCount(len(aircraft))
        for row, a in enumerate(aircraft):
            info = self._info(a)
            values = [
                a.reg,
                info.type_code if info else "",
                info.operator if info else "",
                str(a.count),
                a.last.replace("T", " ")[:19],
            ]
            for col, value in enumerate(values):
                self._list.setItem(row, col, QTableWidgetItem(value))
            if a.reg_key == self._selected:
                self._list.selectRow(row)
        self._list.blockSignals(False)
        self._list.resizeColumnsToContents()
        self._apply_search()
        self._show_details()

    def _apply_search(self) -> None:
        needle = self._search.text().strip().lower()
        for row in range(self._list.rowCount()):
            cells = (self._list.item(row, col) for col in range(3))
            text = " ".join(c.text() for c in cells if c is not None).lower()
            self._list.setRowHidden(row, needle not in text)

    def _on_selection(self) -> None:
        row = self._list.currentRow()
        self._selected = self._aircraft[row].reg_key if 0 <= row < len(self._aircraft) else ""
        self._show_details()

    def _show_details(self) -> None:
        aircraft = next((a for a in self._aircraft if a.reg_key == self._selected), None)
        self._messages.setRowCount(0)
        if aircraft is None:
            for label in self._fields.values():
                label.setText("—")
            self._picture.clear()
            return
        info = self._info(aircraft)
        icao = aircraft.icao or (info.icao if info else "")
        kind = " ".join(x for x in (info.type_code, info.description) if x) if info else ""
        for key, value in (
            ("reg", aircraft.reg),
            ("icao", icao),
            ("type", kind),
            ("operator", info.operator if info else ""),
            ("country", country_of(icao)),
            ("year", info.year if info else ""),
            ("count", str(aircraft.count)),
            ("first", aircraft.first.replace("T", " ")[:19]),
            ("last", aircraft.last.replace("T", " ")[:19]),
        ):
            self._fields[key].setText(value or "—")
        self._show_picture(aircraft.reg, icao, info)
        for m in self._log.messages(aircraft.reg_key):
            self._messages.add_message(m.timestamp, m.direction, m.reg, m.flight, m.label, m.text)

    def _show_picture(self, registration: str, icao: str, info: AircraftInfo | None) -> None:
        photo = find_photo(photo_dir(), registration, icao)
        pixmap = QPixmap(str(photo)) if photo else QPixmap()
        if pixmap.isNull():
            pixmap = silhouette(classify(info.type_code if info else ""), _PICTURE_SIZE)
        else:
            pixmap = pixmap.scaled(
                self._picture.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        self._picture.setPixmap(pixmap)

    # -- actions ----------------------------------------------------------

    def _on_download(self) -> None:
        self._btn_data.setEnabled(False)
        self._lbl_status.setText(_("Downloading aircraft data…"))

        def work() -> None:
            try:
                count = self._data.download()
            except Exception as exc:  # network, disk or format errors
                result = (str(exc) or type(exc).__name__, 0)
            else:
                result = ("", count)
            with contextlib.suppress(RuntimeError):  # window already destroyed
                self._downloaded.emit(*result)

        threading.Thread(target=work, daemon=True).start()

    def _on_downloaded(self, error: str, count: int) -> None:
        self._btn_data.setEnabled(True)
        if error:
            self._lbl_status.setText(_("Download failed: {error}").format(error=error))
            return
        self._lbl_status.setText(_("Aircraft data installed: {n} airframes.").format(n=count))
        self._infos.clear()
        self._revision = None
        self.refresh()

    def _on_open_photos(self) -> None:
        folder = str(photo_dir())
        opener = {"darwin": "open", "win32": "explorer"}.get(sys.platform, "xdg-open")
        subprocess.Popen([opener, folder])
        self._lbl_status.setText(_("Name photos after the registration, for example JA123A.jpg."))

    def _on_clear(self) -> None:
        answer = QMessageBox.question(
            self,
            _("Delete Log"),
            _("Delete every stored ACARS message? This cannot be undone."),
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._log.clear()
            self._selected = ""
            self.refresh()


def show_aircraft_log(widget: QWidget) -> None:
    """Open the one aircraft log window of *widget*'s main window."""
    owner = widget.window()
    window = getattr(owner, "_aircraft_log_window", None)
    if window is None:
        window = AircraftLogWindow(owner)
        owner._aircraft_log_window = window  # type: ignore[attr-defined]
    window.refresh()
    window.show()
    window.raise_()
    window.activateWindow()
