"""NMEA line sources for the runner.

A source is anything that yields raw NMEA sentence strings and can be closed.
The simulator source makes the whole monitor testable offline; the gpsd and
serial sources feed it from real hardware. Keeping this a narrow protocol is
what lets the ``Monitor`` stay ignorant of transport.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

import socket
import time
from typing import Iterator, Protocol, runtime_checkable

from ..exceptions import ConfigError
from ..simulators.nmea_sim import NmeaSimulator, Scenario


# Read cap per line. Comfortably above the NMEA 0183 maximum of 82 so a
# conforming sentence is never truncated, while still bounding what a stream
# that never sends a newline can make us buffer. An over-long line is truncated
# here and then refused by validate_sentence, which enforces the real limit.
MAX_LINE_BYTES = 128


@runtime_checkable
class NmeaSource(Protocol):
    """A closable stream of raw NMEA sentence lines."""

    def lines(self) -> Iterator[str]:
        """Yield NMEA sentences (each a full ``$...*CS`` string) until closed."""
        ...

    def close(self) -> None:
        """Release any underlying resource (socket, serial port). Idempotent."""
        ...


class SimulatorSource:
    """Wrap :class:`NmeaSimulator` as a finite live source (tests + demo).

    Args:
        simulator: A configured :class:`NmeaSimulator`.
        duration_s: Simulated span to emit.
        scenario: Attack/clean profile.
        rate_hz: Frames per simulated second.
        paced: When true, emit in real time — sleep so that wall-clock elapsed
            tracks simulated elapsed. The daemon needs this: it stamps samples
            with the wall clock, so an unpaced replay makes GPS-reported time
            race ahead of local time and every channel alarms on a clean
            scenario. Defaults to false so tests and demos stay fast.
        sleep: Injectable sleep (for tests).
        clock: Injectable monotonic clock (for tests).
    """

    def __init__(
        self,
        simulator: NmeaSimulator,
        duration_s: float,
        scenario: Scenario,
        *,
        rate_hz: float = 1.0,
        paced: bool = False,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        self._sim = simulator
        self._duration = duration_s
        self._scenario = scenario
        self._rate = rate_hz
        self._paced = paced
        self._sleep = sleep
        self._clock = clock

    def lines(self) -> Iterator[str]:
        """Yield the scenario's NMEA sentences, paced in real time when asked."""
        started = self._clock()
        for i, frame in enumerate(
            self._sim.frames(self._duration, self._scenario, self._rate)
        ):
            if self._paced:
                # Absolute target, not a per-frame sleep: per-frame work would
                # otherwise accumulate into drift, which is the same failure
                # this fixes, only smaller.
                delay = (started + i / self._rate) - self._clock()
                if delay > 0:
                    self._sleep(delay)
            # Pacing happens BEFORE this guard on purpose: a dropout frame
            # yields nothing but must still cost wall time, or a simulated
            # outage passes instantly and staleness never fires.
            if frame.rmc is not None:  # dropout frames are silence — staleness handles them
                yield frame.rmc
                yield from frame.gsv  # satellites-in-view cycle (C/N0 channel)

    def close(self) -> None:
        """No-op: the simulator holds no external resource."""
        pass


class GpsdSource:
    """Read raw NMEA from a local gpsd over TCP (default 2947), stdlib only.

    gpsd multiplexes JSON control objects and, when asked, NMEA sentences on
    the same stream; we request NMEA and keep only the lines that start with
    ``$``. Real-gpsd behaviour is a deployment concern — verify against a live
    gpsd once; the unit test pins the framing and the watch handshake.

    Args:
        host, port: gpsd address.
        connect: Injectable factory returning a connected socket (for tests).
        timeout_s: Socket connect/read timeout.
    """

    _WATCH = b'?WATCH={"enable":true,"nmea":true}\n'

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 2947,
        *,
        connect=None,
        timeout_s: float = 10.0,
    ) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout_s
        self._connect = connect or (
            lambda: socket.create_connection((host, port), timeout=timeout_s)
        )
        self._sock = None
        self._fp = None

    def lines(self) -> Iterator[str]:
        """Yield NMEA sentences from gpsd, skipping its JSON control objects."""
        self._sock = self._connect()
        self._sock.sendall(self._WATCH)
        self._fp = self._sock.makefile("r", encoding="ascii", errors="replace")
        # Bounded read: a stream that never sends a newline cannot make us
        # buffer without limit before the parser is ever consulted.
        for raw in iter(lambda: self._fp.readline(MAX_LINE_BYTES), ""):
            line = raw.strip()
            if line.startswith("$"):  # NMEA sentence; skip gpsd JSON control objects
                yield line

    def close(self) -> None:
        """Close the gpsd socket and its file wrapper. Idempotent."""
        for closer in (self._fp, self._sock):
            try:
                if closer is not None:
                    closer.close()
            except OSError:  # pragma: no cover - close failures are non-fatal
                pass


class SerialSource:
    """Read NMEA from a serial port via ``pyserial`` (the ``[serial]`` extra).

    ``pyserial`` is imported lazily so the stdlib-only core never depends on
    it. The handle is opened blocking (no read timeout) so ``lines()`` waits
    on the device; the Monitor stops this source by calling :meth:`close`,
    which closes the port and makes ``readline()`` return ``b""``, ending the
    generator.

    Args:
        port: Serial device path.
        baudrate: Line rate.
        open_serial: Injectable factory returning a serial-like handle
            (``readline() -> bytes``, ``close()``) for tests.

    Raises:
        ConfigError: ``pyserial`` is not installed and no ``open_serial`` was
            supplied.
    """

    def __init__(self, port: str, baudrate: int = 9600, *, open_serial=None) -> None:
        self._port = port
        self._baud = baudrate
        self._open = open_serial
        self._handle = None

    def _open_handle(self):
        if self._open is not None:
            return self._open()
        try:
            import serial  # lazy: only when actually reading a real port
        except ImportError as exc:
            raise ConfigError(
                "SerialSource requires the [serial] extra: pip install 'atri-sangam[serial]'"
            ) from exc
        return serial.Serial(self._port, self._baud, timeout=None)

    def lines(self) -> Iterator[str]:
        """Yield NMEA sentences read from the serial port, bounded per read."""
        self._handle = self._open_handle()
        # Bounded read, same reasoning as GpsdSource: pyserial inherits
        # readline(size) from io.IOBase.
        for raw in iter(lambda: self._handle.readline(MAX_LINE_BYTES), b""):
            line = raw.decode("ascii", "replace").strip()
            if line.startswith("$"):
                yield line

    def close(self) -> None:
        """Release the serial handle; makes readline() return b"" and end lines()."""
        try:
            if self._handle is not None:
                self._handle.close()
        except OSError:  # pragma: no cover - close failures are non-fatal
            pass
