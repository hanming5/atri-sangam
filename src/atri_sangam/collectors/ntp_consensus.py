"""Multi-server NTP consensus — a Byzantine-tolerant time channel.

Polls several NTP servers and agrees a robust clock offset via Marzullo's
interval-intersection algorithm, so a minority of lying or malfunctioning
servers cannot skew the result. The spread between servers is exposed as a
second integrity signal.

Spec: ``openspec/specs/ntp-consensus/spec.md``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable, Sequence

from ..exceptions import CollectorTimeout, ConfigError, NtpConsensusError, NtpQueryError
from ..models import CH_NTP_SPREAD, CH_NTP_TIME, Sample
from .ntp import SntpClient

logger = logging.getLogger(__name__)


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


class MultiNtpCollector:
    """Consensus adapter over several :class:`SntpClient` instances.

    Polls each client, agrees a robust offset via :func:`marzullo`, and emits
    two samples: the consensus ``ntp_time_offset`` and the inter-server
    ``ntp_consensus_spread``. A minority of falsetickers cannot move the
    consensus; wide disagreement surfaces on the spread channel.

    Args:
        clients: Two or more configured SNTP clients on diverse paths.
        min_agreement: How many servers must agree for a valid round.
            Defaults to a strict majority ``len(clients) // 2 + 1``.
        time_func: Local clock used to timestamp the emitted samples.

    Raises:
        ConfigError: Fewer than two clients, or ``min_agreement`` outside
            ``[2, len(clients)]``.
    """

    channel = CH_NTP_TIME
    spread_channel = CH_NTP_SPREAD

    def __init__(
        self,
        clients: Sequence[SntpClient],
        *,
        min_agreement: int | None = None,
        time_func: Callable[[], float] = time.time,
    ) -> None:
        n = len(clients)
        if n < 2:
            raise ConfigError(f"consensus needs >= 2 servers, got {n}")
        agree = n // 2 + 1 if min_agreement is None else min_agreement
        if not 2 <= agree <= n:
            raise ConfigError(f"min_agreement must be in [2, {n}], got {agree}")
        self._clients = list(clients)
        self._min = agree
        self._time = time_func

    def collect(self) -> list[Sample]:
        """Poll all servers and emit consensus + spread samples.

        Returns:
            ``[Sample(ntp_time_offset, ...), Sample(ntp_consensus_spread, ...)]``.

        Raises:
            NtpConsensusError: Too few servers responded, or fewer than
                ``min_agreement`` agree. No sample is produced — the engine's
                staleness detection covers the gap.
        """
        offsets: list[float] = []
        intervals: list[Interval] = []
        for client in self._clients:
            try:
                result = client.query()
            except (CollectorTimeout, NtpQueryError) as exc:
                logger.warning("NTP server dropped from consensus round: %s", exc)
                continue
            if result.delay_s < 0:
                logger.warning(
                    "NTP server dropped from consensus round: negative round-trip "
                    "delay %.6fs from %s",
                    result.delay_s,
                    result.server,
                )
                continue
            offsets.append(result.offset_s)
            half = result.delay_s / 2.0
            intervals.append(Interval(result.offset_s - half, result.offset_s + half))

        if len(intervals) < self._min:
            raise NtpConsensusError(
                f"only {len(intervals)} NTP servers responded, need {self._min} to agree"
            )
        agreed = marzullo(intervals, self._min)
        if agreed is None:
            raise NtpConsensusError(
                f"{len(intervals)} servers responded but fewer than {self._min} "
                f"agree on the time"
            )

        consensus = agreed.midpoint
        spread = max(abs(o - consensus) for o in offsets)
        now = self._time()
        return [
            Sample(self.channel, now, consensus),
            Sample(self.spread_channel, now, spread),
        ]
