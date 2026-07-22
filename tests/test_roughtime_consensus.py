"""Multi-server Roughtime consensus — offline, no sockets and no Ed25519."""

from __future__ import annotations

import logging

import pytest

from atri_sangam.collectors.roughtime import RoughtimeResult
from atri_sangam.collectors.roughtime_consensus import MultiRoughtimeCollector
from atri_sangam.exceptions import (
    CollectorTimeout,
    ConfigError,
    RoughtimeConsensusError,
    RoughtimeError,
    RoughtimeTransportError,
)
from atri_sangam.models import (
    CH_ROUGHTIME_SPREAD,
    CH_ROUGHTIME_TIME,
    CH_ROUGHTIME_VERIFY_FAIL,
)


class FakeClient:
    """Returns a canned result, or raises a canned exception."""

    def __init__(
        self,
        *,
        offset_s=0.0,
        radius_s=0.1,
        rtt_s=0.02,
        at=1000.0,
        raises=None,
        server="fake-server",
    ):
        self._raises = raises
        self._at = at
        self._offset = offset_s
        self._radius = radius_s
        self._rtt = rtt_s
        self.server = server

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

    @pytest.mark.parametrize("invalid_radius", [0.0, -1.0, float("nan"), float("inf")])
    def test_nonpositive_max_radius_rejected(self, invalid_radius):
        with pytest.raises(ConfigError):
            MultiRoughtimeCollector([FakeClient(), FakeClient()], max_radius_s=invalid_radius)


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
        with pytest.raises(RoughtimeConsensusError) as exc_info:
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()

        # This is the no-quorum raise site (all three servers verified, but
        # no region satisfies min_agreement) -- distinct from the too-few-
        # verified raise site. It is the field-realistic failure: reachable,
        # signed, genuinely disagreeing servers -- exactly the spoofing
        # signature this channel exists to catch. It must still surrender
        # its verification-failure evidence.
        evidence = _by_channel(exc_info.value.samples)
        assert evidence[CH_ROUGHTIME_VERIFY_FAIL].value == 0.0


class TestIntervalConstruction:
    def test_interval_spans_radius_plus_half_rtt(self):
        # radius 1.0, rtt 0.4 -> half-width 1.2. Two servers 2.3 apart still
        # overlap (2 * 1.2 = 2.4); widen the gap and they must not.
        # This is the ONLY pin on the transit term's (rtt / 2) scale, and it
        # is valid only because 1.2 < DEFAULT_MAX_HALF_WIDTH_S (2.0).
        # Lowering that bound below 1.2 breaks this test for an unrelated
        # reason -- the width guard, not the transit-term arithmetic -- and
        # would silently remove this pin.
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


