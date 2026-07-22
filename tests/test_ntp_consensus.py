"""Multi-NTP consensus tests — pure Marzullo logic + offline collector."""

from __future__ import annotations

import logging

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
        assert consensus.value == pytest.approx(5.01, abs=1e-9)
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
        assert consensus.value == pytest.approx(5.0, abs=1e-9)
        assert consensus.timestamp == 42.0


class TestFalseConsensusClosed:
    """The two attacks PR #33 documented, now closed.

    This class replaces TestUnboundedDelayResidual, which asserted the
    same scenarios produced a wrong answer. Those tests were written to
    turn RED when the weakness was fixed, and they did.
    """

    def test_a_fast_replying_server_no_longer_moves_the_consensus(self):
        # Was: consensus landed on the liar's 0.19. Now the median of the
        # survivors' own offsets ignores its claimed precision.
        honest = [FakeClient(0.0, delay=0.4), FakeClient(0.0, delay=0.4)]
        liar = FakeClient(0.19, delay=0.002)
        c = MultiNtpCollector([*honest, liar], time_func=lambda: 1000.0)
        consensus, spread = c.collect()
        assert consensus.value == pytest.approx(0.0, abs=1e-9)
        # The liar stays visible on the integrity channel even when outvoted.
        assert spread.value == pytest.approx(0.19, abs=1e-9)

    def test_a_stalled_reply_no_longer_manufactures_a_quorum(self):
        # Two honest servers 0.3s apart overlap nowhere; the correct
        # outcome is an error, with or without the staller present.
        honest = [FakeClient(0.0, delay=0.02), FakeClient(0.3, delay=0.02)]
        with pytest.raises(NtpConsensusError):
            MultiNtpCollector(list(honest)).collect()
        staller = FakeClient(0.15, delay=1.0)
        with pytest.raises(NtpConsensusError):
            MultiNtpCollector([*honest, staller]).collect()

    def test_a_narrow_bridge_is_also_rejected(self):
        # Corroboration is gap-independent, which a width bound alone
        # could never achieve.
        honest = [FakeClient(0.0, delay=0.01), FakeClient(0.06, delay=0.01)]
        staller = FakeClient(0.03, delay=1.0)
        with pytest.raises(NtpConsensusError):
            MultiNtpCollector([*honest, staller]).collect()

    def test_a_server_beyond_the_width_bound_is_dropped(self):
        # delay 4.0s -> half 2.0s, past the 1.0s default bound. The two
        # honest servers still form a quorum.
        clients = [
            FakeClient(5.0, delay=0.02),
            FakeClient(5.0, delay=0.02),
            FakeClient(5.0, delay=4.0),
        ]
        c = MultiNtpCollector(clients, time_func=lambda: 1000.0)
        consensus, _ = c.collect()
        assert consensus.value == pytest.approx(5.0, abs=1e-9)

    def test_a_width_dropped_server_does_not_reach_the_spread_channel(self):
        # Matches the spec scenario. With identical offsets the consensus is
        # 5.0 either way, so the spread assertion is what observes the
        # exclusion: kept, this server would put it at 0.5.
        clients = [
            FakeClient(5.0, delay=0.02, server="good-a"),
            FakeClient(5.0, delay=0.02, server="good-b"),
            FakeClient(5.5, delay=4.0, server="stalled-one"),
        ]
        consensus, spread = MultiNtpCollector(
            clients, time_func=lambda: 1000.0
        ).collect()
        assert consensus.value == pytest.approx(5.0, abs=1e-9)
        assert spread.value == pytest.approx(0.0, abs=1e-9)

    def test_max_half_width_must_be_finite_and_positive(self):
        for bad in (0.0, -1.0, float("inf"), float("nan")):
            with pytest.raises(ConfigError):
                MultiNtpCollector(
                    [FakeClient(5.0), FakeClient(5.0)], max_half_width_s=bad
                )

    def test_the_configured_quorum_governs_corroboration(self):
        # Two honest servers at 0.0 on slow links, plus a fast-replying
        # liar at 0.19. The median is 0.0, which only the two honest
        # servers' intervals contain -- the liar's tight [0.189, 0.191]
        # does not. So exactly 2 sources corroborate.
        #
        # At min_agreement=3 that is not enough and the round must fail.
        # If the collector ever passed a hardcoded quorum instead of the
        # configured one, this would wrongly succeed, and a site asking
        # for 3-server agreement would silently get 2.
        clients = [
            FakeClient(0.0, delay=0.4),
            FakeClient(0.0, delay=0.4),
            FakeClient(0.19, delay=0.002),
        ]
        with pytest.raises(NtpConsensusError):
            MultiNtpCollector(clients, min_agreement=3).collect()

        # Same servers, quorum 2: two backers are enough, and the liar's
        # claimed precision still buys it nothing.
        consensus, _ = MultiNtpCollector(
            clients, min_agreement=2, time_func=lambda: 1000.0
        ).collect()
        assert consensus.value == pytest.approx(0.0, abs=1e-9)

    def test_a_width_drop_names_the_server_at_warning(self, caplog):
        # agree() would exclude this server anyway, so the ONLY observable
        # effect of the collector's inline width check is this log line.
        # Without an assertion on it, the operator-facing signal that a
        # specific server is being ignored can be deleted silently.
        clients = [
            FakeClient(5.0, delay=0.02, server="good-a"),
            FakeClient(5.0, delay=0.02, server="good-b"),
            FakeClient(5.0, delay=4.0, server="stalled-one"),
        ]
        with caplog.at_level(logging.WARNING):
            consensus, _ = MultiNtpCollector(
                clients, time_func=lambda: 1000.0
            ).collect()
        assert consensus.value == pytest.approx(5.0, abs=1e-9)
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any("stalled-one" in r.getMessage() for r in warnings)
        # And it must not be logged at ERROR: a slow link is not an attack.
        assert not any(r.levelno >= logging.ERROR for r in caplog.records)

    def test_half_width_is_delay_over_two_and_the_bound_is_inclusive(self, caplog):
        # Pins the FORMULA, not just the outcome. delay 2.0 -> half exactly
        # 1.0, which equals the bound and must be KEPT (the check is `>`,
        # exclusive). If half were delay rather than delay/2, this server
        # would be dropped and named.
        edge = [
            FakeClient(5.0, delay=0.02, server="good-a"),
            FakeClient(5.0, delay=0.02, server="good-b"),
            FakeClient(5.0, delay=2.0, server="edge"),
        ]
        with caplog.at_level(logging.WARNING):
            MultiNtpCollector(edge, time_func=lambda: 1.0).collect()
        assert not any("edge" in r.getMessage() for r in caplog.records)

        caplog.clear()
        # A hair over the bound must be dropped and named.
        over = [
            FakeClient(5.0, delay=0.02, server="good-a"),
            FakeClient(5.0, delay=0.02, server="good-b"),
            FakeClient(5.0, delay=2.000002, server="over"),
        ]
        with caplog.at_level(logging.WARNING):
            MultiNtpCollector(over, time_func=lambda: 1.0).collect()
        assert any("over" in r.getMessage() for r in caplog.records)

    def test_a_negative_delay_server_is_named_and_left_out_of_the_spread(self, caplog):
        # agree() would discard the inverted interval regardless, so the
        # collector guard's only observable effects are this WARNING and
        # the server's absence from the spread channel. A wild offset of
        # 99.0 would blow the spread wide open if it leaked in.
        clients = [
            FakeClient(5.0, delay=0.02, server="good-a"),
            FakeClient(5.0, delay=0.02, server="good-b"),
            FakeClient(99.0, delay=-1.0, server="impossible"),
        ]
        with caplog.at_level(logging.WARNING):
            consensus, spread = MultiNtpCollector(
                clients, time_func=lambda: 1.0
            ).collect()
        assert consensus.value == pytest.approx(5.0, abs=1e-9)
        assert spread.value == pytest.approx(0.0, abs=1e-9)
        assert any("impossible" in r.getMessage() for r in caplog.records)

    def test_a_successful_round_logs_which_servers_backed_it(self, caplog):
        # "Which servers stood behind this value" is the question an operator
        # asks when an offset looks wrong. The fixture deliberately makes
        # backers a STRICT SUBSET of counted -- the fast-replying liar is
        # counted in the median but its own tight interval does not contain
        # the result, so it must not appear as a backer. A two-server fixture
        # cannot detect this: there backers == counted, and the assertion
        # passes even if the log reports counted twice.
        clients = [
            FakeClient(0.0, delay=0.4, server="honest-a"),
            FakeClient(0.0, delay=0.4, server="honest-b"),
            FakeClient(0.19, delay=0.002, server="fast-liar"),
        ]
        with caplog.at_level(logging.DEBUG):
            MultiNtpCollector(
                clients, min_agreement=2, time_func=lambda: 1000.0
            ).collect()
        debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
        assert len(debug) == 1
        message = debug[0]
        backed_by, _, of_counted = message.partition(" of ")
        assert "fast-liar" not in backed_by      # counted, but does not vouch
        assert "honest-a" in backed_by and "honest-b" in backed_by
        assert "fast-liar" in of_counted         # and it IS counted
