"""Core value objects shared by collectors, detectors, storage, and UI.

All models are frozen dataclasses: they are safe to share across threads and
to use as dictionary keys, and equality is by value.

Spec: ``openspec/specs/anomaly-detection/spec.md`` (Alarm provenance),
``openspec/specs/persistence/spec.md`` (Sample shape).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


# Canonical channel names. Channels are plain strings so downstream users can
# add their own (e.g. "wwvb_time_offset") without touching this package;
# these constants just prevent typos for the built-in ones.
CH_GPS_TIME = "gps_time_offset"        # seconds: GPS-reported UTC minus local clock
CH_GPS_POSITION = "gps_position_error" # meters: fix distance from surveyed site
CH_NTP_TIME = "ntp_time_offset"        # seconds: NTP server minus local clock
CH_HOLDOVER = "holdover_residual"      # seconds: observed offset minus drift model
CH_SOLAR = "solar_elevation_residual"  # degrees: observed minus predicted elevation
CH_WWVB_TIME = "wwvb_time_offset"       # seconds: WWVB radio UTC minus local clock
CH_ROUGHTIME_TIME = "roughtime_time_offset"  # seconds: Roughtime midpoint minus local clock
CH_NTP_SPREAD = "ntp_consensus_spread"  # seconds: max deviation of any server from NTP consensus
CH_ROUGHTIME_SPREAD = "roughtime_consensus_spread"  # seconds: max deviation of any server from Roughtime consensus
CH_ROUGHTIME_VERIFY_FAIL = "roughtime_verify_failures"  # count: servers failing crypto verification this round
CH_GPS_CN0_SPREAD = "gps_cn0_spread"   # dB-Hz: std-dev of per-SV C/N0; collapse toward 0 = spoof tell


class ChannelStatus(str, Enum):
    """Health state of a single measurement channel."""

    OK = "ok"
    ALARM = "alarm"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class Sample:
    """One scalar measurement on one channel.

    Attributes:
        channel: Channel name, e.g. ``"gps_time_offset"``.
        timestamp: Unix time (seconds, UTC) the measurement refers to.
        value: The measured residual in the channel's native unit.
    """

    channel: str
    timestamp: float
    value: float


@dataclass(frozen=True, slots=True)
class Alarm:
    """An anomaly declaration with full provenance.

    Every alarm records *which* channel disagreed, *by how much*, *against
    what threshold*, and *which detector* decided — so the dashboard can show
    an explainable event rather than an opaque red light.

    Attributes:
        channel: Channel that triggered.
        timestamp: Unix time of the triggering sample (or of the staleness
            check for ``detector == "staleness"``).
        detector: One of ``"step"``, ``"cusum"``, ``"staleness"``.
        value: Observed value (for CUSUM, the decision statistic).
        threshold: Configured limit that was exceeded.
        message: Human-readable one-line description.
    """

    channel: str
    timestamp: float
    detector: str
    value: float
    threshold: float
    message: str
