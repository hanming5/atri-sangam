"""WWVB decoder tests — pure, offline, no radio."""

from __future__ import annotations

import pytest

from atri_sangam.collectors.wwvb import Symbol, symbol_from_low_ms
from atri_sangam.exceptions import WwvbDecodeError


class TestSymbolFromLowMs:
    def test_nominal_widths_map_to_symbols(self):
        assert symbol_from_low_ms(200) is Symbol.ZERO
        assert symbol_from_low_ms(500) is Symbol.ONE
        assert symbol_from_low_ms(800) is Symbol.MARKER

    def test_within_tolerance(self):
        assert symbol_from_low_ms(250) is Symbol.ZERO
        assert symbol_from_low_ms(560) is Symbol.ONE
        assert symbol_from_low_ms(730) is Symbol.MARKER

    def test_out_of_band_raises(self):
        with pytest.raises(WwvbDecodeError):
            symbol_from_low_ms(350)
        with pytest.raises(WwvbDecodeError):
            symbol_from_low_ms(1000)
