"""Roughtime channel tests — offline, crafted packets + a fake verifier."""

from __future__ import annotations

import struct

import pytest

from atri_sangam.collectors.roughtime import build_message, parse_message
from atri_sangam.exceptions import RoughtimeError


class TestMessageCodec:
    def test_round_trip(self):
        fields = {b"NONC": b"\xaa" * 32, b"MIDP": struct.pack("<Q", 123456)}
        parsed = parse_message(build_message(fields))
        assert parsed[b"NONC"] == b"\xaa" * 32
        assert parsed[b"MIDP"] == struct.pack("<Q", 123456)

    def test_single_field(self):
        parsed = parse_message(build_message({b"ROOT": b"\x01" * 64}))
        assert parsed[b"ROOT"] == b"\x01" * 64

    def test_truncated_header_raises(self):
        with pytest.raises(RoughtimeError):
            parse_message(b"\x05\x00\x00\x00")  # claims 5 fields, no room

    def test_zero_fields_raises(self):
        with pytest.raises(RoughtimeError):
            parse_message(struct.pack("<I", 0))

    def test_out_of_bounds_offset_raises(self):
        # 2 fields, offset points past the values blob.
        data = struct.pack("<I", 2) + struct.pack("<I", 999) + b"AAAA" + b"BBBB" + b"\x00\x00\x00\x00"
        with pytest.raises(RoughtimeError):
            parse_message(data)
