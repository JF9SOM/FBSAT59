"""Which Iridium satellites are above the horizon, and their current passes."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from skyfield.api import EarthSatellite, load, wgs84

_STEP_S = 20
# A pass of a 780 km orbit is far shorter than this in either direction.
_MAX_STEPS = 60


@dataclass(frozen=True)
class SkyPosition:
    """One satellite above the horizon."""

    name: str
    norad_cat_id: int
    azimuth_deg: float
    elevation_deg: float
    track: list[tuple[float, float]]  # this pass, (az, el) from rise to set


class IridiumSky:
    """Compute the visible part of a constellation for one ground station."""

    def __init__(
        self,
        tles: Sequence[tuple[str, str, str]],
        latitude_deg: float,
        longitude_deg: float,
        elevation_m: float = 0.0,
    ) -> None:
        self._ts = load.timescale()
        self._station = wgs84.latlon(latitude_deg, longitude_deg, elevation_m)
        self._sats = [EarthSatellite(l1, l2, name, self._ts) for name, l1, l2 in tles]
        # satnum -> (track, time the pass ends)
        self._passes: dict[int, tuple[list[tuple[float, float]], datetime]] = {}

    def __len__(self) -> int:
        return len(self._sats)

    def _look(self, sat: EarthSatellite, when: datetime) -> tuple[float, float]:
        alt, az, _distance = (sat - self._station).at(self._ts.from_datetime(when)).altaz()
        return float(az.degrees), float(alt.degrees)

    def _pass_track(
        self, sat: EarthSatellite, now: datetime
    ) -> tuple[list[tuple[float, float]], datetime]:
        def walk(step: int) -> tuple[list[tuple[float, float]], datetime]:
            points: list[tuple[float, float]] = []
            when = now
            for _i in range(_MAX_STEPS):
                when += timedelta(seconds=step)
                az, el = self._look(sat, when)
                points.append((az, max(0.0, el)))
                if el < 0:
                    break
            return points, when

        before, _rise = walk(-_STEP_S)
        after, set_time = walk(_STEP_S)
        return [*reversed(before), self._look(sat, now), *after], set_time

    def visible(self, now: datetime | None = None) -> list[SkyPosition]:
        """Return the satellites above the horizon, highest first."""
        now = now or datetime.now(UTC)
        result: list[SkyPosition] = []
        for sat in self._sats:
            az, el = self._look(sat, now)
            number = int(sat.model.satnum)
            if el <= 0:
                self._passes.pop(number, None)
                continue
            cached = self._passes.get(number)
            if cached is None or now >= cached[1]:
                cached = self._passes[number] = self._pass_track(sat, now)
            result.append(SkyPosition(str(sat.name), number, az, el, cached[0]))
        return sorted(result, key=lambda p: -p.elevation_deg)
