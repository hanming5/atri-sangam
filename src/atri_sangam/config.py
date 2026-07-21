"""Configuration objects for a fixed-site deployment.

Everything is a frozen dataclass validated at construction time: an invalid
configuration fails loudly at startup (:class:`~atri_sangam.exceptions.ConfigError`
/ :class:`~atri_sangam.exceptions.ThresholdConfigError`) rather than producing
silent nonsense at 3 a.m. during an actual GPS event.

Spec: ``openspec/specs/anomaly-detection/spec.md`` (detector parameters).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from .exceptions import ConfigError, ThresholdConfigError
from . import models


@dataclass(frozen=True, slots=True)
class SiteConfig:
    """Surveyed coordinates of the fixed installation.

    The antenna position is surveyed once and thereafter treated as truth:
    any GPS fix excursion from it is itself evidence of degradation.

    Attributes:
        name: Human-readable site identifier.
        latitude_deg: Geodetic latitude, degrees, north positive, [-90, 90].
        longitude_deg: Longitude, degrees, east positive, [-180, 180].
        altitude_m: Height above mean sea level, meters.

    Raises:
        ConfigError: If latitude or longitude is out of range.
    """

    name: str
    latitude_deg: float
    longitude_deg: float
    altitude_m: float = 0.0

    def __post_init__(self) -> None:
        if not -90.0 <= self.latitude_deg <= 90.0:
            raise ConfigError(
                f"latitude_deg must be in [-90, 90], got {self.latitude_deg!r}"
            )
        if not -180.0 <= self.longitude_deg <= 180.0:
            raise ConfigError(
                f"longitude_deg must be in [-180, 180], got {self.longitude_deg!r}"
            )


@dataclass(frozen=True, slots=True)
class CusumConfig:
    """Two-sided tabular CUSUM parameters.

    Attributes:
        k: Slack (reference) value per sample; drifts smaller than ``k`` per
            sample are ignored. Must be >= 0.
        h: Decision threshold on the cumulative statistic. Must be > 0.
        target: Expected in-control mean of the channel (usually 0).

    Raises:
        ThresholdConfigError: If ``k < 0`` or ``h <= 0``.
    """

    k: float
    h: float
    target: float = 0.0

    def __post_init__(self) -> None:
        if self.k < 0:
            raise ThresholdConfigError(f"CUSUM slack k must be >= 0, got {self.k!r}")
        if self.h <= 0:
            raise ThresholdConfigError(f"CUSUM threshold h must be > 0, got {self.h!r}")


@dataclass(frozen=True, slots=True)
class StepConfig:
    """Instantaneous step-detector parameters.

    Attributes:
        threshold: Alarm when ``abs(value - target) > threshold``. Must be > 0.
        target: Expected in-control value (usually 0).

    Raises:
        ThresholdConfigError: If ``threshold <= 0``.
    """

    threshold: float
    target: float = 0.0

    def __post_init__(self) -> None:
        if self.threshold <= 0:
            raise ThresholdConfigError(
                f"step threshold must be > 0, got {self.threshold!r}"
            )


@dataclass(frozen=True, slots=True)
class DetectorConfig:
    """Per-channel detector bundle (step + CUSUM + staleness).

    Attributes:
        step: Instantaneous-jump detector settings.
        cusum: Slow-walk detector settings.
        max_sample_age_s: Silence beyond this raises a staleness alarm.
        alarm_clear_s: How long after its newest alarm a channel keeps
            reporting ALARM. Measured on the sample clock: the channel returns
            to OK once its newest sample is more than this far past its newest
            alarm. Set above the channel's own observation cadence so it cannot
            clear between two consecutive observations of itself.
    """

    step: StepConfig
    cusum: CusumConfig
    max_sample_age_s: float = 10.0
    alarm_clear_s: float = 300.0

    def __post_init__(self) -> None:
        if self.max_sample_age_s <= 0:
            raise ThresholdConfigError(
                f"max_sample_age_s must be > 0, got {self.max_sample_age_s!r}"
            )
        if self.alarm_clear_s <= 0:
            raise ThresholdConfigError(
                f"alarm_clear_s must be > 0, got {self.alarm_clear_s!r}"
            )


def _default_detectors() -> Mapping[str, DetectorConfig]:
    """Sensible defaults per built-in channel.

    Step thresholds catch jamming / crude spoofing; CUSUM slack values are
    set well above in-control noise so slow walks are caught without false
    alarms. All are meant to be overridden per deployment.
    """
    return MappingProxyType(
        {
            models.CH_GPS_TIME: DetectorConfig(
                step=StepConfig(threshold=0.5),          # 0.5 s jump
                cusum=CusumConfig(k=0.02, h=0.5),        # catches ~ms/s walks
                alarm_clear_s=60.0,                      # ~1 Hz: 60 clean samples
            ),
            models.CH_GPS_POSITION: DetectorConfig(
                step=StepConfig(threshold=15.0),         # 15 m excursion
                cusum=CusumConfig(k=5.0, h=50.0),
                alarm_clear_s=60.0,                      # ~1 Hz
            ),
            models.CH_NTP_TIME: DetectorConfig(
                step=StepConfig(threshold=0.25),
                cusum=CusumConfig(k=0.01, h=0.3),
                alarm_clear_s=300.0,                     # 64s poll default
            ),
            models.CH_NTP_SPREAD: DetectorConfig(
                step=StepConfig(threshold=0.5),          # servers disagreeing by > 0.5s
                cusum=CusumConfig(k=0.05, h=0.5),
                max_sample_age_s=200.0,                  # ~3 missed polls at the 64s default
                alarm_clear_s=300.0,                     # 64s poll
            ),
            models.CH_HOLDOVER: DetectorConfig(
                step=StepConfig(threshold=0.1),
                cusum=CusumConfig(k=0.005, h=0.1),
                alarm_clear_s=60.0,                      # derived per GPS fix
            ),
            models.CH_SOLAR: DetectorConfig(
                step=StepConfig(threshold=2.0),          # degrees
                cusum=CusumConfig(k=0.2, h=2.0),
                alarm_clear_s=300.0,                     # predictor cadence
            ),
            models.CH_WWVB_TIME: DetectorConfig(
                step=StepConfig(threshold=1.0),          # coarse ~1 s radio time
                cusum=CusumConfig(k=0.05, h=1.0),
                max_sample_age_s=150.0,                  # one frame/minute; tolerate ~2 misses
                alarm_clear_s=600.0,                     # one frame/minute
            ),
            models.CH_ROUGHTIME_TIME: DetectorConfig(
                step=StepConfig(threshold=0.25),         # ms-class network time
                cusum=CusumConfig(k=0.01, h=0.3),
                max_sample_age_s=900.0,                  # ~3 missed polls at the 300s default
                alarm_clear_s=1800.0,                    # must span several 300s polls
            ),
            models.CH_ROUGHTIME_SPREAD: DetectorConfig(
                step=StepConfig(threshold=0.5),          # servers disagreeing by > 0.5s
                cusum=CusumConfig(k=0.05, h=0.5),
                max_sample_age_s=900.0,
                alarm_clear_s=1800.0,                    # 300s poll
            ),
            models.CH_ROUGHTIME_VERIFY_FAIL: DetectorConfig(
                # A count, not a residual: target 0 with a sub-1 threshold means
                # a single forged or unverifiable response alarms immediately.
                step=StepConfig(threshold=0.5, target=0.0),
                cusum=CusumConfig(k=0.5, h=1.0, target=0.0),
                max_sample_age_s=900.0,
                alarm_clear_s=1800.0,                    # 300s poll
            ),
        }
    )


# C/N0 spread: the tell is a *downward* collapse toward uniform power. Target is
# the healthy sky baseline (~6 dB-Hz for the simulator constellation); a collapse
# to ~0 trips both step and the CUSUM S- arm. Applied to every `*_cn0_spread`
# channel (one per constellation) via `detector_for`, so new constellations need
# no config entry. Tune target/threshold to your own receiver's in-view
# geometry. An unusually *high* spread also trips the symmetric step detector —
# rare, and arguably worth flagging.
CN0_SPREAD_SUFFIX = "_cn0_spread"
CN0_DETECTOR = DetectorConfig(
    step=StepConfig(threshold=3.0, target=6.0),
    cusum=CusumConfig(k=0.5, h=4.0, target=6.0),
    max_sample_age_s=10.0,
    alarm_clear_s=60.0,                                  # per GSV cycle, ~1 Hz
)


# Fallback for channels registered at runtime without explicit config.
FALLBACK_DETECTOR = DetectorConfig(
    step=StepConfig(threshold=1.0),
    cusum=CusumConfig(k=0.05, h=1.0),
    alarm_clear_s=300.0,                                 # unknown cadence; middle ground
)


@dataclass(frozen=True)
class MonitorConfig:
    """Top-level engine configuration.

    Attributes:
        site: Surveyed fixed-site coordinates.
        detectors: Mapping of channel name -> :class:`DetectorConfig`.
            Channels absent from the mapping fall back to
            :data:`FALLBACK_DETECTOR`.
    """

    site: SiteConfig
    detectors: Mapping[str, DetectorConfig] = field(default_factory=_default_detectors)

    def detector_for(self, channel: str) -> DetectorConfig:
        """Return the detector bundle for ``channel``.

        Resolution order: an explicit ``detectors`` entry (deployment override),
        then the shared C/N0 detector for any ``*_cn0_spread`` constellation
        channel, then :data:`FALLBACK_DETECTOR`.
        """
        explicit = self.detectors.get(channel)
        if explicit is not None:
            return explicit
        if channel.endswith(CN0_SPREAD_SUFFIX):
            return CN0_DETECTOR
        return FALLBACK_DETECTOR
