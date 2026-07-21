"""Roughtime — a cryptographically-authenticated, GPS-independent time channel.

Roughtime returns a *signed* timestamp: an on-path attacker cannot forge it
without the server's Ed25519 key, and the client nonce is proven present in a
Merkle tree so a lying server can be caught. This module is pure stdlib except
for an injected ``verify`` callable (Ed25519 lives behind the ``[roughtime]``
extra). Nothing here ever returns unverified time.

Spec: ``openspec/specs/roughtime-time/spec.md``.
"""

from __future__ import annotations

import hashlib
import os
import socket
import struct
import time
from dataclasses import dataclass, replace
from typing import Callable, Sequence

from ..exceptions import CollectorTimeout, RoughtimeError, RoughtimeTransportError
from ..models import CH_ROUGHTIME_TIME, Sample

# 4-byte tag names (short names are null- or 0xff-padded, per the wire format).
T_SIG = b"SIG\x00"
T_NONC = b"NONC"
T_PAD = b"PAD\xff"
T_SREP = b"SREP"
T_CERT = b"CERT"
T_INDX = b"INDX"
T_PATH = b"PATH"
T_MIDP = b"MIDP"
T_RADI = b"RADI"
T_ROOT = b"ROOT"
T_DELE = b"DELE"
T_PUBK = b"PUBK"
T_MINT = b"MINT"
T_MAXT = b"MAXT"


def build_message(fields: dict[bytes, bytes]) -> bytes:
    """Encode ``{4-byte tag: value}`` as a Roughtime message (tags ascending).

    Values must be 4-byte aligned (all Roughtime values are).
    """
    items = sorted(fields.items(), key=lambda kv: struct.unpack("<I", kv[0])[0])
    n = len(items)
    values = b"".join(v for _, v in items)
    out = struct.pack("<I", n)
    pos = 0
    for i, (_, v) in enumerate(items):
        if i > 0:
            out += struct.pack("<I", pos)
        pos += len(v)
    for tag, _ in items:
        out += tag
    return out + values


def parse_message(data: bytes) -> dict[bytes, bytes]:
    """Decode a Roughtime message into ``{4-byte tag: value}``.

    Raises:
        RoughtimeError: Malformed length, non-monotonic or out-of-bounds offsets.
    """
    if len(data) < 4:
        raise RoughtimeError("message shorter than 4 bytes")
    (n,) = struct.unpack_from("<I", data, 0)
    if n == 0 or n > 1024:
        raise RoughtimeError(f"bad field count {n}")
    header_len = 4 + (n - 1) * 4 + n * 4
    if len(data) < header_len:
        raise RoughtimeError("truncated message header")
    offsets = [struct.unpack_from("<I", data, 4 + i * 4)[0] for i in range(n - 1)]
    base = 4 + (n - 1) * 4
    tags = [data[base + i * 4 : base + i * 4 + 4] for i in range(n)]
    values = data[header_len:]
    bounds = [0] + offsets + [len(values)]
    for a, b in zip(bounds, bounds[1:]):
        if not 0 <= a <= b <= len(values):
            raise RoughtimeError("offsets out of bounds or non-monotonic")
    return {tags[i]: values[bounds[i] : bounds[i + 1]] for i in range(n)}


_DELE_CONTEXT = b"RoughTime v1 delegation signature\x00"
_SREP_CONTEXT = b"RoughTime v1 response signature\x00"


def merkle_root(leaf_hash: bytes, index: int, path: Sequence[bytes]) -> bytes:
    """Reproduce the Merkle root from a leaf hash and its authentication path.

    At each level, ``index``'s low bit says whether the current node is the
    right (1) or left (0) child of the parent.
    """
    node = leaf_hash
    for sibling in path:
        if index & 1:
            node = hashlib.sha512(b"\x01" + sibling + node).digest()
        else:
            node = hashlib.sha512(b"\x01" + node + sibling).digest()
        index >>= 1
    return node


