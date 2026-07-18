"""Minimal SNTP (RFC 4330) client — a GPS-independent time channel.

Implements the standard four-timestamp offset calculation over UDP with no
third-party dependencies. Socket and clock are injectable so tests can run a
fully deterministic exchange without network access.

Spec: ``openspec/specs/ntp-time/spec.md``.
"""

from __future__ import annotations

import socket
import struct
import time
from dataclasses import dataclass
from typing import Callable

from ..exceptions import CollectorTimeout, NtpQueryError
from ..models import CH_NTP_TIME, Sample

_NTP_DELTA = 2_208_988_800  # seconds between NTP epoch (1900) and Unix epoch (1970)
_PACKET_LEN = 48


def _to_ntp(unix_s: float) -> bytes:
    """Encode Unix seconds as an 8-byte NTP timestamp (32.32 fixed point)."""
    ntp = unix_s + _NTP_DELTA
    sec = int(ntp)
    frac = int((ntp - sec) * (1 << 32)) & 0xFFFFFFFF
    return struct.pack("!II", sec & 0xFFFFFFFF, frac)

def _from_ntp(raw: bytes) -> float:
    """Decode an 8-byte NTP timestamp to Unix seconds."""
    sec, frac = struct.unpack("!II", raw)
    return sec - _NTP_DELTA + frac / (1 << 32)


@dataclass(frozen=True, slots=True)
class NtpResult:
    """Outcome of one SNTP exchange.

    Attributes:
        offset_s: Estimated (server - local clock), seconds.
        delay_s: Round-trip delay, seconds (quality indicator).
        server: Hostname queried.
    """

    offset_s: float
    delay_s: float
    server: str


class SntpClient:
    """One-shot SNTP client.

    Args:
        server: NTP server hostname (e.g. ``"pool.ntp.org"``).
        port: UDP port, default 123.
        timeout_s: Socket timeout.
        socket_factory: Callable returning a UDP-socket-like object with
            ``settimeout``, ``sendto``, ``recvfrom``, ``close``. Injectable
            for tests; defaults to a real UDP socket.
        time_func: Local clock, injectable for tests.
    """

    def __init__(
        self,
        server: str,
        *,
        port: int = 123,
        timeout_s: float = 2.0,
        socket_factory: Callable[[], object] | None = None,
        time_func: Callable[[], float] = time.time,
    ) -> None:
        self._server = server
        self._port = port
        self._timeout_s = timeout_s
        self._socket_factory = socket_factory or (
            lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        )
        self._time = time_func

    def query(self) -> NtpResult:
        """Perform one SNTP exchange.

        Returns:
            :class:`NtpResult` with clock offset and round-trip delay.

        Raises:
            CollectorTimeout: Server did not answer within ``timeout_s``.
            NtpQueryError: Network failure or malformed response packet.
        """
        # Mode 3 (client), version 3; client transmit timestamp in bytes 40:48.
        t1 = self._time()
        request = b"\x1b" + b"\x00" * 39 + _to_ntp(t1)
        sock = self._socket_factory()
        try:
            sock.settimeout(self._timeout_s)  # type: ignore[attr-defined]
            sock.sendto(request, (self._server, self._port))  # type: ignore[attr-defined]
            data, _addr = sock.recvfrom(_PACKET_LEN)  # type: ignore[attr-defined]
        except socket.timeout as exc:
            raise CollectorTimeout(
                f"NTP server {self._server} timed out after {self._timeout_s}s"
            ) from exc
        except OSError as exc:
            raise NtpQueryError(f"NTP query to {self._server} failed: {exc}") from exc
        finally:
            try:
                sock.close()  # type: ignore[attr-defined]
            except OSError:  # pragma: no cover - close failures are non-fatal
                pass
        t4 = self._time()

        if len(data) < _PACKET_LEN:
            raise NtpQueryError(
                f"short NTP response from {self._server}: {len(data)} bytes"
            )

        # Anti-spoofing validation (RFC 4330). This channel exists to detect
        # deception, so a reply that fails any check is treated as spoofed or
        # injected rather than trusted. The originate-timestamp echo is the
        # load-bearing defence: an off-path attacker who cannot observe the
        # request cannot forge the 64-bit transmit timestamp we sent, so a
        # blindly-injected reply is rejected here.
        leap = (data[0] >> 6) & 0x03
        mode = data[0] & 0x07
        stratum = data[1]
        if mode != 4:
            raise NtpQueryError(
                f"NTP response from {self._server} is not a server reply "
                f"(mode {mode}, expected 4)"
            )
        if leap == 3:
            raise NtpQueryError(
                f"NTP server {self._server} reports an unsynchronized clock "
                f"(leap indicator 3)"
            )
        if not 1 <= stratum <= 15:
            raise NtpQueryError(
                f"NTP response from {self._server} has unusable stratum {stratum} "
                f"(expected 1-15)"
            )
        if data[24:32] != request[40:48]:
            raise NtpQueryError(
                f"NTP response from {self._server} did not echo the request's "
                f"transmit timestamp — possible spoofed or replayed packet"
            )

        t2 = _from_ntp(data[32:40])  # server receive
        t3 = _from_ntp(data[40:48])  # server transmit
        if t3 <= 0:
            raise NtpQueryError(f"NTP response from {self._server} has zero transmit time")
        offset = ((t2 - t1) + (t3 - t4)) / 2.0
        delay = (t4 - t1) - (t3 - t2)
        return NtpResult(offset_s=offset, delay_s=delay, server=self._server)


class NtpCollector:
    """Adapter producing :class:`~atri_sangam.models.Sample` objects.

    Args:
        client: Configured :class:`SntpClient`.
        time_func: Local clock used to timestamp samples.
    """

    channel = CH_NTP_TIME

    def __init__(
        self, client: SntpClient, *, time_func: Callable[[], float] = time.time
    ) -> None:
        self._client = client
        self._time = time_func

    def collect(self) -> Sample:
        """Query once and return an ``ntp_time_offset`` sample.

        Raises:
            CollectorTimeout, NtpQueryError: Propagated from the client so the
                engine's staleness logic (not fake data) covers the outage.
        """
        result = self._client.query()
        return Sample(self.channel, self._time(), result.offset_s)
