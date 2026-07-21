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


from atri_sangam.discrepancy.engine import DiscrepancyEngine
from atri_sangam.models import Sample

CH = models.CH_GPS_TIME  # step threshold 0.5, alarm_clear_s 60


def _engine():
    return DiscrepancyEngine(MonitorConfig(site=SITE))


def _status(engine, channel=CH):
    return engine.status()[channel]["status"]


def test_channel_alarms_then_clears_after_the_window():
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 0.0))     # clean
    engine.ingest(Sample(CH, 1001.0, 5.0))     # 5s offset -> step alarm
    assert _status(engine) == "alarm"

    engine.ingest(Sample(CH, 1062.0, 0.0))     # 61s later, clean: past the 60s window
    assert _status(engine) == "ok"


def test_channel_stays_alarmed_inside_the_window():
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 5.0))     # alarm at t=1000
    engine.ingest(Sample(CH, 1030.0, 0.0))     # 30s later, clean: still inside 60s
    assert _status(engine) == "alarm"


def test_clearing_preserves_the_alarm_count():
    """alarm_count is context, not status — it must survive the clear."""
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 5.0))
    before = engine.status()[CH]["alarms"]
    engine.ingest(Sample(CH, 1062.0, 0.0))
    assert _status(engine) == "ok"
    assert engine.status()[CH]["alarms"] == before
    assert before > 0


def test_stale_takes_precedence_over_a_recent_alarm():
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 5.0))     # alarm
    engine.check_staleness(1000.0 + 10_000)    # far past max_sample_age_s
    assert _status(engine) == "stale"


def test_a_cleared_channel_that_goes_silent_becomes_stale():
    """Clearing must not make a channel immune to the staleness check."""
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 5.0))     # alarm
    engine.ingest(Sample(CH, 1062.0, 0.0))     # clears
    assert _status(engine) == "ok"
    engine.check_staleness(1062.0 + 10_000)    # then goes silent
    assert _status(engine) == "stale"


def test_a_second_alarm_restarts_the_window():
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 5.0))     # alarm
    engine.ingest(Sample(CH, 1050.0, 5.0))     # alarm again at t=1050
    engine.ingest(Sample(CH, 1080.0, 0.0))     # 30s after the SECOND alarm
    assert _status(engine) == "alarm"
    engine.ingest(Sample(CH, 1111.0, 0.0))     # 61s after the second alarm
    assert _status(engine) == "ok"


def test_recovery_after_staleness_returns_to_ok():
    """The original defect, end to end: outage, then recovery, then green."""
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 0.0))
    engine.check_staleness(1000.0 + 100)       # goes stale
    assert _status(engine) == "stale"
    engine.ingest(Sample(CH, 1200.0, 0.0))     # data resumes, clean
    assert _status(engine) == "ok"
