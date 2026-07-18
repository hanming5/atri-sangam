"""WWVB (60 kHz) time-code decoder — an independent radio time channel.

We decode the amplitude-modulated WWVB frame ourselves (like ``nmea.py``): a
"dumb" receiver module gives only the demodulated envelope, so we turn each
second's carrier-reduction duration into a symbol and a 60-symbol minute into a
UTC datetime. Pure and dependency-free — the whole decode path is auditable and
unit-testable with no radio.

Spec: ``openspec/specs/wwvb-time/spec.md``.
"""

from __future__ import annotations

from enum import Enum

from ..exceptions import WwvbDecodeError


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
