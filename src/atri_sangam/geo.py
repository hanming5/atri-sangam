"""Small geodesy helpers for the fixed-site position channel."""

from __future__ import annotations

import math

_EARTH_RADIUS_M = 6_371_008.8  # IUGG mean Earth radius


def haversine_m(
    lat1_deg: float, lon1_deg: float, lat2_deg: float, lon2_deg: float
) -> float:
    """Great-circle distance between two points, in meters.

    Accurate to ~0.5% (spherical model), which is far tighter than any GPS
    excursion we care about at a fixed site.

    Args:
        lat1_deg: Latitude of point 1, degrees.
        lon1_deg: Longitude of point 1, degrees.
        lat2_deg: Latitude of point 2, degrees.
        lon2_deg: Longitude of point 2, degrees.

    Returns:
        Distance in meters (>= 0).
    """
    p1, p2 = math.radians(lat1_deg), math.radians(lat2_deg)
    dphi = p2 - p1
    dlmb = math.radians(lon2_deg - lon1_deg)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(a))
