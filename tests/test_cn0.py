"""Cn0Collector: assemble a GSV cycle and emit the per-SV C/N0 spread channel.

Real sky -> wide C/N0 spread (elevation-dependent); a spoofer transmits every
channel at ~equal power -> spread collapses toward zero.
"""

from __future__ import annotations

import statistics

from atri_sangam.collectors.cn0 import Cn0Collector
from atri_sangam.collectors.nmea import compute_checksum
from atri_sangam.models import CH_GPS_CN0_SPREAD


def _gsv(payload: str) -> str:
    return f"${payload}*{compute_checksum(payload)}"


def test_single_message_cycle_emits_spread():
    snrs = [42.0, 38.0, 47.0, 33.0]
    line = _gsv("GPGSV,1,1,04,14,45,090,42,16,30,180,38,18,60,270,47,22,10,300,33")
    samples = Cn0Collector().feed(line, timestamp=100.0)
    assert len(samples) == 1
    s = samples[0]
    assert s.channel == CH_GPS_CN0_SPREAD
    assert s.timestamp == 100.0
    assert s.value == statistics.pstdev(snrs)


def test_uniform_power_collapses_spread_to_zero():
    line = _gsv("GPGSV,1,1,04,14,45,090,46,16,30,180,46,18,60,270,46,22,10,300,46")
    samples = Cn0Collector().feed(line, timestamp=1.0)
    assert samples[0].value == 0.0


def test_multi_message_cycle_emits_once_at_end():
    c = Cn0Collector(min_sats=4)
    m1 = _gsv("GPGSV,2,1,06,14,45,090,42,16,30,180,38,18,60,270,47,22,10,300,33")
    m2 = _gsv("GPGSV,2,2,06,05,05,020,20,09,80,120,50")
    assert c.feed(m1, timestamp=1.0) == []       # cycle incomplete
    out = c.feed(m2, timestamp=2.0)
    assert len(out) == 1
    assert out[0].timestamp == 2.0


def test_too_few_tracked_sats_emits_nothing():
    # Only two SVs with a valid SNR; below the default min_sats of 4.
    line = _gsv("GPGSV,1,1,04,14,45,090,42,16,30,180,,18,60,270,,22,10,300,")
    assert Cn0Collector().feed(line, timestamp=1.0) == []


def test_out_of_order_message_discards_partial_cycle():
    c = Cn0Collector(min_sats=4)
    m1 = _gsv("GPGSV,3,1,10,14,45,090,42,16,30,180,38,18,60,270,47,22,10,300,33")
    gap = _gsv("GPGSV,3,3,10,05,05,020,20,09,80,120,50")  # msg 2 missing
    assert c.feed(m1, timestamp=1.0) == []
    assert c.feed(gap, timestamp=2.0) == []  # partial cycle discarded, no sample
    # Resync on a fresh cycle.
    fresh = _gsv("GPGSV,1,1,04,14,45,090,42,16,30,180,38,18,60,270,47,22,10,300,33")
    assert len(c.feed(fresh, timestamp=3.0)) == 1
