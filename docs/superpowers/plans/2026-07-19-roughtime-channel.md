# Roughtime Time Channel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a cryptographically-authenticated Roughtime time channel (`roughtime_time_offset`) — a GPS- and network-MITM-independent time reference — and make it the third honest stream in the `atri-sangam-compare` demo.

**Architecture:** A pure-stdlib `collectors/roughtime.py` (tag-length-value message parse/build, SHA-512 Merkle, a full `verify_response` pipeline, `RoughtimeClient` with an injectable socket/clock/verifier/nonce, `RoughtimeCollector`). Ed25519 verification is an injected `verify(pubkey, sig, msg) -> bool`; the real one lives in `collectors/roughtime_ed25519.py` behind a `[roughtime]` extra (lazy `cryptography`). **Verification is mandatory — no code path returns unverified time; a missing verifier raises `ConfigError`.** The demo injects an honest offset (crypto exercised only in the unit tests).

**Tech Stack:** Python stdlib (`struct`, `hashlib`, `socket`, `os`). `cryptography` only via the optional `[roughtime]` extra, lazy-imported. pytest.

## Global Constraints

- **Stdlib-only core** — `cryptography` is imported only inside `roughtime_ed25519.py`, lazily, and only via the `[roughtime]` extra. No third-party import at load time anywhere in the core.
- **Never trust unverified time** — `verify_response` raises `RoughtimeError` on ANY verification/parse failure and returns only after the cert→SREP signature chain, the Merkle proof, and the validity window all pass. `RoughtimeClient` with no verifier resolves the default, which raises `ConfigError` if the extra is absent — it never falls back to accepting time.
- **No fabricated data** — collector failures propagate (`RoughtimeError`/`CollectorTimeout`); staleness covers the gap.
- **Everything injectable** — socket, clock, verifier, and nonce are parameters, so all tests are offline and deterministic (crafted packets + a fake verifier).
- **MIDP = microseconds since the Unix epoch (uint64 LE); RADI = microseconds (uint32 LE).**
- **Signature contexts (verbatim):** delegation `b"RoughTime v1 delegation signature\x00"`; response `b"RoughTime v1 response signature\x00"`. Signed data = context + sub-message bytes.
- **Merkle (SHA-512):** leaf = `sha512(b"\x00" + nonce)`; node = `sha512(b"\x01" + left + right)`.
- **Channel constant (verbatim):** `CH_ROUGHTIME_TIME = "roughtime_time_offset"`. **Exception:** `RoughtimeError(CollectorError)`. **Extra:** `roughtime = ["cryptography>=42"]`.
- **Test runner:** `PYTHONPATH=src python3 -m pytest` (use `python3`).

---

### Task 1: Message TLV parse/build + RoughtimeError

**Files:**
- Modify: `src/atri_sangam/exceptions.py` (add `RoughtimeError` after `NtpQueryError`)
- Create: `src/atri_sangam/collectors/roughtime.py`
- Test: `tests/test_roughtime.py` (new)

**Interfaces:**
- Consumes: `CollectorError` from `..exceptions`.
- Produces: `RoughtimeError(CollectorError)`; tag constants; `parse_message(data: bytes) -> dict[bytes, bytes]`; `build_message(fields: dict[bytes, bytes]) -> bytes`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_roughtime.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.collectors.roughtime'`.

- [ ] **Step 3: Add the exception**

In `src/atri_sangam/exceptions.py`, immediately after `NtpQueryError`, add:

```python
class RoughtimeError(CollectorError):
    """A Roughtime response was malformed or failed cryptographic verification."""
```

- [ ] **Step 4: Create the module with the codec**

Create `src/atri_sangam/collectors/roughtime.py`:

