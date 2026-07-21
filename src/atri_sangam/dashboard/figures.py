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

from ..models import Alarm, ChannelStatusRecord, Sample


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


@dataclass(frozen=True, slots=True)
class Gap:
    """A span of time with no data — silence rendered as presence."""

    start: float
    end: float


def staleness_gap(status: ChannelStatusRecord, now: float) -> Gap | None:
    """The silent span for a channel that has gone stale.

    Absence is the one thing a line chart cannot show by drawing a line, so a
    stale channel gets its trailing gap shaded instead — the helicorder move.

    Args:
        status: A :class:`~atri_sangam.models.ChannelStatusRecord`.
        now: Right-hand edge of the plotted window.

    Returns:
        The gap, or ``None`` when the channel is not stale or never reported.
    """
    if status.status.value != "stale" or status.last_timestamp is None:
        return None
    return Gap(start=status.last_timestamp, end=now)


def alarm_marks(alarms: Sequence[Alarm]) -> dict[str, list[tuple[float, float]]]:
    """Group alarm points by the detector that raised them.

    All three detector layers are legible from data already persisted: each
    alarm carries its detector, so step, CUSUM and staleness get distinct
    marker shapes without persisting the CUSUM accumulator.

    Returns:
        Detector name -> list of ``(timestamp, value)``, in input order.
    """
    marks: dict[str, list[tuple[float, float]]] = {}
    for alarm in alarms:
        marks.setdefault(alarm.detector, []).append((alarm.timestamp, alarm.value))
    return marks


def last_agreement(
    gps: Sequence[Sample], envelope: EnvelopeSeries, tolerance: float = 0.0
) -> float | None:
    """The most recent instant GPS agreed with the consensus band.

    This is the hero number: how long since the assembly and the satellite
    constellation last told the same story.

    ``tolerance`` widens the band before the test, and passing it is normally
    required rather than optional. A site with a single independent reference —
    the common case, since holdover is always present while NTP and Roughtime
    are opt-in — produces a *zero-width* band, and GPS can never sit exactly on
    it in floating point. Callers should pass that channel's own step threshold,
    so "agreement" means the daemon's own definition of close enough rather
    than an invented one.

    Args:
        gps: GPS time-offset samples, ascending.
        envelope: The consensus band.
        tolerance: Half-width added to each side of the band before testing.

    Returns:
        That timestamp, or ``None`` if GPS never agreed (or there is no band).
    """
    if not envelope.timestamps or not gps:
        return None
    latest: float | None = None
    cursor = 0
    for sample in gps:
        while (
            cursor + 1 < len(envelope.timestamps)
            and envelope.timestamps[cursor + 1] <= sample.timestamp
        ):
            cursor += 1
        if envelope.timestamps[cursor] > sample.timestamp:
            continue  # the band had not started yet
        if (envelope.low[cursor] - tolerance
                <= sample.value
                <= envelope.high[cursor] + tolerance):
            latest = sample.timestamp
    return latest


# Severity order for the headline verdict. Silence outranks a firing alarm for
# the same reason it does in the engine: a channel that has stopped reporting
# is the more actionable condition.
_SEVERITY = {"ok": 0, "alarm": 1, "stale": 2}


def worst_status(statuses: Sequence[ChannelStatusRecord]) -> str:
    """The most severe channel status, for the headline verdict.

    Returns:
        ``"stale"``, ``"alarm"``, ``"ok"``, or ``"unknown"`` when no channel
        has reported yet.
    """
    if not statuses:
        return "unknown"
    return max((s.status.value for s in statuses), key=lambda v: _SEVERITY.get(v, 0))
