"""Show the Inmarsat satellite in use on the radars and in Satellite Detail."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QObject, QTimer, Signal

from core.geostationary import GEO_ALTITUDE_KM, best_satellite
from i18n import _
from ui.radar_view import RadarView, SatTrackData

UPDATE_MS = 5000


class InmarsatRadarOverlay(QObject):
    """Replace the radar contents with the best Inmarsat satellite until stopped.

    ``detail`` holds the Satellite Detail values; ``changed`` is emitted when it
    may have changed.  While suspended (the Iridium tab has the radars) nothing
    is drawn.
    """

    changed = Signal()
    stopped = Signal()
    tab_bound = True  # only on its own tab and the Radar tab

    def __init__(
        self,
        radars: Sequence[RadarView],
        station: Callable[[], tuple[float, float, float] | None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._radars = list(radars)
        self._station = station
        self._active = False
        self.suspended = False
        self.detail: tuple[str, int, float, float, float, float] | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(UPDATE_MS)
        self._timer.timeout.connect(self.refresh)

    def start(self) -> None:
        """Draw now and follow later station changes."""
        self._active = True
        self.refresh()
        self._timer.start()

    def refresh(self) -> None:
        """Recompute the direction and hand it to the radars."""
        if not self._active:
            return
        satellite, look = best_satellite(self._station())
        if look is None:
            return  # station unknown: leave the radars alone
        self.detail = (
            satellite.name,
            satellite.norad_cat_id,
            look.azimuth_deg,
            look.elevation_deg,
            GEO_ALTITUDE_KM,
            look.range_km,
        )
        if not self.suspended:
            visible = look.elevation_deg > 0
            track = SatTrackData(
                name=satellite.name,
                norad_cat_id=satellite.norad_cat_id,
                azimuth_deg=look.azimuth_deg,
                elevation_deg=look.elevation_deg,
                is_visible=visible,
                track=[],
            )
            text = _("{name}   AZ {az:.0f}°  EL {el:.0f}°").format(
                name=satellite.name, az=look.azimuth_deg, el=look.elevation_deg
            )
            for radar in self._radars:
                radar.set_override([track] if visible else [], text)
        self.changed.emit()

    def stop(self) -> None:
        """Give the radars back."""
        if not self._active:
            return
        self._active = False
        self._timer.stop()
        self.detail = None
        if not self.suspended:
            for radar in self._radars:
                radar.set_override(None)
        self.stopped.emit()