class TestRadiusBound:
    def test_implausible_radius_is_dropped_not_miscounted(self):
        # An implausibly wide RADI is a legitimately-signed but untrustworthy
        # claim, not a forged one -- it must be dropped without touching the
        # verify-failure counter, which alarms on a single occurrence.
        clients = [
            FakeClient(offset_s=0.0),
            FakeClient(offset_s=0.0),
            FakeClient(offset_s=0.0, radius_s=1000.0),
        ]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, min_agreement=2, time_func=lambda: 500.0).collect()
        )
        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.0, abs=0.02)
        assert samples[CH_ROUGHTIME_VERIFY_FAIL].value == 0.0

    def test_wide_radius_liar_cannot_force_a_false_quorum(self):
        # Defends against: a single malicious server signing an enormous RADI
        # so its interval overlaps every honest server, manufacturing a
        # quorum (and picking the "winner" via marzullo's narrowest-region
        # tie-break) between two honest servers that genuinely disagree.
        # Honest A ~0.0, honest B ~10.0 must fail the round; without the
        # radius bound, the liar's oversized interval bridges both and the
        # round wrongly succeeds.
        clients = [
            FakeClient(offset_s=0.0),
            FakeClient(offset_s=10.0),
            FakeClient(offset_s=0.0, radius_s=1000.0),
        ]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()

    def test_radius_at_the_boundary_is_accepted(self):
        # max_radius_s bounds the SIGNED claim; max_half_width_s bounds the
        # DERIVED interval. At default settings the width bound is tighter
        # and subsumes it, so raise the width bound to isolate the check
        # this test is about.
        clients = [
            FakeClient(offset_s=0.0, radius_s=10.0),
            FakeClient(offset_s=0.0, radius_s=10.0),
        ]
        c = MultiRoughtimeCollector(
            clients, max_half_width_s=20.0, time_func=lambda: 1000.0
        )
        consensus, _, fails = c.collect()
        assert consensus.value == pytest.approx(0.0, abs=1e-6)
        assert fails.value == 0.0

    def test_radius_past_the_boundary_is_dropped_even_when_width_allows_it(self):
        # max_half_width_s is raised out of the way so max_radius_s is the
        # ONLY thing that can reject this server -- otherwise the width
        # bound absorbs every over-radius fixture and deleting the radius
        # check entirely leaves the suite green.
        #
        # The over-radius server reports a DIFFERENT offset on purpose. If
        # all three agreed, consensus and spread would be identical whether
        # it was kept or dropped, and this test would observe nothing.
        # Kept, its 5.0s offset would put the spread at 5.0.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.01, server="a"),
            FakeClient(offset_s=0.0, radius_s=0.01, server="b"),
            FakeClient(offset_s=5.0, radius_s=10.5, server="over-radius"),
        ]
        c = MultiRoughtimeCollector(
            clients, max_half_width_s=20.0, time_func=lambda: 1000.0
        )
        consensus, spread, fails = c.collect()
        assert consensus.value == pytest.approx(0.0, abs=1e-3)
        assert spread.value == pytest.approx(0.0, abs=1e-3)  # excluded, observably
        assert fails.value == 0.0                            # and not a crypto failure


class TestVerificationFailures:
    def test_failure_counted_while_majority_still_agrees(self):
        clients = [
            FakeClient(offset_s=0.10),
            FakeClient(offset_s=0.10),
            FakeClient(raises=RoughtimeError("response signature invalid")),
        ]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, min_agreement=2, time_func=lambda: 500.0).collect()
        )

        assert samples[CH_ROUGHTIME_VERIFY_FAIL].value == 1.0
        # One bad trust anchor must not take the channel down.
        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.10, abs=0.02)

    def test_failure_logged_at_error(self, caplog):
        clients = [
            FakeClient(offset_s=0.10),
            FakeClient(offset_s=0.10),
            FakeClient(raises=RoughtimeError("nonce not present in the Merkle tree")),
        ]
        with caplog.at_level(logging.ERROR):
            MultiRoughtimeCollector(clients, min_agreement=2, time_func=lambda: 500.0).collect()

        assert any(r.levelno == logging.ERROR for r in caplog.records)

    def test_evidence_emitted_even_when_the_round_fails(self):
        # Every server forged: no consensus is possible, but the count of
        # verification failures is precisely what must be persisted.
        clients = [
            FakeClient(raises=RoughtimeError("response signature invalid")),
            FakeClient(raises=RoughtimeError("response signature invalid")),
        ]
        with pytest.raises(RoughtimeConsensusError) as exc_info:
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()

        evidence = _by_channel(exc_info.value.samples)
        assert evidence[CH_ROUGHTIME_VERIFY_FAIL].value == 2.0
        assert evidence[CH_ROUGHTIME_VERIFY_FAIL].timestamp == 500.0


class TestTransportIsNotAVerificationFailure:
    @pytest.mark.parametrize(
        "exc",
        [
            RoughtimeTransportError("network is unreachable"),
            CollectorTimeout("timed out after 2.0s"),
        ],
    )
    def test_unreachable_server_leaves_the_counter_at_zero(self, exc, caplog):
        # RoughtimeTransportError subclasses RoughtimeError, so a handler
        # ordering slip here would alarm on every ordinary outage.
        clients = [FakeClient(offset_s=0.10), FakeClient(offset_s=0.10), FakeClient(raises=exc)]
        with caplog.at_level(logging.WARNING):
            samples = _by_channel(
                MultiRoughtimeCollector(clients, min_agreement=2, time_func=lambda: 500.0).collect()
            )

        assert samples[CH_ROUGHTIME_VERIFY_FAIL].value == 0.0
        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.10, abs=0.02)
        # An ordinary transport outage must never be logged as an ERROR --
        # that severity is reserved for cryptographic verification failure.
        # caplog is set to WARNING-and-above so this assertion has teeth:
        # the drop itself is expected to log at WARNING, just not ERROR.
        assert any(r.levelno == logging.WARNING for r in caplog.records)
        assert not any(r.levelno >= logging.ERROR for r in caplog.records)


