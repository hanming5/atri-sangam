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


from atri_sangam.dashboard.figures import (
    Gap, alarm_marks, last_agreement, staleness_gap,
)
from atri_sangam.models import Alarm, ChannelStatus, ChannelStatusRecord


def _status(status, last_ts):
    return ChannelStatusRecord(
        channel="gps_time_offset", status=status, last_value=0.0,
        last_timestamp=last_ts, sample_count=1, alarm_count=0,
        updated_timestamp=last_ts,
    )


class TestStalenessGap:
    def test_a_stale_channel_gaps_from_its_last_sample_to_now(self):
        gap = staleness_gap(_status(ChannelStatus.STALE, 100.0), now=160.0)
        assert gap == Gap(start=100.0, end=160.0)

    def test_a_healthy_channel_has_no_gap(self):
        assert staleness_gap(_status(ChannelStatus.OK, 100.0), now=160.0) is None
        assert staleness_gap(_status(ChannelStatus.ALARM, 100.0), now=160.0) is None

    def test_a_stale_channel_with_no_samples_has_no_gap(self):
        rec = ChannelStatusRecord(
            channel="c", status=ChannelStatus.STALE, last_value=None,
            last_timestamp=None, sample_count=0, alarm_count=0,
            updated_timestamp=1.0,
        )
        assert staleness_gap(rec, now=10.0) is None


class TestAlarmMarks:
    def test_marks_are_grouped_by_detector(self):
        alarms = [
            Alarm("c", 1.0, "step", 5.0, 0.5, "jump"),
            Alarm("c", 2.0, "cusum", 6.0, 0.5, "walk"),
            Alarm("c", 3.0, "step", 7.0, 0.5, "jump"),
        ]
        marks = alarm_marks(alarms)
        assert set(marks) == {"step", "cusum"}
        assert marks["step"] == [(1.0, 5.0), (3.0, 7.0)]
        assert marks["cusum"] == [(2.0, 6.0)]

    def test_no_alarms_gives_no_marks(self):
        assert alarm_marks([]) == {}


class TestLastAgreement:
    def _env(self):
        return EnvelopeSeries(
            timestamps=[1.0, 2.0, 3.0],
            low=[-0.1, -0.1, -0.1],
            high=[0.1, 0.1, 0.1],
            median=[0.0, 0.0, 0.0],
        )

    def test_the_latest_instant_gps_sat_inside_the_band(self):
        gps = [_s("gps_time_offset", 1.0, 0.0),    # inside
               _s("gps_time_offset", 2.0, 0.05),   # inside
               _s("gps_time_offset", 3.0, 9.0)]    # outside — departed
        assert last_agreement(gps, self._env()) == pytest.approx(2.0)

    def test_none_when_gps_never_agreed(self):
        gps = [_s("gps_time_offset", 1.0, 9.0)]
        assert last_agreement(gps, self._env()) is None

    def test_none_without_an_envelope(self):
        assert last_agreement([_s("gps_time_offset", 1.0, 0.0)],
                              EnvelopeSeries([], [], [], [])) is None


class TestWorstStatus:
    def _rec(self, channel, status):
        return ChannelStatusRecord(
            channel=channel, status=status, last_value=0.0, last_timestamp=1.0,
            sample_count=1, alarm_count=0, updated_timestamp=1.0,
        )

    def test_stale_outranks_alarm_outranks_ok(self):
        from atri_sangam.dashboard.figures import worst_status

        assert worst_status([self._rec("a", ChannelStatus.OK)]) == "ok"
        assert worst_status([self._rec("a", ChannelStatus.OK),
                             self._rec("b", ChannelStatus.ALARM)]) == "alarm"
        assert worst_status([self._rec("a", ChannelStatus.ALARM),
                             self._rec("b", ChannelStatus.STALE)]) == "stale"

    def test_no_channels_reads_as_unknown(self):
        from atri_sangam.dashboard.figures import worst_status

        assert worst_status([]) == "unknown"


class TestLastAgreementTolerance:
    """A single reference makes a zero-width band, so tolerance is load-bearing."""

    def _hairline(self):
        # One reference: low == high at every instant.
        return EnvelopeSeries(timestamps=[1.0, 2.0], low=[0.0, 0.0],
                              high=[0.0, 0.0], median=[0.0, 0.0])

    def test_a_hairline_band_never_agrees_without_tolerance(self):
        gps = [_s("gps_time_offset", 1.0, 0.001)]
        assert last_agreement(gps, self._hairline()) is None

    def test_tolerance_admits_a_near_miss(self):
        gps = [_s("gps_time_offset", 1.0, 0.001)]
        assert last_agreement(gps, self._hairline(), tolerance=0.5) == pytest.approx(1.0)

    def test_tolerance_still_excludes_a_real_departure(self):
        gps = [_s("gps_time_offset", 1.0, 0.001),   # within tolerance
               _s("gps_time_offset", 2.0, 9.0)]     # far outside
        assert last_agreement(gps, self._hairline(), tolerance=0.5) == pytest.approx(1.0)
