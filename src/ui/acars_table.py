"""Table of received ACARS messages, shared by the Iridium and Inmarsat tabs."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from i18n import _


def is_ack(label: str, text: str) -> bool:
    """True for a general acknowledgement: label "_" + DEL (shown "_d"), no text."""
    return label == "_d" and not text.strip()


class AcarsTable(QTableWidget):
    """Read-only list of ACARS messages."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, 6, parent)
        self.setHorizontalHeaderLabels(
            [_("Time (UTC)"), _("Direction"), _("Aircraft"), _("Flight"), _("Label"), _("Text")]
        )
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.verticalHeader().setVisible(False)
        # Wide enough for a full ISO 8601 time, whatever the font.
        metrics = self.fontMetrics()
        self.setColumnWidth(0, metrics.horizontalAdvance("2000-00-00T00:00:00+00:00") + 24)
        self.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        # Placed by the owning tab, above the table.
        self.chk_hide_acks = QCheckBox(_("Hide acknowledgements (_d)"))
        self.chk_hide_acks.toggled.connect(self._apply_filter)

    def _apply_filter(self) -> None:
        """Show or hide the acknowledgement rows already in the table."""
        hide = self.chk_hide_acks.isChecked()
        for row in range(self.rowCount()):
            label, text = self.item(row, 4), self.item(row, 5)
            if label is not None and text is not None:
                self.setRowHidden(row, hide and is_ack(label.text(), text.text()))

    def add_message(
        self,
        timestamp: str,
        direction: str,
        registration: str,
        flight: str,
        label: str,
        text: str,
    ) -> None:
        """Append one message; *direction* is "uplink", "downlink" or free text."""
        direction = {"uplink": _("From aircraft"), "downlink": _("To aircraft")}.get(
            direction, direction
        )
        one_line = text.replace("\r", " ").replace("\n", " ").strip()
        row = self.rowCount()
        self.insertRow(row)
        for col, value in enumerate([timestamp, direction, registration, flight, label, one_line]):
            item = QTableWidgetItem(value)
            item.setToolTip(value)
            self.setItem(row, col, item)
        if self.chk_hide_acks.isChecked() and is_ack(label, one_line):
            self.setRowHidden(row, True)
