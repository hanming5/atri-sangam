# ntp-consensus Specification

## Purpose

Turn several independent NTP servers into a time channel that resists a
minority of falsetickers: agree a robust `ntp_time_offset` and expose
inter-server disagreement as `ntp_consensus_spread`. The resistance is
partial, not absolute — each interval's width is the client's *measured*
round-trip delay, which a malicious server controls simply by choosing how
fast to reply, so a single liar can both move the consensus and manufacture a
quorum. See the unbounded round-trip delay requirement below.

## Requirements

### Requirement: Marzullo consensus offset

The system SHALL build a `[offset - delay/2, offset + delay/2]` interval per
responding server and select the offset as the midpoint of the tightest
region overlapped by at least the configured quorum of servers, so that a
falseticker whose interval misses the region the quorum agrees on is
excluded.

#### Scenario: A falseticker is excluded

- **GIVEN** three servers reporting offsets near 5 s and one reporting 60 s
- **WHEN** a consensus round runs with quorum 3
- **THEN** the consensus offset is ~5 s and the 60 s server is excluded

### Requirement: Disagreement channel

The system SHALL emit, alongside the consensus sample, an
`ntp_consensus_spread` sample equal to the maximum absolute deviation of any
responding server from the consensus, in seconds.

#### Scenario: Spread spikes on disagreement

- **GIVEN** the falseticker round above
- **WHEN** the consensus round runs
- **THEN** an `ntp_consensus_spread` sample of ~55 s is emitted

### Requirement: Quorum and configuration

The system SHALL require at least two servers and a quorum in the range
`[2, server_count]`, defaulting to a strict majority `count // 2 + 1`, and
SHALL raise `ConfigError` for out-of-range configuration.

#### Scenario: Fewer than two servers is rejected

- **GIVEN** a single SNTP client
- **WHEN** a `MultiNtpCollector` is constructed
- **THEN** `ConfigError` is raised

### Requirement: No fabricated consensus

The system SHALL raise `NtpConsensusError` when fewer than the quorum of
servers respond, or when the responders fail to agree, and SHALL NOT emit a
placeholder sample — channel silence is handled by staleness detection.

#### Scenario: No agreement produces no sample

- **GIVEN** three servers whose offsets do not overlap within their intervals
- **WHEN** a consensus round runs with quorum 2
- **THEN** `NtpConsensusError` is raised and no sample is produced

### Requirement: Unbounded round-trip delay leaves a false-consensus attack open

The system SHALL drop (log at WARNING) any server reporting a negative
round-trip delay, and SHALL NOT otherwise bound the delay term. Interval
half-width is `delay_s / 2`, where `delay_s` is the client's *measured*
round-trip time — a quantity under the control of anyone who can pace or
delay that server's replies. No key or signature is required to influence it.
Two consequences follow, both currently unmitigated:

- **Skew.** Marzullo selects the *tightest* qualifying region, so a server
  that replies quickly (small measured delay) while claiming an offset inside
  the honest servers' wider intervals wins outright and pulls the consensus
  to its own offset. The achievable skew is bounded only by the honest
  servers' own delay: a claimed offset outside every honest interval is still
  excluded.
- **Manufactured quorum.** A server that stalls its reply widens its own
  interval until it bridges honest servers that genuinely disagree, turning a
  safe `NtpConsensusError` into a confident answer.

The liar's offset does contribute to `ntp_consensus_spread`, so a skew is
accompanied by an alarm *only above that channel's sensitivity*: a sustained
skew at or below the CUSUM slack `k` (0.05 s) accumulates nothing and is
permanently silent.

This is the NTP analogue of the Roughtime `max_radius_s` residual, and is
strictly weaker — Roughtime at least bounds its signed radius term, whereas
the NTP delay term has no upper bound at all. Closing it needs new consensus
logic (bounding or cross-checking the delay term), deliberately out of scope.

#### Scenario: A fast-replying server moves the consensus

- **GIVEN** two honest servers, each reporting offset 0 s over a measured
  0.4 s round-trip delay (intervals `[-0.2, +0.2]`)
- **AND** one malicious server reporting offset 0.19 s over a measured 0.002 s
  delay
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset is 0.19 s, not the 0 s both honest servers
  reported

#### Scenario: An offset outside every honest interval is still excluded

- **GIVEN** the same two honest servers
- **AND** one malicious server reporting offset 0.45 s, outside their
  `[-0.2, +0.2]` intervals
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset is 0 s and the malicious server is excluded

#### Scenario: A stalled reply manufactures a quorum

- **GIVEN** two honest servers 0.3 s apart over 0.02 s delays, which on their
  own overlap nowhere and yield no quorum
- **AND** one server stalling its reply to a measured 1.0 s delay
- **WHEN** a consensus round runs with quorum 2
- **THEN** a consensus offset is emitted where `NtpConsensusError` would
  otherwise have been raised

#### Scenario: A skew within the CUSUM slack raises no alarm

- **GIVEN** a sustained `ntp_consensus_spread` of 0.05 s, equal to the
  channel's CUSUM slack `k`
- **WHEN** the detector runs for 200 polls
- **THEN** no alarm is raised on the channel
