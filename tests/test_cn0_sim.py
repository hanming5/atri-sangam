"""Simulator emits GSV whose C/N0 spread separates healthy sky from a spoof."""

from __future__ import annotations

from datetime import datetime, timezone

from atri_sangam.collectors.cn0 import Cn0Collector
from atri_sangam.config import SiteConfig
from atri_sangam.simulators.nmea_sim import Clean, Cn0Uniform, Dropout, NmeaSimulator

_SITE = SiteConfig(name="t", latitude_deg=51.0, longitude_deg=-0.1, altitude_m=10.0)
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _spread_of_first_frame(scenario) -> float:
    sim = NmeaSimulator(_SITE, _START, seed=0)
    frame = next(sim.frames(duration_s=5.0, scenario=scenario, rate_hz=1.0))
    collector = Cn0Collector()
    samples = []
    for line in frame.gsv:
        samples += collector.feed(line, timestamp=frame.true_unix_time)
    assert len(samples) == 1, "one full GSV cycle should close per frame"
    return samples[0].value


def test_clean_scenario_has_wide_cn0_spread():
    assert _spread_of_first_frame(Clean()) > 3.0


def test_cn0_uniform_scenario_collapses_spread():
    assert _spread_of_first_frame(Cn0Uniform(begin_at_s=0.0)) == 0.0


def test_normal_frame_carries_gsv_dropout_does_not():
    sim = NmeaSimulator(_SITE, _START, seed=0)
    frames = list(sim.frames(duration_s=5.0, scenario=Dropout(begin_at_s=2.0, duration_s=2.0), rate_hz=1.0))
    assert frames[0].gsv, "healthy frame should carry GSV sentences"
    assert frames[2].gsv == (), "dropout frame should carry no GSV"
