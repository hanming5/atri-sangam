"""WWVB (60 kHz) time-code decoder — an independent radio time channel.

We decode the amplitude-modulated WWVB frame ourselves (like ``nmea.py``): a
"dumb" receiver module gives only the demodulated envelope, so we turn each
second's carrier-reduction duration into a symbol and a 60-symbol minute into a
UTC datetime. Pure and dependency-free — the whole decode path is auditable and
unit-testable with no radio.

Spec: ``openspec/specs/wwvb-time/spec.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Iterable, Iterator, Sequence

from ..exceptions import WwvbDecodeError
from ..models import CH_WWVB_TIME, Sample


class Symbol(Enum):
    """One WWVB second-symbol, distinguished by carrier-reduction duration."""

    ZERO = "0"
    ONE = "1"
    MARKER = "M"


_SYMBOL_MS = ((200.0, Symbol.ZERO), (500.0, Symbol.ONE), (800.0, Symbol.MARKER))


def symbol_from_low_ms(low_ms: float, *, tolerance_ms: float = 100.0) -> Symbol:
    """Map a carrier-reduction duration (ms) to its WWVB symbol.

    Args:
        low_ms: Duration the carrier was reduced within the second.
        tolerance_ms: Max deviation from the nominal 200/500/800 ms.

    Raises:
        WwvbDecodeError: The duration matches no symbol within tolerance.
    """
    for nominal, symbol in _SYMBOL_MS:
        if abs(low_ms - nominal) <= tolerance_ms:
            return symbol
    raise WwvbDecodeError(f"pulse width {low_ms}ms matches no WWVB symbol")


_MARKERS = (0, 9, 19, 29, 39, 49, 59)
_RESERVED_ZEROS = (4, 10, 11, 14, 20, 21, 24, 34, 35, 44, 54)
# (weight, second-index) per BCD field, per the WWVB amplitude-modulated code.
_MINUTE = ((40, 1), (20, 2), (10, 3), (8, 5), (4, 6), (2, 7), (1, 8))
_HOUR = ((20, 12), (10, 13), (8, 15), (4, 16), (2, 17), (1, 18))
_DOY = ((200, 22), (100, 23), (80, 25), (40, 26), (20, 27), (10, 28),
        (8, 30), (4, 31), (2, 32), (1, 33))
_YEAR = ((80, 45), (40, 46), (20, 47), (10, 48), (8, 50), (4, 51), (2, 52), (1, 53))


def _bcd(symbols: Sequence[Symbol], field) -> int:
    """Sum the weights of the ONE bits in a field; a MARKER there is invalid."""
    total = 0
    for weight, idx in field:
        sym = symbols[idx]
        if sym is Symbol.MARKER:
            raise WwvbDecodeError(f"unexpected marker at data second {idx}")
        if sym is Symbol.ONE:
            total += weight
    return total


def decode_frame(symbols: Sequence[Symbol]) -> datetime:
    """Decode a 60-symbol WWVB minute into its on-time UTC (second 0).

    Args:
        symbols: Exactly 60 symbols, aligned so index 0 is the frame reference
            marker.

    Returns:
        Aware UTC ``datetime`` at the top of the encoded minute.

    Raises:
        WwvbDecodeError: Wrong length, a misplaced marker, a non-zero reserved
            position, or an out-of-range time field.
    """
    if len(symbols) != 60:
        raise WwvbDecodeError(f"frame must be 60 symbols, got {len(symbols)}")
    for i in _MARKERS:
        if symbols[i] is not Symbol.MARKER:
            raise WwvbDecodeError(f"expected marker at second {i}, got {symbols[i].name}")
    for i in _RESERVED_ZEROS:
        if symbols[i] is not Symbol.ZERO:
            raise WwvbDecodeError(f"reserved second {i} must be 0, got {symbols[i].name}")

    minute = _bcd(symbols, _MINUTE)
    hour = _bcd(symbols, _HOUR)
    doy = _bcd(symbols, _DOY)
    year = 2000 + _bcd(symbols, _YEAR)
    if minute > 59 or hour > 23 or not 1 <= doy <= 366:
        raise WwvbDecodeError(
            f"out-of-range time: year={year} doy={doy} {hour:02d}:{minute:02d}"
        )
    return datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(
        days=doy - 1, hours=hour, minutes=minute
    )


class SymbolFrameReceiver:
    """Emit aligned 60-symbol frames from a continuous WWVB symbol stream.

    The only place two markers occur back-to-back is the minute boundary —
    second 59 (the previous minute's end marker) immediately followed by second
    0 (this minute's reference marker). We sync on that double-marker: the
    second marker begins a frame. Symbols before the first sync are discarded.
    """

    def frames(self, symbols: Iterable[Symbol]) -> Iterator[list[Symbol]]:
        """Group symbols into one-minute frames, split on the marker pair."""
        prev_marker = False
        frame: list[Symbol] | None = None
        for sym in symbols:
            if frame is not None:
                frame.append(sym)
                if len(frame) == 60:
                    yield frame
                    # The last symbol (second 59) is a marker; the next symbol
                    # is second 0 of the following minute — continue framing.
                    frame = None
                    prev_marker = sym is Symbol.MARKER
                continue
            if sym is Symbol.MARKER and prev_marker:
                frame = [sym]  # this marker is second 0 of a new frame
            prev_marker = sym is Symbol.MARKER


@dataclass(frozen=True, slots=True)
class WwvbReading:
    """A decoded WWVB time paired with the local clock at its on-time reference.

    Attributes:
        utc: Aware UTC decoded from the frame (top of the minute).
        local_unix_time: Local clock (Unix seconds) at that reference instant.
    """

    utc: datetime
    local_unix_time: float


class WwvbCollector:
    """Adapter turning a WWVB receiver's reading into a ``wwvb_time_offset`` sample.

    Args:
        receiver: Object with ``read() -> WwvbReading`` that raises
            ``WwvbDecodeError`` / ``CollectorTimeout`` on failure. No clock is
            needed here — the reading already carries its reference time.
    """

    channel = CH_WWVB_TIME

    def __init__(self, receiver) -> None:
        self._receiver = receiver

    def collect(self) -> Sample:
        """Read one WWVB frame and return the offset sample.

        Raises:
            WwvbDecodeError, CollectorTimeout: Propagated from the receiver so
                the engine's staleness logic (not fake data) covers the gap.
        """
        reading = self._receiver.read()
        offset = reading.utc.timestamp() - reading.local_unix_time
        return Sample(self.channel, reading.local_unix_time, offset)

    def close(self) -> None:
        """Close the underlying receiver if it supports it (for clean shutdown)."""
        closer = getattr(self._receiver, "close", None)
        if closer is not None:
            closer()
