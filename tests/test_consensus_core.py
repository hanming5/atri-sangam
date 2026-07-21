"""The Marzullo core is protocol-agnostic and reachable from both import paths."""

from __future__ import annotations

from atri_sangam.collectors.consensus import Interval, marzullo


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
