# Multi-server Roughtime consensus — design

**Date:** 2026-07-21
**Status:** approved

## Problem

The Roughtime channel polls exactly one server. Its responses are
cryptographically signed, so an on-path attacker cannot forge them — but a
*compromised or simply wrong* server lies unchallenged, and a single unreachable
server takes the whole channel down. The NTP channel already solved this in
v0.1.0 with Marzullo interval intersection over several servers plus an
`ntp_consensus_spread` integrity signal; Roughtime never got the same treatment.
It was deferred explicitly by the v0.1.1 daemon-wiring design.

Roughtime can do better than NTP here. An SNTP interval is `offset ± delay/2` —
inferred from round-trip time. A Roughtime response carries `RADI`, an
uncertainty radius the server **asserts and signs**. A falseticker cannot hide
behind "the network was slow": a signed wrong time is non-repudiable.

## Goal

Poll several Roughtime servers, agree a robust offset by majority, and expose
both the inter-server disagreement and any cryptographic verification failure as
monitored, alarmable channels. Fully offline-testable, no behavior change for
existing single-server deployments.

## Non-goals

- Retaining or exporting misbehavior proofs (the signed response bytes that
  demonstrate a lying server). Worth doing; a separate feature.
- A bundled trust-anchor list. Keys stay explicit on the command line — this
  project does not ship trust decisions.
- Cross-checking Roughtime against NTP consensus. Each channel stays
  independent; the discrepancy engine already compares them downstream.
- Per-server poll intervals. One cadence for the whole channel.

## Design

### 1. Shared consensus core (`collectors/consensus.py`)

`Interval` and `marzullo()` move out of `collectors/ntp_consensus.py` into a new
`collectors/consensus.py`. Both are already pure and protocol-agnostic — only
the *construction* of intervals differs per protocol. No logic changes.

`ntp_consensus.py` re-imports both names, so `from
atri_sangam.collectors.ntp_consensus import Interval, marzullo` keeps working.
`tests/test_ntp_consensus.py` depends on that path and is not touched.

### 2. Local timestamps on the exchange

Building an honest interval needs the local clock on both sides of the round
trip. `RoughtimeResult` gains two fields:

```python
local_send_s: float | None = None   # local clock before send
local_recv_s: float | None = None   # local clock after receive
```

Both default to `None`, so every existing construction site and test is
unaffected. `verify_response()` stays pure — it parses and verifies bytes and
never reads a clock. `RoughtimeClient.query()` stamps the two values around the
socket exchange and attaches them with `dataclasses.replace`.

### 3. Interval construction

For a verified response:

```
local_mid = (t0 + t1) / 2
rtt       = t1 - t0
centre    = midp - local_mid
half      = radi + rtt / 2
Interval(centre - half, centre + half)
```

`RADI` covers only the server's uncertainty about its own clock; it says nothing
about time spent in flight. Feeding raw `[midp ± radi]` to Marzullo would yield
intervals too narrow to overlap honestly, so well-behaved servers on diverse
paths would fail to reach quorum. Adding `rtt/2` makes a slow path *widen* its
interval rather than falsely disagree.

A negative `rtt` (non-monotonic local clock during the exchange) drops that
server from the round with a warning, mirroring the negative-delay guard in
`MultiNtpCollector`.

### 4. Separating transport failure from verification failure

`RoughtimeClient.query()` currently raises `RoughtimeError` for a socket
`OSError` — a DNS failure, an unreachable network, a closed port — which is the
*same* exception it raises for a forged signature. Consensus must not conflate
them: counting an unplugged cable as a cryptographic attack would alarm on
`roughtime_verify_failures` during an ordinary outage, and the channel would cry
wolf exactly where credibility matters.

A new `RoughtimeTransportError(RoughtimeError)` is raised for socket-level
failures instead. Subclassing keeps every existing `except RoughtimeError`
caller — including the single-server `RoughtimeCollector` and the runner — behaving
as it does today, while consensus can catch transport first and fall through to
the crypto case.

### 5. `MultiRoughtimeCollector` (`collectors/roughtime_consensus.py`)

Mirrors `MultiNtpCollector`: takes two or more `RoughtimeClient`s, a
`min_agreement` defaulting to a strict majority (`n // 2 + 1`), and an injectable
`time_func`. Raises `ConfigError` for fewer than two clients or a quorum outside
`[2, n]`.

Per round, each client is classified:

