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
