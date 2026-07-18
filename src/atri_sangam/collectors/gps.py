"""Turn parsed GPS sentences into integrity residuals for a fixed site.

This module is a pure transformer — it takes an NMEA sentence plus the local
clock reading at arrival and emits :class:`~atri_sangam.models.Sample`
objects. Serial/gpsd I/O lives in a thin runner (future work) so that all the
logic here is unit-testable against the simulator and recorded logs.

Spec: ``openspec/specs/nmea-ingestion/spec.md``.
"""

from __future__ import annotations

from ..config import SiteConfig
from ..geo import haversine_m
from ..models import CH_GPS_POSITION, CH_GPS_TIME, Sample
from . import nmea


class GpsSampleFactory:
    """Convert RMC sentences into time-offset and position-error samples.

    Args:
        site: Surveyed fixed-site coordinates (the position truth reference).
    """

    def __init__(self, site: SiteConfig) -> None:
        self._site = site

    def samples_from_rmc(
        self, sentence: str, local_unix_time: float
    ) -> list[Sample]:
        """Produce residual samples from one RMC sentence.

        Args:
            sentence: Raw ``$xxRMC`` sentence.
            local_unix_time: Local system clock (Unix seconds) when the
                sentence arrived. Serves as the "our clock" side of the
                time-offset residual.

        Returns:
            ``[gps_time_offset, gps_position_error]`` samples for a valid
            fix; an empty list when the receiver reports status ``V``
            (no fix) — absence of data is handled by the staleness check,
            not by fabricating zeros.

        Raises:
            NmeaParseError: Malformed sentence.
            NmeaChecksumError: Corrupt sentence.
        """
        rmc = nmea.parse_rmc(sentence)
        if not rmc.valid:
            return []
        gps_unix = rmc.time_utc.timestamp()
        time_offset = gps_unix - local_unix_time
        pos_err = haversine_m(
            rmc.latitude_deg,
            rmc.longitude_deg,
            self._site.latitude_deg,
            self._site.longitude_deg,
        )
        return [
            Sample(CH_GPS_TIME, local_unix_time, time_offset),
            Sample(CH_GPS_POSITION, local_unix_time, pos_err),
        ]