| Outcome | Handling |
| --- | --- |
| `CollectorTimeout` / `RoughtimeTransportError` | drop from the round, log WARNING |
| `RoughtimeError` — bad signature, nonce absent from the Merkle tree, midpoint outside the cert window | drop from the round, log **ERROR**, increment `verify_failures` |
| verified | contribute an interval per §3 |

Order matters: `RoughtimeTransportError` is caught before its `RoughtimeError`
base, so an outage never reaches the verification counter.

The WARNING/ERROR split is the point: an unreachable server is noise, but a
response that fails verification is evidence that something between the monitor
and that key is wrong — a compromised server, a stale trust anchor, or an active
attacker. It must not look like a dropped packet.

Given at least `min_agreement` verified intervals and a Marzullo region, the
round emits:

```python
[Sample(CH_ROUGHTIME_TIME,   now, agreed.midpoint),
 Sample(CH_ROUGHTIME_SPREAD, now, max(abs(o - consensus) for o in offsets)),
 Sample(CH_ROUGHTIME_VERIFY_FAIL, now, float(verify_failures))]
```

Too few verified replies, or no region meeting quorum, raises
`RoughtimeConsensusError` (new, subclassing `CollectorError`). **The verify-failure
sample is still emitted in that case** — a round that fails *because* servers
failed verification is exactly when the count matters most. The offset and
spread samples are not emitted; the engine's staleness detection covers the gap
rather than inventing a number.

### 6. RADI bound against a false-quorum attack

A server's signed RADI radius, fed through §3's interval construction, is
otherwise unbounded: nothing described so far stops a single malicious
server from signing an implausibly wide radius — large enough to overlap
every other configured server, however far apart they truly are — and
manufacturing a quorum that should not exist.

`MultiRoughtimeCollector` therefore rejects (drops, logs at WARNING) any
response whose signed `radius_s` exceeds `max_radius_s`: a finite positive
number, default `DEFAULT_MAX_RADIUS_S = 10.0` seconds, configurable per
instance via the constructor argument of the same name. A non-finite or
non-positive value raises `ConfigError` at construction.

This is a mitigation, not a closure, and the residual it leaves is a
deliberately accepted one. `half = radius_s + rtt / 2.0` has two terms and
the bound covers only the signed one, so a radius that stays *under* the
cap can still be wide enough to bridge two honest servers that genuinely
disagree, producing a confident, wrong consensus offset instead of the
`RoughtimeConsensusError` a round without the liar would correctly raise.
Whether that false consensus is detectable depends entirely on the size of
the bridged disagreement relative to the `roughtime_consensus_spread` alarm
threshold (§7 below): a bridge of several seconds still drives the spread
sample past its alarm, so the wrong answer is loud; a narrower bridge — well
within what an ordinary slow or noisy server could look like, and requiring
no unusual radius at all — produces the same wrong answer with no alarm.
Raising the cost of the attack does not make it impossible, and closing the
sub-threshold case is out of scope for this change. See
`tests/test_roughtime_consensus.py`
(`test_permitted_radius_can_still_bridge_documents_residual` for the
alarming case, `test_sub_threshold_bridge_produces_a_silent_false_consensus`
for the silent one) and the "RADI bound mitigates, but does not close, a
false-quorum attack" requirement in
`openspec/specs/roughtime-time/spec.md`.

### 7. Channels and detectors

Two new constants in `models.py`:

```python
CH_ROUGHTIME_SPREAD = "roughtime_consensus_spread"   # seconds
CH_ROUGHTIME_VERIFY_FAIL = "roughtime_verify_failures"  # count per round
```

Detector defaults in `config.py`:

| Channel | step | cusum | `max_sample_age_s` |
| --- | --- | --- | --- |
| `roughtime_time_offset` | threshold 0.25 (unchanged) | k=0.01, h=0.3 (unchanged) | 120 → **900** |
| `roughtime_consensus_spread` | threshold 0.5 | k=0.05, h=0.5 | 900 |
| `roughtime_verify_failures` | threshold 0.5, **target 0.0** | k=0.5, h=1.0, target 0.0 | 900 |

`roughtime_verify_failures` is a count, not a residual. The 0.5 threshold against
target 0.0 is chosen so a single failure — value 1.0 — trips the step detector on
the very next sample.

