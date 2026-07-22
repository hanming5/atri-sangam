"""Detector defaults for the NTP consensus channels."""

from __future__ import annotations

from atri_sangam.config import MonitorConfig, SiteConfig, FALLBACK_DETECTOR
from atri_sangam.discrepancy.engine import DiscrepancyEngine
from atri_sangam.models import CH_NTP_SPREAD, Sample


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


class TestSensitivity:
    def test_ntp_spread_detector_is_twice_as_sensitive_as_the_fallback(self):
        # Pins the alarm-sensitivity change introduced alongside the
        # staleness fix: giving ntp_consensus_spread an explicit detector
        # entry also tightened its step threshold and CUSUM h from the
        # fallback's 1.0 to 0.5 (matching roughtime_consensus_spread). That
        # change is intentional (see CHANGELOG.md), but it is a real
        # behavior change for every existing multi-NTP deployment, so pin
        # it here to catch any future silent drift.
        det = CONFIG.detector_for(CH_NTP_SPREAD)
        assert det.step.threshold == 0.5
        assert det.cusum.h == 0.5


class TestResidualDetectionBand:
    """How much of the unbounded-delay skew this channel actually catches.

    A skew produced by that attack shows up on ntp_consensus_spread, so it is
    caught — but only above the channel's sensitivity. These pin where the
    silence ends, so the spec's claim is measured rather than asserted. See
    the "Unbounded round-trip delay leaves a false-consensus attack open"
    "Agreement requires corroboration" requirement in
    openspec/specs/ntp-consensus/spec.md.
    """

    POLL_S = 64.0

    def _first_alarm_poll(self, spread: float, polls: int = 200) -> int | None:
        """Poll number that first alarms on a sustained spread, or None."""
        engine = DiscrepancyEngine(CONFIG)
        for i in range(polls):
            if engine.ingest(Sample(CH_NTP_SPREAD, (i + 1) * self.POLL_S, spread)):
                return i + 1
        return None

    def test_a_skew_within_the_cusum_slack_is_permanently_silent(self):
        # k=0.05 is the CUSUM's per-sample slack, so a sustained skew at or
        # below it accumulates nothing and never alarms. This is the residual
        # attack's silent band, and it is exactly k wide -- not open-ended.
        assert CONFIG.detector_for(CH_NTP_SPREAD).cusum.k == 0.05
        assert self._first_alarm_poll(0.05) is None

    def test_a_skew_above_the_slack_is_caught_by_cusum(self):
        # Just past the slack the attack is detected, though slowly; a larger
        # skew is caught proportionally faster. Pinning both directions keeps
        # the silent-band test above honest -- if this one ever returns None,
        # the channel has gone blind rather than the attack having narrowed.
        assert self._first_alarm_poll(0.06) is not None
        assert self._first_alarm_poll(0.19) == 4  # ~4 min at the 64s poll