class TestFalseConsensusClosed:
    def test_a_narrow_radius_server_does_not_move_the_consensus(self):
        # The same skew attack as NTP, reached via a signed RADI of ~0
        # instead of a fast reply. max_radius_s bounds only the upper
        # side, so it never helped here; the median does.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.2, rtt_s=0.002),
            FakeClient(offset_s=0.0, radius_s=0.2, rtt_s=0.002),
            FakeClient(offset_s=0.19, radius_s=0.0, rtt_s=0.002),
        ]
        c = MultiRoughtimeCollector(clients, time_func=lambda: 1000.0)
        consensus, spread, fails = c.collect()
        assert consensus.value == pytest.approx(0.0, abs=1e-3)
        assert fails.value == 0.0

    def test_a_wide_server_cannot_bridge_two_disagreeing_servers(self):
        # Replaces test_permitted_radius_can_still_bridge_documents_residual.
        # The bridging server's radius is under BOTH bounds, so only
        # corroboration can reject it -- and does.
        honest = [
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=0.3, radius_s=0.01, rtt_s=0.002),
        ]
        # Control: the honest pair alone must genuinely disagree (too few to
        # reach quorum), or the three-client assertion below would stay green
        # even if a lower DEFAULT_MAX_HALF_WIDTH_S let them agree unaided.
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(honest).collect()

        clients = [*honest, FakeClient(offset_s=0.15, radius_s=0.5, rtt_s=0.002)]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(clients).collect()

    def test_a_narrow_bridge_is_rejected_too(self):
        # Replaces test_sub_threshold_bridge_produces_a_silent_false_consensus.
        # That test existed because the old rule failed SILENTLY below the
        # spread alarm threshold. There is now no false consensus to be
        # silent about.
        honest = [
            FakeClient(offset_s=0.0, radius_s=0.005, rtt_s=0.002),
            FakeClient(offset_s=0.06, radius_s=0.005, rtt_s=0.002),
        ]
        # Control, as above: establish the honest pair genuinely disagrees
        # before the bridging server is added.
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(honest).collect()

        clients = [*honest, FakeClient(offset_s=0.03, radius_s=0.5, rtt_s=0.002)]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(clients).collect()

    def test_a_server_beyond_the_width_bound_is_dropped_not_counted(self, caplog):
        # Radius 3.0 is under max_radius_s (10.0) but its derived
        # half-width exceeds max_half_width_s (2.0). Dropped as
        # implausible, and NOT counted -- a wide interval is not a
        # cryptographic failure.
        #
        # The wide server reports a DIFFERENT offset (5.5) on purpose. If
        # all three agreed, the consensus would be 5.0 whether it was kept
        # or dropped, and the test would pass with the width bound removed
        # entirely -- which is exactly the blind spot a reviewer found in
        # the NTP twin of this test. The spread assertion is what makes
        # the exclusion observable: kept, it would be 0.5.
        clients = [
            FakeClient(offset_s=5.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=5.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=5.5, radius_s=3.0, rtt_s=0.002, server="stalled-one"),
        ]
        c = MultiRoughtimeCollector(clients, time_func=lambda: 1000.0)
        with caplog.at_level(logging.WARNING):
            consensus, spread, fails = c.collect()
        assert consensus.value == pytest.approx(5.0, abs=1e-3)
        assert spread.value == pytest.approx(0.0, abs=1e-3)
        assert fails.value == 0.0
        assert any("stalled-one" in r.getMessage() for r in caplog.records)
        # A wide interval is not a forged signature: ERROR is reserved for
        # cryptographic verification failure on this channel.
        assert not any(r.levelno >= logging.ERROR for r in caplog.records)

    def test_a_negative_rtt_server_is_left_out_of_the_spread(self):
        # agree() would discard the inverted interval regardless, so the
        # collector's negative-rtt guard has exactly two observable
        # effects: the WARNING, and the server's absence from the spread
        # channel. A wild offset of 99.0 would blow the spread open if it
        # leaked in. Same gap the NTP review found on its twin guard.
        clients = [
            FakeClient(offset_s=5.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=5.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=99.0, radius_s=0.01, rtt_s=-1.0),
        ]
        c = MultiRoughtimeCollector(clients, time_func=lambda: 1000.0)
        consensus, spread, fails = c.collect()
        assert consensus.value == pytest.approx(5.0, abs=1e-3)
        assert spread.value == pytest.approx(0.0, abs=1e-3)
        assert fails.value == 0.0

    def test_the_width_bound_is_exclusive_at_the_boundary(self):
        # half = 0.5 + 1.0/2 = exactly 1.0 == the bound, so it is KEPT
        # (the check is `>`, exclusive, matching agree()'s inclusive
        # `half <= max_half_s`). Nothing else holds those two in sync.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=0.4, radius_s=0.5, rtt_s=1.0, server="at-bound"),
        ]
        c = MultiRoughtimeCollector(
            clients, max_half_width_s=1.0, time_func=lambda: 1000.0
        )
        _, spread, _ = c.collect()
        # Kept, so its 0.4 offset reaches the spread channel.
        assert spread.value == pytest.approx(0.4, abs=1e-3)

    @pytest.mark.parametrize("bad", [0.0, -1.0, float("inf"), float("nan")])
    def test_max_half_width_must_be_finite_and_positive(self, bad):
        clients = [FakeClient(), FakeClient()]
        with pytest.raises(ConfigError):
            MultiRoughtimeCollector(clients, max_half_width_s=bad)

    def test_the_configured_quorum_governs_corroboration(self):
        # Two honest servers at 0.0 signing a wide 0.2s radius, plus a
        # liar at 0.19 signing a near-zero radius. The median is 0.0,
        # which only the two honest intervals contain -- the liar's tight
        # interval does not. So exactly 2 servers corroborate.
        #
        # At min_agreement=3 that is not enough and the round must fail.
        # If the collector ever passed a hardcoded quorum instead of the
        # configured one, this would wrongly succeed, and a site asking
        # for 3-server agreement would silently get 2.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.2, rtt_s=0.002, server="honest-a"),
            FakeClient(offset_s=0.0, radius_s=0.2, rtt_s=0.002, server="honest-b"),
            FakeClient(offset_s=0.19, radius_s=0.0, rtt_s=0.002, server="fast-liar"),
        ]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(clients, min_agreement=3).collect()

        # Same servers at quorum 2: two backers suffice, and the liar's
        # claimed precision still buys it nothing.
        samples = _by_channel(
            MultiRoughtimeCollector(
                clients, min_agreement=2, time_func=lambda: 1000.0
            ).collect()
        )
        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.0, abs=1e-3)

    def test_a_successful_round_logs_which_servers_backed_it(self, caplog):
        # "Which servers stood behind this value" is the question an operator
        # asks when an offset looks wrong. The fixture deliberately makes
        # backers a STRICT SUBSET of counted -- the liar's near-zero radius
        # is counted in the median but its own tight interval does not
        # contain the result, so it must not appear as a backer. A
        # two-server fixture cannot detect this: there backers == counted,
        # and the assertion passes even if the log reports counted twice.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.2, rtt_s=0.002, server="rt-honest-a"),
            FakeClient(offset_s=0.0, radius_s=0.2, rtt_s=0.002, server="rt-honest-b"),
            FakeClient(offset_s=0.19, radius_s=0.0, rtt_s=0.002, server="rt-liar"),
        ]
        with caplog.at_level(logging.DEBUG):
            MultiRoughtimeCollector(
                clients, min_agreement=2, time_func=lambda: 1000.0
            ).collect()
        debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
        assert len(debug) == 1
        message = debug[0]
        backed_by, _, of_counted = message.partition(" of ")
        assert "rt-liar" not in backed_by  # counted, but does not vouch
        assert "rt-honest-a" in backed_by and "rt-honest-b" in backed_by
        assert "rt-liar" in of_counted     # and it IS counted


