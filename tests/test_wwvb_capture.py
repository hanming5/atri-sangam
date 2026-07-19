"""WWVB envelope-capture tests — offline, no hardware."""

from __future__ import annotations

import io

import pytest

from atri_sangam.collectors.wwvb_capture import EdgeRecordSource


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
