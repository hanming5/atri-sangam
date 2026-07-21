"""WWVB envelope capture — turn demodulated edges into decoded time readings.

The pure decoder in ``wwvb.py`` needs symbols; a "dumb" WWVB module gives only
the AM envelope. This module owns the timing: it pairs each second's falling
edge (carrier reduced, top of the second) with the following rising edge to
measure the reduction width, maps it to a symbol, marker-syncs a minute, and
decodes it. The edge stream is injectable, so the whole path is offline-testable
with no hardware; a real capture backend just writes edge records.

Spec: ``openspec/specs/wwvb-capture/spec.md``.
"""

from __future__ import annotations

import logging
from typing import Iterator

from ..exceptions import CollectorTimeout, WwvbDecodeError
from .wwvb import Symbol, WwvbReading, decode_frame, symbol_from_low_ms

logger = logging.getLogger(__name__)


class EdgeRecordSource:
    """Read ``"<ts> <0|1>"`` envelope-edge records from a text stream.

    Each record is a timestamp (seconds) and a level, where ``1`` means the
    carrier is reduced (envelope low). Any capture backend — a GPIO edge
    script, the module's serial output — appends these lines to a file / FIFO /
    serial device.

    Args:
        stream: A text stream (iterable of lines, with ``close()``). Mutually
            exclusive with ``opener``.
        opener: A zero-arg callable returning a text stream, invoked lazily on
            the first :meth:`edges` call rather than at construction. Use this
            for a source whose ``open()`` blocks (e.g. reading a FIFO blocks
            until a writer connects) so the block happens on the reader thread
            instead of during wiring/startup. Mutually exclusive with
            ``stream``.
    """

    def __init__(self, stream=None, *, opener=None) -> None:
        if (stream is None) == (opener is None):
            raise ValueError("EdgeRecordSource needs exactly one of stream or opener")
        self._stream = stream
        self._opener = opener

    def edges(self) -> Iterator[tuple[float, bool]]:
        """Yield ``(timestamp, level)`` edges parsed from the record stream."""
        if self._stream is None:
            self._stream = self._opener()  # deferred open (may block on a FIFO writer)
        for line in self._stream:
            parts = line.split()
            if len(parts) != 2:
                if line.strip():
                    logger.warning("skipping malformed edge record: %r", line)
                continue
            try:
                ts = float(parts[0])
            except ValueError:
                logger.warning("skipping edge record with bad timestamp: %r", line)
                continue
            yield ts, parts[1] == "1"

    def close(self) -> None:
        """Close the edge-record stream. Idempotent."""
        if self._stream is None:
            return  # opener path, never opened — nothing to close
        try:
            self._stream.close()
        except OSError:  # pragma: no cover - close failures are non-fatal
            pass


class WwvbCaptureReceiver:
    """Decode WWVB readings from an envelope edge stream.

    Pairs each falling edge (carrier reduced, top of the second) with the next
    rising edge to get the reduction width, maps it to a symbol, and marker-syncs
    a 60-symbol minute — the same 59/0 double-marker rule as
    :class:`~atri_sangam.collectors.wwvb.SymbolFrameReceiver`, carried alongside
    each symbol's on-time timestamp so the frame's second-0 falling edge becomes
    the reading's reference. Stateful across ``read()`` calls.

    Args:
        edge_source: Object with ``edges() -> Iterator[(ts, is_low)]`` and
            ``close()``.
    """

    def __init__(self, edge_source) -> None:
        self._source = edge_source
        self._edges: Iterator[tuple[float, bool]] | None = None
        self._prev_marker = False
        self._frame: list[Symbol] | None = None
        self._frame_ref_ts = 0.0
        self._falling_ts: float | None = None

    def read(self) -> WwvbReading:
        """Drive the edge stream until one frame decodes; return its reading.

        Raises:
            CollectorTimeout: The edge stream ended before a frame completed.
        """
        if self._edges is None:
            self._edges = self._source.edges()
        for ts, is_low in self._edges:
            if is_low:
                self._falling_ts = ts               # top of a second
                continue
            if self._falling_ts is None:
                continue                            # unpaired rising edge
            low_ms = (ts - self._falling_ts) * 1000.0
            ref_ts = self._falling_ts
            self._falling_ts = None
            try:
                symbol = symbol_from_low_ms(low_ms)
            except WwvbDecodeError:
                self._reset_frame()                 # glitch → resync
                continue
            reading = self._accept(symbol, ref_ts)
            if reading is not None:
                return reading
        raise CollectorTimeout("WWVB edge stream ended before a frame completed")

    def _accept(self, symbol: Symbol, ref_ts: float) -> WwvbReading | None:
        """Feed one (symbol, ref_ts) through marker sync; decode on a full frame."""
        if self._frame is not None:
            self._frame.append(symbol)
            if len(self._frame) == 60:
                frame, ref = self._frame, self._frame_ref_ts
                self._frame = None
                self._prev_marker = symbol is Symbol.MARKER
                try:
                    return WwvbReading(decode_frame(frame), ref)
                except WwvbDecodeError:
                    return None                     # bad frame → drop, keep syncing
            return None
        if symbol is Symbol.MARKER and self._prev_marker:
            self._frame = [symbol]                  # second 0 of a new frame
            self._frame_ref_ts = ref_ts
        self._prev_marker = symbol is Symbol.MARKER
        return None

    def _reset_frame(self) -> None:
        self._frame = None
        self._prev_marker = False

    def close(self) -> None:
        """Release the underlying edge stream. Idempotent."""
        self._source.close()
