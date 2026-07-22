"""Protocol-agnostic consensus primitives.

Both the multi-NTP and multi-Roughtime channels build intervals their own
way and then agree an offset here via :func:`agree`: every source past a
width bound is counted, the offset is the median of the counted sources'
own reported offsets, and that value must be corroborated by a quorum of
them. :func:`marzullo`, Marzullo's interval-intersection algorithm, remains
a public export — it has been importable from here since v0.1.0 — but
:func:`agree` no longer calls it, and no interval-overlap step decides the
offset.
"""

from __future__ import annotations

import math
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

    .. note::
       This no longer decides the consensus offset — :func:`agree` does, and
       does not call this function. Interval intersection selects by overlap
       count, and overlap count is shapeable by any source that chooses its
       own width, which let a lying server evict a precise honest server from
       the counted set. Retained because it has been a public import path
       since v0.1.0, and because the intersection itself is still correct.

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
        offset: The agreed offset — the median of every counted source's
            reported offset.
        backers: Labels of the sources whose own interval contains ``offset``.
            These are the servers that vouch for the answer; a bridging server
            cannot be among them, which is what makes corroboration work.
        counted: Labels of the sources that passed the width gate and entered
            the median. There is deliberately no narrower "survivor" set —
            selecting one by interval overlap let a lying server choose which
            honest servers were heard. A strict minority of ``counted`` lying
            cannot move ``offset`` outside the range the honest members of
            ``counted`` reported — but if the width gate itself dropped an
            honest source, the honest members of ``counted`` may no longer be
            a majority of it, and the guarantee weakens accordingly.
    """

    offset: float
    backers: tuple[str, ...]
    counted: tuple[str, ...]


def agree(
    sources: Sequence[Source], quorum: int, max_half_s: float
) -> Agreement | None:
    """Agree an offset from disagreeing sources, or ``None`` if they cannot.

    Three steps, two of which can reject:

    1. **Width bound** *(gate)* — drop any source whose offset is not finite
       (``nan`` or ``inf``) or whose half-width is not in
       ``[0, max_half_s]``. Limits how far one server can reach.
    2. **Median** *(combine, never rejects)* — the offset is the median of
       every kept source's own reported offset. The median is robust to a
       strict minority, so a lying server contributes exactly one value and
       cannot move the result outside the range the honest *kept* sources
       reported. That guarantee is over the kept set, not every honest
       source that answered: if the width bound drops an honest source, the
       honest sources remaining in ``kept`` may no longer be a majority of
       it, and the guarantee weakens accordingly.
    3. **Corroboration** *(gate)* — the median must lie inside at least
       ``quorum`` kept sources' own intervals, endpoints included. A server
       that bridges two honest servers is counted, but the value it
       manufactures lands inside neither of theirs, so it cannot supply the
       backing the round needs.

    There is deliberately **no survivor-selection step**. Selecting a subset by
    interval overlap — which is what :func:`marzullo` computes — let a lying
    server shape which honest servers were heard: a tight claim near a wide
    honest server's edge evicted a precise honest server, and two liars could
    build a region of strictly greater overlap that did the same. Counting
    everyone past the width gate removes that lever entirely.

    Args:
        sources: One entry per responding server.
        quorum: How many must back the value for the round to stand.
        max_half_s: Upper bound on a source's interval half-width.

    Returns:
        The :class:`Agreement`, or ``None`` when a gate is not satisfied. Never
        raises — "no consensus" is a return value, and callers map it onto
        their own exception type.
    """
    kept = [s for s in sources if math.isfinite(s.offset) and 0.0 <= s.half <= max_half_s]
    if len(kept) < max(quorum, 1):
        return None

    offset = median([s.offset for s in kept])

    backers = [s for s in kept if s.interval.lo <= offset <= s.interval.hi]
    if len(backers) < quorum:
        return None

    return Agreement(
        offset=offset,
        backers=tuple(s.label for s in backers),
        counted=tuple(s.label for s in kept),
    )