```python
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
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime.py -v`
Expected: PASS — round-trip, single-field, and three malformed cases.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/exceptions.py src/atri_sangam/collectors/roughtime.py tests/test_roughtime.py
git commit -m "feat(roughtime): message TLV codec + RoughtimeError"
```

---

### Task 2: Merkle root + verify_response (the verification core)

**Files:**
- Modify: `src/atri_sangam/collectors/roughtime.py` (append merkle + verify_response + RoughtimeResult)
- Test: `tests/test_roughtime.py` (append `TestVerify` + a `craft_response` helper)

**Interfaces:**
- Consumes: `parse_message`, tag constants (Task 1); `hashlib`.
- Produces:
  - `merkle_root(leaf_hash: bytes, index: int, path: list[bytes]) -> bytes`.
  - `RoughtimeResult(midpoint_unix_s: float, radius_s: float)` — frozen.
  - `verify_response(response: bytes, nonce: bytes, long_term_pubkey: bytes, verify) -> RoughtimeResult`.
  - Context constants `_DELE_CONTEXT`, `_SREP_CONTEXT`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_roughtime.py`:

```python
import hashlib

from atri_sangam.collectors.roughtime import (
    RoughtimeResult, merkle_root, verify_response,
    _DELE_CONTEXT, _SREP_CONTEXT,
    T_CERT, T_DELE, T_INDX, T_MAXT, T_MIDP, T_MINT, T_PATH, T_PUBK,
    T_RADI, T_ROOT, T_SIG, T_SREP,
)

_LTK = b"L" * 32          # stand-in long-term public key
_DELE_PUBK = b"P" * 32    # stand-in delegated public key
_NONCE = b"\x37" * 32


def craft_response(nonce=_NONCE, midp_us=1_700_000_000_000_000, mint=0, maxt=2**63 - 1, root=None):
    if root is None:
        root = hashlib.sha512(b"\x00" + nonce).digest()  # single-leaf tree
    srep = build_message({
        T_RADI: struct.pack("<I", 1_000_000),
        T_MIDP: struct.pack("<Q", midp_us),
        T_ROOT: root,
    })
    dele = build_message({
        T_MINT: struct.pack("<Q", mint),
        T_MAXT: struct.pack("<Q", maxt),
        T_PUBK: _DELE_PUBK,
    })
    cert = build_message({T_SIG: b"C" * 64, T_DELE: dele})
    return build_message({
        T_SIG: b"R" * 64, T_PATH: b"", T_SREP: srep, T_CERT: cert,
        T_INDX: struct.pack("<I", 0),
    })


def _accept_all(_pub, _sig, _msg):
    return True


class TestMerkle:
    def test_single_leaf_is_root(self):
        leaf = hashlib.sha512(b"\x00" + _NONCE).digest()
        assert merkle_root(leaf, 0, []) == leaf

    def test_two_leaf_left(self):
        leaf = hashlib.sha512(b"\x00" + _NONCE).digest()
        sib = b"\x22" * 64
        expected = hashlib.sha512(b"\x01" + leaf + sib).digest()
        assert merkle_root(leaf, 0, [sib]) == expected  # index bit 0 => we are left


class TestVerify:
    def test_happy_path_returns_time(self):
        result = verify_response(craft_response(), _NONCE, _LTK, _accept_all)
        assert isinstance(result, RoughtimeResult)
        assert result.midpoint_unix_s == pytest.approx(1_700_000_000.0)
        assert result.radius_s == pytest.approx(1.0)

    def test_bad_cert_signature_raises(self):
        # verify returns False for the delegation context only.
        def v(_pub, _sig, msg):
            return not msg.startswith(_DELE_CONTEXT)
        with pytest.raises(RoughtimeError):
            verify_response(craft_response(), _NONCE, _LTK, v)

    def test_bad_response_signature_raises(self):
        def v(_pub, _sig, msg):
            return not msg.startswith(_SREP_CONTEXT)
        with pytest.raises(RoughtimeError):
            verify_response(craft_response(), _NONCE, _LTK, v)

    def test_nonce_not_in_tree_raises(self):
        wrong_root = hashlib.sha512(b"\x00" + b"\x99" * 32).digest()
        with pytest.raises(RoughtimeError):
            verify_response(craft_response(root=wrong_root), _NONCE, _LTK, _accept_all)

    def test_midpoint_outside_validity_raises(self):
        with pytest.raises(RoughtimeError):
            verify_response(
                craft_response(midp_us=10, mint=1_000_000, maxt=2_000_000),
                _NONCE, _LTK, _accept_all,
            )
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime.py::TestVerify -v`
Expected: FAIL — `ImportError: cannot import name 'verify_response'`.

- [ ] **Step 3: Append the verification code**

