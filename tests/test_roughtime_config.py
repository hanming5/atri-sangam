"""Detector defaults for the Roughtime consensus channels."""

from __future__ import annotations

from atri_sangam.config import MonitorConfig, SiteConfig
from atri_sangam.models import (
    CH_ROUGHTIME_SPREAD,
    CH_ROUGHTIME_TIME,
    CH_ROUGHTIME_VERIFY_FAIL,
)

CONFIG = MonitorConfig(
    site=SiteConfig(name="site", latitude_deg=0.0, longitude_deg=0.0, altitude_m=0.0)
)


class TestVerifyFailureDetector:
    def test_a_single_failure_alarms(self):
        det = CONFIG.detector_for(CH_ROUGHTIME_VERIFY_FAIL)
        # The channel is a count against a target of zero: one forged response
        # must trip the step detector on the very next sample.
        assert det.step.target == 0.0
        assert abs(1.0 - det.step.target) > det.step.threshold

    def test_zero_failures_does_not_alarm(self):
        det = CONFIG.detector_for(CH_ROUGHTIME_VERIFY_FAIL)
        assert abs(0.0 - det.step.target) <= det.step.threshold


class TestStaleness:
    def test_limits_tolerate_the_default_poll_interval(self):
        # --roughtime-poll-s defaults to 300. A limit below that alarms on
        # every poll cycle forever, which is what the pre-fix 120s value did.
        default_poll_s = 300.0
        for channel in (CH_ROUGHTIME_TIME, CH_ROUGHTIME_SPREAD, CH_ROUGHTIME_VERIFY_FAIL):
            det = CONFIG.detector_for(channel)
            assert det.max_sample_age_s > default_poll_s, channel

    def test_spread_channel_has_an_explicit_detector(self):
        # Not the runtime fallback: the fallback's staleness limit is far too
        # tight for a 300s poll.
        from atri_sangam.config import FALLBACK_DETECTOR

        assert CONFIG.detector_for(CH_ROUGHTIME_SPREAD) is not FALLBACK_DETECTOR
