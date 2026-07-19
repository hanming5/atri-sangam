"""Roughtime — a cryptographically-authenticated, GPS-independent time channel.

Roughtime returns a *signed* timestamp: an on-path attacker cannot forge it
without the server's Ed25519 key, and the client nonce is proven present in a
Merkle tree so a lying server can be caught. This module is pure stdlib except
for an injected ``verify`` callable (Ed25519 lives behind the ``[roughtime]``
extra). Nothing here ever returns unverified time.

Spec: ``openspec/specs/roughtime-time/spec.md``.
"""

from __future__ import annotations

import struct

from ..exceptions import RoughtimeError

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
