"""Multi-server Roughtime consensus — a fault-tolerant *verified* time channel.

A single Roughtime server's response is signed, so it cannot be forged in
flight — but a compromised or simply wrong server still lies unchallenged, and
one unreachable server takes the channel down. Polling several servers and
agreeing by majority reduces reliance on any single point of trust.

The false-quorum attack, where one malicious server signs an oversized
uncertainty to bridge two honest, genuinely-disagreeing clusters, is closed:
the derived half-width is bounded by ``max_half_width_s`` (see below), the
agreed offset is the median of every counted server's own offset so a wide
claimed uncertainty cannot outweigh a fellow server, and that median must
still be corroborated by a quorum of counted servers' own intervals — which
a bridging server, by construction, cannot satisfy.

A *tight* claimed uncertainty once mattered too: it decided which servers
survived a Marzullo intersection, so a liar signing a near-zero radius near
a wide honest server's edge could evict that honest server. That selection
step is gone — every server past the width bound is counted — so a signed
radius no longer buys a seat or costs an honest server theirs.

Roughtime gives consensus a better input than NTP does: each response carries
``RADI``, an uncertainty the server *signs for*, rather than an interval
inferred from round-trip time alone.

Each server's Marzullo interval half-width is ``radius_s + rtt / 2.0``, and is
bounded directly by ``max_half_width_s``. ``max_radius_s`` remains a check on
the *signed* claim, which is a different assertion: one is cryptographic, the
other is arithmetic on what arrived. Bounding the derived width here removes
the former dependence on :class:`~atri_sangam.collectors.roughtime.RoughtimeClient`'s
socket timeout, where raising a value in another module silently widened this
one.

Spec: ``openspec/specs/roughtime-time/spec.md``.
"""

from __future__ import annotations

import logging
import math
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
# Re-exported: the Marzullo core moved to the shared module, but this has been
# its public import path since v0.1.0 — keep it working.
from .consensus import Interval, Source, agree, marzullo
from .roughtime import RoughtimeClient

__all__ = ["Interval", "marzullo", "MultiRoughtimeCollector"]

logger = logging.getLogger(__name__)

# Honest Roughtime servers publish uncertainties in the milliseconds-to-low-
# seconds range. RADI arrives as an unbounded uint32 of microseconds (up to
# ~4295s), and a server's Marzullo interval is sized directly by it -- an
# unbounded radius would let one malicious server's interval overlap every
# other server and manufacture a quorum that should not exist. Bounding the
# signed claim here raises the cost of that attack; max_half_width_s below
# bounds the derived interval and, together with agree()'s median-plus-
# corroboration gates, closes it. This is the documented default; operators
# with an unusual server population can override it per instance via
# ``max_radius_s``.
DEFAULT_MAX_RADIUS_S = 10.0

# Bounds the DERIVED interval, radius_s + rtt/2, where max_radius_s bounds
# only the signed claim. Real servers customarily sign a 1s RADI, so a
# tighter bound would reject honest servers every round. This replaces
# "max_radius_s + timeout_s / 2" as the effective width bound, removing a
# coupling to a socket timeout configured in another module.
DEFAULT_MAX_HALF_WIDTH_S = 2.0