**Staleness fix.** `CH_ROUGHTIME_TIME` currently sets `max_sample_age_s=120.0`
while `--roughtime-poll-s` defaults to `300.0`. The staleness sweep fires at
120 s, resets when the next sample lands at 300 s, and fires again — a false
"outage or jamming" alarm on every poll cycle, indefinitely. Roughtime is opt-in
and recent, so no deployment has hit it. Raising the limit to 900 s tolerates
about three missed polls at the default cadence (900 / 300 = 3), matching how
`CH_WWVB_TIME` sets 150 s against its one-frame-per-minute rate.

### 8. CLI and runner wiring

`--roughtime-server` and `--roughtime-pubkey` both become `action="append"`.
The Nth server takes the Nth key. `--roughtime-server` accepts `HOST[:PORT]`, so
servers on non-standard ports (Cloudflare uses 2003) coexist; a bare host falls
back to `--roughtime-port`. New `--roughtime-min-agreement`, mirroring
`--ntp-min-agreement`.

```
atri-sangam-run \
  --roughtime-server roughtime.cloudflare.com:2003 \
  --roughtime-pubkey <base64> \
  --roughtime-server roughtime.int08h.com \
  --roughtime-pubkey <base64> \
  --roughtime-min-agreement 2
```

`_build_roughtime_collector` dispatches on count exactly as
`_build_ntp_collector` does: zero servers → `None` (channel off), one →
`RoughtimeCollector` (unchanged), two or more → `MultiRoughtimeCollector`.

Startup `ConfigError`, never a mid-run failure, for: mismatched server/key counts
(the message names both counts), a non-base64 or non-32-byte key (the message
names the offending server), an unparseable `:PORT`, or a missing `[roughtime]`
extra. A misconfigured trust anchor must never silently degrade into weaker
verification.

`Monitor._roughtime_step` gains the `isinstance(result, list)` handling that
`_ntp_step` already has, so both collector shapes ingest through one path.

### 9. Single-server path

`RoughtimeCollector` keeps its behavior with one correction: it computes the
offset against the *exchange midpoint* `(t0 + t1) / 2` rather than the clock read
after the round trip. The current form biases every offset by roughly one network
transit time. Sub-RTT in magnitude and harmless against a 0.25 s threshold, but
it is wrong, the fix is free once §2 lands, and consensus depends on the same
correction.

## Error handling

Every failure mode is either a startup `ConfigError` (misconfiguration — fail
fast, refuse to run) or a per-round `CollectorError` subclass logged and skipped
(runtime — degrade, never fabricate). Nothing in this design ever emits an
unverified timestamp or substitutes a default for missing data.

## Testing

Entirely offline; no sockets and no network.

- **Consensus logic** — fake clients returning canned `RoughtimeResult`s against
  a fixed clock: honest agreement; one falseticker out-voted by the majority;
  quorum not met (raises); no overlapping region (raises).
- **Verification failures** — a client raising `RoughtimeError` is counted and
  excluded while the honest majority still reaches consensus; the failure sample
  is emitted even when the round itself fails.
- **Transport is not a verification failure** — a client raising
  `RoughtimeTransportError` (or `CollectorTimeout`) is dropped with the failure
  count left at zero. This is the regression guard for the conflation described
  in §4.
- **Interval construction** — width equals `radi + rtt/2` on each side; centre
  uses the exchange midpoint; a negative RTT drops the server.
- **Config validation** — fewer than two clients, and quorum outside `[2, n]`.
- **CLI** — index pairing across repeated flags; mismatched counts; `HOST:PORT`
  parsing with fallback to `--roughtime-port`; one server still builds the
  single-server collector; zero servers still disables the channel.
- **Detectors** — a verify-failure count of 1 alarms; the raised staleness limit
  does not alarm across one 300 s poll gap.
- **Monitor** — a list-returning Roughtime collector ingests every sample.

CI installs only `[dev]` and `[dashboard]`, not `[roughtime]`, so `cryptography`
is normally unavailable there. `_build_roughtime_collector` takes an optional
`verify` parameter for exactly this reason: CLI tests pass a stub verifier and
run in CI rather than skipping as a module; only a test that genuinely needs
real Ed25519 verification uses a narrowly-scoped `pytest.importorskip("cryptography")`.

## Spec updates

`openspec/specs/roughtime-time/spec.md` gains consensus requirements and
scenarios; `openspec/specs/runner/spec.md` documents the repeated flags and the
count-based dispatch.
