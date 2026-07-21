"""Detector defaults for the NTP consensus channels."""

from __future__ import annotations

from atri_sangam.config import MonitorConfig, SiteConfig, FALLBACK_DETECTOR
from atri_sangam.models import CH_NTP_SPREAD, CH_NTP_TIME


CONFIG = MonitorConfig(
    site=SiteConfig(name="site", latitude_deg=0.0, longitude_deg=0.0, altitude_m=0.0)
)


class TestStaleness:
    def test_ntp_spread_limit_tolerates_the_default_poll_interval(self):
        # --ntp-poll-s defaults to 64.0. A limit below that alarms on
        # every poll cycle forever, which is what the pre-fix 10s value did.
        default_poll_s = 64.0
        det = CONFIG.detector_for(CH_NTP_SPREAD)
        assert det.max_sample_age_s > default_poll_s

    def test_ntp_spread_channel_has_an_explicit_detector(self):
        # Not the runtime fallback: the fallback's staleness limit is far too
        # tight for a 64s poll.
        assert CONFIG.detector_for(CH_NTP_SPREAD) is not FALLBACK_DETECTOR
