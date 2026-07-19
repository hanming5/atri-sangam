"""WWVB envelope-capture tests — offline, no hardware."""

from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest

from atri_sangam.collectors.wwvb import _DOY, _HOUR, _MINUTE, _YEAR, Symbol
from atri_sangam.collectors.wwvb_capture import EdgeRecordSource, WwvbCaptureReceiver
from atri_sangam.exceptions import CollectorTimeout


class TestEdgeRecordSource:
    def test_parses_records(self):
        stream = io.StringIO("1000.0 1\n1000.2 0\n1001.0 1\n1001.5 0\n")
        edges = list(EdgeRecordSource(stream).edges())
        assert edges == [(1000.0, True), (1000.2, False), (1001.0, True), (1001.5, False)]

    def test_skips_malformed_lines(self):
        stream = io.StringIO("1000.0 1\ngarbage line here\n\nNaNoops x\n1000.2 0\n")
        edges = list(EdgeRecordSource(stream).edges())
        assert edges == [(1000.0, True), (1000.2, False)]

    def test_close_closes_stream(self):
        stream = io.StringIO("")
        src = EdgeRecordSource(stream)
        src.close()
        assert stream.closed

    def test_opener_is_lazy_and_called_once_on_first_edges_call(self):
        calls = {"n": 0}

        def opener():
            calls["n"] += 1
            return io.StringIO("1000.0 1\n1000.2 0\n")

        src = EdgeRecordSource(opener=opener)
        assert calls["n"] == 0  # not called at construction

        edges = list(src.edges())
        assert calls["n"] == 1  # called on first edges() iteration
        assert edges == [(1000.0, True), (1000.2, False)]

    def test_close_before_edges_with_opener_is_a_safe_noop(self):
        calls = {"n": 0}

        def opener():
            calls["n"] += 1
            return io.StringIO("")

        src = EdgeRecordSource(opener=opener)
        src.close()  # must not raise
        assert calls["n"] == 0  # opener never invoked

    def test_requires_exactly_one_of_stream_or_opener(self):
        with pytest.raises(ValueError):
            EdgeRecordSource()
        with pytest.raises(ValueError):
            EdgeRecordSource(io.StringIO(""), opener=lambda: io.StringIO(""))


_LOW_S = {Symbol.ZERO: 0.2, Symbol.ONE: 0.5, Symbol.MARKER: 0.8}


def encode_frame(minute: int, hour: int, doy: int, year2: int) -> list[Symbol]:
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


def edges_for(symbols, start=1000.0):
    """Edge records for a symbol list: falling at each second top, rising after low_s."""
    edges = []
    for i, sym in enumerate(symbols):
        t = start + i
        edges.append((t, True))                    # carrier reduced (falling)
        edges.append((t + _LOW_S[sym], False))     # carrier restored (rising)
    return edges


class _ListEdgeSource:
    def __init__(self, edges):
        self._edges = edges

    def edges(self):
        return iter(self._edges)

    def close(self):
        pass


class TestWwvbCaptureReceiver:
    def test_reads_one_minute_with_reference_timestamp(self):
        frame = encode_frame(0, 12, 199, 26)
        # A lone leading marker (prior minute's second 59), then the aligned
        # frame whose second 0 is a marker → sync boundary; frame starts at t=1001.
        edges = edges_for([Symbol.MARKER] + frame, start=1000.0)
        receiver = WwvbCaptureReceiver(_ListEdgeSource(edges))
        reading = receiver.read()
        assert reading.utc == datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)
        assert reading.local_unix_time == pytest.approx(1001.0)  # second-0 falling edge

    def test_bad_pulse_resyncs_and_next_minute_decodes(self):
        frame = encode_frame(1, 12, 199, 26)
        edges = (
            [(1000.0, True), (1000.35, False)]      # 350 ms → invalid symbol
            + edges_for([Symbol.MARKER] + frame, start=1005.0)
        )
        receiver = WwvbCaptureReceiver(_ListEdgeSource(edges))
        reading = receiver.read()
        assert reading.utc == datetime(2026, 7, 18, 12, 1, tzinfo=timezone.utc)

    def test_exhausted_stream_raises_timeout(self):
        edges = edges_for([Symbol.ZERO, Symbol.ONE, Symbol.ZERO])  # never a frame
        receiver = WwvbCaptureReceiver(_ListEdgeSource(edges))
        with pytest.raises(CollectorTimeout):
            receiver.read()

    def test_close_closes_source(self):
        closed = {"v": False}

        class _Src:
            def edges(self):
                return iter(())

            def close(self):
                closed["v"] = True

        WwvbCaptureReceiver(_Src()).close()
        assert closed["v"]
