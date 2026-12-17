"""Telemetry tab page that graphs decoded fields over time.

The page reads the logged frames of the selected satellite from ``telemetry_log`` (see
:mod:`comms.telemetry.graph_data`) and draws one small chart per ticked field, stacked in a
scrolling column.  Each chart has its own y-axis, so fields of different scales are never
put on one axis.  What is ticked is remembered per satellite; before the first choice the
battery voltage, temperature and current are drawn.
"""

from __future__ import annotations

import json
import time
from typing import Any

from PySide6.QtCharts import QChart, QChartView, QDateTimeAxis, QLineSeries, QValueAxis
from PySide6.QtCore import QDateTime, QMargins, Qt, QTimer, QTimeZone
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from comms.telemetry.graph_data import (
    CAT_ATTITUDE,
    CAT_COUNTER,
    CAT_OTHER,
    CAT_POWER,
    CAT_RADIO,
    CAT_SYSTEM,
    CAT_TEMPERATURE,
    FieldSeries,
    default_selection,
    grouped,
    load_series,
    plottable,
    related_norads,
)
from i18n import _

# app_settings key prefix of the ticked fields; the NORAD ID is appended.
_ITEMS_SETTING_PREFIX = "telemetry_graph_items_"
# app_settings key of the period choice (days; 0 means all, the default: satellites are
# often received only every few days or weeks).
_PERIOD_SETTING_KEY = "telemetry_graph_period_days"
_PERIOD_CHOICES_DAYS: tuple[int, ...] = (7, 30, 0)
_CHART_HEIGHT = 150
_LINE_COLOR = "#257de0"
# How often a visible page looks for newly logged frames.
_POLL_INTERVAL_MS = 5000


def _category_title(category: str) -> str:
    """The heading of a group in the field list."""
    titles = {
        CAT_POWER: _("Battery / power"),
        CAT_TEMPERATURE: _("Temperature"),
        CAT_ATTITUDE: _("Attitude / sensors"),
        CAT_RADIO: _("Radio signal"),
        CAT_SYSTEM: _("CPU / memory"),
        CAT_OTHER: _("Other"),
        CAT_COUNTER: _("Counters / time"),
    }
    return titles.get(category, category)


