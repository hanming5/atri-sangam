"""SNTP client tests — fully deterministic via fake socket + fake clock."""

from __future__ import annotations

import socket
import struct

import pytest

from atri_sangam.collectors.ntp import NtpCollector, SntpClient, _to_ntp
from atri_sangam.exceptions import CollectorTimeout, NtpQueryError
from atri_sangam.models import CH_NTP_TIME


class FakeSocket:
    """UDP socket double that replies with a crafted NTP packet.

    Defaults produce a well-formed server reply: leap 0, version 3, mode 4
    (server), stratum 2, and an originate timestamp that echoes the client's
    transmit timestamp. Override any field to craft a spoofed / malformed
    reply for the anti-spoofing tests.
    """

    def __init__(self, server_time: float | None, *, timeout: bool = False,
                 short: bool = False, li: int = 0, vn: int = 3, mode: int = 4,
                 stratum: int = 2, originate: bytes | None = None):
        self._server_time = server_time
        self._timeout = timeout
        self._short = short
        self._li = li
        self._vn = vn
        self._mode = mode
        self._stratum = stratum
        self._originate = originate  # None → echo the request (well-formed)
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
        first = (self._li << 6) | (self._vn << 3) | self._mode
        originate = (
            self._originate if self._originate is not None
            else self._request[40:48]         # echo client transmit ts
        )
        server_ts = _to_ntp(self._server_time)
        packet = (
            bytes([first & 0xFF, self._stratum & 0xFF])  # LI/VN/Mode + stratum
            + b"\x00" * 22                    # poll .. reference ts
            + originate                       # originate  (bytes 24:32)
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

    def test_rejects_spoofed_originate_timestamp(self):
        # An honest server echoes the client's transmit timestamp into the
        # originate field. A reply that does not is a replay / off-path
        # injection — an attacker who cannot see the request cannot forge it.
        sock = FakeSocket(server_time=1005.1, originate=_to_ntp(999.0))
        client = SntpClient(
            "test.invalid",
            socket_factory=lambda: sock,
            time_func=make_clock([1000.0, 1000.2]),
        )
        with pytest.raises(NtpQueryError):
            client.query()
        assert sock.closed, "socket must be closed even on a rejected reply"

    def test_rejects_non_server_mode(self):
        # Mode 3 = client. A genuine reply is mode 4 (server).
        sock = FakeSocket(server_time=1005.1, mode=3)
        client = SntpClient(
            "test.invalid",
            socket_factory=lambda: sock,
            time_func=make_clock([1000.0, 1000.2]),
        )
        with pytest.raises(NtpQueryError):
            client.query()

    def test_rejects_kiss_of_death_stratum_zero(self):
        # Stratum 0 is a kiss-o'-death / unspecified packet, not a usable time.
        sock = FakeSocket(server_time=1005.1, stratum=0)
        client = SntpClient(
            "test.invalid",
            socket_factory=lambda: sock,
            time_func=make_clock([1000.0, 1000.2]),
        )
        with pytest.raises(NtpQueryError):
            client.query()

    def test_rejects_unsynchronized_stratum(self):
        # Stratum >= 16 means the server itself is not synchronized.
        sock = FakeSocket(server_time=1005.1, stratum=16)
        client = SntpClient(
            "test.invalid",
            socket_factory=lambda: sock,
            time_func=make_clock([1000.0, 1000.2]),
        )
        with pytest.raises(NtpQueryError):
            client.query()

    def test_rejects_alarm_leap_indicator(self):
        # Leap indicator 3 = alarm condition (clock not synchronized).
        sock = FakeSocket(server_time=1005.1, li=3)
        client = SntpClient(
            "test.invalid",
            socket_factory=lambda: sock,
            time_func=make_clock([1000.0, 1000.2]),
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
