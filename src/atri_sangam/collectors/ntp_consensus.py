"""Multi-server NTP consensus — a fault-tolerant time channel.

Polls several NTP servers and agrees a robust clock offset via
:func:`~atri_sangam.collectors.consensus.agree`: every server whose interval
half-width is within bounds is counted, the offset is the median of their own
reported offsets, and that value must be corroborated by a quorum of them.
No subset is selected by interval overlap — doing so let a lying server
choose which honest servers were heard.

An SNTP interval is ``offset ± delay/2``, and ``delay`` is *measured*
round-trip time — a quantity anyone able to pace a server's replies
controls. That is why the half-width is bounded, and why it is never
allowed to weight the result: a server that answers quickly must not
thereby out-vote one on a slow link. The spread between servers is exposed
as a second integrity signal.

Spec: ``openspec/specs/ntp-consensus/spec.md``.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Callable, Sequence

from ..exceptions import CollectorTimeout, ConfigError, NtpConsensusError, NtpQueryError
from ..models import CH_NTP_SPREAD, CH_NTP_TIME, Sample
# Re-exported: the Marzullo core moved to the shared module, but this has been
# its public import path since v0.1.0 — keep it working.
from .consensus import Interval, Source, agree, marzullo
from .ntp import SntpClient

__all__ = ["Interval", "marzullo", "MultiNtpCollector"]

logger = logging.getLogger(__name__)

# An SNTP interval's half-width is delay/2. Real paths are far under this:
# LAN under 10ms, WAN under 300ms, geostationary satellite around 700ms. A
# half-width past 1.0s means a 2s round trip -- pathological, or stalled on
# purpose to widen the interval until it bridges two honest servers.
DEFAULT_MAX_HALF_WIDTH_S = 1.0


class MultiNtpCollector:
    """Consensus adapter over several :class:`SntpClient` instances.

    Polls each client, agrees a robust offset via :func:`agree`, and emits
    two samples: the consensus ``ntp_time_offset`` and the inter-server
    ``ntp_consensus_spread``. Claimed precision no longer decides which
    servers survive — every server past the width gate is counted, and the
    offset is the median of their own reported offsets, corroborated by a
    quorum of them. A strict minority of lying servers among the counted
    servers can move the agreed offset only within the range the honest
    counted servers reported; wide disagreement surfaces on the spread
    channel regardless.

    Args:
        clients: Two or more configured SNTP clients on diverse paths.
        min_agreement: How many servers must agree for a valid round.
            Defaults to a strict majority ``len(clients) // 2 + 1``.
        max_half_width_s: Upper bound on a server's interval half-width,
            ``delay_s / 2``. Servers past it are dropped with a WARNING and
            counted nowhere — a slow link is not an attack.
        time_func: Local clock used to timestamp the emitted samples.

    Raises:
        ConfigError: Fewer than two clients, or ``min_agreement`` outside
            ``[2, len(clients)]``.
            ``max_half_width_s`` not finite and positive.
    """

    channel = CH_NTP_TIME
    spread_channel = CH_NTP_SPREAD

    def __init__(
        self,
        clients: Sequence[SntpClient],
        *,
        min_agreement: int | None = None,
        max_half_width_s: float = DEFAULT_MAX_HALF_WIDTH_S,
        time_func: Callable[[], float] = time.time,
    ) -> None:
        n = len(clients)
        if n < 2:
            raise ConfigError(f"consensus needs >= 2 servers, got {n}")
        quorum = n // 2 + 1 if min_agreement is None else min_agreement
        if not 2 <= quorum <= n:
            raise ConfigError(f"min_agreement must be in [2, {n}], got {quorum}")
        if not math.isfinite(max_half_width_s) or max_half_width_s <= 0:
            raise ConfigError(
                f"max_half_width_s must be a finite positive number, "
                f"got {max_half_width_s}"
            )
        self._clients = list(clients)
        self._min = quorum
        self._max_half_width_s = max_half_width_s
        self._time = time_func

    def collect(self) -> list[Sample]:
        """Poll all servers and emit consensus + spread samples.

        Returns:
            ``[Sample(ntp_time_offset, ...), Sample(ntp_consensus_spread, ...)]``.

        Raises:
            NtpConsensusError: Too few servers responded, or fewer than
                ``min_agreement`` agree. No sample is produced — the engine's
                staleness detection covers the gap.

        Servers whose interval half-width exceeds ``max_half_width_s`` are
        dropped with a WARNING and counted on no channel. The inline width
        check here is deliberately redundant with the one inside
        :func:`agree` — ``agree`` only reports the sources it counted, never
        the reason a source was dropped, so it cannot name the offending
        server. Do not "simplify" this check away.
        """
        offsets: list[float] = []
        sources: list[Source] = []
        responded = 0
        for client in self._clients:
            try:
                result = client.query()
            except (CollectorTimeout, NtpQueryError) as exc:
                logger.warning("NTP server dropped from consensus round: %s", exc)
                continue
            responded += 1
            if result.delay_s < 0:
                logger.warning(
                    "NTP server dropped from consensus round: negative round-trip "
                    "delay %.6fs from %s",
                    result.delay_s,
                    result.server,
                )
                continue
            half = result.delay_s / 2.0
            if half > self._max_half_width_s:
                logger.warning(
                    "NTP server %s dropped from consensus round: interval "
                    "half-width %.6fs exceeds bound %.1fs (round-trip delay "
                    "%.6fs)",
                    result.server,
                    half,
                    self._max_half_width_s,
                    result.delay_s,
                )
                continue
            offsets.append(result.offset_s)
            sources.append(Source(result.offset_s, half, result.server))

        if len(sources) < self._min:
            raise NtpConsensusError(
                f"{responded} NTP servers responded but only {len(sources)} passed "
                f"the interval-width and delay guards, need {self._min} to agree"
            )
        agreement = agree(sources, self._min, self._max_half_width_s)
        if agreement is None:
            raise NtpConsensusError(
                f"{len(sources)} servers responded but fewer than {self._min} "
                f"agree on the time"
            )
        logger.debug(
            "NTP consensus %.6fs backed by %s of %s",
            agreement.offset,
            ", ".join(agreement.backers),
            ", ".join(agreement.counted),
        )

        consensus = agreement.offset
        spread = max(abs(o - consensus) for o in offsets)
        now = self._time()
        return [
            Sample(self.channel, now, consensus),
            Sample(self.spread_channel, now, spread),
        ]
