"""SNTP client tests — fully deterministic via fake socket + fake clock."""

from __future__ import annotations

import socket
import struct

import pytest

from atri_sangam.collectors.ntp import NtpCollector, SntpClient, _to_ntp
from atri_sangam.exceptions import CollectorTimeout, NtpQueryError
from atri_sangam.models import CH_NTP_TIME


class FakeSocket:
    """UDP socket double that replies with a crafted NTP packet."""

    def __init__(self, server_time: float | None, *, timeout: bool = False,
                 short: bool = False):
        self._server_time = server_time
        self._timeout = timeout
        self._short = short
        self._request: bytes | None = None
        self.closed = False

    def settimeout(self, _t: float) -> None:
        pass

    def sendto(self, data: bytes, _addr) -> None:
        self._request = data

    def recvfrom(self, _n: int):
        if self._timeout:
            raise socket.timeout("no reply")
        if self._short:
            return b"\x00" * 10, ("127.0.0.1", 123)
        assert self._request is not None
        # Echo client transmit ts into originate; set receive == transmit.
        server_ts = _to_ntp(self._server_time)
        packet = (
            b"\x1c" + b"\x00" * 23           # header + ref ts
            + self._request[40:48]            # originate  (bytes 24:32)
            + server_ts                       # receive    (bytes 32:40)
            + server_ts                       # transmit   (bytes 40:48)
        )
        assert len(packet) == 48
        return packet, ("127.0.0.1", 123)

    def close(self) -> None:
        self.closed = True


def make_clock(values: list[float]):
    """Callable popping successive local-clock readings."""
    seq = iter(values)
    return lambda: next(seq)


class TestSntpClient:
    def test_offset_computation(self):
        # Local clock: t1=1000.0 (send), t4=1000.2 (receive).
        # Server clock: t2=t3=1005.1  →  offset = ((5.1)+(4.9))/2 = 5.0 s.
        sock = FakeSocket(server_time=1005.1)
        client = SntpClient(
            "test.invalid",
            socket_factory=lambda: sock,
            time_func=make_clock([1000.0, 1000.2]),
        )
        result = client.query()
        assert result.offset_s == pytest.approx(5.0, abs=1e-6)
        assert result.delay_s == pytest.approx(0.2, abs=1e-6)
        assert sock.closed, "socket must be closed even on success"

    def test_timeout_raises_collector_timeout(self):
        sock = FakeSocket(None, timeout=True)
        client = SntpClient(
            "test.invalid",
            socket_factory=lambda: sock,
            time_func=make_clock([0.0, 0.1]),
        )
        with pytest.raises(CollectorTimeout):
            client.query()
        assert sock.closed, "socket must be closed on timeout"

    def test_short_packet_raises_query_error(self):
        client = SntpClient(
            "test.invalid",
            socket_factory=lambda: FakeSocket(None, short=True),
            time_func=make_clock([0.0, 0.1]),
        )
        with pytest.raises(NtpQueryError):
            client.query()


class TestNtpCollector:
    def test_collect_produces_channel_sample(self):
        sock = FakeSocket(server_time=2000.0)
        client = SntpClient(
            "test.invalid",
            socket_factory=lambda: sock,
            time_func=make_clock([1000.0, 1000.0]),
        )
        collector = NtpCollector(client, time_func=lambda: 1000.0)
        sample = collector.collect()
        assert sample.channel == CH_NTP_TIME
        assert sample.timestamp == 1000.0
        assert sample.value == pytest.approx(1000.0, abs=1e-6)
