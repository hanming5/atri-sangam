"""The Monitor — orchestrates sources and collectors into the engine.

One ``threading.Lock`` guards every engine + store touch, so with
``check_same_thread=False`` on the store the whole pipeline is thread-safe by
serialization. Each thread body is a ``_step`` method, unit-tested directly
single-threaded; the threading wrapper (Task 6) only loops these.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from ..collectors.gps import GpsSampleFactory
from ..collectors.holdover import HoldoverModel
from ..discrepancy.engine import DiscrepancyEngine
from ..exceptions import CollectorError, NmeaParseError
from ..models import CH_GPS_TIME
from .config import RunnerConfig
from .sources import NmeaSource

logger = logging.getLogger(__name__)


class Monitor:
    """Continuously feed NMEA + NTP + holdover + staleness into the engine.

    Args:
        engine: The :class:`DiscrepancyEngine` (optionally store-backed).
        source: An :class:`NmeaSource` (may be ``None`` for step-only tests).
        gps_factory: Transforms RMC lines into residual samples.
        holdover: Local-clock holdover model, driven off the GPS time offset.
        ntp_collector: Optional collector whose ``collect()`` returns a
            ``Sample`` or ``list[Sample]``. ``None`` disables NTP polling.
        config: Cadences and shutdown timeout.
        time_func: Clock for sample/staleness timestamps (injectable).
    """

    def __init__(
        self,
        engine: DiscrepancyEngine,
        source: NmeaSource | None,
        gps_factory: GpsSampleFactory,
        holdover: HoldoverModel,
        *,
        ntp_collector=None,
        config: RunnerConfig = RunnerConfig(),
        time_func: Callable[[], float] = time.time,
    ) -> None:
        self._engine = engine
        self._source = source
        self._gps = gps_factory
        self._holdover = holdover
        self._ntp = ntp_collector
        self._config = config
        self._time = time_func
        self._lock = threading.Lock()

    # -- step bodies (unit-tested directly) -----------------------------
    def _nmea_step(self, line: str, local_unix_time: float) -> None:
        """Ingest one NMEA line and update the derived holdover channel."""
        try:
            samples = self._gps.samples_from_rmc(line, local_unix_time)
        except NmeaParseError as exc:  # covers checksum errors too (subclass)
            logger.warning("dropping bad NMEA line: %s", exc)
            return
        with self._lock:
            for sample in samples:
                self._engine.ingest(sample)
            gps_time = next((s for s in samples if s.channel == CH_GPS_TIME), None)
            if gps_time is not None:
                # Update the holdover model first, then compute residual against
                # the now-ready model if it has enough points.
                self._holdover.update(gps_time.timestamp, gps_time.value)
                if self._holdover.ready:
                    self._engine.ingest(
                        self._holdover.residual_sample(gps_time.timestamp, gps_time.value)
                    )

    def _ntp_step(self) -> None:
        """Poll NTP once and ingest the resulting sample(s)."""
        if self._ntp is None:
            return
        try:
            result = self._ntp.collect()
        except CollectorError as exc:  # timeout, query error, or consensus error
            logger.warning("NTP poll failed: %s", exc)
            return
        samples = result if isinstance(result, list) else [result]
        with self._lock:
            for sample in samples:
                self._engine.ingest(sample)

    def _staleness_step(self, now: float) -> None:
        """Sweep for silent channels."""
        with self._lock:
            self._engine.check_staleness(now)
