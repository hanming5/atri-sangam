"""Multi-server Roughtime consensus — a Byzantine-tolerant *verified* time channel.

A single Roughtime server's response is signed, so it cannot be forged in
flight — but a compromised or simply wrong server still lies unchallenged, and
one unreachable server takes the channel down. Polling several servers and
agreeing by majority removes that single point of trust.

Roughtime gives consensus a better input than NTP does: each response carries
``RADI``, an uncertainty the server *signs for*, rather than an interval
inferred from round-trip time alone.

Spec: ``openspec/specs/roughtime-time/spec.md``.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Sequence

from ..exceptions import (
    CollectorTimeout,
    ConfigError,
    RoughtimeConsensusError,
    RoughtimeError,
    RoughtimeTransportError,
)
from ..models import (
    CH_ROUGHTIME_SPREAD,
    CH_ROUGHTIME_TIME,
    CH_ROUGHTIME_VERIFY_FAIL,
    Sample,
)
from .consensus import Interval, marzullo
from .roughtime import RoughtimeClient

logger = logging.getLogger(__name__)

# Honest Roughtime servers publish uncertainties in the milliseconds-to-low-
# seconds range. RADI arrives as an unbounded uint32 of microseconds (up to
# ~4295s), and a server's Marzullo interval is sized directly by it -- an
# unbounded radius would let one malicious server's interval overlap every
# other server and manufacture a quorum that should not exist.
MAX_RADIUS_S = 10.0


class MultiRoughtimeCollector:
    """Consensus adapter over several :class:`RoughtimeClient` instances.

    Polls each client, agrees a robust offset via :func:`marzullo`, and emits
    the consensus offset, the inter-server spread, and a count of servers that
    failed cryptographic verification this round.

    Args:
        clients: Two or more configured Roughtime clients, each with its own
            long-term Ed25519 key.
        min_agreement: How many servers must agree for a valid round. Defaults
            to a strict majority ``len(clients) // 2 + 1``.
        time_func: Local clock used to timestamp the emitted samples.

    Raises:
        ConfigError: Fewer than two clients, or ``min_agreement`` outside
            ``[2, len(clients)]``.
    """

    channel = CH_ROUGHTIME_TIME
    spread_channel = CH_ROUGHTIME_SPREAD
    verify_fail_channel = CH_ROUGHTIME_VERIFY_FAIL

    def __init__(
        self,
        clients: Sequence[RoughtimeClient],
        *,
        min_agreement: int | None = None,
        time_func: Callable[[], float] = time.time,
    ) -> None:
        n = len(clients)
        if n < 2:
            raise ConfigError(f"consensus needs >= 2 Roughtime servers, got {n}")
        agree = n // 2 + 1 if min_agreement is None else min_agreement
        if not 2 <= agree <= n:
            raise ConfigError(f"min_agreement must be in [2, {n}], got {agree}")
        self._clients = list(clients)
        self._min = agree
        self._time = time_func

    def collect(self) -> list[Sample]:
        """Poll all servers and emit consensus, spread, and failure-count samples.

        Returns:
            ``[Sample(roughtime_time_offset, ...),
               Sample(roughtime_consensus_spread, ...),
               Sample(roughtime_verify_failures, ...)]``.

        Raises:
            RoughtimeConsensusError: Too few servers verified, or fewer than
                ``min_agreement`` agree. No offset is produced — the engine's
                staleness detection covers the gap. The exception still carries
                the verification-failure sample, which is exactly the evidence
                that matters when a round fails.
        """
        offsets: list[float] = []
        intervals: list[Interval] = []
        verify_failures = 0

        for client in self._clients:
            try:
                result = client.query()
            except (CollectorTimeout, RoughtimeTransportError) as exc:
                # Unreachable is noise, not evidence. Caught before the
                # RoughtimeError base below, so an outage never reaches the
                # verification counter.
                logger.warning("Roughtime server dropped from consensus round: %s", exc)
                continue
            except RoughtimeError as exc:
                # A response that fails verification means something between us
                # and that key is wrong: a compromised server, a stale trust
                # anchor, or an active attacker. Never log this as routine.
                verify_failures += 1
                logger.error("Roughtime server FAILED VERIFICATION, dropped: %s", exc)
                continue

            t0, t1 = result.local_send_s, result.local_recv_s
            if t0 is None or t1 is None:  # pragma: no cover - client always stamps
                logger.warning("Roughtime result missing local timestamps, dropped")
                continue
            rtt = t1 - t0
            if rtt < 0:
                logger.warning(
                    "Roughtime server dropped from consensus round: negative "
                    "round-trip time %.6fs (local clock stepped mid-exchange)",
                    rtt,
                )
                continue
            if result.radius_s > MAX_RADIUS_S:
                logger.warning(
                    "Roughtime server dropped from consensus round: implausible "
                    "radius %.6fs exceeds sanity bound %.1fs",
                    result.radius_s,
                    MAX_RADIUS_S,
                )
                continue

            # RADI is the uncertainty the server signed for; it knows nothing
            # about time spent in flight. Adding rtt/2 makes a slow path widen
            # its interval rather than falsely disagree with a fast one.
            centre = result.midpoint_unix_s - (t0 + t1) / 2.0
            half = result.radius_s + rtt / 2.0
            offsets.append(centre)
            intervals.append(Interval(centre - half, centre + half))

        now = self._time()
        fail_sample = Sample(self.verify_fail_channel, now, float(verify_failures))

        if len(intervals) < self._min:
            raise RoughtimeConsensusError(
                f"only {len(intervals)} Roughtime servers verified, need "
                f"{self._min} to agree ({verify_failures} failed verification)",
                samples=(fail_sample,),
            )
        agreed = marzullo(intervals, self._min)
        if agreed is None:
            raise RoughtimeConsensusError(
                f"{len(intervals)} Roughtime servers verified but fewer than "
                f"{self._min} agree on the time",
                samples=(fail_sample,),
            )

        consensus = agreed.midpoint
        spread = max(abs(o - consensus) for o in offsets)
        return [
            Sample(self.channel, now, consensus),
            Sample(self.spread_channel, now, spread),
            fail_sample,
        ]