class TestMaxRadiusBoundFromTheCli:
    def _fakes(self):
        # The third server signs a 12s radius: past the 10.0s default, and
        # past it BEFORE the width check ever runs. Its offset differs from
        # the others on purpose -- with identical offsets the consensus is
        # 0.0 whether it is counted or dropped, and the test observes nothing.
        return [
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="a"),
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="b"),
            FakeClient(offset_s=0.5, radius_s=12.0, rtt_s=0.002, server="wide"),
        ]

    def test_the_radius_bound_gates_before_the_width_bound(self):
        # THE POINT OF THE FLAG. At defaults the wide server is dropped.
        # Raising ONLY the width bound changes nothing, because the radius
        # check rejects first. Both must be raised.
        at_defaults = MultiRoughtimeCollector(self._fakes(), time_func=lambda: 1000.0)
        _, spread, fails = at_defaults.collect()
        assert spread.value == pytest.approx(0.0, abs=1e-3)
        assert fails.value == 0.0

        width_only = MultiRoughtimeCollector(
            self._fakes(), max_half_width_s=20.0, time_func=lambda: 1000.0
        )
        _, spread, fails = width_only.collect()
        assert spread.value == pytest.approx(0.0, abs=1e-3)  # still dropped

        both = MultiRoughtimeCollector(
            self._fakes(), max_radius_s=15.0, max_half_width_s=20.0,
            time_func=lambda: 1000.0,
        )
        _, spread, fails = both.collect()
        assert spread.value == pytest.approx(0.5, abs=1e-3)  # now counted
        assert fails.value == 0.0  # and never a verification failure

    def test_a_width_bound_above_the_radius_bound_warns(self, caplog):
        # That combination is useless, not invalid: the radius check rejects
        # first, so the wider width bound can never take effect. Warn rather
        # than raise -- the library does not otherwise refuse useless config.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="a"),
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="b"),
        ]
        with caplog.at_level(logging.WARNING):
            MultiRoughtimeCollector(
                clients, max_radius_s=10.0, max_half_width_s=20.0,
                time_func=lambda: 1000.0,
            )
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any("max_radius_s" in r.getMessage() for r in warnings)
        # ERROR is reserved for cryptographic verification failure here.
        assert not any(r.levelno >= logging.ERROR for r in caplog.records)
        # Pin the interpolated values too, not just the literal format-string
        # text -- swapping the two %.1f arguments would still pass the
        # assertions above. The message reads "...max_half_width_s 20.0s
        # exceeds max_radius_s 10.0s...", so 20.0 must land before "exceeds"
        # and 10.0 after it.
        message = next(r.getMessage() for r in warnings if "max_radius_s" in r.getMessage())
        before, _, after = message.partition("exceeds")
        assert "20.0" in before
        assert "10.0" in after

    def test_no_warning_when_the_bounds_are_consistent(self, caplog):
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="a"),
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="b"),
        ]
        with caplog.at_level(logging.WARNING):
            MultiRoughtimeCollector(
                clients, max_radius_s=15.0, max_half_width_s=2.0,
                time_func=lambda: 1000.0,
            )
        assert caplog.records == []

    def test_no_warning_when_the_bounds_are_equal(self, caplog):
        # At equality the width bound still does work: a server can pass the
        # radius gate and be rejected by the width gate -- with both at 5.0,
        # radius 1.0 and rtt 10.0 gives half 6.0, radius-clean but too wide.
        # So the condition must be strict `>`; `>=` would warn about a
        # perfectly sensible configuration.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="a"),
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="b"),
        ]
        with caplog.at_level(logging.WARNING):
            MultiRoughtimeCollector(
                clients, max_radius_s=5.0, max_half_width_s=5.0,
                time_func=lambda: 1000.0,
            )
        assert caplog.records == []
