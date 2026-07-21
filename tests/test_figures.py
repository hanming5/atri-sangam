"""Pure figure computation — no Plotly, no browser."""

from __future__ import annotations

import pytest

from atri_sangam.dashboard.figures import EnvelopeSeries, consensus_envelope
from atri_sangam.models import Sample


def _s(channel, ts, value):
    return Sample(channel, ts, value)


def test_empty_input_gives_an_empty_envelope():
    env = consensus_envelope({})
    assert env == EnvelopeSeries([], [], [], [])


def test_agreeing_references_give_a_hairline_band():
    env = consensus_envelope({
        "ntp_time_offset": [_s("ntp_time_offset", 10.0, 0.01)],
        "wwvb_time_offset": [_s("wwvb_time_offset", 10.0, 0.01)],
    })
    assert env.timestamps == [10.0]
    assert env.high[0] - env.low[0] == pytest.approx(0.0)


def test_one_diverging_reference_fans_the_band_open():
    env = consensus_envelope({
        "ntp_time_offset": [_s("ntp_time_offset", 10.0, 0.01),
                            _s("ntp_time_offset", 20.0, 0.01)],
        "wwvb_time_offset": [_s("wwvb_time_offset", 10.0, 0.01),
                             _s("wwvb_time_offset", 20.0, 5.00)],
    })
    assert env.high[0] - env.low[0] == pytest.approx(0.0)      # agreed at t=10
    assert env.high[1] - env.low[1] == pytest.approx(4.99)     # fanned at t=20


def test_a_sparse_reference_holds_its_last_value():
    """Step interpolation: a reference measured rarely still contributes."""
    env = consensus_envelope({
        "ntp_time_offset": [_s("ntp_time_offset", 10.0, 0.0),
                            _s("ntp_time_offset", 11.0, 0.0),
                            _s("ntp_time_offset", 12.0, 0.0)],
        "roughtime_time_offset": [_s("roughtime_time_offset", 10.0, 1.0)],
    })
    # Roughtime has one sample but must bound the band at every later instant.
    assert env.timestamps == [10.0, 11.0, 12.0]
    assert env.high == pytest.approx([1.0, 1.0, 1.0])


def test_a_reference_contributes_nothing_before_its_first_sample():
    env = consensus_envelope({
        "ntp_time_offset": [_s("ntp_time_offset", 10.0, 0.0),
                            _s("ntp_time_offset", 20.0, 0.0)],
        "wwvb_time_offset": [_s("wwvb_time_offset", 20.0, 9.0)],
    })
    assert env.high[0] == pytest.approx(0.0)   # t=10: WWVB not yet online
    assert env.high[1] == pytest.approx(9.0)   # t=20: it is


def test_median_is_the_middle_reference():
    env = consensus_envelope({
        "a": [_s("a", 1.0, 0.0)],
        "b": [_s("b", 1.0, 1.0)],
        "c": [_s("c", 1.0, 10.0)],
    })
    assert env.median == pytest.approx([1.0])
