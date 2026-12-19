"""Stored SSDV pictures: every picture the SSTV / SSDV tab has collected packets for.

Packets from all passes and all SSDV modes are kept (comms.sstv.packet_store); a picture can be
built from whatever has been collected so far, and a later pass adds to it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from comms.arica2.image_restore import (
    ARICA2_NORADS,
    ImagePacketStore,
    PictureInfo,
)
from comms.sstv.packet_store import KIND_DSLWP, GroupInfo, SsdvPacketStore
from i18n import _

_KIND_SSDV = "ssdv"
_KIND_ARICA2 = "arica2"
_KIND_ROLE = Qt.ItemDataRole.UserRole + 1  # which store the row's id belongs to


def format_stamp(iso: str) -> str:
    """A stored ISO timestamp as local ``YYYY-MM-DD HH:MM``."""
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso


class _SortItem(QTableWidgetItem):
    """A cell that sorts by a key (a number for Image ID / Packets) instead of its text."""

    def __init__(self, text: str, key: Any) -> None:
        super().__init__(text)
        self._key = key

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _SortItem):
            return bool(self._key < other._key)
        return super().__lt__(other)


class SsdvStoreDialog(QDialog):
    """List of stored pictures with Build Image / Delete."""

    build_requested: Signal = Signal(int)  # group id
    arica2_build_requested: Signal = Signal(int)  # ARICA-2 image set
    arica2_collect_requested: Signal = Signal(int)  # ARICA-2 image set to add new packets to

    def __init__(
        self,
        store: SsdvPacketStore,
        name_of: Callable[[int], str],
        parent: QWidget | None = None,
        arica2_store: ImagePacketStore | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._name_of = name_of
        self._arica2_store = arica2_store
        self.setWindowTitle(_("Stored SSDV Images"))
        self.resize(720, 360)

        root = QVBoxLayout(self)
        hint = QLabel(
            _(
                "Packets received in every SSDV mode are kept, so a picture can be built from "
                "several passes: select it and press Build Image. New packets of the same "
                "picture are added automatically. ARICA-2 pictures are listed too (Image ID is "
                "its picture number)."
            )
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888;")
        root.addWidget(hint)

        self._table = QTableWidget(0, 6)
        self._table.setHorizontalHeaderLabels(
            [
                _("Satellite"),
                _("Format"),
                _("Image ID"),
                _("Size"),
                _("Packets"),
                _("Last received"),
            ]
        )
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.horizontalHeader().setStretchLastSection(True)
        # Click a column header to sort by it (the list starts newest first, unsorted).
        self._table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self._table.setSortingEnabled(True)
        self._table.itemSelectionChanged.connect(self._update_buttons)
        self._table.itemDoubleClicked.connect(lambda _i: self._on_build())
        root.addWidget(self._table, stretch=1)

        buttons = QHBoxLayout()
        self._build_btn = QPushButton(_("🖼 Build Image"))
        self._build_btn.clicked.connect(self._on_build)
        buttons.addWidget(self._build_btn)
        # Only ARICA-2 pictures: its packets carry no picture number, so the app has to be told
        # which picture new packets belong to (SSDV packets name their picture themselves).
        self._collect_btn = QPushButton(_("Collect into this picture"))
        self._collect_btn.setToolTip(
            _(
                "ARICA-2 packets carry no picture number. Make this the picture that newly "
                "received packets and imported files are added to."
            )
        )
        self._collect_btn.clicked.connect(self._on_collect)
        buttons.addWidget(self._collect_btn)
        self._delete_btn = QPushButton(_("🗑 Delete"))
        self._delete_btn.clicked.connect(self._on_delete)
        buttons.addWidget(self._delete_btn)
        buttons.addStretch()
        close = QPushButton(_("Close"))
        close.clicked.connect(self.close)
        buttons.addWidget(close)
        root.addLayout(buttons)

        self.refresh()

    def refresh(self) -> None:
        """Reload the list from the store."""
        groups = self._store.groups()
        pictures = self._arica2_store.pictures() if self._arica2_store is not None else []
        self._table.setSortingEnabled(False)  # rows must not move while they are filled
        self._table.setRowCount(len(groups) + len(pictures))
        for row, g in enumerate(groups):
            keys = (None, None, g.image_id, g.width * g.height, g.packets, g.updated_at)
            self._fill_row(row, self._cells(g), keys, (_KIND_SSDV, g.id))
        for row, p in enumerate(pictures, start=len(groups)):
            keys = (None, None, p.image_set, 0, p.with_data, p.updated_at)
            self._fill_row(row, self._arica2_cells(p), keys, (_KIND_ARICA2, p.image_set))
        self._table.setSortingEnabled(True)  # re-applies the column the user chose
        self._table.resizeColumnsToContents()
        self._update_buttons()

    def _fill_row(
        self, row: int, cells: list[str], keys: tuple[Any, ...], ident: tuple[str, int]
    ) -> None:
        for col, text in enumerate(cells):
            item = _SortItem(text, text if keys[col] is None else keys[col])
            if col == 0:
                item.setData(Qt.ItemDataRole.UserRole, ident[1])
                item.setData(_KIND_ROLE, ident[0])
            if col in (2, 4):
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._table.setItem(row, col, item)

    def _cells(self, g: GroupInfo) -> list[str]:
        fmt = _("CCSDS (DSLWP)") if g.kind == KIND_DSLWP else _("Standard SSDV")
        packets = f"{g.packets}" + (f" / {g.total}" if g.total else "")
        return [
            self._name_of(g.norad),
            fmt,
            str(g.image_id),
            f"{g.width * 16}x{g.height * 16}",
            packets,
            format_stamp(g.updated_at),
        ]

    def _arica2_cells(self, p: PictureInfo) -> list[str]:
        return [
            self._name_of(ARICA2_NORADS[0]) or "ARICA-2",
            _("ARICA-2 camera"),
            str(p.image_set),
            "–",
            f"{p.with_data} / {p.total or '?'}",  # the padding packets are not counted
            format_stamp(p.updated_at),
        ]

    def _selected(self) -> tuple[str, int] | None:
        """``(kind, id)`` of the selected row: an SSDV group id or an ARICA-2 image set."""
        rows = self._table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self._table.item(rows[0].row(), 0)
        if item is None:
            return None
        return str(item.data(_KIND_ROLE)), int(item.data(Qt.ItemDataRole.UserRole))

    def _selected_id(self) -> int | None:
        """The id of the selected row (see :meth:`_selected` for which store it is from)."""
        picked = self._selected()
        return picked[1] if picked else None

    def _update_buttons(self) -> None:
        picked = self._selected()
        have = picked is not None
        self._build_btn.setEnabled(have)
        self._delete_btn.setEnabled(have)
        self._collect_btn.setVisible(have and picked[0] == _KIND_ARICA2)  # type: ignore[index]

    def _on_build(self) -> None:
        picked = self._selected()
        if picked is None:
            return
        kind, number = picked
        if kind == _KIND_ARICA2:
            self.arica2_build_requested.emit(number)
        else:
            self.build_requested.emit(number)

    def _on_collect(self) -> None:
        picked = self._selected()
        if picked is not None and picked[0] == _KIND_ARICA2:
            self.arica2_collect_requested.emit(picked[1])

    def _on_delete(self) -> None:
        picked = self._selected()
        if picked is None:
            return
        kind, number = picked
        reply = QMessageBox.question(
            self,
            _("Delete"),
            _("Delete the stored packets of this picture?"),
        )
        if reply == QMessageBox.StandardButton.Yes:
            if kind == _KIND_ARICA2 and self._arica2_store is not None:
                self._arica2_store.delete_image(number)
            else:
                self._store.delete(number)
            self.refresh()
