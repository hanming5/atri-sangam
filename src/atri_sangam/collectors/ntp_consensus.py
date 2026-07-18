"""Multi-server NTP consensus — a Byzantine-tolerant time channel.

Polls several NTP servers and agrees a robust clock offset via Marzullo's
interval-intersection algorithm, so a minority of lying or malfunctioning
servers cannot skew the result. The spread between servers is exposed as a
second integrity signal.

Spec: ``openspec/specs/ntp-consensus/spec.md``.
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
        edges.append((iv.lo, -1))  # interval start
        edges.append((iv.hi, +1))  # interval end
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

    if best < quorum:
        return None
    return min(best_intervals, key=lambda iv: iv.hi - iv.lo)