Add to the imports of `src/atri_sangam/collectors/roughtime.py`:

```python
import hashlib
from dataclasses import dataclass
from typing import Callable, Sequence
```

Append to the module:

```python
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
    """

    midpoint_unix_s: float
    radius_s: float


def _require(msg: dict[bytes, bytes], tags: tuple[bytes, ...], where: str) -> None:
    for tag in tags:
        if tag not in msg:
            raise RoughtimeError(f"{where}: missing tag {tag!r}")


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
    (index,) = struct.unpack("<I", msg[T_INDX])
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
    (mint,) = struct.unpack("<Q", dele_msg[T_MINT])
    (maxt,) = struct.unpack("<Q", dele_msg[T_MAXT])

    # Response signed by the delegated key.
    if not verify(dele_msg[T_PUBK], resp_sig, _SREP_CONTEXT + srep):
        raise RoughtimeError("response signature invalid")

    srep_msg = parse_message(srep)
    _require(srep_msg, (T_MIDP, T_RADI, T_ROOT), "srep")
    (midp,) = struct.unpack("<Q", srep_msg[T_MIDP])
    (radi,) = struct.unpack("<I", srep_msg[T_RADI])

    # Nonce must be provably in the tree.
    leaf = hashlib.sha512(b"\x00" + nonce).digest()
    if merkle_root(leaf, index, path) != srep_msg[T_ROOT]:
        raise RoughtimeError("nonce not present in the Merkle tree")

    # Midpoint within the delegation's validity window.
    if not mint <= midp <= maxt:
        raise RoughtimeError("midpoint outside certificate validity window")

    return RoughtimeResult(midpoint_unix_s=midp / 1e6, radius_s=radi / 1e6)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime.py -v`
Expected: PASS — merkle (single + two-leaf) and all five verify cases (happy + four failures).

- [ ] **Step 5: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS — no regressions.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/collectors/roughtime.py tests/test_roughtime.py
git commit -m "feat(roughtime): SHA-512 Merkle + full verify_response pipeline"
```

---

### Task 3: RoughtimeClient + RoughtimeCollector + channel + defaults

**Files:**
- Modify: `src/atri_sangam/models.py` (add `CH_ROUGHTIME_TIME`)
- Modify: `src/atri_sangam/config.py` (default detector for the channel)
- Modify: `src/atri_sangam/collectors/roughtime.py` (append client/collector + build_request)
- Test: `tests/test_roughtime.py` (append `TestClient`)

**Interfaces:**
- Consumes: `verify_response` (Task 2); `Sample`, `CH_ROUGHTIME_TIME` from `..models`; `CollectorTimeout` from `..exceptions`; `socket`, `os`, `time`.
- Produces:
  - `CH_ROUGHTIME_TIME = "roughtime_time_offset"`.
  - `build_request(nonce: bytes, *, pad_to: int = 1024) -> bytes`.
  - `RoughtimeClient(server, public_key, *, port=2002, timeout_s=2.0, socket_factory=None, time_func=time.time, verify=None, nonce_func=None)` with `query() -> RoughtimeResult`.
  - `RoughtimeCollector(client, *, time_func=time.time)` with `channel = CH_ROUGHTIME_TIME` and `collect() -> Sample`.
  - A `_default_detectors` entry for `CH_ROUGHTIME_TIME`.

- [ ] **Step 1: Add the channel constant**

In `src/atri_sangam/models.py`, after the `CH_WWVB_TIME = ...` line, add:

```python
CH_ROUGHTIME_TIME = "roughtime_time_offset"  # seconds: Roughtime midpoint minus local clock
```

- [ ] **Step 2: Add the detector default**

In `src/atri_sangam/config.py`, inside `_default_detectors()` (after the `CH_WWVB_TIME` entry), add:

```python
            models.CH_ROUGHTIME_TIME: DetectorConfig(
                step=StepConfig(threshold=0.25),         # ms-class network time
                cusum=CusumConfig(k=0.01, h=0.3),
                max_sample_age_s=120.0,
            ),
