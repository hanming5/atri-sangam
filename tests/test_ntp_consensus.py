"""Multi-NTP consensus tests — pure Marzullo logic + offline collector."""

from __future__ import annotations

import pytest

from atri_sangam.collectors.ntp_consensus import Interval, marzullo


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
