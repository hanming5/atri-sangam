"""Multi-NTP consensus tests — pure Marzullo logic + offline collector."""

from __future__ import annotations

import pytest

from atri_sangam.collectors.ntp import NtpResult
from atri_sangam.collectors.ntp_consensus import Interval, MultiNtpCollector, marzullo
from atri_sangam.exceptions import ConfigError, CollectorTimeout, NtpConsensusError, NtpQueryError
from atri_sangam.models import CH_NTP_SPREAD, CH_NTP_TIME


class TestMarzullo:
    def test_unanimous_returns_intersection(self):
        agreed = marzullo([Interval(-1, 1), Interval(0, 2)], quorum=2)
        assert agreed == Interval(0, 1)
        assert agreed.midpoint == pytest.approx(0.5)

    def test_rejects_falseticker(self):
        # Two honest servers agree near 0; one liar sits far away.
        ivs = [Interval(-1, 1), Interval(0, 2), Interval(50, 52)]
        assert marzullo(ivs, quorum=2) == Interval(0, 1)

    def test_no_quorum_returns_none(self):
        ivs = [Interval(-1, 1), Interval(50, 52), Interval(200, 202)]
        assert marzullo(ivs, quorum=2) is None

    def test_tie_prefers_tightest(self):
        # All three overlap on [0, 2]; that is the tightest max-overlap region.
        ivs = [Interval(0, 10), Interval(0, 2), Interval(0, 6)]
        assert marzullo(ivs, quorum=3) == Interval(0, 2)

    def test_touching_intervals_overlap_at_endpoint(self):
        assert marzullo([Interval(0, 5), Interval(5, 10)], quorum=2) == Interval(5, 5)

    def test_empty_returns_none(self):
        assert marzullo([], quorum=2) is None

    def test_empty_with_zero_quorum_returns_none(self):
        # No candidates at all must never raise, even for quorum=0.
        assert marzullo([], quorum=0) is None

    def test_inverted_interval_does_not_crash(self):
        # A negative-delay responder can produce an inverted interval
        # (lo > hi). marzullo must normalize it rather than crash or
        # silently corrupt the overlap count. The two honest servers at
        # [-0.5, 0.5] should still form quorum.
        ivs = [Interval(1, -1), Interval(-0.5, 0.5), Interval(-0.5, 0.5)]
        agreed = marzullo(ivs, quorum=2)
        assert agreed == Interval(-0.5, 0.5)


class FakeClient:
    """SntpClient double: returns a preset NtpResult, or raises a preset error."""

    def __init__(self, offset=None, delay=0.10, *, error=None, server="fake"):
        self._offset = offset
        self._delay = delay
        self._error = error
        self._server = server

    def query(self) -> NtpResult:
        if self._error is not None:
            raise self._error
        return NtpResult(offset_s=self._offset, delay_s=self._delay, server=self._server)


class TestMultiNtpCollector:
    def test_all_agree_emits_consensus_and_spread(self):
        # Three servers straddle 5.0 s; ±0.05 s intervals share [4.97, 5.03].
        clients = [FakeClient(5.0), FakeClient(5.02), FakeClient(4.98)]
        c = MultiNtpCollector(clients, time_func=lambda: 1000.0)
        consensus, spread = c.collect()
        assert [consensus.channel, spread.channel] == [CH_NTP_TIME, CH_NTP_SPREAD]
        assert consensus.value == pytest.approx(5.0, abs=1e-6)
        assert consensus.timestamp == 1000.0
        assert spread.value == pytest.approx(0.02, abs=1e-6)

    def test_falseticker_excluded_and_spread_spikes(self):
        clients = [FakeClient(5.0), FakeClient(5.02), FakeClient(4.98), FakeClient(60.0)]
        c = MultiNtpCollector(clients, time_func=lambda: 1000.0)
        consensus, spread = c.collect()
        assert consensus.value == pytest.approx(5.0, abs=0.05)  # liar didn't move it
        assert spread.value == pytest.approx(55.0, abs=0.1)     # liar shows on spread

    def test_no_quorum_raises_and_emits_nothing(self):
        clients = [FakeClient(1.0), FakeClient(50.0), FakeClient(100.0)]
        c = MultiNtpCollector(clients)  # quorum = 2, but none agree
        with pytest.raises(NtpConsensusError):
            c.collect()

    def test_too_few_responders_raises(self):
        clients = [
            FakeClient(5.0),
            FakeClient(error=CollectorTimeout("down")),
            FakeClient(error=CollectorTimeout("down")),
        ]
        c = MultiNtpCollector(clients)  # quorum = 2, only one responds
        with pytest.raises(NtpConsensusError):
            c.collect()

    def test_failed_server_dropped_round_still_succeeds(self):
        clients = [
            FakeClient(5.0),
            FakeClient(5.02),
            FakeClient(error=NtpQueryError("bad packet")),
        ]
        c = MultiNtpCollector(clients, time_func=lambda: 7.0)  # quorum = 2
        consensus, spread = c.collect()
        assert consensus.value == pytest.approx(5.01, abs=0.05)
        assert consensus.timestamp == 7.0

    def test_requires_two_servers(self):
        with pytest.raises(ConfigError):
            MultiNtpCollector([FakeClient(5.0)])

    def test_min_agreement_out_of_range(self):
        with pytest.raises(ConfigError):
            MultiNtpCollector([FakeClient(5.0), FakeClient(5.0)], min_agreement=3)

    def test_negative_delay_server_dropped_round_still_succeeds(self):
        # A negative round-trip delay is physically impossible (server-influenced
        # timestamps passed anti-spoof checks but produced an inverted interval).
        # The collector must drop it as an honest exclusion, not let it corrupt
        # or crash the consensus — three honest servers still form quorum=3.
        clients = [
            FakeClient(5.0),
            FakeClient(5.02),
            FakeClient(4.98),
            FakeClient(5.0, delay=-1.0),
        ]
        c = MultiNtpCollector(clients, time_func=lambda: 1000.0)
        consensus, spread = c.collect()
        assert consensus.value == pytest.approx(5.0, abs=0.05)
        assert consensus.timestamp == 1000.0

    def test_unanimity_boundary_min_agreement_equals_n(self):
        # min_agreement == len(clients) is the strictest valid quorum; all
        # clients must agree for the round to succeed.
        clients = [FakeClient(5.0), FakeClient(5.01), FakeClient(4.99)]
        c = MultiNtpCollector(clients, min_agreement=len(clients), time_func=lambda: 42.0)
        consensus, spread = c.collect()
        assert consensus.value == pytest.approx(5.0, abs=0.02)
        assert consensus.timestamp == 42.0


