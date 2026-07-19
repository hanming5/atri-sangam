"""WWVB decoder tests — pure, offline, no radio."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from atri_sangam.collectors.wwvb import (
    Symbol,
    SymbolFrameReceiver,
    _DOY,
    _HOUR,
    _MINUTE,
    _YEAR,
    decode_frame,
    symbol_from_low_ms,
)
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


def encode_frame(minute: int, hour: int, doy: int, year2: int) -> list[Symbol]:
    """Build a 60-symbol WWVB frame (test helper, independent of decode_frame)."""
    frame = [Symbol.ZERO] * 60
    for i in (0, 9, 19, 29, 39, 49, 59):
        frame[i] = Symbol.MARKER

    def put(value: int, field) -> None:
        for weight, idx in field:
            if value >= weight:
                frame[idx] = Symbol.ONE
                value -= weight

    put(minute, _MINUTE)
    put(hour, _HOUR)
    put(doy, _DOY)
    put(year2, _YEAR)
    return frame


class TestDecodeFrame:
    def test_decodes_known_utc(self):
        # 2026-07-18 is day-of-year 199; the frame encodes the top of the minute.
        frame = encode_frame(minute=0, hour=12, doy=199, year2=26)
        assert decode_frame(frame) == datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)

    def test_decodes_nonzero_minute_hour(self):
        frame = encode_frame(minute=59, hour=23, doy=1, year2=26)
        assert decode_frame(frame) == datetime(2026, 1, 1, 23, 59, tzinfo=timezone.utc)

    def test_wrong_length_raises(self):
        with pytest.raises(WwvbDecodeError):
            decode_frame([Symbol.MARKER] * 59)

    def test_missing_marker_raises(self):
        frame = encode_frame(0, 12, 199, 26)
        frame[9] = Symbol.ZERO  # P1 marker corrupted
        with pytest.raises(WwvbDecodeError):
            decode_frame(frame)

    def test_nonzero_reserved_raises(self):
        frame = encode_frame(0, 12, 199, 26)
        frame[4] = Symbol.ONE  # reserved-zero second 4
        with pytest.raises(WwvbDecodeError):
            decode_frame(frame)

    def test_marker_in_data_position_raises(self):
        frame = encode_frame(0, 12, 199, 26)
        frame[1] = Symbol.MARKER  # a data bit can't be a marker
        with pytest.raises(WwvbDecodeError):
            decode_frame(frame)

    def test_out_of_range_hour_raises(self):
        # Force hour = 20+8 = 28 (invalid) via the hour bits directly.
        frame = encode_frame(0, 0, 199, 26)
        for weight, idx in _HOUR:
            if weight in (20, 8):
                frame[idx] = Symbol.ONE
        with pytest.raises(WwvbDecodeError):
            decode_frame(frame)


class TestSymbolFrameReceiver:
    def test_syncs_on_double_marker_and_emits_one_frame(self):
        good = encode_frame(0, 12, 199, 26)  # 60 symbols, index 0 is a MARKER
        # Leading junk, then a lone MARKER (acts as the prior minute's second 59),
        # then the aligned frame whose index 0 is also a MARKER → sync boundary.
        stream = [Symbol.ZERO, Symbol.ONE, Symbol.MARKER] + good
        frames = list(SymbolFrameReceiver().frames(iter(stream)))
        assert len(frames) == 1
        assert frames[0] == good
        assert decode_frame(frames[0]) == datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)

    def test_emits_consecutive_minutes(self):
        m1 = encode_frame(0, 12, 199, 26)
        m2 = encode_frame(1, 12, 199, 26)
        # m1 ends with a MARKER (second 59); m2 starts with a MARKER (second 0)
        # → the boundary between them is the double-marker sync.
        stream = [Symbol.MARKER] + m1 + m2
        frames = list(SymbolFrameReceiver().frames(iter(stream)))
        assert frames == [m1, m2]

    def test_no_frame_without_sync(self):
        # A run with no consecutive markers never yields a frame.
        stream = [Symbol.ZERO, Symbol.ONE] * 100
        assert list(SymbolFrameReceiver().frames(iter(stream))) == []


from atri_sangam.collectors.wwvb import WwvbCollector, WwvbReading
from atri_sangam.models import CH_WWVB_TIME


class _FakeReceiver:
    def __init__(self, result):
        self._result = result

    def read(self):
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class TestWwvbCollector:
    def test_emits_offset_sample(self):
        utc = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)
        local = utc.timestamp() - 0.3  # local clock is 0.3 s behind WWVB
        collector = WwvbCollector(_FakeReceiver(WwvbReading(utc, local)))
        sample = collector.collect()
        assert sample.channel == CH_WWVB_TIME
        assert sample.timestamp == local
        assert sample.value == pytest.approx(0.3, abs=1e-6)

    def test_decode_failure_propagates_no_sample(self):
        collector = WwvbCollector(_FakeReceiver(WwvbDecodeError("bad frame")))
        with pytest.raises(WwvbDecodeError):
            collector.collect()
