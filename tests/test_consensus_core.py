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
        # The liar is still a survivor -- it overlaps the region -- but
        # being narrow earns it one vote, not a decisive one.
        sources = [
            self._src(0.0, 0.2, "honest-a"),
            self._src(0.0, 0.2, "honest-b"),
            self._src(0.19, 0.001, "liar"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert "liar" in result.survivors
        assert result.offset == pytest.approx(0.0, abs=1e-9)

    def test_a_source_wider_than_the_bound_is_dropped(self):
        # A 5.0s half-width exceeds the 1.0s bound, so it never reaches
        # marzullo and cannot bridge anything.
        sources = [
            self._src(0.0, 0.01, "honest-a"),
            self._src(0.0, 0.01, "honest-b"),
            self._src(0.0, 5.0, "too-wide"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result is not None
        assert "too-wide" not in result.survivors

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
        assert set(result.survivors) == {"a", "b", "c"}

    def test_far_falseticker_is_excluded_from_survivors(self):
        sources = [
            self._src(5.0, 0.05, "a"),
            self._src(5.02, 0.05, "b"),
            self._src(60.0, 0.05, "liar"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert "liar" not in result.survivors
        assert result.offset == pytest.approx(5.01, abs=1e-9)

    def test_no_quorum_returns_none(self):
        sources = [self._src(0.0, 0.01, "a"), self._src(50.0, 0.01, "b")]
        assert agree(sources, quorum=2, max_half_s=1.0) is None

    def test_negative_and_nan_half_widths_are_dropped(self):
        # Callers already filter these, but agree() must be total: NaN
        # comparisons are always False, so an ungated NaN would reach
        # marzullo and corrupt the sweep.
        sources = [
            self._src(0.0, 0.01, "a"),
            self._src(0.0, 0.01, "b"),
            self._src(0.0, -1.0, "negative"),
            self._src(0.0, float("nan"), "nan"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert set(result.survivors) == {"a", "b"}

    def test_an_excluded_source_cannot_corroborate(self):
        # Corroboration counts SURVIVORS, not everyone who responded. If a
        # source Marzullo rejected could still vouch for the answer, the
        # bridging attack reopens: this round must be rejected, and is only
        # rejected because the backer count is taken over survivors.
        sources = [
            self._src(0.01, 0.25, "a"),
            self._src(-0.29, 0.18, "b"),
            self._src(0.08, 0.32, "c"),
            self._src(0.22, 0.23, "d"),
        ]
        assert agree(sources, quorum=3, max_half_s=1.0) is None

    def test_a_negative_half_width_cannot_skew_the_result(self):
        # Source.interval is un-normalised; marzullo() normalises internally.
        # A negative half-width would therefore be counted one way in the
        # sweep and judged another way in survivor selection, giving three
        # inconsistent views of one source. The lower bound prevents that.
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
        # A NaN offset would reach marzullo() and poison the endpoint sort,
        # shifting the agreed value while never appearing in survivors.
        sources = [
            self._src(0.0, 0.01, "a"),
            self._src(0.0, 0.01, "b"),
            self._src(float("nan"), 0.01, "nan-offset"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result is not None
        assert set(result.survivors) == {"a", "b"}
        assert result.offset == pytest.approx(0.0, abs=1e-9)


class TestAgreeDocumentedResiduals:
    """Pins what this design does NOT close, so it cannot drift silently.

    See "What this closes, and what it does not" in
    docs/superpowers/specs/2026-07-22-consensus-hardening-design.md.
    """

    def test_half_the_survivors_lying_moves_the_median(self):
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

    def test_a_liar_can_evict_a_precise_honest_server(self):
        # THE RESIDUAL. Marzullo returns the tightest max-count region, and
        # survivors are those overlapping it, so a liar placed near a WIDE
        # honest server's edge makes its own overlap tighter than the precise
        # honest server's -- evicting that server from the survivor set. The
        # median is over survivors only.
        #
        # The sibling sweep above holds both honest half-widths equal, which
        # makes this impossible by construction. Heterogeneous honest
        # precision is what enables it, and diverse paths produce exactly that.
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
        assert result.offset == pytest.approx(0.475, abs=1e-9)
        assert "honest-precise" not in result.survivors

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
