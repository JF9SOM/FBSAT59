"""Help > ARICA-2 Image Program…: get the team's image reconstruction program.

The program is published by Aoyama Gakuin University's ARICA-2 team and is not part
of FBSAT59. This dialog downloads it from the link on their page (or takes a file the
user downloaded) and, when its content is not a version already reviewed, asks
before accepting it -- FBSAT59 will run it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from comms.arica2 import image_restore as restore
from i18n import _


class _DownloadWorker(QThread):
    """Downloads the program off the GUI thread."""

    done: Signal = Signal(bytes)
    failed: Signal = Signal(str)

    def run(self) -> None:
        try:
            self.done.emit(restore.download_program())
        except restore.ProgramError as exc:
            self.failed.emit(str(exc))


class Arica2ProgramDialog(QDialog):
    """Install or replace the ARICA-2 image reconstruction program."""

    def __init__(self, conn: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn = conn
        self._worker: _DownloadWorker | None = None
        self.setWindowTitle(_("ARICA-2 Image Program"))
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        intro = QLabel(
            _(
                "ARICA-2 camera pictures are rebuilt by a Python program published by the "
                "ARICA-2 team (Aoyama Gakuin University). It is not part of FBSAT59: "
                "download it here once, and FBSAT59 runs it on the packets you receive. "
                "No Python installation is needed.\n\n"
                "The download comes from the Google Drive link on the team's page."
            )
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self._status = QLabel()
        self._status.setWordWrap(True)
        layout.addWidget(self._status)

        buttons = QHBoxLayout()
        self._download_btn = QPushButton(_("Download and Install"))
        self._download_btn.clicked.connect(self.download)
        buttons.addWidget(self._download_btn)
        choose = QPushButton(_("Install from File…"))
        choose.clicked.connect(self._on_choose)
        buttons.addWidget(choose)
        page = QPushButton(_("Open the team's page"))
        page.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(restore.PAGE_URL)))
        buttons.addWidget(page)
        buttons.addStretch()
        close = QPushButton(_("Close"))
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self._refresh()

    def _refresh(self) -> None:
        if restore.is_ready(self._conn):
            text = _("Installed: {path}").format(path=restore.program_path())
        elif restore.installed_sha256() is not None:
            text = _("The installed file has changed. Download it again or install it from a file.")
        else:
            text = _("Not installed.")
        self._status.setText(text)

    def download(self) -> None:
        """Download the program in the background, then install it."""
        if self._worker is not None:
            return
        self._download_btn.setEnabled(False)
        self._status.setText(_("Downloading…"))
        self._worker = _DownloadWorker(self)
        self._worker.done.connect(self._on_downloaded)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _finish_worker(self) -> None:
        if self._worker is not None:
            self._worker.wait(5000)
            self._worker = None
        self._download_btn.setEnabled(True)

    def _on_downloaded(self, data: bytes) -> None:
        self._finish_worker()
        self.install(data)

    def _on_failed(self, message: str) -> None:
        self._finish_worker()
        self._refresh()
        self._status.setText(
            _(
                "Download failed: {error}\n"
                "Download it from the team's page and use Install from File…."
            ).format(error=message)
        )

    def _on_choose(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            _("ARICA-2 Image Program"),
            str(Path.home() / "Downloads"),
            "Python (*.py);;All files (*)",
        )
        if not path:
            return
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            self._status.setText(str(exc))
            return
        self.install(data)

    def install(self, data: bytes) -> None:
        """Check *data*, ask if its content is new to FBSAT59, and install it."""
        try:
            digest = restore.check_program(data)
            if digest not in restore.REVIEWED_SHA256 and not self._confirm_unknown(digest):
                self._refresh()
                return
            restore.install_program(self._conn, data)
        except restore.ProgramError as exc:
            self._refresh()
            self._status.setText(_("Could not install: {error}").format(error=exc))
            return
        self._refresh()

    def _confirm_unknown(self, digest: str) -> bool:
        answer = QMessageBox.warning(
            self,
            _("ARICA-2 Image Program"),
            _(
                "This file is not the version FBSAT59 was checked with. FBSAT59 will run "
                "it on this computer, so use it only if it comes from the team's page.\n\n"
                "SHA-256: {digest}\n\nUse this file?"
            ).format(digest=digest),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def done(self, result: int) -> None:
        """Wait for a running download before the dialog goes away."""
        if self._worker is not None:
            self._worker.done.disconnect()
            self._worker.failed.disconnect()
            self._worker.wait(35000)
            self._worker = None
        super().done(result)
