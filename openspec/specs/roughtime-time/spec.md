# roughtime-time Specification

## Purpose

Provide a cryptographically-authenticated, GPS- and network-MITM-independent
time reference. A single configured server produces `roughtime_time_offset`
samples (verified server midpoint minus the local exchange midpoint, seconds).
Two or more servers turn the channel into a consensus over lying or
compromised servers whose claimed uncertainty is implausible. A server's
signed uncertainty no longer decides how much a surviving server counts, and
the agreed value must be corroborated by a quorum of servers whose own
intervals contain it — but signed uncertainty still decides *which* servers
survive, and a minority of lying servers can determine the agreed offset when
the honest servers sign differing uncertainty. The consensus exposes
inter-server disagreement as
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
interval rather than falsely disagreeing with a fast one. The system SHALL
intersect these intervals by Marzullo to select the set of servers that
agree — the tightest region overlapped by at least the configured quorum of
servers. Marzullo selects the survivors; it does not supply the agreed
value. The agreed offset is determined as described under "RADI bound and
corroboration close the false-quorum attack" below.

#### Scenario: Honest servers agree

- **GIVEN** three Roughtime servers reporting offsets within a few
  milliseconds of each other
- **WHEN** a consensus round runs with the default quorum
- **THEN** the consensus offset agrees closely with all three servers'
  offsets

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

### Requirement: RADI bound and corroboration close the false-quorum attack

The system SHALL reject (drop, log at WARNING) any server whose signed RADI
radius exceeds `max_radius_s` (finite and positive, default 10.0 s), and
separately any server whose derived interval half-width `radius_s + rtt / 2`
exceeds `max_half_width_s` (finite and positive, default 2.0 s). Neither
rejection SHALL be counted on `roughtime_verify_failures` — a wide interval is
not a cryptographic failure.

`max_radius_s` bounds the *signed claim*; `max_half_width_s` bounds the
*derived interval*. The latter replaces `max_radius_s + timeout_s / 2` as the
effective bound, removing a dependence on a socket timeout configured in
another module.

A server signing a near-zero radius can no longer win on claimed precision:
the agreed offset is the median of the survivors' own offsets, so a narrow
interval decides only whether a server is heard. A server wide enough to
bridge two honest servers that genuinely disagree can no longer manufacture a
quorum: the value it produces lies inside neither honest interval, so it fails
corroboration.

As on the NTP channel, claimed precision no longer decides how much a
surviving server counts — but it still decides **which** servers survive,
and only survivors are counted. A liar signing a tight radius near a wide
honest server's edge can evict that honest server from the survivor set the
same way a fast-answering NTP liar can, so a minority of lying servers can
determine the agreed offset when the honest servers sign differing
uncertainty. The achievable skew is bounded by `min(max_half_width_s, the
largest honest half-width among the responders)`, and is zero when every
honest server signs the same uncertainty.

At default settings `max_half_width_s` (2.0 s) is tighter than `max_radius_s`
(10.0 s), and since the derived half-width is never less than the signed
radius, any server the radius bound would reject also exceeds the width
bound. The radius check still runs, and still fires, at these defaults — a
server signing more than 10.0 s radius is dropped by it and logged with its
own WARNING before the width check is ever reached. What is true is only
that *removing* the radius check would change nothing at these defaults: the
width check would drop the same server anyway, just logged as a width
violation instead. It is retained rather than removed because the two check
cryptographically distinct assertions — one what the server *signed for*, the
other what the exchange *produced*.

#### Scenario: A near-zero radius does not move the consensus

- **GIVEN** two honest servers at 0 s signing a 0.2 s radius
- **AND** one server at 0.19 s signing a 0 s radius
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset is 0 s and `roughtime_verify_failures` is 0

#### Scenario: A wide server cannot bridge two disagreeing servers

- **GIVEN** two honest servers 0.3 s apart signing 0.01 s radii
- **AND** one server between them signing a 0.5 s radius
- **WHEN** a consensus round runs with quorum 2
- **THEN** `RoughtimeConsensusError` is raised and no offset is produced

#### Scenario: A server past the width bound is dropped, not counted

- **GIVEN** a server whose radius is under `max_radius_s` but whose derived
  half-width exceeds `max_half_width_s`
- **WHEN** a consensus round runs
- **THEN** it is dropped with a WARNING and `roughtime_verify_failures` is 0

#### Scenario: The radius bound still rejects when the width bound is relaxed

- **GIVEN** `max_half_width_s` raised to 20 s, so it cannot reject anything
- **AND** a server signing a radius above `max_radius_s`
- **WHEN** a consensus round runs
- **THEN** it is dropped with a WARNING and `roughtime_verify_failures` is 0

### Requirement: A dropped Roughtime server leaves no numeric trace

The system SHALL compute `roughtime_consensus_spread` over the servers that
passed the negative-RTT, radius and width guards, not over every server that
verified. A server dropped by any of those guards therefore does **not**
appear on the spread channel, and is not counted on
`roughtime_verify_failures` either — that channel means cryptographic failure
and nothing else. Its only trace is a WARNING log line.

This is the same deliberate trade as on the NTP channel, and it is more
reachable here: tightening the effective bound from `max_radius_s +
timeout_s / 2` (about 11 s) to `max_half_width_s` (2.0 s) means real servers
will land in this path. An operator can see `roughtime_verify_failures` at
zero and a tight spread while one server is half a second out and lying about
its uncertainty.

#### Scenario: A width-dropped server does not reach the spread channel

- **GIVEN** two honest servers at 5 s signing 0.01 s radii
- **AND** one server at 5.5 s signing a 3 s radius, past the width bound
- **WHEN** a consensus round runs with quorum 2
- **THEN** `roughtime_consensus_spread` is 0 s, not 0.5 s, and
  `roughtime_verify_failures` is 0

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