class MultiRoughtimeCollector:
    """Consensus adapter over several :class:`RoughtimeClient` instances.

    Polls each client, agrees a robust offset via :func:`agree`, and emits
    the consensus offset, the inter-server spread, and a count of servers that
    failed cryptographic verification this round.

    Args:
        clients: Two or more configured Roughtime clients, each with its own
            long-term Ed25519 key.
        min_agreement: How many servers must agree for a valid round. Defaults
            to a strict majority ``len(clients) // 2 + 1``.
        max_radius_s: Upper bound on a server's signed RADI uncertainty;
            responses claiming more are dropped as implausible. Defaults to
            :data:`DEFAULT_MAX_RADIUS_S`. This bounds the *signed claim*,
            distinct from ``max_half_width_s``, which bounds the *derived*
            interval (``radius_s + rtt / 2``). At the documented defaults the
            width bound is tighter and subsumes it, so ``max_radius_s`` only
            bites when an operator raises ``max_half_width_s`` above it. A
            server must pass *both* gates, so raising ``max_half_width_s``
            alone can never admit a server whose signed radius exceeds
            ``max_radius_s`` — both must be raised. The radius gate runs
            first in :meth:`collect`, which decides only *which* WARNING is
            emitted for a server that fails both; that ordering is what an
            operator reading logs will see, and is why a ``max_half_width_s``
            raised above ``max_radius_s`` logs a WARNING at construction time
            rather than raising — the combination is useless, not invalid.
        max_half_width_s: Upper bound on the derived interval half-width,
            ``radius_s + rtt / 2``. Dropped servers are logged at WARNING and
            NOT counted as verification failures — a wide interval is not a
            cryptographic failure.
        time_func: Local clock used to timestamp the emitted samples.

    Raises:
        ConfigError: Fewer than two clients, ``min_agreement`` outside
            ``[2, len(clients)]``, or ``max_radius_s`` or ``max_half_width_s``
            not finite and positive.
    """

    channel = CH_ROUGHTIME_TIME
    spread_channel = CH_ROUGHTIME_SPREAD
    verify_fail_channel = CH_ROUGHTIME_VERIFY_FAIL

    def __init__(
        self,
        clients: Sequence[RoughtimeClient],
        *,
        min_agreement: int | None = None,
        max_radius_s: float = DEFAULT_MAX_RADIUS_S,
        max_half_width_s: float = DEFAULT_MAX_HALF_WIDTH_S,
        time_func: Callable[[], float] = time.time,
    ) -> None:
        n = len(clients)
        if n < 2:
            raise ConfigError(f"consensus needs >= 2 Roughtime servers, got {n}")
        quorum = n // 2 + 1 if min_agreement is None else min_agreement
        if not 2 <= quorum <= n:
            raise ConfigError(f"min_agreement must be in [2, {n}], got {quorum}")
        if not math.isfinite(max_radius_s) or max_radius_s <= 0:
            raise ConfigError(f"max_radius_s must be a finite positive number, got {max_radius_s}")
        if not math.isfinite(max_half_width_s) or max_half_width_s <= 0:
            raise ConfigError(
                f"max_half_width_s must be a finite positive number, "
                f"got {max_half_width_s}"
            )
        if max_half_width_s > max_radius_s:
            # Useless rather than invalid: collect() checks radius first, so a
            # server past max_radius_s is dropped before the wider width bound
            # is ever consulted. Warn instead of raising -- this library does
            # not otherwise refuse a configuration merely for being pointless.
            logger.warning(
                "roughtime max_half_width_s %.1fs exceeds max_radius_s %.1fs, so "
                "the signed-radius check rejects first and the wider width bound "
                "cannot take effect; raise max_radius_s too",
                max_half_width_s,
                max_radius_s,
            )
        self._clients = list(clients)
        self._min = quorum
        self._max_radius_s = max_radius_s
        self._max_half_width_s = max_half_width_s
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
        sources: list[Source] = []
        verify_failures = 0
        verified = 0

        for client in self._clients:
            try:
                result = client.query()
            except (CollectorTimeout, RoughtimeTransportError) as exc:
                # Unreachable is noise, not evidence. Caught before the
                # RoughtimeError base below, so an outage never reaches the
                # verification counter.
                logger.warning(
                    "Roughtime server %s dropped from consensus round: %s",
                    client.server,
                    exc,
                )
                continue
            except RoughtimeError as exc:
                # A response that fails verification means something between us
                # and that key is wrong: a compromised server, a stale trust
                # anchor, or an active attacker. Never log this as routine.
                verify_failures += 1
                logger.error(
                    "Roughtime server %s FAILED VERIFICATION, dropped: %s",
                    client.server,
                    exc,
                )
                continue
            verified += 1

            t0, t1 = result.local_send_s, result.local_recv_s
            if t0 is None or t1 is None:  # pragma: no cover - client always stamps
                logger.warning(
                    "Roughtime result from %s missing local timestamps, dropped",
                    client.server,
                )
                continue
            rtt = t1 - t0
            if rtt < 0:
                logger.warning(
                    "Roughtime server %s dropped from consensus round: negative "
                    "round-trip time %.6fs (local clock stepped mid-exchange)",
                    client.server,
                    rtt,
                )
                continue
            if result.radius_s > self._max_radius_s:
                logger.warning(
                    "Roughtime server %s dropped from consensus round: implausible "
                    "radius %.6fs exceeds sanity bound %.1fs",
                    client.server,
                    result.radius_s,
                    self._max_radius_s,
                )
                continue

            # RADI is the uncertainty the server signed for; it knows nothing
            # about time spent in flight. Adding rtt/2 makes a slow path widen
            # its interval rather than falsely disagree with a fast one.
            centre = result.midpoint_unix_s - (t0 + t1) / 2.0
            half = result.radius_s + rtt / 2.0
            if half > self._max_half_width_s:
                logger.warning(
                    "Roughtime server %s dropped from consensus round: interval "
                    "half-width %.6fs exceeds bound %.1fs (radius %.6fs, rtt "
                    "%.6fs). Not a verification failure.",
                    client.server,
                    half,
                    self._max_half_width_s,
                    result.radius_s,
                    rtt,
                )
                continue
            offsets.append(centre)
            sources.append(Source(centre, half, client.server))

        now = self._time()
        fail_sample = Sample(self.verify_fail_channel, now, float(verify_failures))

        if len(sources) < self._min:
            raise RoughtimeConsensusError(
                f"{verified} Roughtime servers verified but only {len(sources)} passed "
                f"the radius, width and RTT guards, need {self._min} to agree "
                f"({verify_failures} failed verification)",
                samples=(fail_sample,),
            )
        agreement = agree(sources, self._min, self._max_half_width_s)
        if agreement is None:
            raise RoughtimeConsensusError(
                f"{len(sources)} Roughtime servers verified but fewer than "
                f"{self._min} agree on the time",
                samples=(fail_sample,),
            )
        logger.debug(
            "Roughtime consensus %.6fs backed by %s of %s",
            agreement.offset,
            ", ".join(agreement.backers),
            ", ".join(agreement.counted),
        )

        consensus = agreement.offset
        spread = max(abs(o - consensus) for o in offsets)
        return [
            Sample(self.channel, now, consensus),
            Sample(self.spread_channel, now, spread),
            fail_sample,
        ]
