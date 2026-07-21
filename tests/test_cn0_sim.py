"""Simulator emits multi-constellation GSV whose C/N0 spread separates healthy
sky from a spoof, per constellation.
"""

from __future__ import annotations

from datetime import datetime, timezone

from atri_sangam.collectors.cn0 import Cn0Collector
from atri_sangam.config import SiteConfig
from atri_sangam.simulators.nmea_sim import Clean, Cn0Uniform, Dropout, NmeaSimulator

_SITE = SiteConfig(name="t", latitude_deg=51.0, longitude_deg=-0.1, altitude_m=10.0)
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _spreads_of_first_frame(scenario) -> dict[str, float]:
    """Map channel -> spread for the first frame's GSV cycles."""
    sim = NmeaSimulator(_SITE, _START, seed=0)
    frame = next(sim.frames(duration_s=5.0, scenario=scenario, rate_hz=1.0))
    collector = Cn0Collector()
    out = {}
    for line in frame.gsv:
        for s in collector.feed(line, timestamp=frame.true_unix_time):
            out[s.channel] = s.value
    return out


def test_frame_carries_gps_and_glonass():
    spreads = _spreads_of_first_frame(Clean())
    assert set(spreads) == {"gps_cn0_spread", "glonass_cn0_spread"}


def test_clean_scenario_has_wide_spread_on_both():
    spreads = _spreads_of_first_frame(Clean())
    assert spreads["gps_cn0_spread"] > 3.0
    assert spreads["glonass_cn0_spread"] > 3.0


def test_cn0_uniform_all_collapses_both():
    spreads = _spreads_of_first_frame(Cn0Uniform(begin_at_s=0.0))
    assert spreads["gps_cn0_spread"] == 0.0
    assert spreads["glonass_cn0_spread"] == 0.0


def test_cn0_uniform_isolated_to_one_constellation():
    # Flattening only GPS must leave GLONASS's spread wide.
    spreads = _spreads_of_first_frame(Cn0Uniform(begin_at_s=0.0, talkers={"GP"}))
    assert spreads["gps_cn0_spread"] == 0.0
    assert spreads["glonass_cn0_spread"] > 3.0


def test_dropout_frame_carries_no_gsv():
    sim = NmeaSimulator(_SITE, _START, seed=0)
    frames = list(sim.frames(
        duration_s=5.0,
        scenario=Dropout(begin_at_s=2.0, duration_s=2.0), rate_hz=1.0))
    assert frames[0].gsv, "healthy frame should carry GSV sentences"
    assert frames[2].gsv == (), "dropout frame should carry no GSV"
