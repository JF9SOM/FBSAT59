"""ARICA-2 picture bar of the SSTV / SSDV tab.

Shown while ARICA-2 is picked in SSDV (AX.25) mode. It stores the picture packets
among the received frames (live or from a recording) and runs the team's program on
them a few seconds after the last new one.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from comms.arica2 import image_restore as restore
from i18n import _

_AUTO_DELAY_MS = 5000


class _RestoreWorker(QThread):
    """Runs the program off the GUI thread."""

    finished_result: Signal = Signal(object, int)  # RestoreResult, image set

    def __init__(
        self, script: Path, text: str, result_dir: Path, image_set: int, parent: Any = None
    ) -> None:
        super().__init__(parent)
        self._script = script
        self._text = text
        self._dir = result_dir
        self._image_set = image_set

    def run(self) -> None:
        result = restore.restore_image(self._script, self._text, self._dir)
        self.finished_result.emit(result, self._image_set)


class Arica2ImagePanel(QWidget):
    """Packet count, program state and picture reconstruction for ARICA-2."""

    image_restored: Signal = Signal(QImage, int)  # picture, image set

    def __init__(self, conn: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn = conn
        self._store = restore.ImagePacketStore(conn)
        self._worker: _RestoreWorker | None = None
        self._run_again = False
        self._queue: list[int] = []  # pictures still to rebuild after an import
        self._shown_set: int | None = None  # a stored picture opened from the list (None: current)
        self._other: str | None = None  # name of a non-ARICA-2 image picked in the history
        self._changed = 0  # packets whose data differed from the stored copy
        self._log = ""
        self._note = ""
        self._batch_note = ""  # what the last recording / file added (kept until the next one)
        self._gained = 0  # new picture packets stored since begin_batch()
        self._asked = False  # the download question is asked once per tab

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(_AUTO_DELAY_MS)
        self._timer.timeout.connect(self.restore_now)
        # A child timer, so a pending question dies with the panel
        self._offer_timer = QTimer(self)
        self._offer_timer.setSingleShot(True)
        self._offer_timer.setInterval(0)
        self._offer_timer.timeout.connect(self.offer_download)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._status = QLabel()
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        buttons = QHBoxLayout()
        self._restore_btn = QPushButton(_("Restore image"))
        self._restore_btn.clicked.connect(self._on_restore_clicked)
        buttons.addWidget(self._restore_btn)
        for label, slot in (
            (_("New image…"), self._on_new_image),
            (_("Export KISS…"), self._on_export),
            (_("Program log"), self._on_show_log),
            (_("Image program…"), self.open_program_dialog),
        ):
            button = QPushButton(label)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.refresh()

    # ------------------------------------------------------------ state

    @property
    def store(self) -> restore.ImagePacketStore:
        """The packet store."""
        return self._store

    def refresh(self) -> None:
        """Update the status line and the per-group counts in its tooltip."""
        ids = self._store.ids()
        self._restore_btn.setEnabled(bool(ids) and self._worker is None)
        if self._other is not None:
            self._status.setText(_("Image: {name}").format(name=self._other))
            self._status.setToolTip("")
            return
        current = self._store.image_set
        shown = current if self._shown_set is None else self._shown_set
        data_ids = self._store.data_ids(shown)  # the all-zero padding packets are not counted
        parts = [
            _("ARICA-2 image #{n}: Image packets {count}/{total}").format(
                n=shown, count=len(data_ids), total=self._store.total_of(shown) or "??"
            )
        ]
        parts.append(_("(collecting)") if shown == current else _("(stored)"))
        if not restore.is_ready(self._conn):
            parts.append(_("image program not installed"))
        if self._changed:
            parts.append(
                _(
                    "⚠ {n} packet(s) changed — if the satellite switched images, press New image…"
                ).format(n=self._changed)
            )
        if self._batch_note:
            parts.append(self._batch_note)
        if self._note:
            parts.append(self._note)
        self._status.setText("   ".join(parts))
        self._status.setToolTip(
            "\n".join(f"{a}–{b}: {n}/{b - a + 1}" for a, b, n in restore.group_counts(data_ids))
        )
        self._restore_btn.setEnabled(bool(ids) and self._worker is None)

    def schedule_offer(self) -> None:
        """Call :meth:`offer_download` once the window has settled."""
        self._offer_timer.start()

    def offer_download(self) -> None:
        """Ask to download the program if it is missing (once per tab, only when visible)."""
        if self._asked or not self.isVisible() or restore.is_ready(self._conn):
            return
        self._asked = True
        answer = QMessageBox.question(
            self,
            _("ARICA-2 Image Program"),
            _(
                "Rebuilding ARICA-2 images needs the program published by the ARICA-2 "
                "team. Open the download window now?\n\n"
                "Packets are stored either way, so the image can be made later."
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.open_program_dialog()

    def open_program_dialog(self) -> None:
        """Open the download window; restore right away once the program is there."""
        from ui.arica2_program_dialog import Arica2ProgramDialog

        Arica2ProgramDialog(self._conn, self).exec()
        self.refresh()
        if restore.is_ready(self._conn) and self._store.ids():
            self.restore_now()

    # ------------------------------------------------------------ packets

    def add_frame(self, frame: bytes) -> None:
        """Store a received frame if it is a picture packet and schedule a reconstruction."""
        outcome = self._store.add(frame)
        if outcome is None or outcome == "same":
            return
        self._shown_set = None  # the count shown follows the picture being collected again
        self._other = None
        if restore.carries_data(frame):  # all-zero padding packets are not picture data
            self._gained += 1
        if outcome == "changed":
            self._changed += 1
        self.refresh()
        self._timer.start()  # restarted by every new packet: runs once they stop

    def begin_batch(self) -> None:
        """Start counting the packets a recording or file adds (see :meth:`end_batch`)."""
        self._gained = 0
        self._batch_note = ""

    def end_batch(self) -> None:
        """Say how many picture packets the batch added; the picture shown may be an old one."""
        if self._gained:
            self._batch_note = _("{n} new image packet(s) added.").format(n=self._gained)
        else:
            self._batch_note = "⚠ " + _(
                "No new image packets in this recording — the image shown is rebuilt "
                "from packets stored earlier."
            )
        self.refresh()

    def import_frames(self, frames: list[tuple[datetime, bytes]]) -> restore.ImportOutcome:
        """Store the picture packets of a whole file and rebuild every picture in it.

        *frames* are ``(time, frame)``. The file may hold several pictures (the satellite
        sends a new one now and then); each goes to its own image set, see
        :meth:`restore.ImagePacketStore.import_timed`.
        """
        outcome = self._store.import_timed(frames)
        self._shown_set = None
        self._other = None
        if outcome.packets:
            self._changed = 0
            self.restore_pictures(outcome.image_sets)
        return outcome

    # ------------------------------------------------------------ restore

    def _on_restore_clicked(self) -> None:
        if not restore.is_ready(self._conn):
            self.open_program_dialog()  # restores by itself once installed
            return
        self.restore_now()

    def restore_now(self) -> None:
        """Run the program on the stored packets (no-op without packets or program)."""
        self._timer.stop()
        self._shown_set = None
        self._other = None
        if self._worker is not None:
            self._run_again = True
            return
        if not self._store.ids() or not restore.is_ready(self._conn):
            self.refresh()
            return
        self._start_restore(self._store.image_set)

    def restore_pictures(self, image_sets: list[int]) -> None:
        """Rebuild each of *image_sets* one after the other (the last one stays on screen)."""
        self._timer.stop()
        if not restore.is_ready(self._conn):
            self.refresh()
            return
        self._queue.extend(n for n in image_sets if n not in self._queue)
        if self._worker is None:
            self._restore_next()

    def build_picture(self, image_set: int) -> None:
        """Rebuild stored picture *image_set* (from the Stored Images list)."""
        if not restore.is_ready(self._conn):
            self.open_program_dialog()  # restores the current picture by itself once installed
            return
        self._note = _("restoring…")
        self._shown_set = image_set
        self._other = None
        self.restore_pictures([image_set])

    def show_other(self, name: str) -> None:
        """Describe an image of another satellite or mode that was picked in the history."""
        self._other = name
        self.refresh()

    def show_picture(self, image_set: int) -> None:
        """Make the status line describe picture *image_set* (a thumbnail was picked)."""
        self._shown_set = image_set
        self._other = None
        self._note = _("Image stored in {path}").format(path=self._result_dir(image_set))
        self.refresh()

    def collect_into(self, image_set: int) -> None:
        """Add the packets received from now on (and imported files) to picture *image_set*."""
        self._timer.stop()
        self._store.select_image(image_set)
        self._shown_set = None
        self._other = None
        self._changed = 0
        self._note = ""
        self.refresh()

    def _restore_next(self) -> None:
        """Start the next queued picture that holds packets."""
        while self._queue:
            image_set = self._queue.pop(0)
            if self._store.packets_of(image_set):
                self._start_restore(image_set)
                return
        self.refresh()

    def _start_restore(self, image_set: int) -> None:
        self._worker = _RestoreWorker(
            restore.program_path(),
            self._store.kiss_text(image_set),
            self._result_dir(image_set),
            image_set,
            self,
        )
        self._worker.finished_result.connect(self._on_result)
        self._note = _("restoring…")
        self.refresh()
        self._worker.start()

    @staticmethod
    def _result_dir(image_set: int) -> Path:
        from core.data_paths import KIND_SSDV, get_dir

        return get_dir(KIND_SSDV) / "ARICA-2" / f"image_{image_set}"

    def _on_result(self, result: restore.RestoreResult, image_set: int) -> None:
        if self._worker is not None:
            self._worker.wait(5000)
            self._worker = None
        self._log = result.log
        picture = QImage(str(result.image)) if result.image is not None else QImage()
        if picture.isNull():
            self._note = _(
                "no image yet — the packets with the start of the image may be missing "
                "(see Program log)"
            )
        else:
            self._note = _("Image stored in {path}").format(path=self._result_dir(image_set))
            self._shown_set = image_set  # the status line follows the picture on screen
            self._other = None
            self.image_restored.emit(picture, image_set)
        self.refresh()
        if self._run_again:
            self._run_again = False
            self.restore_now()
        elif self._queue:
            self._restore_next()

    # ------------------------------------------------------------ buttons

    def _on_new_image(self) -> None:
        answer = QMessageBox.question(
            self,
            _("New image"),
            _(
                "Start collecting a new image? Packets received from now on are kept "
                "apart from the current ones."
            ),
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.start_new_image()

    def start_new_image(self) -> None:
        """Begin the next picture."""
        self._timer.stop()
        self._store.start_new_image()
        self._shown_set = None
        self._other = None
        self._changed = 0
        self._note = ""
        self.refresh()

    def _on_export(self) -> None:
        default = Path.home() / f"ARICA-2_image{self._store.image_set}_kiss.txt"
        path, _filter = QFileDialog.getSaveFileName(
            self, _("Export KISS…"), str(default), "Text (*.txt);;All files (*)"
        )
        if not path:
            return
        try:
            Path(path).write_text(self._store.kiss_text(), encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, _("Export KISS…"), str(exc))

    def _on_show_log(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(_("Program log"))
        dialog.resize(640, 420)
        layout = QVBoxLayout(dialog)
        view = QPlainTextEdit(self._log or _("The program has not run yet."))
        view.setReadOnly(True)
        layout.addWidget(view)
        dialog.exec()

    def shutdown(self) -> None:
        """Stop the timer and wait for a running reconstruction."""
        self._timer.stop()
        self._run_again = False
        if self._worker is not None:
            self._worker.finished_result.disconnect()
            self._worker.wait(125000)
            self._worker = None
