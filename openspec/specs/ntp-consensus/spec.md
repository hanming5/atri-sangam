# ntp-consensus Specification

## Purpose

Turn several independent NTP servers into a single Byzantine-tolerant time
channel: agree a robust `ntp_time_offset` that a minority of lying servers
cannot skew, and expose inter-server disagreement as `ntp_consensus_spread`.

## Requirements

### Requirement: Marzullo consensus offset

The system SHALL build a `[offset - delay/2, offset + delay/2]` interval per
responding server and select the offset as the midpoint of the tightest
region overlapped by at least the configured quorum of servers, so that a
minority of falsetickers cannot move the consensus.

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
