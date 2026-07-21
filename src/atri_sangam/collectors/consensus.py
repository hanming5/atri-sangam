"""Protocol-agnostic consensus primitives.

Marzullo's interval-intersection algorithm is pure interval arithmetic: it
agrees a robust value from disagreeing sources without knowing what produced
them. Both the multi-NTP and multi-Roughtime channels build intervals their own
way and then intersect them here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True, slots=True)
class Interval:
    """A closed confidence interval ``[lo, hi]`` on the clock offset (seconds)."""

    lo: float
    hi: float

    @property
    def midpoint(self) -> float:
        """Centre of the interval — the offset this source is reporting."""
        return (self.lo + self.hi) / 2.0


def marzullo(intervals: Sequence[Interval], quorum: int) -> Interval | None:
    """Smallest interval agreed by at least ``quorum`` of ``intervals``.

    Implements Marzullo's algorithm: sweep the interval endpoints and find the
    region of maximum overlap. Returns that region as an :class:`Interval` (the
    tightest one, if several share the maximum overlap), or ``None`` if the
    maximum overlap is below ``quorum`` — i.e. too few sources agree.
    """
    edges: list[tuple[float, int]] = []
    for iv in intervals:
        # Normalize in case an inverted interval (lo > hi) slipped through —
        # e.g. from a caller that built one off a negative round-trip delay.
        lo, hi = sorted((iv.lo, iv.hi))
        edges.append((lo, -1))  # interval start
        edges.append((hi, +1))  # interval end
    # At equal positions, starts (-1) sort before ends (+1) so that touching
    # intervals count as overlapping at the shared endpoint.
    edges.sort(key=lambda e: (e[0], e[1]))

    best = 0
    count = 0
    best_intervals: list[Interval] = []
    for i, (pos, typ) in enumerate(edges):
        count -= typ
        if typ == -1:  # a segment begins here and ends at the next edge
            seg = Interval(pos, edges[i + 1][0])
            if count > best:
                best = count
                best_intervals = [seg]
            elif count == best:
                best_intervals.append(seg)

    if best < quorum or not best_intervals:
        return None
    return min(best_intervals, key=lambda iv: iv.hi - iv.lo)
