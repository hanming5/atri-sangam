"""NMEA line sources for the runner.

A source is anything that yields raw NMEA sentence strings and can be closed.
The simulator source makes the whole monitor testable offline; the gpsd and
serial sources feed it from real hardware. Keeping this a narrow protocol is
what lets the ``Monitor`` stay ignorant of transport.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

from typing import Iterator, Protocol, runtime_checkable

from ..simulators.nmea_sim import NmeaSimulator, Scenario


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
    """

    def __init__(
        self,
        simulator: NmeaSimulator,
        duration_s: float,
        scenario: Scenario,
        *,
        rate_hz: float = 1.0,
    ) -> None:
        self._sim = simulator
        self._duration = duration_s
        self._scenario = scenario
        self._rate = rate_hz

    def lines(self) -> Iterator[str]:
        for frame in self._sim.frames(self._duration, self._scenario, self._rate):
            if frame.rmc is not None:  # dropout frames are silence — staleness handles them
                yield frame.rmc

    def close(self) -> None:
        pass
