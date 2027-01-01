"""Table of received ACARS messages, shared by the Iridium and Inmarsat tabs."""

from __future__ import annotations

from PySide6.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem, QWidget

from i18n import _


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
