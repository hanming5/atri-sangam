"""Multi-server Roughtime consensus — offline, no sockets and no Ed25519."""

from __future__ import annotations

import pytest

from atri_sangam.collectors.roughtime import RoughtimeResult
from atri_sangam.config import MonitorConfig, SiteConfig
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
        # The bound is exclusive (> not >=): a radius exactly at the limit
        # must still contribute its interval. This test requires ALL three
        # clients via min_agreement=3, so that dropping the boundary server
        # would leave only two servers, failing the quorum requirement.
        clients = [
            FakeClient(offset_s=0.0),
            FakeClient(offset_s=0.0),
            FakeClient(offset_s=0.0, radius_s=10.0),
        ]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, min_agreement=3, time_func=lambda: 500.0).collect()
        )
        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.0, abs=0.02)

    def test_permitted_radius_can_still_bridge_documents_residual(self):
        # DOCUMENTS A KNOWN RESIDUAL WEAKNESS -- this is NOT desired behavior.
        #
        # MAX_RADIUS_S mitigates the false-quorum attack; it does not close
        # it. `half = radius_s + rtt / 2.0` has two terms and the cap bounds
        # only the signed one. A radius that stays *under* the cap can still
        # be wide enough to bridge two honest clusters that genuinely
        # disagree:
        #   honest A, offset 0.0, radius 0.1  -> [-0.11, 0.11]
        #   honest B, offset 3.0, radius 0.1  -> [ 2.89, 3.11]  (a real 3s
        #       disagreement that must fail the round on its own)
        #   liar,     offset 0.0, radius 9.9  -> [-9.91, 9.91]  (under the
        #       10.0 cap, yet it overlaps both A and B)
        # All three pairings reach the default quorum of 2, so marzullo
        # finds an agreeing region and collect() returns a confident
        # consensus instead of raising. The attack is priced, not
        # prevented -- raising the cost of lying does not make lying
        # impossible.
        #
        # What makes this survivable: the liar's own centre (0.0) is still
        # in `offsets`, so `roughtime_consensus_spread` is computed against
        # the *other* client centres too. Here it comes out at 3.0 -- the
        # distance from consensus to honest B -- which is far above the
        # documented 0.5 alarm threshold. The monitor reports a wrong
        # offset, but it does so beside a loud disagreement alarm rather
        # than going silent.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.1),
            FakeClient(offset_s=3.0, radius_s=0.1),
            FakeClient(offset_s=0.0, radius_s=9.9),
        ]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()
        )
        # Today's actual behavior: it returns, it does not raise.
        assert CH_ROUGHTIME_TIME in samples
        # And the residual is survivable, not silent: the spread channel
        # screams far past its 0.5 alarm threshold.
        assert samples[CH_ROUGHTIME_SPREAD].value == pytest.approx(3.0, abs=0.2)
        assert samples[CH_ROUGHTIME_SPREAD].value > 0.5

    def test_sub_threshold_bridge_produces_a_silent_false_consensus(self):
        # DOCUMENTS A KNOWN, UNDETECTED RESIDUAL -- this is NOT desired
        # behavior, and NOT a regression to fix here.
        #
        # The sibling test above shows the residual is "loud, not silent"
        # when the bridged disagreement happens to land past the spread
        # channel's alarm threshold. That framing is incomplete: nothing
        # requires a bridged disagreement to be that large. A stealthy
        # attacker would deliberately choose a *narrow* bridge -- one that
        # both produces a wrong consensus and stays under the alarm
        # threshold, so the false consensus is genuinely silent:
        #   honest A, offset 0.00, radius 0.10  -> [-0.10, 0.10]
        #   honest B, offset 0.30, radius 0.10  -> [ 0.20, 0.40]  (a real
        #       0.3s disagreement -- without the liar this correctly FAILS
        #       the round, see the assertion below)
        #   liar,     offset 0.15, radius 0.27  -> [-0.12, 0.42]  (~37x
        #       under the 10.0 cap -- indistinguishable from an ordinary
        #       slow server, no unusual radius needed)
        # All three pairings overlap, so quorum 2 is reached and collect()
        # returns a confident, wrong offset. Unlike the >3s bridge above,
        # the resulting spread sample stays *below* the configured alarm
        # threshold: no alarm accompanies the wrong answer.
        clients = [
            FakeClient(offset_s=0.00, radius_s=0.10),
            FakeClient(offset_s=0.30, radius_s=0.10),
            FakeClient(offset_s=0.15, radius_s=0.27),
        ]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()
        )

        # Sanity check: without the liar, the two honest servers genuinely
        # disagree and the round correctly fails on its own.
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(clients[:2], time_func=lambda: 500.0).collect()

        # Today's actual behavior: it returns a confident, wrong offset.
        assert CH_ROUGHTIME_TIME in samples
        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.30, abs=0.02)

        # The residual here IS silent: the spread sample tracks below the
        # real, configured alarm threshold rather than a hardcoded number,
        # so this test tracks the actual alarm boundary if it ever moves.
        threshold = (
            MonitorConfig(
                site=SiteConfig(
                    name="site", latitude_deg=0.0, longitude_deg=0.0, altitude_m=0.0
                )
            )
            .detector_for(CH_ROUGHTIME_SPREAD)
            .step.threshold
        )
        assert samples[CH_ROUGHTIME_SPREAD].value < threshold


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
        import logging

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
        import logging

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
