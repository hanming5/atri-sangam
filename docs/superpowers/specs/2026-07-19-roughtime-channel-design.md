# Roughtime Time Channel — Design

**Status:** Approved (brainstorming complete, decisions settled). Pending: spec review → `writing-plans` → TDD. Not yet implemented.
**Date:** 2026-07-19

## Goal

Add a **Roughtime** time channel: a cryptographically-authenticated, GPS-independent time reference that is also resistant to network MITM (which plain NTP is not). This is the strongest independent time source of the three network channels — an on-path attacker cannot forge it without the server's Ed25519 key, and the nonce chaining lets a client *prove* a server lied. It becomes the third independent stream in the no-hardware two-stream proof (`atri-sangam-compare`).

## Decisions (settled)

1. **Injectable verifier + `[roughtime]` extra.** The core stays stdlib-only. Verification is done through an injected `verify(pubkey, sig, msg) -> bool`. A real Ed25519 verifier ships behind an optional `[roughtime]` extra (`cryptography`), lazy-imported like `pyserial`. **Verification is required** — there is no "trust unverified" fallback; a missing verifier is a `ConfigError`, never accepted time.
2. **Focused single-query verify.** Parse the tag-length-value message, verify the delegation-cert → SREP signature chain and the (single-nonce) Merkle path, check the cert validity window, extract MIDP + RADI. Deferred: request batching / multi-nonce Merkle roots, draft-version negotiation, real-server interop tuning.
3. **Channel + third stream in the demo.** Add the channel, `RoughtimeClient`/`RoughtimeCollector`, and detector defaults, and extend `atri-sangam-compare` with a third honest stream. Runner/CLI `--roughtime-server` wiring is a follow-up (as NTP/WWVB went).

## Wire format (Roughtime, IETF-draft semantics)

A Roughtime message is a set of tagged fields:
- `num_fields` — uint32 LE.
- `offsets[]` — `num_fields - 1` uint32 LE end-offsets into the values region.
- `tags[]` — `num_fields` uint32 LE tag values (a tag is 4 ASCII bytes read as LE uint32); ascending.
- `values` — concatenated; field *i* spans `[offsets[i-1], offsets[i])` (0 and end implied).

**Response** top-level tags: `SIG` (64-byte Ed25519 over the response), `PATH` (Merkle path, k×64 bytes), `SREP` (signed-response sub-message), `CERT` (delegation sub-message), `INDX` (uint32 leaf index).
- `SREP`: `RADI` (uint32 µs radius), `MIDP` (uint64 µs since Unix epoch), `ROOT` (64-byte Merkle root).
- `CERT`: `SIG` (64-byte over `DELE`), `DELE` sub-message.
- `DELE`: `MINT` (uint64 µs), `MAXT` (uint64 µs), `PUBK` (32-byte delegated key).

**Merkle tree (SHA-512):** leaf = `sha512(b"\x00" + nonce)`; interior node = `sha512(b"\x01" + left + right)`; walking `PATH` per the bits of `INDX` must reproduce `ROOT`. Single-leaf case: empty `PATH`, `ROOT == leaf`.

**Signature contexts:** delegation = `b"RoughTime v1 delegation signature\x00"`; response = `b"RoughTime v1 response signature\x00"`. Signed data = context + sub-message bytes.

## Module `collectors/roughtime.py` (pure stdlib)

```python
def parse_message(data: bytes) -> dict[bytes, bytes]         # tag(4B) -> value; bounds-checked, RoughtimeError on malformed
def build_message(fields: dict[bytes, bytes]) -> bytes       # sorted tags (tests + request building)
def merkle_root(leaf_hash: bytes, index: int, path: list[bytes]) -> bytes

@dataclass(frozen=True, slots=True)
class RoughtimeResult:
    midpoint_unix_s: float
    radius_s: float

def verify_response(
    response: bytes, nonce: bytes, long_term_pubkey: bytes,
    verify: Callable[[bytes, bytes, bytes], bool],
) -> RoughtimeResult:
    """Full verification. Raises RoughtimeError on ANY failure:
       - CERT sig by long_term_pubkey over DELE fails
       - response SIG by DELE.PUBK over SREP fails
       - nonce not provably in the Merkle tree (ROOT mismatch)
       - MIDP outside [MINT, MAXT]
       - malformed / missing tags
       Never returns unverified time."""
```

