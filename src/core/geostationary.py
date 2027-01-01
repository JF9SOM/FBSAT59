"""Look angles to the Inmarsat geostationary satellites.

The satellites are taken at their nominal longitude on the equator.  The older
ones drift north and south of it by a few degrees (I-3 F5 about 10), so their
elevation is approximate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

GEO_ALTITUDE_KM = 35786.0
_EARTH_RADIUS_KM = 6378.137
_FLATTENING = 1.0 / 298.257223563


@dataclass(frozen=True)
class GeoSatellite:
    """One Inmarsat satellite the decoder has a channel table for."""

    designator: str  # inmarsat-sniffer --satellite value
    name: str
    longitude_deg: float  # east positive
    norad_cat_id: int

    @property
    def label(self) -> str:
        """Name with the orbital position, e.g. "Inmarsat I-6 F1 (83.5°E)"."""
        side = "E" if self.longitude_deg >= 0 else "W"
        return f"{self.name} ({abs(self.longitude_deg):g}°{side})"


INMARSAT_SATELLITES = (
    GeoSatellite("F1", "Inmarsat I-6 F1", 83.5, 50319),
    GeoSatellite("AF1", "Alphasat", 25.0, 39215),
    GeoSatellite("3F5", "Inmarsat I-3 F5", -54.0, 25153),
    GeoSatellite("4F3", "Inmarsat I-4 F3", -98.0, 33278),
)


@dataclass(frozen=True)
class LookAngles:
    """Direction and distance from a station."""

    azimuth_deg: float  # true north = 0, east = 90
    elevation_deg: float
    range_km: float


def look_angles(
    latitude_deg: float, longitude_deg: float, elevation_m: float, satellite_longitude_deg: float
) -> LookAngles:
    """Return the look angles from a WGS84 station to a geostationary longitude."""
    lat, lon = math.radians(latitude_deg), math.radians(longitude_deg)
    e2 = _FLATTENING * (2.0 - _FLATTENING)
    n = _EARTH_RADIUS_KM / math.sqrt(1.0 - e2 * math.sin(lat) ** 2)
    height = elevation_m / 1000.0
    station = (
        (n + height) * math.cos(lat) * math.cos(lon),
        (n + height) * math.cos(lat) * math.sin(lon),
        (n * (1.0 - e2) + height) * math.sin(lat),
    )
    radius = _EARTH_RADIUS_KM + GEO_ALTITUDE_KM
    sat_lon = math.radians(satellite_longitude_deg)
    dx = radius * math.cos(sat_lon) - station[0]
    dy = radius * math.sin(sat_lon) - station[1]
    dz = -station[2]
    east = -math.sin(lon) * dx + math.cos(lon) * dy
    north = -math.sin(lat) * math.cos(lon) * dx - math.sin(lat) * math.sin(lon) * dy
    north += math.cos(lat) * dz
    up = math.cos(lat) * math.cos(lon) * dx + math.cos(lat) * math.sin(lon) * dy
    up += math.sin(lat) * dz
    distance = math.sqrt(dx * dx + dy * dy + dz * dz)
    return LookAngles(
        azimuth_deg=math.degrees(math.atan2(east, north)) % 360.0,
        elevation_deg=math.degrees(math.asin(up / distance)),
        range_km=distance,
    )


def best_satellite(
    station: tuple[float, float, float] | None,
) -> tuple[GeoSatellite, LookAngles | None]:
    """The satellite highest above the station; I-6 F1 when the station is unknown."""
    if station is None:
        return INMARSAT_SATELLITES[0], None
    return max(
        ((s, look_angles(*station, s.longitude_deg)) for s in INMARSAT_SATELLITES),
        key=lambda pair: pair[1].elevation_deg,
    )
