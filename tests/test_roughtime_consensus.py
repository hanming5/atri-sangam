"""Multi-server Roughtime consensus — offline, no sockets and no Ed25519."""

from __future__ import annotations

import pytest

from atri_sangam.collectors.roughtime import RoughtimeResult
from atri_sangam.collectors.roughtime_consensus import MultiRoughtimeCollector
from atri_sangam.exceptions import ConfigError, RoughtimeConsensusError
from atri_sangam.models import (
    CH_ROUGHTIME_SPREAD,
    CH_ROUGHTIME_TIME,
    CH_ROUGHTIME_VERIFY_FAIL,
)


class FakeClient:
    """Returns a canned result, or raises a canned exception."""

    def __init__(self, *, offset_s=0.0, radius_s=0.1, rtt_s=0.02, at=1000.0, raises=None):
        self._raises = raises
        self._at = at
        self._offset = offset_s
        self._radius = radius_s
        self._rtt = rtt_s

    def query(self):
        if self._raises is not None:
            raise self._raises
        t0 = self._at
        t1 = self._at + self._rtt
        local_mid = (t0 + t1) / 2.0
        return RoughtimeResult(
            midpoint_unix_s=local_mid + self._offset,
            radius_s=self._radius,
            local_send_s=t0,
            local_recv_s=t1,
        )


def _by_channel(samples):
    return {s.channel: s for s in samples}


class TestConfigValidation:
    def test_single_client_rejected(self):
        with pytest.raises(ConfigError):
            MultiRoughtimeCollector([FakeClient()])

    def test_quorum_below_two_rejected(self):
        with pytest.raises(ConfigError):
            MultiRoughtimeCollector([FakeClient(), FakeClient()], min_agreement=1)

    def test_quorum_above_client_count_rejected(self):
        with pytest.raises(ConfigError):
            MultiRoughtimeCollector([FakeClient(), FakeClient()], min_agreement=3)


class TestConsensus:
    def test_agreeing_servers_produce_consensus_and_spread(self):
        clients = [FakeClient(offset_s=0.10), FakeClient(offset_s=0.12), FakeClient(offset_s=0.11)]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()
        )

        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.11, abs=0.02)
        assert samples[CH_ROUGHTIME_TIME].timestamp == 500.0
        # Spread is the widest deviation of any server from the consensus.
        assert samples[CH_ROUGHTIME_SPREAD].value == pytest.approx(0.01, abs=0.005)
        assert samples[CH_ROUGHTIME_VERIFY_FAIL].value == 0.0

    def test_falseticker_is_outvoted(self):
        # Two honest servers near +0.10; one liar 5 seconds out. The liar's
        # interval cannot overlap the majority, so it cannot move the consensus.
        clients = [
            FakeClient(offset_s=0.10),
            FakeClient(offset_s=0.10),
            FakeClient(offset_s=5.00),
        ]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()
        )

        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.10, abs=0.02)
        # But the disagreement is loudly visible on the spread channel.
        assert samples[CH_ROUGHTIME_SPREAD].value == pytest.approx(4.90, abs=0.02)

    def test_no_overlapping_region_raises(self):
        clients = [FakeClient(offset_s=0.0), FakeClient(offset_s=50.0), FakeClient(offset_s=99.0)]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()


class TestIntervalConstruction:
    def test_interval_spans_radius_plus_half_rtt(self):
        # radius 1.0, rtt 0.4 -> half-width 1.2. Two servers 2.3 apart still
        # overlap (2 * 1.2 = 2.4); widen the gap and they must not.
        near = [FakeClient(offset_s=0.0, radius_s=1.0, rtt_s=0.4),
                FakeClient(offset_s=2.3, radius_s=1.0, rtt_s=0.4)]
        assert MultiRoughtimeCollector(near, time_func=lambda: 500.0).collect()

        far = [FakeClient(offset_s=0.0, radius_s=1.0, rtt_s=0.4),
               FakeClient(offset_s=2.5, radius_s=1.0, rtt_s=0.4)]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(far, time_func=lambda: 500.0).collect()

    def test_negative_rtt_drops_the_server(self):
        # A local clock that stepped backwards mid-exchange yields a nonsense
        # interval; drop it rather than feed a negative width to Marzullo.
        bad = FakeClient(offset_s=0.0, rtt_s=-0.5)
        clients = [bad, FakeClient(offset_s=0.0), FakeClient(offset_s=0.0)]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, min_agreement=2, time_func=lambda: 500.0).collect()
        )
        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.0, abs=0.02)

        only_bad = [bad, FakeClient(offset_s=0.0, rtt_s=-0.5)]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(only_bad, time_func=lambda: 500.0).collect()