- **`RoughtimeClient(server, public_key, *, port=2002, timeout_s=2.0, socket_factory=None, time_func=time.time, verify=None)`** — mirrors `SntpClient`. `query() -> RoughtimeResult` builds a padded request with a fresh 32-byte nonce, sends over UDP, receives, and calls `verify_response`. If `verify is None`, resolve the default Ed25519 verifier (raises `ConfigError` if the `[roughtime]` extra is absent). Typed failures: `CollectorTimeout` (no reply), `RoughtimeError` (verification / parse).
- **`RoughtimeCollector`** — `channel = CH_ROUGHTIME_TIME`; `collect() -> Sample`: `offset = result.midpoint_unix_s - local_recv`; returns `Sample(CH_ROUGHTIME_TIME, local_recv, offset)`. No fabricated data — failures propagate; staleness covers the gap.

## Ed25519 verifier (`collectors/roughtime_ed25519.py`, `[roughtime]` extra)

```python
def ed25519_verify(pubkey: bytes, sig: bytes, msg: bytes) -> bool  # lazy-imports cryptography; False on bad sig
def default_verify() -> Callable[..., bool]                         # returns ed25519_verify, or raises ConfigError if cryptography absent
```
Lazy import inside the function, guarded — the stdlib core never imports `cryptography` at load time.

## Channel, exception, detectors

- `models.py`: `CH_ROUGHTIME_TIME = "roughtime_time_offset"` (seconds: Roughtime midpoint minus local clock).
- `exceptions.py`: `RoughtimeError(CollectorError)`.
- `config.py` default: `DetectorConfig(step=StepConfig(threshold=0.25), cusum=CusumConfig(k=0.01, h=0.3), max_sample_age_s=120.0)` — like NTP; Roughtime is millisecond-class network time.

## Demo integration (`compare.py`)

Add a third honest stream: `CH_ROUGHTIME_TIME`, injected with an honest offset (~0 + seeded noise) on the same cadence as NTP — so under the `time_walk` GPS spoof, GPS diverges and alarms while **both** the NTP and the Roughtime channels stay flat and clean. The report and (optionally) the chart show three streams. The real crypto path is exercised in `test_roughtime.py`, not the demo (the demo injects the offset, keeping it deterministic and dependency-free).

## Files

- **Add:** `collectors/roughtime.py`, `collectors/roughtime_ed25519.py`, `tests/test_roughtime.py`, `openspec/specs/roughtime-time/spec.md`.
- **Modify:** `models.py` (+`CH_ROUGHTIME_TIME`), `exceptions.py` (+`RoughtimeError`), `config.py` (+ default), `pyproject.toml` (+`[roughtime]` extra `cryptography>=42`), `compare.py` (+3rd stream), `tests/test_compare.py`, `README.md`.

## Testing (TDD, offline)

- `parse_message` / `build_message` round-trip; malformed (bad num_fields, non-monotonic offsets, out-of-bounds) → `RoughtimeError`.
- `merkle_root`: single leaf (empty path → leaf); a two-leaf tree with a crafted sibling reproduces the expected root.
- `verify_response` with a **crafted response** + a **fake `verify`**:
  - happy path (verify → True, nonce in tree, MIDP within validity) → correct `RoughtimeResult`.
  - `verify` returns False (cert or response sig) → `RoughtimeError`.
  - nonce absent from the Merkle tree (ROOT mismatch) → `RoughtimeError`.
  - MIDP outside `[MINT, MAXT]` → `RoughtimeError`.
- `RoughtimeClient` with a fake socket returning a crafted response + injected fake verify → correct offset; timeout → `CollectorTimeout`.
- `default_verify` raising `ConfigError` when `cryptography` is unavailable (monkeypatch the import) — mirrors the `SerialSource` no-pyserial test.
- `compare`: `time_walk` → `roughtime_time_offset` alarms count 0 (stays clean) alongside NTP, while GPS alarms.
- All offline/deterministic — crafted packets + fake verifier; no network, no real crypto required for the suite (the real Ed25519 verifier is exercised only if `cryptography` is present).

## Out of scope (v1)

- Runner/CLI `--roughtime-server` poller wiring (follow-up).
- Request batching / Merkle roots over many nonces; draft-version negotiation; real-server interop quirks.

## Related

- Precedents: `collectors/ntp.py` (`SntpClient` injectable socket → `NtpCollector`); `collectors/wwvb.py` (auditable pure protocol + typed errors); `[serial]` extra + lazy import (`SerialSource`); the two-stream demo `compare.py`.
- Roughtime is the "escapes the network failure domain too" channel flagged in the early landscape analysis — NTP escapes the GPS domain but shares the network domain; Roughtime's crypto authentication is what breaks that.
