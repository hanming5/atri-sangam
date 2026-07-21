"""Alarm state clears after a quiet window instead of latching forever."""

from __future__ import annotations

import pytest

from atri_sangam import models
from atri_sangam.config import (
    CN0_DETECTOR,
    FALLBACK_DETECTOR,
    CusumConfig,
    DetectorConfig,
    MonitorConfig,
    SiteConfig,
    StepConfig,
)
from atri_sangam.exceptions import ThresholdConfigError

SITE = SiteConfig(name="t", latitude_deg=51.5, longitude_deg=0.0)


def test_detector_config_rejects_non_positive_alarm_clear():
    with pytest.raises(ThresholdConfigError):
        DetectorConfig(
            step=StepConfig(threshold=1.0),
            cusum=CusumConfig(k=0.1, h=1.0),
            alarm_clear_s=0.0,
        )


def test_alarm_clear_defaults_to_300():
    d = DetectorConfig(step=StepConfig(threshold=1.0), cusum=CusumConfig(k=0.1, h=1.0))
    assert d.alarm_clear_s == 300.0


def test_every_shipped_channel_has_a_positive_alarm_clear():
    for channel, detector in MonitorConfig(site=SITE).detectors.items():
        assert detector.alarm_clear_s > 0, channel
    assert CN0_DETECTOR.alarm_clear_s > 0
    assert FALLBACK_DETECTOR.alarm_clear_s > 0


def test_clear_windows_span_the_channel_cadence():
    """A channel must not be able to clear between two of its own observations,
    so the window is set above that channel's staleness limit."""
    detectors = MonitorConfig(site=SITE).detectors
    for channel in (
        models.CH_ROUGHTIME_TIME,
        models.CH_ROUGHTIME_SPREAD,
        models.CH_ROUGHTIME_VERIFY_FAIL,
        models.CH_WWVB_TIME,
        models.CH_NTP_SPREAD,
    ):
        d = detectors[channel]
        assert d.alarm_clear_s > d.max_sample_age_s, channel
