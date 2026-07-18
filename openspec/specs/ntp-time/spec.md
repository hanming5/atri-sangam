# ntp-time Specification

## Purpose

Provide a GPS-independent time reference by querying NTP servers with a
minimal SNTP (RFC 4330) client, producing `ntp_time_offset` samples
(server minus local clock, seconds).

## Requirements

### Requirement: Four-timestamp offset computation

The system SHALL compute clock offset as `((t2 - t1) + (t3 - t4)) / 2` and
round-trip delay as `(t4 - t1) - (t3 - t2)` from the standard SNTP exchange,
using injectable socket and clock dependencies so the exchange is fully
testable without network access.

#### Scenario: Deterministic offset from a crafted exchange

- **GIVEN** a fake socket answering with server receive/transmit time 1005.1
  and a fake local clock reading 1000.0 at send and 1000.2 at receive
- **WHEN** a query is performed
- **THEN** the reported offset is 5.0 s and the delay is 0.2 s

### Requirement: Typed failure modes

The system SHALL raise `CollectorTimeout` when the server does not respond
within the configured deadline and `NtpQueryError` for network failures or
responses shorter than 48 bytes or with a zero transmit timestamp. The
socket SHALL be closed on every path.

#### Scenario: Timeout surfaces as CollectorTimeout

- **GIVEN** an NTP server that never responds
- **WHEN** a query is performed
- **THEN** `CollectorTimeout` is raised and the socket is closed

### Requirement: No fabricated samples

The collector SHALL propagate query failures rather than emitting a
placeholder sample, so that channel silence is handled by the engine's
staleness detection.

#### Scenario: Failure produces no sample

- **GIVEN** a failing NTP exchange
- **WHEN** the collector's `collect()` is called
- **THEN** the typed exception propagates and no sample is produced
