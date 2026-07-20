"""The default gps_cn0_spread detector is tuned to the simulator baseline:
a healthy spread (~6 dB-Hz) is quiet, a collapse toward uniform (0) alarms.
"""

from __future__ import annotations

from atri_sangam.config import MonitorConfig, SiteConfig
from atri_sangam.discrepancy.step import StepDetector
from atri_sangam.models import CH_GPS_CN0_SPREAD, Sample

_CFG = MonitorConfig(site=SiteConfig(name="t", latitude_deg=0.0, longitude_deg=0.0))


def test_cn0_spread_has_dedicated_detector():
    det = _CFG.detector_for(CH_GPS_CN0_SPREAD)
    # Not the runtime fallback (target 0): the baseline is a wide healthy spread.
    assert det.step.target > 0.0


def test_any_constellation_cn0_channel_resolves_cn0_detector():
    # Channels created at runtime per constellation must get the cn0 tuning,
    # not the generic fallback (target 0).
    for channel in ("glonass_cn0_spread", "galileo_cn0_spread", "beidou_cn0_spread"):
        det = _CFG.detector_for(channel)
        assert det.step.target > 0.0, channel
        assert det.step.target == _CFG.detector_for(CH_GPS_CN0_SPREAD).step.target


def test_healthy_spread_is_quiet():
    det = StepDetector(_CFG.detector_for(CH_GPS_CN0_SPREAD).step)
    assert det.update(Sample(CH_GPS_CN0_SPREAD, 1.0, 5.967)) is None


def test_collapse_to_uniform_alarms():
    det = StepDetector(_CFG.detector_for(CH_GPS_CN0_SPREAD).step)
    assert det.update(Sample(CH_GPS_CN0_SPREAD, 1.0, 0.0)) is not None
