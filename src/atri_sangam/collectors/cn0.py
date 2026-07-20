"""C/N0 spread collector — the carrier-power-uniformity spoofing tell.

Genuine sky signals show per-satellite C/N0 that varies with elevation, so a
healthy constellation has a wide C/N0 spread. A GPS simulator or spoofer
typically transmits every channel at ~equal power, collapsing the spread toward
zero. This collector assembles a GSV cycle (which spans several sentences) and
emits one :data:`~atri_sangam.models.CH_GPS_CN0_SPREAD` sample per cycle: the
population standard deviation of the tracked satellites' C/N0.

Stateful by necessity (a cycle spans messages), so it is kept separate from the
pure :class:`~atri_sangam.collectors.gps.GpsSampleFactory`.

Multi-constellation: cycles are assembled independently per talker id, so a
multi-GNSS receiver interleaving ``$GPGSV`` and ``$GLGSV`` yields one sample per
constellation per epoch on its own channel (``gps_cn0_spread``,
``glonass_cn0_spread``, …). A GPS-only receiver produces only ``gps_cn0_spread``,
exactly as before.

Spec: ``openspec/specs/cn0-integrity/spec.md``.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from ..exceptions import NmeaParseError
from ..models import Sample
from .nmea import parse_gsv

# Talker id -> constellation slug. Unknown talkers fall back to the lowercased
# talker so no constellation is silently dropped.
_TALKER_SLUG = {
    "GP": "gps",
    "GL": "glonass",
    "GA": "galileo",
    "GB": "beidou",
    "BD": "beidou",
    "GQ": "qzss",
    "GN": "gnss",
}


def cn0_spread_channel(talker: str) -> str:
    """Channel name for a talker's C/N0 spread, e.g. ``"GL"`` -> ``glonass_cn0_spread``."""
    return f"{_TALKER_SLUG.get(talker, talker.lower())}_cn0_spread"


@dataclass
class _CycleState:
    """In-progress GSV cycle for one talker."""

    expected_count: int | None = None
    next_num: int = 1
    snrs: list[float] = field(default_factory=list)


class Cn0Collector:
    """Assemble per-talker GSV cycles and emit per-cycle C/N0 spread samples.

    Args:
        min_sats: Minimum satellites with a valid SNR required to emit a sample;
            fewer means too little of the constellation is tracked to judge
            uniformity, so the cycle is skipped (silence, left to staleness).
    """

    def __init__(self, min_sats: int = 4) -> None:
        self._min_sats = min_sats
        self._states: dict[str, _CycleState] = {}

    def feed(self, sentence: str, timestamp: float) -> list[Sample]:
        """Feed one GSV sentence; return a one-element list when a cycle closes.

        Cycles are tracked independently per talker. A gap or out-of-order
        message discards that talker's partial cycle and resyncs on its next
        ``msg_num == 1``. A malformed sentence cannot be attributed to a talker,
        so it is dropped without disturbing any in-progress cycle.
        """
        try:
            msg = parse_gsv(sentence)
        except NmeaParseError:
            return []

        state = self._states.setdefault(msg.talker, _CycleState())

        if msg.msg_num == 1:
            # Start (or restart) this talker's cycle.
            state.expected_count = msg.msg_count
            state.next_num = 1
            state.snrs = []
        elif state.expected_count is None or msg.msg_num != state.next_num:
            # Gap / out-of-order for this talker: drop its partial cycle.
            self._states.pop(msg.talker, None)
            return []

        state.snrs.extend(s.snr_dbhz for s in msg.sats if s.snr_dbhz is not None)
        state.next_num = msg.msg_num + 1

        if msg.msg_num != state.expected_count:
            return []  # cycle still open

        snrs = state.snrs
        self._states.pop(msg.talker, None)
        if len(snrs) < self._min_sats:
            return []
        return [Sample(cn0_spread_channel(msg.talker), timestamp, statistics.pstdev(snrs))]