class TestUnboundedDelayResidual:
    """Pins the documented false-consensus attack the delay term leaves open.

    Interval half-width is `delay_s / 2`, and `delay_s` is the *measured*
    round-trip time — controllable by anyone who can pace a server's replies,
    with no key or signature involved. These tests assert the weakness as it
    actually behaves, so that any future bound on the delay term turns them
    RED rather than passing silently. See the "Unbounded round-trip delay
    leaves a false-consensus attack open" requirement in
    openspec/specs/ntp-consensus/spec.md.
    """

    def test_a_fast_replying_server_moves_the_consensus(self):
        # THE ATTACK. Marzullo selects the *tightest* qualifying region, so a
        # liar that answers quickly (0.002s measured RTT => a ±0.001s interval)
        # while claiming an offset inside the honest servers' wide ±0.2s
        # intervals wins outright. Both honest servers report 0.0; consensus
        # lands on the liar's 0.19 anyway.
        honest = [FakeClient(0.0, delay=0.4), FakeClient(0.0, delay=0.4)]
        liar = FakeClient(0.19, delay=0.002)
        c = MultiNtpCollector([*honest, liar], time_func=lambda: 1000.0)
        consensus, spread = c.collect()
        assert consensus.value == pytest.approx(0.19, abs=1e-6)  # NOT 0.0
        assert spread.value == pytest.approx(0.19, abs=1e-6)

    def test_an_offset_outside_every_honest_interval_is_still_excluded(self):
        # The bound on that attack: the liar must land *inside* the honest
        # intervals. At 0.45 it misses [-0.2, +0.2] entirely and is excluded,
        # so the achievable skew is limited by the honest servers' own delay.
        honest = [FakeClient(0.0, delay=0.4), FakeClient(0.0, delay=0.4)]
        liar = FakeClient(0.45, delay=0.002)
        c = MultiNtpCollector([*honest, liar], time_func=lambda: 1000.0)
        consensus, spread = c.collect()
        assert consensus.value == pytest.approx(0.0, abs=1e-6)
        assert spread.value == pytest.approx(0.45, abs=1e-6)

    def test_a_stalled_reply_manufactures_a_quorum(self):
        # Two honest servers 0.3s apart over tight 0.02s delays overlap
        # nowhere: the correct outcome is a loud NtpConsensusError.
        honest = [FakeClient(0.0, delay=0.02), FakeClient(0.3, delay=0.02)]
        with pytest.raises(NtpConsensusError):
            MultiNtpCollector(list(honest)).collect()

        # A third server that merely STALLS its reply widens its own interval
        # to ±0.5s, bridges the two, and converts that safe failure into a
        # confident answer. Which honest server wins is a marzullo tie-break
        # detail; that a sample is produced at all is the security defect.
        staller = FakeClient(0.15, delay=1.0)
        consensus, spread = MultiNtpCollector(
            [*honest, staller], time_func=lambda: 1000.0
        ).collect()
        assert consensus.channel == CH_NTP_TIME
        assert spread.value == pytest.approx(0.3, abs=1e-6)