```

- [ ] **Step 3: Write the failing client tests**

Append to `tests/test_roughtime.py`:

```python
from atri_sangam.collectors.roughtime import (
    RoughtimeClient, RoughtimeCollector, build_request,
)
from atri_sangam.exceptions import CollectorTimeout
from atri_sangam.models import CH_ROUGHTIME_TIME


class _FakeUdp:
    def __init__(self, reply, *, timeout=False):
        self._reply = reply
        self._timeout = timeout
        self.sent = None
        self.closed = False

    def settimeout(self, _t):
        pass

    def sendto(self, data, _addr):
        self.sent = data

    def recvfrom(self, _n):
        if self._timeout:
            import socket as _s
            raise _s.timeout("no reply")
        return self._reply, ("127.0.0.1", 2002)

    def close(self):
        self.closed = True


class TestClient:
    def test_build_request_is_padded_and_carries_nonce(self):
        req = build_request(_NONCE)
        assert len(req) >= 1024
        assert _NONCE in req

    def test_query_returns_verified_time(self):
        sock = _FakeUdp(craft_response())
        client = RoughtimeClient(
            "test.invalid", _LTK,
            socket_factory=lambda: sock,
            verify=_accept_all,
            nonce_func=lambda: _NONCE,
        )
        result = client.query()
        assert result.midpoint_unix_s == pytest.approx(1_700_000_000.0)
        assert sock.closed

    def test_timeout_raises(self):
        client = RoughtimeClient(
            "test.invalid", _LTK,
            socket_factory=lambda: _FakeUdp(b"", timeout=True),
            verify=_accept_all,
            nonce_func=lambda: _NONCE,
        )
        with pytest.raises(CollectorTimeout):
            client.query()

    def test_collector_emits_offset_sample(self):
        sock = _FakeUdp(craft_response())
        client = RoughtimeClient(
            "test.invalid", _LTK,
            socket_factory=lambda: sock, verify=_accept_all, nonce_func=lambda: _NONCE,
        )
        collector = RoughtimeCollector(client, time_func=lambda: 1_700_000_000.4)
        sample = collector.collect()
        assert sample.channel == CH_ROUGHTIME_TIME
        assert sample.value == pytest.approx(-0.4, abs=1e-6)  # midpoint 1.7e9 minus local 1.7e9+0.4
```

- [ ] **Step 4: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime.py::TestClient -v`
Expected: FAIL — `ImportError: cannot import name 'RoughtimeClient'`.

- [ ] **Step 5: Append client/collector**

Add to the imports of `src/atri_sangam/collectors/roughtime.py`:

```python
import os
import socket
import time

from ..exceptions import CollectorTimeout
from ..models import CH_ROUGHTIME_TIME, Sample
```

Append to the module:

```python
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
        try:
            sock.settimeout(self._timeout)  # type: ignore[attr-defined]
            sock.sendto(request, (self._server, self._port))  # type: ignore[attr-defined]
            data, _addr = sock.recvfrom(4096)  # type: ignore[attr-defined]
        except socket.timeout as exc:
            raise CollectorTimeout(
                f"Roughtime server {self._server} timed out after {self._timeout}s"
            ) from exc
        except OSError as exc:
            raise RoughtimeError(f"Roughtime query to {self._server} failed: {exc}") from exc
        finally:
            try:
                sock.close()  # type: ignore[attr-defined]
            except OSError:  # pragma: no cover
                pass
        return verify_response(data, nonce, self._pub, self._verify)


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

        Raises:
            CollectorTimeout, RoughtimeError: Propagated so staleness (not fake
                data) covers the gap.
        """
        result = self._client.query()
        now = self._time()
        return Sample(self.channel, now, result.midpoint_unix_s - now)
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime.py -v`
Expected: PASS — request padding, verified query, timeout, collector offset.

- [ ] **Step 7: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add src/atri_sangam/models.py src/atri_sangam/config.py \
        src/atri_sangam/collectors/roughtime.py tests/test_roughtime.py
git commit -m "feat(roughtime): RoughtimeClient/Collector + channel + defaults"
```

---

### Task 4: Real Ed25519 verifier + [roughtime] extra

**Files:**
- Create: `src/atri_sangam/collectors/roughtime_ed25519.py`
- Modify: `pyproject.toml` (add the `roughtime` optional dependency)
- Test: `tests/test_roughtime.py` (append `TestDefaultVerify`)

**Interfaces:**
- Consumes: `cryptography` (lazy); `ConfigError` from `..exceptions`.
- Produces: `ed25519_verify(pubkey, sig, msg) -> bool`; `default_verify() -> Callable` (raises `ConfigError` if `cryptography` is absent).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_roughtime.py`:

