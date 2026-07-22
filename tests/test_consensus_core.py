"""The Marzullo core is protocol-agnostic and reachable from both import paths."""

from __future__ import annotations

import pytest

from atri_sangam.collectors.consensus import Interval, Source, agree, marzullo


class TestSharedCore:
    def test_intersects_a_majority(self):
        agreed = marzullo([Interval(-1, 1), Interval(0, 2), Interval(0, 2)], quorum=2)
        assert agreed == Interval(0, 1)

    def test_rejects_below_quorum(self):
        assert marzullo([Interval(0, 1), Interval(50, 51)], quorum=2) is None

    def test_ntp_consensus_reexports_the_same_objects(self):
        # The multi-NTP module and its tests import these names from their
        # original home; moving the code must not break that path.
        from atri_sangam.collectors import ntp_consensus

        assert ntp_consensus.Interval is Interval
        assert ntp_consensus.marzullo is marzullo


class TestAgree:
    def _src(self, offset, half, label="s"):
        return Source(offset=offset, half=half, label=label)

    def test_offset_is_the_median_not_the_region_midpoint(self):
        # THE SKEW ATTACK. Two honest servers report 0.0 over a wide 0.2s
        # half-width; a liar answers fast (0.001s) claiming 0.19. The old
        # rule returned the tightest region's midpoint -- the liar's 0.19.
        # The median of the survivors' own offsets is 0.0.
        sources = [
            self._src(0.0, 0.2, "honest-a"),
            self._src(0.0, 0.2, "honest-b"),
            self._src(0.19, 0.001, "liar"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result is not None
        assert result.offset == pytest.approx(0.0, abs=1e-9)

    def test_claimed_precision_does_not_buy_extra_weight(self):
        # The liar is counted in the median, but its own interval does not
        # contain the result, so it does not back it -- being narrow earns
        # it one vote, not a decisive one.
        sources = [
            self._src(0.0, 0.2, "honest-a"),
            self._src(0.0, 0.2, "honest-b"),
            self._src(0.19, 0.001, "liar"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert "liar" in result.counted
        assert "liar" not in result.backers
        assert result.offset == pytest.approx(0.0, abs=1e-9)

    def test_a_source_wider_than_the_bound_is_dropped(self):
        # A 5.0s half-width exceeds the 1.0s bound, so it never reaches
        # the median and cannot bridge anything.
        sources = [
            self._src(0.0, 0.01, "honest-a"),
            self._src(0.0, 0.01, "honest-b"),
            self._src(0.0, 5.0, "too-wide"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result is not None
        assert "too-wide" not in result.counted

    def test_uncorroborated_median_is_rejected(self):
        # THE BRIDGING ATTACK. Two honest servers 0.3s apart overlap
        # nowhere. A staller (half 0.5, inside the 1.0 bound) overlaps
        # both, manufacturing a quorum. The median it produces, 0.075,
        # lies inside NEITHER honest interval -- only its own. One backer
        # is below quorum, so the round correctly fails.
        sources = [
            self._src(0.0, 0.01, "honest-a"),
            self._src(0.3, 0.01, "honest-b"),
            self._src(0.15, 0.5, "staller"),
        ]
        assert agree(sources, quorum=2, max_half_s=1.0) is None

    def test_uncorroborated_median_is_rejected_at_a_narrow_gap(self):
        # Corroboration is gap-independent: a 0.06s bridge fails too. A
        # width bound alone could never do this, because the bound must
        # stay above real network delay.
        sources = [
            self._src(0.0, 0.005, "honest-a"),
            self._src(0.06, 0.005, "honest-b"),
            self._src(0.03, 0.5, "staller"),
        ]
        assert agree(sources, quorum=2, max_half_s=1.0) is None

    def test_honest_round_passes_every_gate(self):
        sources = [
            self._src(5.0, 0.05, "a"),
            self._src(5.02, 0.05, "b"),
            self._src(4.98, 0.05, "c"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result is not None
        assert result.offset == pytest.approx(5.0, abs=1e-9)
        assert set(result.backers) == {"a", "b", "c"}

    def test_a_far_falseticker_cannot_pull_the_offset_outside_the_honest_span(self):
        # The liar at 60 is counted, so the median moves from 5.01 to 5.02 --
        # but 5.02 is a value an honest server actually reported. A strict
        # minority can move the offset only WITHIN the honest range, however
        # extreme the lie. It does not vouch for the result.
        sources = [
            self._src(5.0, 0.05, "a"),
            self._src(5.02, 0.05, "b"),
            self._src(60.0, 0.05, "liar"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result.offset == pytest.approx(5.02, abs=1e-9)
        assert "liar" not in result.backers
        assert "liar" in result.counted

    def test_no_quorum_returns_none(self):
        sources = [self._src(0.0, 0.01, "a"), self._src(50.0, 0.01, "b")]
        assert agree(sources, quorum=2, max_half_s=1.0) is None

    def test_negative_and_nan_half_widths_are_dropped(self):
        # Callers already filter these, but agree() must be total. The width
        # gate is what keeps a source with an undefined uncertainty claim out
        # of `kept` at all -- and the same gate's offset check is the only
        # thing standing between a NaN and median(), which does not protect
        # against it: median([0.0, float("nan"), 0.0]) silently returns nan
        # rather than raising, so gating before the median is load-bearing.
        sources = [
            self._src(0.0, 0.01, "a"),
            self._src(0.0, 0.01, "b"),
            self._src(0.0, -1.0, "negative"),
            self._src(0.0, float("nan"), "nan"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert set(result.counted) == {"a", "b"}

    def test_a_width_gated_source_cannot_corroborate(self):
        # Corroboration counts only sources that passed the width gate. If a
        # source the width bound rejected could still vouch, the bridging
        # attack reopens through the widest, least trustworthy responders:
        # here the staller bridges two honest servers 0.06s apart, and two
        # 5.0s-wide sources would supply the backing it needs.
        sources = [
            self._src(0.000, 0.005, "honest-a"),
            self._src(0.060, 0.005, "honest-b"),
            self._src(0.030, 0.50, "staller"),
            self._src(0.030, 5.0, "wide-1"),
            self._src(0.030, 5.0, "wide-2"),
        ]
        assert agree(sources, quorum=3, max_half_s=1.0) is None

    def test_a_negative_half_width_cannot_skew_the_result(self):
        # Source.interval is un-normalised: a negative half-width flips lo
        # above hi, an interval nothing downstream repairs. There is no
        # survivor selection to be inconsistent with any more -- the width
        # gate simply drops it before it can reach the median, so a
        # nonsensical half-width can neither skew the result nor pretend to
        # back it.
        sources = [
            self._src(-0.07, 0.4, "a"),
            self._src(-0.25, 0.38, "b"),
            self._src(-0.04, 0.17, "c"),
            self._src(-0.09, -0.07, "negative"),
        ]
        result = agree(sources, quorum=3, max_half_s=1.0)
        assert result is not None
        assert result.offset == pytest.approx(-0.07, abs=1e-9)

    def test_a_nan_offset_is_dropped(self):
        # A NaN offset must never reach median(): whether it corrupts the
        # result is a matter of sort position, not a guarantee -- median()
        # gives no NaN protection -- and even where it wouldn't move the
        # value, an ungated NaN would still show up in `counted`,
        # misreporting which servers were actually used.
        sources = [
            self._src(0.0, 0.01, "a"),
            self._src(0.0, 0.01, "b"),
            self._src(float("nan"), 0.01, "nan-offset"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result is not None
        assert set(result.counted) == {"a", "b"}
        assert result.offset == pytest.approx(0.0, abs=1e-9)

    def test_an_infinite_offset_is_dropped(self):
        # The specs promise to drop any source whose offset is not a number.
        # NaN was already handled; infinity was not, and would have been
        # returned as the agreed offset.
        sources = [
            self._src(0.0, 0.01, "a"),
            self._src(0.0, 0.01, "b"),
            self._src(float("inf"), 0.01, "inf-offset"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result is not None
        assert set(result.counted) == {"a", "b"}
        assert result.offset == pytest.approx(0.0, abs=1e-12)

    def test_corroboration_includes_the_endpoints_exactly(self):
        # "Endpoints included" is a documented promise and the difference
        # between accepting and rejecting a round. The median here is exactly
        # 0.010, which is honest-b's interval endpoint to the bit.
        on_edge = [
            self._src(0.000, 0.010, "honest-a"),
            self._src(0.020, 0.010, "honest-b"),
        ]
        result = agree(on_edge, quorum=2, max_half_s=1.0)
        assert result is not None
        assert result.offset == pytest.approx(0.010, abs=1e-12)
        assert set(result.backers) == {"honest-a", "honest-b"}

    def test_corroboration_rejects_just_outside_the_endpoint(self):
        # One ulp-scale step further apart and the median falls outside both
        # intervals, so nobody vouches and the round must fail. Pins that the
        # gate is a real boundary and not approximate.
        just_outside = [
            self._src(0.000, 0.005, "honest-a"),
            self._src(0.011, 0.005, "honest-b"),
            self._src(0.0055, 0.50, "staller"),
        ]
        assert agree(just_outside, quorum=3, max_half_s=1.0) is None

    def test_no_sources_returns_none_rather_than_raising(self):
        # agree() promises never to raise; median([]) would.
        assert agree([], quorum=0, max_half_s=1.0) is None
        assert agree([], quorum=2, max_half_s=1.0) is None


class TestAgreeDocumentedResiduals:
    """Pins the closed eviction attack and the Byzantine bound that remains.

    The design doc's "survivor eviction" residual -- see "What this closes,
    and what it does not" in
    docs/superpowers/specs/2026-07-22-consensus-hardening-design.md -- is
    closed by dropping survivor selection: with no narrower set chosen by
    interval overlap, a liar can no longer evict a precise honest source
    from the counted set (pinned below). What remains open, and is not a
    defect, is the plain Byzantine bound: liars forming up to half of
    ``counted`` can still move the median within the honest range, because
    that is the limit of any median-based rule, not a gap this design left
    unclosed.
    """

    def test_half_the_counted_sources_lying_moves_the_median(self):
        # The Byzantine bound, not a defect. Two honest at 0.0 and two
        # liars at 0.2 claiming a 0.1 half-width: the median they
        # manufacture is 0.1, and every source's interval contains it,
        # so corroboration passes and the answer is wrong by 0.1.
        sources = [
            Source(0.0, 0.2, "honest-a"),
            Source(0.0, 0.2, "honest-b"),
            Source(0.2, 0.1, "liar-a"),
            Source(0.2, 0.1, "liar-b"),
        ]
        result = agree(sources, quorum=3, max_half_s=1.0)
        assert result is not None
        assert result.offset == pytest.approx(0.1, abs=1e-9)

    def test_liars_too_precise_to_back_their_own_median_are_rejected(self):
        # Corroboration is sharper than a plain majority count. To move
        # the median to L/2 the liars must claim a half-width of at least
        # L/2 -- otherwise their own interval does not contain the value
        # they manufactured, and they cannot vouch for it. Same coalition
        # as above at half 0.05 instead of 0.1: rejected outright.
        sources = [
            Source(0.0, 0.2, "honest-a"),
            Source(0.0, 0.2, "honest-b"),
            Source(0.19, 0.05, "liar-a"),
            Source(0.19, 0.05, "liar-b"),
        ]
        assert agree(sources, quorum=3, max_half_s=1.0) is None

    def test_a_lying_half_cannot_escape_the_honest_interval(self):
        # The bound on that residual, swept empirically: the achievable
        # skew is min(honest half-width, max_half_s). A coalition can
        # never drag the answer outside the honest servers' OWN stated
        # uncertainty. Here honest half is 0.05, so 0.05 is the ceiling
        # no matter how the liars are placed.
        worst = 0.0
        for tenths in range(1, 41):
            for hundredths in range(1, 101):
                result = agree(
                    [
                        Source(0.0, 0.05, "honest-a"),
                        Source(0.0, 0.05, "honest-b"),
                        Source(tenths / 10.0, hundredths / 100.0, "liar-a"),
                        Source(tenths / 10.0, hundredths / 100.0, "liar-b"),
                    ],
                    quorum=3,
                    max_half_s=1.0,
                )
                if result is not None:
                    worst = max(worst, abs(result.offset))
        assert worst == pytest.approx(0.05, abs=1e-9)

    def test_a_strict_minority_cannot_move_the_median(self):
        # The guarantee that DOES hold, proven in the same shape so the
        # residual above reads as a boundary rather than a hole.
        sources = [
            Source(0.0, 0.2, "honest-a"),
            Source(0.0, 0.2, "honest-b"),
            Source(0.0, 0.2, "honest-c"),
            Source(0.19, 0.05, "liar"),
        ]
        result = agree(sources, quorum=3, max_half_s=1.0)
        assert result.offset == pytest.approx(0.0, abs=1e-9)

    def test_a_liar_can_no_longer_evict_a_precise_honest_server(self):
        # WAS a documented residual: the liar made its overlap with the wide
        # honest server tighter than the precise honest server's, evicting
        # that server from the survivor set, and the consensus was +0.475.
        # There is no survivor set now -- the median runs over everyone past
        # the width gate -- so both honest servers are counted and the liar
        # gets exactly one vote.
        result = agree(
            [
                Source(0.0, 0.05, "honest-precise"),
                Source(0.0, 0.50, "honest-wide"),
                Source(0.95, 0.50, "liar"),
            ],
            quorum=2,
            max_half_s=1.0,
        )
        assert result is not None
        assert result.offset == pytest.approx(0.0, abs=1e-9)
        assert "honest-precise" in result.counted
        assert set(result.backers) == {"honest-precise", "honest-wide"}

    def test_two_liars_cannot_build_a_higher_count_region(self):
        # The second, worse form: the liars' left edge at 0.012 sits inside
        # H2's interval and outside H0's, building a region of overlap 4
        # against the honest region's 3 -- no tie to break, so widening the
        # survivor set could never have fixed it. Consensus was +0.506.
        result = agree(
            [
                Source(0.0, 0.01, "H0"),
                Source(0.0, 1.00, "H1"),
                Source(0.0, 0.02, "H2"),
                Source(1.0125, 1.00, "L0"),
                Source(1.0125, 1.00, "L1"),
            ],
            quorum=3,
            max_half_s=1.0,
        )
        assert result is not None
        assert result.offset == pytest.approx(0.0, abs=1e-9)

    def test_a_minority_cannot_move_the_offset_outside_the_honest_range(self):
        # The guarantee, swept: with liars a strict minority, the agreed
        # offset always lies within the range the honest servers themselves
        # reported. Deterministic seed so a failure is reproducible.
        # This pins the median invariant only -- it stays green even with
        # the corroboration gate deleted -- not corroboration itself.
        import random

        rng = random.Random(11)
        checked = 0
        for _ in range(4000):
            n = rng.choice([3, 4, 5, 6, 7])
            quorum = n // 2 + 1
            liars = rng.randint(1, (n - 1) // 2)
            honest = [rng.uniform(-0.4, 0.4) for _ in range(n - liars)]
            sources = [
                Source(o, rng.choice([0.01, 0.05, 0.3, 0.9]), f"H{i}")
                for i, o in enumerate(honest)
            ]
            sources += [
                Source(rng.uniform(-1.5, 1.5), rng.choice([0.01, 0.05, 0.3, 0.9]), f"L{j}")
                for j in range(liars)
            ]
            result = agree(sources, quorum, 1.0)
            if result is None:
                continue
            checked += 1
            assert min(honest) - 1e-12 <= result.offset <= max(honest) + 1e-12
        assert checked > 500  # the sweep must actually exercise the rule

    def test_identical_honest_precision_admits_no_skew(self):
        # The bound's other half: when every honest server declares the same
        # half-width there is no tighter overlap for a liar to manufacture,
        # and a single liar cannot move the result at all.
        worst = 0.0
        for xi in range(1, 201):
            result = agree(
                [
                    Source(0.0, 0.05, "honest-a"),
                    Source(0.0, 0.05, "honest-b"),
                    Source(xi / 100.0, 0.05, "liar"),
                ],
                quorum=2,
                max_half_s=1.0,
            )
            if result is not None:
                worst = max(worst, abs(result.offset))
        assert worst == pytest.approx(0.0, abs=1e-9)