@dataclass(frozen=True, slots=True)
class RoughtimeResult:
    """A verified Roughtime timestamp.

    Attributes:
        midpoint_unix_s: Server midpoint, Unix seconds.
        radius_s: Stated uncertainty radius, seconds.
        local_send_s: Local clock immediately before the request was sent.
        local_recv_s: Local clock immediately after the reply arrived.

    The two local stamps are populated by :class:`RoughtimeClient`, not by
    :func:`verify_response` — verification is a pure function of the response
    bytes and never reads a clock. They default to ``None`` so a result built
    from bytes alone stays valid.
    """

    midpoint_unix_s: float
    radius_s: float
    local_send_s: float | None = None
    local_recv_s: float | None = None


def _require(msg: dict[bytes, bytes], tags: tuple[bytes, ...], where: str) -> None:
    for tag in tags:
        if tag not in msg:
            raise RoughtimeError(f"{where}: missing tag {tag!r}")


def _u32(value: bytes, name: str) -> int:
    if len(value) != 4:
        raise RoughtimeError(f"{name}: expected 4 bytes, got {len(value)}")
    return struct.unpack("<I", value)[0]


def _u64(value: bytes, name: str) -> int:
    if len(value) != 8:
        raise RoughtimeError(f"{name}: expected 8 bytes, got {len(value)}")
    return struct.unpack("<Q", value)[0]


def verify_response(
    response: bytes,
    nonce: bytes,
    long_term_pubkey: bytes,
    verify: Callable[[bytes, bytes, bytes], bool],
) -> RoughtimeResult:
    """Fully verify a Roughtime response and return its timestamp.

    Raises:
        RoughtimeError: Any structural or cryptographic check fails — a bad
            delegation or response signature, a nonce not provably in the
            Merkle tree, or a midpoint outside the certificate's validity
            window. Never returns unverified time.
    """
    msg = parse_message(response)
    _require(msg, (T_SIG, T_SREP, T_CERT, T_INDX), "response")
    resp_sig, srep, cert = msg[T_SIG], msg[T_SREP], msg[T_CERT]
    index = _u32(msg[T_INDX], "INDX")
    path_blob = msg.get(T_PATH, b"")
    if len(path_blob) % 64 != 0:
        raise RoughtimeError("PATH length not a multiple of 64")
    path = [path_blob[i : i + 64] for i in range(0, len(path_blob), 64)]

    # Delegation chain: long-term key signs DELE.
    cert_msg = parse_message(cert)
    _require(cert_msg, (T_SIG, T_DELE), "cert")
    dele = cert_msg[T_DELE]
    if not verify(long_term_pubkey, cert_msg[T_SIG], _DELE_CONTEXT + dele):
        raise RoughtimeError("delegation signature invalid")
    dele_msg = parse_message(dele)
    _require(dele_msg, (T_PUBK, T_MINT, T_MAXT), "dele")
    mint = _u64(dele_msg[T_MINT], "MINT")
    maxt = _u64(dele_msg[T_MAXT], "MAXT")

    # Response signed by the delegated key.
    if not verify(dele_msg[T_PUBK], resp_sig, _SREP_CONTEXT + srep):
        raise RoughtimeError("response signature invalid")

    srep_msg = parse_message(srep)
    _require(srep_msg, (T_MIDP, T_RADI, T_ROOT), "srep")
    midp = _u64(srep_msg[T_MIDP], "MIDP")
    radi = _u32(srep_msg[T_RADI], "RADI")

    # Nonce must be provably in the tree.
    leaf = hashlib.sha512(b"\x00" + nonce).digest()
    if merkle_root(leaf, index, path) != srep_msg[T_ROOT]:
        raise RoughtimeError("nonce not present in the Merkle tree")

    # Midpoint within the delegation's validity window.
    if not mint <= midp <= maxt:
        raise RoughtimeError("midpoint outside certificate validity window")

    return RoughtimeResult(midpoint_unix_s=midp / 1e6, radius_s=radi / 1e6)


