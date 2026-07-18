"""Low-precision solar position — the celestial cross-check channel.

Implements the USNO "Approximate Solar Coordinates" algorithm (also in Meeus,
*Astronomical Algorithms*, ch. 25 low-accuracy form): accurate to roughly
0.01° in ecliptic longitude over the current century, which comfortably
exceeds what commodity sun sensors / cameras can observe. Standard library
only, so the celestial reference works in a fully degraded environment.

At a fixed surveyed site, comparing an *observed* solar azimuth/elevation
against this prediction yields a time check that is completely independent
of GPS and of the network.

Spec: ``openspec/specs/solar-prediction/spec.md``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone

from ..exceptions import ConfigError

_J2000_JD = 2_451_545.0
_UNIX_JD = 2_440_587.5  # Julian date of the Unix epoch


def julian_day(dt: datetime) -> float:
    """Julian day for an aware datetime (UTC-based; leap seconds ignored).

    Args:
        dt: Timezone-aware datetime.

    Returns:
        Julian day number as a float.

    Raises:
        ConfigError: If ``dt`` is naive — silently assuming a zone is exactly
            the class of bug this project exists to catch.
    """
    if dt.tzinfo is None:
        raise ConfigError("datetime must be timezone-aware (use tzinfo=timezone.utc)")
    return dt.timestamp() / 86_400.0 + _UNIX_JD


@dataclass(frozen=True, slots=True)
class SolarPosition:
    """Topocentric solar position (refraction not applied).

    Attributes:
        azimuth_deg: Degrees clockwise from true north, [0, 360).
        elevation_deg: Degrees above the horizon (negative below).
        declination_deg: Apparent solar declination.
        hour_angle_deg: Local hour angle, [-180, 180).
    """

    azimuth_deg: float
    elevation_deg: float
    declination_deg: float
    hour_angle_deg: float


def solar_position(dt: datetime, latitude_deg: float, longitude_deg: float) -> SolarPosition:
    """Compute the Sun's azimuth/elevation for a site and instant.

    Args:
        dt: Timezone-aware observation time.
        latitude_deg: Site geodetic latitude, degrees north.
        longitude_deg: Site longitude, degrees east.

    Returns:
        :class:`SolarPosition`.

    Raises:
        ConfigError: Naive datetime or out-of-range coordinates.
    """
    if not -90.0 <= latitude_deg <= 90.0:
        raise ConfigError(f"latitude out of range: {latitude_deg!r}")
    if not -180.0 <= longitude_deg <= 180.0:
        raise ConfigError(f"longitude out of range: {longitude_deg!r}")

    d = julian_day(dt) - _J2000_JD

    # Mean anomaly and mean ecliptic longitude of the Sun (degrees).
    g = math.radians((357.529 + 0.98560028 * d) % 360.0)
    q = (280.459 + 0.98564736 * d) % 360.0
    # Apparent ecliptic longitude (equation of center applied).
    lam = math.radians(
        (q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) % 360.0
    )
    # Obliquity of the ecliptic.
    eps = math.radians(23.439 - 0.00000036 * d)

    # Equatorial coordinates.
    ra = math.degrees(math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))) % 360.0
    dec = math.asin(math.sin(eps) * math.sin(lam))

    # Greenwich mean sidereal time (degrees) and local hour angle.
    gmst = (280.46061837 + 360.98564736629 * d) % 360.0
    ha = (gmst + longitude_deg - ra + 180.0) % 360.0 - 180.0
    ha_r = math.radians(ha)
    lat_r = math.radians(latitude_deg)

    sin_el = (
        math.sin(lat_r) * math.sin(dec)
        + math.cos(lat_r) * math.cos(dec) * math.cos(ha_r)
    )
    el = math.asin(max(-1.0, min(1.0, sin_el)))

    # Azimuth measured from South (westward positive), then rebased to North.
    az_south = math.atan2(
        math.sin(ha_r),
        math.cos(ha_r) * math.sin(lat_r) - math.tan(dec) * math.cos(lat_r),
    )
    az = (math.degrees(az_south) + 180.0) % 360.0

    return SolarPosition(
        azimuth_deg=az,
        elevation_deg=math.degrees(el),
        declination_deg=math.degrees(dec),
        hour_angle_deg=ha,
    )


def elevation_residual_deg(
    observed_elevation_deg: float,
    dt: datetime,
    latitude_deg: float,
    longitude_deg: float,
) -> float:
    """Observed minus predicted solar elevation, degrees.

    Feed this into the ``solar_elevation_residual`` channel when an optical
    sun sensor is attached.

    Raises:
        ConfigError: Propagated from :func:`solar_position`.
    """
    predicted = solar_position(dt, latitude_deg, longitude_deg)
    return observed_elevation_deg - predicted.elevation_deg
