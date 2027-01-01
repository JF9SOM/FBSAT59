"""Show the Iridium satellites overhead on the radar views while the tab is open."""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable, Sequence

from PySide6.QtCore import QObject, QTimer, Signal

from core.iridium_sky import IridiumSky
from data.iridium_tle import load_iridium_tles
from i18n import _
from ui.radar_view import RadarView, SatTrackData

logger = logging.getLogger(__name__)

UPDATE_MS = 2000


class IridiumRadarOverlay(QObject):
    """Replace the radar contents with the visible Iridium satellites until stopped."""

    _tles_loaded = Signal(object)
    stopped = Signal()
    blanks_detail = True  # many satellites: Satellite Detail shows none

    def __init__(
        self,
        radars: Sequence[RadarView],
        station: Callable[[], tuple[float, float, float] | None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._radars = list(radars)
        self._station = station
        self._sky: IridiumSky | None = None
        self._active = False
        self.suspended = False  # the Inmarsat tab has the radars
        self._timer = QTimer(self)
        self._timer.setInterval(UPDATE_MS)
        self._timer.timeout.connect(self.refresh)
        self._tles_loaded.connect(self._on_tles)

    def start(self) -> None:
        """Load the TLEs in the background, then keep the radars updated."""
        self._active = True

        def worker() -> None:
            tles = load_iridium_tles()
            with contextlib.suppress(RuntimeError):  # the tab was closed meanwhile
                self._tles_loaded.emit(tles)

        threading.Thread(target=worker, name="iridium-tle", daemon=True).start()

    def _on_tles(self, tles: list[tuple[str, str, str]]) -> None:
        station = self._station()
        if not self._active or not tles or station is None:
            return  # leave the radars showing the selected satellite
        self._sky = IridiumSky(tles, *station)
        self.refresh()
        self._timer.start()

    def refresh(self) -> None:
        """Recompute the positions and hand them to the radars."""
        if self._sky is None or self.suspended:
            return
        tracks = [
            SatTrackData(
                name=p.name.replace("IRIDIUM ", "IR "),
                norad_cat_id=p.norad_cat_id,
                azimuth_deg=p.azimuth_deg,
                elevation_deg=p.elevation_deg,
                is_visible=True,
                track=p.track,
            )
            for p in self._sky.visible()
        ]
        text = _("Iridium satellites above the horizon: {n}").format(n=len(tracks))
        for radar in self._radars:
            radar.set_override(tracks, text)

    def stop(self) -> None:
        """Give the radars back to the normal display."""
        if not self._active:
            return
        self._active = False
        self._timer.stop()
        if not self.suspended:
            for radar in self._radars:
                radar.set_override(None)
        self.stopped.emit()
