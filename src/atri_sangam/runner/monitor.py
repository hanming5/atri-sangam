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
from ..exceptions import CollectorError, CollectorTimeout, NmeaParseError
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
        wwvb_collector: Optional collector whose ``collect()`` returns a WWVB time
            Sample. ``None`` disables WWVB polling.
        roughtime_collector: Optional collector whose ``collect()`` returns a
            Roughtime time-offset Sample. ``None`` disables Roughtime polling.
        publisher: Optional :class:`~atri_sangam.runner.publisher.StatusPublisher`.
            When given, channel status and applied thresholds are published to
            the store on each staleness sweep. ``None`` disables publishing.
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
        wwvb_collector=None,
        roughtime_collector=None,
        cn0_collector=None,
        publisher=None,
        config: RunnerConfig = RunnerConfig(),
        time_func: Callable[[], float] = time.time,
    ) -> None:
        self._engine = engine
        self._source = source
        self._gps = gps_factory
        self._holdover = holdover
        self._ntp = ntp_collector
        self._wwvb = wwvb_collector
        self._roughtime = roughtime_collector
        self._cn0 = cn0_collector
        self._publisher = publisher
        self._config = config
        self._time = time_func
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.source_exhausted = threading.Event()
        self.wwvb_exhausted = threading.Event()

    # -- step bodies (unit-tested directly) -----------------------------
    def _nmea_step(self, line: str, local_unix_time: float) -> None:
        """Ingest one NMEA line and update the derived holdover channel.

        Lines are dispatched by sentence type: GSV feeds the C/N0-spread
        collector, everything else takes the RMC fix path.
        """
        if line.split(",", 1)[0].endswith("GSV"):
            self._cn0_step(line, local_unix_time)
            return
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

    def _cn0_step(self, line: str, local_unix_time: float) -> None:
        """Feed one GSV sentence to the C/N0 collector; ingest any closed cycle."""
        if self._cn0 is None:
            return
        samples = self._cn0.feed(line, local_unix_time)
        if not samples:
            return
        with self._lock:
            for sample in samples:
                self._engine.ingest(sample)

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

    def _roughtime_step(self) -> None:
        """Poll Roughtime once and ingest the verified-time sample(s).

        Handles both collector shapes: the single-server collector returns one
        ``Sample``, the consensus collector a list. A failed consensus round
        may still carry integrity samples on its exception — chiefly the count
        of servers that failed verification, which is exactly the evidence
        worth persisting when a round fails.
        """
        if self._roughtime is None:
            return
        try:
            result = self._roughtime.collect()
        except CollectorError as exc:  # timeout, verification, or consensus failure
            logger.warning("Roughtime poll failed: %s", exc)
            evidence = getattr(exc, "samples", ())
            if evidence:
                with self._lock:
                    for sample in evidence:
                        self._engine.ingest(sample)
            return
        samples = result if isinstance(result, list) else [result]
        with self._lock:
            for sample in samples:
                self._engine.ingest(sample)

    def _staleness_step(self, now: float) -> None:
        """Sweep for silent channels, then publish state for viewers.

        Publishing rides this sweep because it already runs on a cadence and
        already holds the lock that guards every engine and store touch. A
        transition therefore reaches the dashboard within one staleness period.
        """
        with self._lock:
            self._engine.check_staleness(now)
            if self._publisher is not None:
                self._publisher.publish(self._engine.status())

    def _wwvb_step(self) -> None:
        """Read one WWVB frame and ingest it; swallow transient collector errors.

        Lets ``CollectorTimeout`` (edge stream ended) propagate so the loop can
        exit; other collector errors (a bad frame) are logged and skipped.
        """
        if self._wwvb is None:
            return
        try:
            sample = self._wwvb.collect()
        except CollectorTimeout:
            raise
        except CollectorError as exc:
            logger.warning("WWVB read failed: %s", exc)
            return
        with self._lock:
            self._engine.ingest(sample)

    # -- thread loops ---------------------------------------------------
    def _nmea_loop(self) -> None:
        try:
            if self._source is None:
                return
            epoch_time: float | None = None
            for line in self._source.lines():
                if self._stop.is_set():
                    break
                # One clock read per epoch: an RMC (the fix) opens a new epoch;
                # the GSV sentences that follow it share that timestamp, so all
                # of a frame's channels are stamped consistently.
                if epoch_time is None or line.split(",", 1)[0].endswith("RMC"):
                    epoch_time = self._time()
                self._nmea_step(line, epoch_time)
        except Exception:  # noqa: BLE001 - one dead source must not kill the process
            logger.exception("NMEA reader thread crashed")
        finally:
            self.source_exhausted.set()

    def _ntp_loop(self) -> None:
        while not self._stop.is_set():
            self._ntp_step()
            self._stop.wait(self._config.ntp_poll_s)

    def _roughtime_loop(self) -> None:
        while not self._stop.is_set():
            self._roughtime_step()
            self._stop.wait(self._config.roughtime_poll_s)

    def _staleness_loop(self) -> None:
        while not self._stop.wait(self._config.staleness_check_s):
            self._staleness_step(self._time())

    def _wwvb_loop(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    self._wwvb_step()
                except CollectorTimeout:
                    break  # edge stream ended
        except Exception:  # noqa: BLE001 - one dead reader must not kill the process
            logger.exception("WWVB reader thread crashed")
        finally:
            self.wwvb_exhausted.set()

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        """Spawn the reader/poller/staleness threads (non-blocking)."""
        self._stop.clear()
        self.source_exhausted.clear()
        self.wwvb_exhausted.clear()
        self._threads = [threading.Thread(target=self._nmea_loop, name="nmea", daemon=True)]
        if self._ntp is not None:
            self._threads.append(
                threading.Thread(target=self._ntp_loop, name="ntp", daemon=True)
            )
        if self._wwvb is not None:
            self._threads.append(
                threading.Thread(target=self._wwvb_loop, name="wwvb", daemon=True)
            )
        if self._roughtime is not None:
            self._threads.append(
                threading.Thread(target=self._roughtime_loop, name="roughtime", daemon=True)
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
            self._source.close()  # unblock a blocking source read (socket/serial: safe)
        # Deliberately do NOT close the WWVB collector here. Unlike a socket or
        # serial fd, closing a file-backed reader (a plain file object wrapping
        # a FIFO) from another thread while the WWVB thread is blocked in
        # readline() does not interrupt that read — it instead blocks the
        # caller (us) on the buffered-reader lock, hanging shutdown. The WWVB
        # thread is a daemon; the join(timeout=...) below plus process exit on
        # SIGINT/SIGTERM are the backstop, same contract already accepted for
        # gpsd/serial sources.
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