def build_request(nonce: bytes, *, pad_to: int = 1024) -> bytes:
    """Build a padded Roughtime request carrying ``nonce`` (>= ``pad_to`` bytes)."""
    body = build_message({T_NONC: nonce, T_PAD: b""})
    if len(body) < pad_to:
        pad_len = ((pad_to - len(body)) + 3) & ~3  # keep 4-byte alignment
        body = build_message({T_NONC: nonce, T_PAD: b"\x00" * pad_len})
    return body


class RoughtimeClient:
    """One-shot Roughtime client (UDP), mirroring :class:`SntpClient`.

    Args:
        server: Roughtime server hostname.
        public_key: The server's long-term Ed25519 public key (32 bytes).
        port, timeout_s: UDP endpoint + socket timeout.
        socket_factory: Injectable UDP-socket factory (tests).
        time_func: Local clock (injectable).
        verify: ``verify(pubkey, sig, msg) -> bool``. If ``None``, the default
            Ed25519 verifier is resolved (raises ``ConfigError`` if the
            ``[roughtime]`` extra is absent) — never a trust-all fallback.
        nonce_func: Nonce source (injectable; defaults to 32 random bytes).
    """

    def __init__(
        self,
        server: str,
        public_key: bytes,
        *,
        port: int = 2002,
        timeout_s: float = 2.0,
        socket_factory=None,
        time_func=time.time,
        verify=None,
        nonce_func=None,
    ) -> None:
        self._server = server
        self._pub = public_key
        self._port = port
        self._timeout = timeout_s
        self._sock_factory = socket_factory or (
            lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        )
        self._time = time_func
        self._verify = verify
        self._nonce = nonce_func or (lambda: os.urandom(32))

    @property
    def server(self) -> str:
        """The configured server hostname, for logging which server misbehaved."""
        return self._server

    def query(self) -> RoughtimeResult:
        """Perform one Roughtime exchange and return the verified timestamp.

        Raises:
            CollectorTimeout: No reply within the deadline.
            RoughtimeError: Verification or parse failure.
            ConfigError: No verifier and the [roughtime] extra is absent.
        """
        if self._verify is None:
            from .roughtime_ed25519 import default_verify

            self._verify = default_verify()
        nonce = self._nonce()
        request = build_request(nonce)
        sock = self._sock_factory()
        t0 = self._time()
        try:
            sock.settimeout(self._timeout)  # type: ignore[attr-defined]
            sock.sendto(request, (self._server, self._port))  # type: ignore[attr-defined]
            data, _addr = sock.recvfrom(4096)  # type: ignore[attr-defined]
            t1 = self._time()
        except socket.timeout as exc:
            raise CollectorTimeout(
                f"Roughtime server {self._server} timed out after {self._timeout}s"
            ) from exc
        except OSError as exc:
            raise RoughtimeTransportError(
                f"Roughtime query to {self._server} failed: {exc}"
            ) from exc
        finally:
            try:
                sock.close()  # type: ignore[attr-defined]
            except OSError:  # pragma: no cover
                pass
        result = verify_response(data, nonce, self._pub, self._verify)
        return replace(result, local_send_s=t0, local_recv_s=t1)


class RoughtimeCollector:
    """Adapter producing a ``roughtime_time_offset`` sample.

    Args:
        client: A configured :class:`RoughtimeClient`.
        time_func: Local clock used to timestamp the sample.
    """

    channel = CH_ROUGHTIME_TIME

    def __init__(self, client: RoughtimeClient, *, time_func=time.time) -> None:
        self._client = client
        self._time = time_func

    def collect(self) -> Sample:
        """Query once and return the offset sample.

        The offset is taken against the *midpoint* of the exchange, not a clock
        read after it: the latter biases every sample by roughly one network
        transit time. Falls back to a single clock read when a result carries no
        local stamps (an injected client in tests).

        Raises:
            CollectorTimeout, RoughtimeTransportError, RoughtimeError: Propagated
                so staleness (not fake data) covers the gap.
        """
        result = self._client.query()
        if result.local_send_s is not None and result.local_recv_s is not None:
            local = (result.local_send_s + result.local_recv_s) / 2.0
        else:
            local = self._time()
        return Sample(self.channel, local, result.midpoint_unix_s - local)
