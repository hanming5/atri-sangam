"""C/N0 spread collector — the carrier-power-uniformity spoofing tell.

Genuine sky signals show per-satellite C/N0 that varies with elevation, so a
healthy constellation has a wide C/N0 spread. A GPS simulator or spoofer
typically transmits every channel at ~equal power, collapsing the spread toward
zero. This collector assembles a GSV cycle (which spans several sentences) and
emits one :data:`~atri_sangam.models.CH_GPS_CN0_SPREAD` sample per cycle: the
population standard deviation of the tracked satellites' C/N0.

Stateful by necessity (a cycle spans messages), so it is kept separate from the
pure :class:`~atri_sangam.collectors.gps.GpsSampleFactory`.

Single-constellation assumption: cycles are keyed on ``msg_num`` only, not the
talker id, so one talker's GSV cycle is taken as *the* constellation. A
multi-GNSS receiver that interleaves ``$GPGSV`` then ``$GLGSV`` would close one
cycle per talker and emit several per-epoch samples (each a per-constellation
subset spread). Per-constellation handling is future work; for now feed a
single talker's GSV, or accept one sample per talker.

Spec: ``openspec/specs/cn0-integrity/spec.md``.
"""

from __future__ import annotations

import statistics

from ..exceptions import NmeaParseError
from ..models import CH_GPS_CN0_SPREAD, Sample
from .nmea import parse_gsv


class Cn0Collector:
    """Assemble GSV cycles and emit per-cycle C/N0 spread samples.

    Args:
        min_sats: Minimum satellites with a valid SNR required to emit a sample;
            fewer means too little of the constellation is tracked to judge
            uniformity, so the cycle is skipped (silence, left to staleness).
    """

    def __init__(self, min_sats: int = 4) -> None:
        self._min_sats = min_sats
        self._expected_count: int | None = None
        self._next_num = 1
        self._snrs: list[float] = []

    def _reset(self) -> None:
        self._expected_count = None
        self._next_num = 1
        self._snrs = []

    def feed(self, sentence: str, timestamp: float) -> list[Sample]:
        """Feed one GSV sentence; return a one-element list when a cycle closes.

        A gap or out-of-order message discards the partial cycle and resyncs on
        the next ``msg_num == 1``. A malformed sentence is dropped (partial cycle
        discarded) rather than raised, so one bad line cannot stall the channel.
        """
        try:
            msg = parse_gsv(sentence)
        except NmeaParseError:
            self._reset()
            return []

        if msg.msg_num == 1:
            # Start (or restart) a cycle.
            self._expected_count = msg.msg_count
            self._next_num = 1
            self._snrs = []
        elif self._expected_count is None or msg.msg_num != self._next_num:
            # Gap / out-of-order: drop the partial cycle and wait for a fresh one.
            self._reset()
            return []

        self._snrs.extend(s.snr_dbhz for s in msg.sats if s.snr_dbhz is not None)
        self._next_num = msg.msg_num + 1

        if msg.msg_num != self._expected_count:
            return []  # cycle still open

        snrs = self._snrs
        self._reset()
        if len(snrs) < self._min_sats:
            return []
        return [Sample(CH_GPS_CN0_SPREAD, timestamp, statistics.pstdev(snrs))]