class TelemetryGraphPage(QWidget):
    """The "Graph" page of the Telemetry tab."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn: Any = None
        self._norad: int | None = None
        self._series: dict[str, FieldSeries] = {}
        self._checked: set[str] = set()
        self._last_id = -1
        self._building = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        bar = QHBoxLayout()
        bar.addWidget(QLabel(_("Period:")))
        self._period = QComboBox()
        self._period.addItem(_("Last 7 days"), 7)
        self._period.addItem(_("Last 30 days"), 30)
        self._period.addItem(_("All"), 0)
        self._period.currentIndexChanged.connect(self._on_period_changed)
        bar.addWidget(self._period)
        self._summary = QLabel("")
        bar.addWidget(self._summary)
        bar.addStretch()
        root.addLayout(bar)

        body = QHBoxLayout()
        root.addLayout(body, 1)
        self._tree = QTreeWidget()
        self._tree.setHeaderHidden(True)
        self._tree.setMaximumWidth(260)
        self._tree.setMinimumWidth(180)
        self._tree.itemChanged.connect(self._on_item_changed)
        body.addWidget(self._tree)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._column = QWidget()
        self._column_layout = QVBoxLayout(self._column)
        self._column_layout.setContentsMargins(0, 0, 0, 0)
        self._column_layout.setSpacing(6)
        self._scroll.setWidget(self._column)
        body.addWidget(self._scroll, 1)

        self._empty = QLabel("")
        self._empty.setWordWrap(True)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Looks for newly logged frames while the page is on screen.
        self._poll = QTimer(self)
        self._poll.setInterval(_POLL_INTERVAL_MS)
        self._poll.timeout.connect(self._poll_new_frames)

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def set_satellite(self, conn: Any, norad: int | None) -> bool:
        """Show the satellite *norad*; return True if it has anything to graph."""
        self._conn = conn
        self._norad = norad
        self._restore_period()
        return self.reload()

    def reload(self) -> bool:
        """Read the log again and rebuild the list and the charts; return True if any data."""
        self._series = {}
        self._checked = set()
        if self._norad is not None:
            since = self._since()
            self._series = plottable(load_series(self._conn, self._numbers(), since))
        self._last_id = self._max_id()
        self._checked = self._load_checked()
        self._rebuild_tree()
        self._rebuild_charts()
        return bool(self._series)

    def showEvent(self, event: Any) -> None:  # noqa: N802
        """Catch up with frames logged while the page was hidden, then watch for new ones."""
        super().showEvent(event)
        if self._max_id() != self._last_id:
            self.reload()
        self._poll.start()

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        """Stop watching the log while the page is not on screen."""
        super().hideEvent(event)
        self._poll.stop()

    # ------------------------------------------------------------------ #
    # Settings
    # ------------------------------------------------------------------ #

    def _get_setting(self, key: str) -> str | None:
        if not hasattr(self._conn, "execute"):
            return None
        try:
            row = self._conn.execute(
                "SELECT value FROM app_settings WHERE key = ?", (key,)
            ).fetchone()
        except Exception:  # noqa: BLE001 - settings are optional
            return None
        return str(row[0]) if row and row[0] is not None else None

    def _put_setting(self, key: str, value: str) -> None:
        if not hasattr(self._conn, "execute"):
            return
        try:
            self._conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
                "VALUES (?, ?, datetime('now'))",
                (key, value),
            )
            self._conn.commit()
        except Exception:  # noqa: BLE001 - settings are optional
            return

    def _restore_period(self) -> None:
        saved = self._get_setting(_PERIOD_SETTING_KEY)
        days = int(saved) if saved and saved.lstrip("-").isdigit() else 0
        if days not in _PERIOD_CHOICES_DAYS:
            days = 0
        self._period.blockSignals(True)
        self._period.setCurrentIndex(self._period.findData(days))
        self._period.blockSignals(False)

    def _load_checked(self) -> set[str]:
        """The ticked fields saved for this satellite, or the defaults if never chosen."""
        if self._norad is None:
            return set()
        saved = self._get_setting(_ITEMS_SETTING_PREFIX + str(self._norad))
        if saved is not None:
            try:
                names = json.loads(saved)
            except ValueError:
                names = []
            if isinstance(names, list):
                return {str(n) for n in names if str(n) in self._series}
        return set(default_selection(self._series))

    def _save_checked(self) -> None:
        if self._norad is None:
            return
        self._put_setting(
            _ITEMS_SETTING_PREFIX + str(self._norad), json.dumps(sorted(self._checked))
        )

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _since(self) -> float | None:
        days = int(self._period.currentData() or 0)
        return time.time() - days * 86400 if days else None

    def _numbers(self) -> list[int]:
        """The catalogue numbers whose frames belong to the selected satellite."""
        return related_norads(self._conn, self._norad) if self._norad is not None else []

    def _max_id(self) -> int:
        if self._norad is None or not hasattr(self._conn, "execute"):
            return -1
        numbers = self._numbers()
        try:
            row = self._conn.execute(
                "SELECT MAX(id) FROM telemetry_log WHERE norad_cat_id IN "
                f"({','.join('?' * len(numbers))})",
                tuple(numbers),
            ).fetchone()
        except Exception:  # noqa: BLE001 - the log may not exist yet
            return -1
        return int(row[0]) if row and row[0] is not None else -1

    def _poll_new_frames(self) -> None:
        if self._max_id() != self._last_id:
            self.reload()

    def _on_period_changed(self) -> None:
        self._put_setting(_PERIOD_SETTING_KEY, str(int(self._period.currentData() or 0)))
        self.reload()

    def _on_item_changed(self, item: QTreeWidgetItem, _column: int) -> None:
        if self._building:
            return
        name = item.data(0, Qt.ItemDataRole.UserRole)
        if not name:
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            self._checked.add(str(name))
        else:
            self._checked.discard(str(name))
        self._save_checked()
        self._rebuild_charts()

    # ------------------------------------------------------------------ #
    # Building the list and the charts
    # ------------------------------------------------------------------ #

    def _rebuild_tree(self) -> None:
        self._building = True
        self._tree.clear()
        for category, members in grouped(self._series):
            parent = QTreeWidgetItem([_category_title(category)])
            parent.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self._tree.addTopLevelItem(parent)
            for member in members:
                unit = f" [{member.unit}]" if member.unit else ""
                child = QTreeWidgetItem([f"{member.name}{unit}  ({len(member.points)})"])
                child.setData(0, Qt.ItemDataRole.UserRole, member.name)
                child.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsSelectable
                )
                child.setCheckState(
                    0,
                    Qt.CheckState.Checked
                    if member.name in self._checked
                    else Qt.CheckState.Unchecked,
                )
                parent.addChild(child)
            # Counters stay folded: they are rarely what one wants to see.
            parent.setExpanded(category != CAT_COUNTER)
        self._building = False

    def _clear_column(self) -> None:
        while self._column_layout.count():
            item = self._column_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is self._empty:
                # The placeholder is reused by later rebuilds: detach it, never delete it.
                widget.hide()
                widget.setParent(None)
            elif widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _rebuild_charts(self) -> None:
        self._clear_column()
        chosen = [self._series[n] for n in sorted(self._checked) if n in self._series]
        self._summary.setText(
            _("{shown} of {total} fields graphed").format(
                shown=len(chosen), total=len(self._series)
            )
        )
        if not chosen:
            self._empty.setText(
                _("No numeric telemetry fields were logged for this satellite in this period.")
                if not self._series
                else _("Tick fields on the left to graph them.")
            )
            self._column_layout.addWidget(self._empty)
            self._empty.show()
            self._column_layout.addStretch()
            return
        start = min(item.points[0][0] for item in chosen)
        end = max(item.points[-1][0] for item in chosen)
        for item in chosen:
            self._column_layout.addWidget(self._make_chart(item, start, end))
        self._column_layout.addStretch()

    @staticmethod
    def _make_chart(item: FieldSeries, start: float, end: float) -> QChartView:
        """One chart of the field *item* with the time range *start*..*end* (epoch seconds)."""
        line = QLineSeries()
        pen = QPen(QColor(_LINE_COLOR))
        pen.setWidthF(1.5)
        line.setPen(pen)
        line.setPointsVisible(True)
        low = min(v for _t, v in item.points)
        high = max(v for _t, v in item.points)
        for when, value in item.points:
            line.append(when * 1000.0, value)

        chart = QChart()
        chart.legend().hide()
        chart.addSeries(line)
        unit = f" [{item.unit}]" if item.unit else ""
        chart.setTitle(f"{item.name}{unit}")
        chart.setMargins(QMargins(4, 0, 4, 0))

        x_axis = QDateTimeAxis()
        x_axis.setFormat("MM-dd HH:mm")
        x_axis.setTickCount(6)
        pad = max((end - start) * 0.02, 60.0)
        x_axis.setRange(
            QDateTime.fromMSecsSinceEpoch(int((start - pad) * 1000), QTimeZone.utc()),
            QDateTime.fromMSecsSinceEpoch(int((end + pad) * 1000), QTimeZone.utc()),
        )
        y_axis = QValueAxis()
        margin = (high - low) * 0.1 or abs(high) * 0.1 or 1.0
        y_axis.setRange(low - margin, high + margin)
        y_axis.setLabelFormat("%.4g")
        chart.addAxis(x_axis, Qt.AlignmentFlag.AlignBottom)
        chart.addAxis(y_axis, Qt.AlignmentFlag.AlignLeft)
        line.attachAxis(x_axis)
        line.attachAxis(y_axis)

        view = QChartView(chart)
        view.setRenderHint(QPainter.RenderHint.Antialiasing)
        view.setMinimumHeight(_CHART_HEIGHT)
        view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return view
