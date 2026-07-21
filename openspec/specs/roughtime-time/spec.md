# roughtime-time Specification

## Purpose

Provide a cryptographically-authenticated, GPS- and network-MITM-independent
time reference. A single configured server produces `roughtime_time_offset`
samples (verified server midpoint minus the local exchange midpoint, seconds).
Two or more servers turn the channel into a consensus that out-votes a
minority of lying or compromised servers whose claimed uncertainty is
implausible. A server signing a large-but-permitted uncertainty can still skew
the result — see the RADI bound mitigates, but does not close, a false-quorum
attack requirement below. The consensus exposes inter-server disagreement as
`roughtime_consensus_spread` and cryptographic-verification failures as
`roughtime_verify_failures`.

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

### Requirement: Marzullo consensus offset

The system SHALL, given two or more configured servers, build each server's
Marzullo interval as `[centre - half, centre + half]`, where `centre` is the
server's signed midpoint minus the local exchange midpoint
(`(local_send_s + local_recv_s) / 2`) and `half` is the server's signed RADI
uncertainty plus half the measured round-trip time — so a slow path widens its
interval rather than falsely disagreeing with a fast one. The consensus offset
SHALL be the midpoint of the tightest region overlapped by at least the
configured quorum of servers.

#### Scenario: Honest servers agree

- **GIVEN** three Roughtime servers reporting offsets within a few
  milliseconds of each other
- **WHEN** a consensus round runs with the default quorum
- **THEN** the consensus offset is the intersected midpoint of all three
  servers' intervals

### Requirement: Disagreement channel

The system SHALL emit, alongside the consensus sample, a
`roughtime_consensus_spread` sample equal to the maximum absolute deviation of
any verified server's centre from the consensus, in seconds.

#### Scenario: A falseticker is out-voted

- **GIVEN** two honest servers agreeing near 0 s and one falseticker reporting
  an offset 60 s away, all three passing verification
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset holds near 0 s, the falseticker's interval is
  excluded from the agreeing region, and `roughtime_consensus_spread` reflects
  its distance from consensus

### Requirement: Quorum and configuration

The system SHALL require at least two clients and a quorum in the range
`[2, client_count]`, defaulting to a strict majority `count // 2 + 1`, and
SHALL raise `ConfigError` for a client count below two or a quorum outside
that range.

#### Scenario: Fewer than two servers is rejected

- **GIVEN** a single Roughtime client
- **WHEN** a `MultiRoughtimeCollector` is constructed
- **THEN** `ConfigError` is raised

### Requirement: Verification failures are excluded, logged, and counted

A response failing cryptographic verification (`RoughtimeError`, excluding its
transport subclass) SHALL be excluded from the round's intervals, logged at
ERROR naming the offending server, and counted on `roughtime_verify_failures`.

#### Scenario: A forged response is counted while the majority still agrees

- **GIVEN** three servers, one of which returns a response that fails
  cryptographic verification while the other two respond and agree
- **WHEN** a consensus round runs with quorum 2
- **THEN** the round returns a consensus offset from the two honest servers
  and `roughtime_verify_failures` is 1

### Requirement: Transport failures are not verification failures

A `CollectorTimeout` or `RoughtimeTransportError` (DNS failure, unreachable
network, closed port) SHALL be excluded from the round's intervals, logged at
WARNING, and SHALL NOT increment `roughtime_verify_failures` — an outage is
noise, not evidence of an attack.

#### Scenario: An unreachable server leaves the failure count at zero

- **GIVEN** one server that raises `RoughtimeTransportError` and two servers
  that respond and agree
- **WHEN** a consensus round runs with quorum 2
- **THEN** the round succeeds using the two honest servers and
  `roughtime_verify_failures` is 0

### Requirement: No fabricated consensus, evidence preserved

The system SHALL raise `RoughtimeConsensusError` when fewer than the quorum of
servers verify, or when the verified responders fail to agree, and SHALL NOT
emit an offset or spread sample in that case — channel silence is handled by
staleness detection. Unlike NTP, which has no verification-failure channel,
Roughtime still carries the `roughtime_verify_failures` sample the round
produced, so evidence of why the round failed is persisted rather than only
logged.

#### Scenario: A fully-forged round emits only evidence

- **GIVEN** quorum 2 of 3 servers, and all three responses fail cryptographic
  verification
- **WHEN** a consensus round runs
- **THEN** `RoughtimeConsensusError` is raised with no offset or spread
  sample, and its carried samples include `roughtime_verify_failures` at 3

### Requirement: RADI bound mitigates, but does not close, a false-quorum attack

The system SHALL reject (drop, log at WARNING) any server whose signed RADI
radius exceeds `max_radius_s` (a finite positive number, default 10.0 s,
configurable per instance; a non-finite or non-positive value SHALL raise
`ConfigError`). This bounds — but does not eliminate — a single malicious
server's ability to widen its interval enough to overlap every honest server
and manufacture a quorum that should not exist: a radius that stays under the
bound can still bridge two honest servers that genuinely disagree. The
liar's own centre still contributes to `roughtime_consensus_spread`, so the
false consensus is accompanied by a spread alarm rather than silence *only
when the bridged disagreement exceeds the spread channel's alarm threshold*.
For a bridged disagreement below that threshold, the false consensus is
silent: no alarm accompanies the wrong offset.

#### Scenario: A permitted radius still bridges two disagreeing honest servers past the alarm threshold

- **GIVEN** two honest servers disagreeing by several seconds and a third
  server whose radius is under `max_radius_s` but wide enough to pairwise
  overlap both
- **WHEN** a consensus round runs at quorum 2
- **THEN** `collect()` returns a confident — and wrong — consensus offset, but
  `roughtime_consensus_spread` is far past its alarm threshold, so the false
  consensus is not silent

#### Scenario: A permitted radius bridges two disagreeing honest servers below the alarm threshold

- **GIVEN** two honest servers disagreeing by less than the spread channel's
  alarm threshold and a third server whose radius is under `max_radius_s`
  but wide enough to pairwise overlap both
- **WHEN** a consensus round runs at quorum 2
- **THEN** `collect()` returns a confident — and wrong — consensus offset, and
  `roughtime_consensus_spread` stays below its alarm threshold, so the false
  consensus is silent

### Requirement: Single-server configuration remains supported

A single configured Roughtime server SHALL continue to be served by
`RoughtimeCollector`, unchanged in behavior and API, and SHALL NOT require
`MultiRoughtimeCollector` or a quorum.

#### Scenario: One server builds the single collector

- **GIVEN** exactly one configured Roughtime server
- **WHEN** the runner builds its Roughtime collector
- **THEN** the result is a `RoughtimeCollector`, not a `MultiRoughtimeCollector`

### Requirement: Independent third stream

The comparison demo SHALL run `roughtime_time_offset` as a third honest stream
so that, under a GPS time spoof, the GPS channel alarms while both the NTP and
Roughtime channels stay clean.

#### Scenario: Roughtime holds under a GPS spoof

- **GIVEN** the `time_walk` comparison scenario
- **WHEN** it runs
- **THEN** `gps_time_offset` alarms while `roughtime_time_offset` does not
