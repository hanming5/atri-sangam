"""WWVB GPIO edge source — read the receiver module's envelope pin directly.

A "dumb" WWVB module drives a GPIO line with its demodulated AM envelope. This
backend watches both edges of that line and yields the same ``(timestamp,
is_low)`` stream :class:`~atri_sangam.collectors.wwvb_capture.WwvbCaptureReceiver`
already consumes — so no external bridge script writing edge records is needed.

The hardware library (libgpiod v2, the ``[gpio]`` extra) is resolved lazily and
only when no reader is injected, so the core stays standard-library only and the
whole path is offline-testable with a fake reader. Timestamps come from the
kernel on the **REALTIME** clock: the reading's on-time reference must be
wall-clock, since ``wwvb_time_offset = decoded_UTC - local_reference``.

Spec: ``openspec/specs/wwvb-capture/spec.md``.
"""

from __future__ import annotations

from typing import Iterator

from ..exceptions import ConfigError


class GpioEdgeSource:
    """Envelope-edge source over a GPIO line, for :class:`WwvbCaptureReceiver`.

    Args:
        chip: GPIO chip path (e.g. ``"/dev/gpiochip0"``).
        line: Line (BCM/offset) the WWVB envelope pin is wired to.
        invert: Flip the polarity for modules whose output is inverted. By
            default a falling edge is carrier reduced (``is_low=True``).
        reader: Injected edge reader with ``events() -> Iterator[(ts, is_rising)]``
            and ``close()``. When ``None`` (production), a libgpiod-backed reader
            is resolved now — raising :class:`ConfigError` if the ``[gpio]`` extra
            is missing or the chip/line is unavailable (fail-fast at startup).
    """

    def __init__(self, chip: str, line: int, *, invert: bool = False, reader=None) -> None:
        self._invert = invert
        self._reader = reader if reader is not None else _default_reader(chip, line)

    def edges(self) -> Iterator[tuple[float, bool]]:
        """Yield ``(timestamp, level)`` edges read from the GPIO line."""
        for ts, is_rising in self._reader.events():
            # Falling edge (pin low) = carrier reduced = envelope low, unless the
            # module's output polarity is inverted.
            is_low = is_rising if self._invert else not is_rising
            yield ts, is_low

    def close(self) -> None:
        """Release the GPIO line request. Idempotent."""
        self._reader.close()


def _default_reader(chip: str, line: int):
    """Build the libgpiod-backed reader, failing fast on a missing extra/line."""
    try:
        import gpiod
    except ImportError as exc:
        raise ConfigError(
            "WWVB GPIO backend needs the [gpio] extra — install with"
            " `pip install atri-sangam[gpio]`"
        ) from exc
    return _GpiodReader(gpiod, chip, line)


class _GpiodReader:
    """libgpiod v2 both-edge reader with wall-clock (REALTIME) event timestamps."""

    def __init__(self, gpiod, chip: str, line: int) -> None:
        self._gpiod = gpiod
        from gpiod.line import Clock, Edge

        try:
            self._req = gpiod.request_lines(
                chip,
                consumer="atri-sangam-wwvb",
                config={
                    line: gpiod.LineSettings(
                        edge_detection=Edge.BOTH, event_clock=Clock.REALTIME
                    )
                },
            )
        except OSError as exc:
            raise ConfigError(
                f"could not open WWVB GPIO line {line} on {chip!r}: {exc}"
            ) from exc

    def events(self) -> Iterator[tuple[float, bool]]:
        rising = self._gpiod.EdgeEvent.Type.RISING_EDGE
        while True:
            for ev in self._req.read_edge_events():
                yield ev.timestamp_ns / 1e9, ev.event_type == rising

    def close(self) -> None:
        try:
            self._req.release()
        except OSError:  # pragma: no cover - release failures are non-fatal
            pass
