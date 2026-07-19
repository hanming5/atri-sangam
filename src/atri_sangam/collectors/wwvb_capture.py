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

logger = logging.getLogger(__name__)


class EdgeRecordSource:
    """Read ``"<ts> <0|1>"`` envelope-edge records from a text stream.

    Each record is a timestamp (seconds) and a level, where ``1`` means the
    carrier is reduced (envelope low). Any capture backend — a GPIO edge
    script, the module's serial output — appends these lines to a file / FIFO /
    serial device.

    Args:
        stream: A text stream (iterable of lines, with ``close()``).
    """

    def __init__(self, stream) -> None:
        self._stream = stream

    def edges(self) -> Iterator[tuple[float, bool]]:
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
        try:
            self._stream.close()
        except OSError:  # pragma: no cover - close failures are non-fatal
            pass
