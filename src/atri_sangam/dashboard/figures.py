"""Pure computation behind the dashboard's figures.

Every function here maps store records to plain numbers. Nothing imports Plotly
or Dash, so the visual decisions are unit-testable without the ``[dashboard]``
extra and without a browser — the same discipline the collectors follow.

Spec: ``docs/superpowers/specs/2026-07-21-dashboard-visual-design.md``.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Mapping, Sequence

from ..models import Sample


@dataclass(frozen=True, slots=True)
class EnvelopeSeries:
    """The consensus of the independent time references, over time.

    Attributes:
        timestamps: Union of every contributing sample time, ascending.
        low: Minimum across references at each timestamp.
        high: Maximum across references at each timestamp.
        median: Median across references at each timestamp.
    """

    timestamps: list[float]
    low: list[float]
    high: list[float]
    median: list[float]


def consensus_envelope(
    series_by_channel: Mapping[str, Sequence[Sample]],
) -> EnvelopeSeries:
    """Bound the independent time references at every instant they were read.

    Uses step interpolation: at time ``t`` a channel contributes its most recent
    sample at or before ``t``. That is the honest reading of a time reference —
    its last measurement holds until the next one — and it invents no
    intermediate values, which linear interpolation would. A channel contributes
    nothing before its first sample, so the band narrows as references come
    online rather than pretending they were always present.

    Args:
        series_by_channel: Samples per independent reference channel, each
            ascending in time.

    Returns:
        An :class:`EnvelopeSeries`; empty when there is nothing to bound.
    """
    ordered = {ch: list(s) for ch, s in series_by_channel.items() if s}
    if not ordered:
        return EnvelopeSeries([], [], [], [])

    timestamps = sorted({sample.timestamp for s in ordered.values() for sample in s})
    cursors = {ch: 0 for ch in ordered}
    held: dict[str, float] = {}

    low: list[float] = []
    high: list[float] = []
    median: list[float] = []
    for t in timestamps:
        for ch, samples in ordered.items():
            i = cursors[ch]
            while i < len(samples) and samples[i].timestamp <= t:
                held[ch] = samples[i].value
                i += 1
            cursors[ch] = i
        live = list(held.values())
        low.append(min(live))
        high.append(max(live))
        median.append(statistics.median(live))
    return EnvelopeSeries(timestamps, low, high, median)
