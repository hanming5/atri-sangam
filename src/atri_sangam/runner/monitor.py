"""The Monitor — orchestrates sources and collectors into the engine.

One ``threading.Lock`` guards every engine + store touch, so with
``check_same_thread=False`` on the store the whole pipeline is thread-safe by
serialization. Each thread body is a ``_step`` method, unit-tested directly
single-threaded; the threading wrapper (Task 6) only loops these.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

import logging
import signal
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
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.source_exhausted = threading.Event()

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
                # Residual against the PRE-update model, so a jump surfaces
                # before it pollutes the drift fit.
                if self._holdover.ready:
                    self._engine.ingest(
                        self._holdover.residual_sample(gps_time.timestamp, gps_time.value)
                    )
                self._holdover.update(gps_time.timestamp, gps_time.value)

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

    # -- thread loops ---------------------------------------------------
    def _nmea_loop(self) -> None:
        try:
            if self._source is None:
                return
            for line in self._source.lines():
                if self._stop.is_set():
                    break
                self._nmea_step(line, self._time())
        except Exception:  # noqa: BLE001 - one dead source must not kill the process
            logger.exception("NMEA reader thread crashed")
        finally:
            self.source_exhausted.set()

    def _ntp_loop(self) -> None:
        while not self._stop.is_set():
            self._ntp_step()
            self._stop.wait(self._config.ntp_poll_s)

    def _staleness_loop(self) -> None:
        while not self._stop.wait(self._config.staleness_check_s):
            self._staleness_step(self._time())

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        """Spawn the reader/poller/staleness threads (non-blocking)."""
        self._stop.clear()
        self.source_exhausted.clear()
        self._threads = [threading.Thread(target=self._nmea_loop, name="nmea", daemon=True)]
        if self._ntp is not None:
            self._threads.append(
                threading.Thread(target=self._ntp_loop, name="ntp", daemon=True)
            )
        self._threads.append(
            threading.Thread(target=self._staleness_loop, name="staleness", daemon=True)
        )
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        """Signal all threads to stop and join them (idempotent)."""
        self._stop.set()
        if self._source is not None:
            self._source.close()  # unblock a blocking source read
        for t in self._threads:
            t.join(timeout=self._config.join_timeout_s)
        self._threads = []

    def run_forever(self) -> None:
        """Start, install SIGINT/SIGTERM handlers, and block until stopped."""
        def _handle(_signum, _frame):
            self._stop.set()

        signal.signal(signal.SIGINT, _handle)
        signal.signal(signal.SIGTERM, _handle)
        self.start()
        try:
            self._stop.wait()
        finally:
            self.stop()