```python
class TestDefaultVerify:
    def test_missing_cryptography_raises_configerror(self, monkeypatch):
        import builtins

        from atri_sangam.collectors.roughtime_ed25519 import default_verify
        from atri_sangam.exceptions import ConfigError

        real_import = builtins.__import__

        def no_crypto(name, *args, **kwargs):
            if name == "cryptography" or name.startswith("cryptography."):
                raise ImportError("no cryptography")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_crypto)
        with pytest.raises(ConfigError):
            default_verify()

    def test_ed25519_verify_rejects_a_bad_signature(self):
        pytest.importorskip("cryptography")
        from atri_sangam.collectors.roughtime_ed25519 import ed25519_verify

        # 32-byte junk key, 64-byte junk sig → must return False, not raise.
        assert ed25519_verify(b"\x00" * 32, b"\x00" * 64, b"hello") is False
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime.py::TestDefaultVerify -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.collectors.roughtime_ed25519'`.

- [ ] **Step 3: Create the verifier module**

Create `src/atri_sangam/collectors/roughtime_ed25519.py`:

```python
"""Real Ed25519 verification for Roughtime (the ``[roughtime]`` extra).

Isolated so the stdlib-only core never imports ``cryptography`` at load time:
``ed25519_verify`` imports it lazily, and ``default_verify`` turns its absence
into a loud ``ConfigError`` rather than a silent trust-everything fallback.
"""

from __future__ import annotations

from typing import Callable

from ..exceptions import ConfigError


def ed25519_verify(pubkey: bytes, sig: bytes, msg: bytes) -> bool:
    """Return ``True`` iff ``sig`` is a valid Ed25519 signature of ``msg``."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        Ed25519PublicKey.from_public_bytes(pubkey).verify(sig, msg)
        return True
    except (InvalidSignature, ValueError):
        return False


def default_verify() -> Callable[[bytes, bytes, bytes], bool]:
    """Return the Ed25519 verifier, or raise if the ``[roughtime]`` extra is absent."""
    try:
        import cryptography  # noqa: F401
    except ImportError as exc:
        raise ConfigError(
            "Roughtime verification needs the [roughtime] extra: "
            "pip install 'atri-sangam[roughtime]'"
        ) from exc
    return ed25519_verify
```

- [ ] **Step 4: Add the extra**

In `pyproject.toml`, under `[project.optional-dependencies]`, add:

```toml
roughtime = ["cryptography>=42"]
```

(Place it alongside `serial`/`dashboard`; do not disturb the others.)

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime.py -v`
Expected: PASS — missing-cryptography → `ConfigError`; a bad signature → `False`. (If `cryptography` is not installed, the second test is skipped via `importorskip`.)

- [ ] **Step 6: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add src/atri_sangam/collectors/roughtime_ed25519.py pyproject.toml tests/test_roughtime.py
git commit -m "feat(roughtime): Ed25519 verifier behind the [roughtime] extra"
```

---

### Task 5: Third stream in the compare demo

**Files:**
- Modify: `src/atri_sangam/compare.py`
- Test: `tests/test_compare.py`

**Interfaces:**
- Consumes: `CH_ROUGHTIME_TIME`; the existing `run_comparison` structure.
- Produces: a third honest `roughtime_time_offset` stream in `run_comparison` + `CompareRow`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_compare.py`:

```python
from atri_sangam.models import CH_ROUGHTIME_TIME


