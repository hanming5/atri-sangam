"""Protocol-agnostic consensus primitives.

Marzullo's interval-intersection algorithm is pure interval arithmetic: it
agrees a robust value from disagreeing sources without knowing what produced
them. Both the multi-NTP and multi-Roughtime channels build intervals their own
way and then intersect them here.
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import Sequence

__all__ = ["Agreement", "Interval", "Source", "agree", "marzullo"]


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


@dataclass(frozen=True, slots=True)
class Source:
    """One server's contribution to a consensus round.

    Attributes:
        offset: The clock offset this server reports, in seconds.
        half: Half-width of its confidence interval, in seconds. Derived
            from measured round-trip time (NTP) or a signed radius plus
            round-trip time (Roughtime) — in both cases a quantity the
            server influences, which is why it is bounded and why it is
            never allowed to weight the result.
        label: Server identity, for logging and diagnostics.
    """

    offset: float
    half: float
    label: str

    @property
    def interval(self) -> Interval:
        """The Marzullo interval this source claims."""
        return Interval(self.offset - self.half, self.offset + self.half)


@dataclass(frozen=True, slots=True)
class Agreement:
    """A successful consensus round.

    Attributes:
        offset: The agreed offset — the median of the survivors' offsets.
        region: The intersection that selected the survivors. Retained for
            diagnostics; it is deliberately *not* the answer.
        survivors: Labels of the sources that reached the region.
    """

    offset: float
    region: Interval
    survivors: tuple[str, ...]


def agree(
    sources: Sequence[Source], quorum: int, max_half_s: float
) -> Agreement | None:
    """Agree an offset from disagreeing sources, or ``None`` if they cannot.

    Four steps: gates 1 and 2 reject, step 3 combines, gate 4 rejects again.

    1. **Width bound** — drop any source whose offset is ``nan`` or whose
       half-width is not in ``[0, max_half_s]``. Limits how far one server
       can reach, and keeps a ``nan`` from corrupting the sweep.
    2. **Intersection** — :func:`marzullo` over the survivors' intervals.
    3. **Median** (combine, never rejects) — the offset is the median of the
       survivors' *own* offsets. A narrow interval decides *whether* a source
       survives, never *how much* it counts once it has — but survivorship
       itself is decided by the tightest-overlap region, so a liar claiming a
       tight interval near a wide honest server's edge can still evict that
       honest server from the survivor set and dominate the median. Claimed
       precision buys an attacker nothing among fellow survivors; it can still
       buy it a seat and cost a precise honest server theirs.
    4. **Corroboration** — the median must lie inside at least ``quorum``
       survivors' intervals, endpoints included. A server that bridges two
       honest servers overlaps both, but the value it manufactures lands
       inside neither of theirs, so it cannot pass this gate.

    Args:
        sources: One entry per responding server.
        quorum: How many must agree for the round to stand.
        max_half_s: Upper bound on a source's interval half-width.

    Returns:
        The :class:`Agreement`, or ``None`` when no gate is satisfied. Never
        raises — "no consensus" is a return value, and callers map it onto
        their own exception type.
    """
    kept = [s for s in sources if s.offset == s.offset and 0.0 <= s.half <= max_half_s]
    region = marzullo([s.interval for s in kept], quorum)
    if region is None:
        return None

    survivors = [
        s for s in kept if s.interval.lo <= region.hi and s.interval.hi >= region.lo
    ]
    offset = median([s.offset for s in survivors])

    backers = sum(1 for s in survivors if s.interval.lo <= offset <= s.interval.hi)
    if backers < quorum:
        return None

    return Agreement(
        offset=offset,
        region=region,
        survivors=tuple(s.label for s in survivors),
    )