class TestRoughtimeStream:
    def test_time_walk_roughtime_stays_clean_like_ntp(self):
        engine, rows = run_comparison("time_walk", 180.0)
        status = engine.status()
        assert status[CH_GPS_TIME]["alarms"] > 0        # GPS spoof caught
        assert status[CH_NTP_TIME]["alarms"] == 0       # NTP holds
        assert status[CH_ROUGHTIME_TIME]["alarms"] == 0  # Roughtime holds
        # the row carries the third series
        assert any(r.roughtime_time_offset is not None for r in rows)

    def test_roughtime_stream_stays_flat(self):
        _, rows = run_comparison("time_walk", 180.0)
        vals = [r.roughtime_time_offset for r in rows if r.roughtime_time_offset is not None]
        assert vals and all(abs(v) < 0.05 for v in vals)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_compare.py::TestRoughtimeStream -v`
Expected: FAIL — `AttributeError: 'CompareRow' object has no attribute 'roughtime_time_offset'`.

- [ ] **Step 3: Add the third stream to `compare.py`**

In `src/atri_sangam/compare.py`:

Add the import: extend the models import to include `CH_ROUGHTIME_TIME`:

```python
from .models import CH_GPS_TIME, CH_NTP_TIME, CH_ROUGHTIME_TIME, Sample
```

Add a field to `CompareRow` (after `ntp_time_offset`):

```python
    roughtime_time_offset: float | None
```

In `run_comparison`, add a `roughtime_offset_fn` parameter (after `ntp_offset_fn`):

```python
    roughtime_offset_fn: Callable[[float], float] | None = None,
```

After the `ntp_offset_fn = ntp_offset_fn or _honest_ntp(rng)` line, add:

```python
    roughtime_offset_fn = roughtime_offset_fn or _honest_ntp(rng)
```

In the per-frame loop, alongside the NTP ingest (inside the `if t >= next_ntp:` block), also ingest the Roughtime sample:

```python
            engine.ingest(
                Sample(CH_ROUGHTIME_TIME, frame.true_unix_time, roughtime_offset_fn(frame.true_unix_time))
            )
```

In the `CompareRow(...)` construction, add:

```python
                roughtime_time_offset=_last(status, CH_ROUGHTIME_TIME),
```

(The `_honest_ntp` helper — an offset ~0 with seeded noise — is reused for the Roughtime stream; in the demo it is honest and independent, so it stays flat.)

- [ ] **Step 4: Update the report to show three streams**

In `_print_report`, extend the header and rows to include a `roughtime_time_offset` column, and add its alarm count to the summary. Concretely, add `CH_ROUGHTIME_TIME` alarms to the printed line and a third data column mirroring the NTP one (same formatting). Keep the verdict logic: GPS alarmed while both NTP and Roughtime clean → the independent channels caught the spoof.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_compare.py -v`
Expected: PASS — Roughtime stays clean alongside NTP while GPS alarms.

- [ ] **Step 6: Run the full suite + eyeball the demo**

Run: `PYTHONPATH=src python3 -m pytest -q` (PASS) then
`PYTHONPATH=src python3 -m atri_sangam.compare --scenario time_walk`
Expected: three columns; GPS climbs into ALARM, NTP and Roughtime both flat.

- [ ] **Step 7: Commit**

```bash
git add src/atri_sangam/compare.py tests/test_compare.py
git commit -m "feat(compare): add Roughtime as a third independent stream"
```

---

### Task 6: openspec contract + README

**Files:**
- Create: `openspec/specs/roughtime-time/spec.md`
- Modify: `README.md`

**Interfaces:**
- Consumes: behavior from Tasks 1–5.
- Produces: docs; no code.

- [ ] **Step 1: Write the openspec contract**

Create `openspec/specs/roughtime-time/spec.md`:

```markdown
# roughtime-time Specification

## Purpose

Provide a cryptographically-authenticated, GPS- and network-MITM-independent
time reference by querying a Roughtime server, producing `roughtime_time_offset`
samples (verified midpoint minus local clock, seconds).

## Requirements

### Requirement: Verified time only

The system SHALL return a Roughtime timestamp only after verifying the
delegation-certificate signature (by the server's long-term key), the response
signature (by the delegated key), the presence of the client nonce in the
response's Merkle tree, and the midpoint's position inside the certificate
validity window. Any failure SHALL raise `RoughtimeError`; no path returns
unverified time.

#### Scenario: A bad response signature is rejected

- **GIVEN** a crafted response whose response-signature check fails
- **WHEN** it is verified
- **THEN** `RoughtimeError` is raised and no timestamp is returned

#### Scenario: A nonce absent from the tree is rejected

- **GIVEN** a response whose Merkle root does not cover the client nonce
- **WHEN** it is verified
- **THEN** `RoughtimeError` is raised

### Requirement: Verification requires the crypto extra

The system SHALL perform Ed25519 verification through an injectable verifier,
and SHALL raise `ConfigError` when no verifier is supplied and the `[roughtime]`
extra (cryptography) is not installed — it SHALL NOT fall back to accepting
unverified time.

#### Scenario: Missing extra fails loud

- **GIVEN** no injected verifier and `cryptography` absent
- **WHEN** the default verifier is resolved
- **THEN** `ConfigError` is raised

### Requirement: Independent third stream

The comparison demo SHALL run `roughtime_time_offset` as a third honest stream
so that, under a GPS time spoof, the GPS channel alarms while both the NTP and
Roughtime channels stay clean.

#### Scenario: Roughtime holds under a GPS spoof

- **GIVEN** the `time_walk` comparison scenario
- **WHEN** it runs
- **THEN** `gps_time_offset` alarms while `roughtime_time_offset` does not
```

- [ ] **Step 2: Update the README**

Add a short "Roughtime" note to the channels/roadmap: the `roughtime_time_offset` channel is implemented (cryptographically-verified network time via the `[roughtime]` extra), it is the third stream in `atri-sangam-compare`, and daemon `--roughtime-server` wiring is a follow-up. Update the roadmap bullet accordingly. Keep to real symbols/flags.

- [ ] **Step 3: Verify the docs reference real symbols**

Run: `PYTHONPATH=src python3 -c "from atri_sangam.collectors.roughtime import RoughtimeClient, RoughtimeCollector, verify_response, merkle_root, build_message, parse_message; from atri_sangam.collectors.roughtime_ed25519 import default_verify; from atri_sangam.models import CH_ROUGHTIME_TIME; from atri_sangam.exceptions import RoughtimeError; print('ok')"`
Expected: prints `ok`.

- [ ] **Step 4: Commit**

```bash
git add openspec/specs/roughtime-time/spec.md README.md
git commit -m "docs(roughtime): spec contract + README channel note"
```

---

## Self-Review

**1. Spec coverage** — every design decision maps to a task:
- Injectable verifier + `[roughtime]` extra (decision 1) → Task 3 (`verify` param, default resolve) + Task 4 (real Ed25519 + `ConfigError` when absent).
- Focused single-query verify (decision 2) → Task 1 (codec) + Task 2 (Merkle + `verify_response` chain + validity).
- Channel + third stream in the demo (decision 3) → Task 3 (channel/collector) + Task 5 (compare).
- Never-trust-unverified → Task 2 (raises on every failure), Task 3 (`query` resolves default, no fallback), Task 4 (`ConfigError`), tested in `TestVerify`/`TestDefaultVerify`.
- Files add/change list from the design → all covered.

**2. Placeholder scan** — no TBD/TODO. Every code step shows complete code; the `craft_response` test helper builds real nested messages via `build_message` (independent of `verify_response`, which parses them back). Task 5 steps 4 and README (Task 6 step 2) are prose edits to existing files, described concretely (columns/summary line, roadmap bullet) rather than pasted verbatim because they weave into existing formatting — the required content (a third column mirroring NTP; the channel note) is fully specified.

**3. Type consistency** — `parse_message`/`build_message`, tag constants `T_*`, `merkle_root(leaf_hash, index, path)`, `RoughtimeResult(midpoint_unix_s, radius_s)`, `verify_response(response, nonce, long_term_pubkey, verify)`, `RoughtimeClient(server, public_key, *, …, verify, nonce_func).query()`, `RoughtimeCollector(client).collect()`, `CH_ROUGHTIME_TIME`, `RoughtimeError`, `ed25519_verify`/`default_verify`, and `CompareRow.roughtime_time_offset` are named identically across tasks and tests.

**Security note for the final review:** the load-bearing property is that no path returns time without (a) both signature checks passing, (b) the Merkle proof reproducing `ROOT`, and (c) `MINT ≤ MIDP ≤ MAXT`; and that a missing verifier is `ConfigError`, never trust-all. The whole-branch review should confirm no early-return or exception-swallow bypasses these.
