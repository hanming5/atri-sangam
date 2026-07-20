# nmea-ingestion Specification

## Purpose

Parse GPS receiver output (NMEA 0183 RMC/GGA/GSV) and convert valid fixes into
integrity residuals against the surveyed fixed site: `gps_time_offset`
(seconds vs. the local clock) and `gps_position_error` (meters vs. the
surveyed antenna position). GSV sentences additionally feed the per-satellite
C/N₀ integrity channel (see the `cn0-integrity` spec).

## Requirements

### Requirement: Checksum validation

The system SHALL validate the NMEA XOR checksum of every sentence before any
field is interpreted, raising `NmeaChecksumError` on mismatch and
`NmeaParseError` on malformed framing. `NmeaChecksumError` SHALL be a
subclass of `NmeaParseError`.

#### Scenario: Corrupt sentence rejected

- **GIVEN** an RMC sentence whose body was altered after checksum computation
- **WHEN** the sentence is validated
- **THEN** `NmeaChecksumError` is raised and no fields are parsed

### Requirement: RMC and GGA field parsing

The system SHALL parse RMC time/date into an aware UTC datetime and NMEA
`ddmm.mmmm` coordinates into signed decimal degrees, raising
`NmeaParseError` for any malformed field rather than substituting defaults.

#### Scenario: Hemisphere signs applied

- **GIVEN** an RMC sentence with hemisphere fields `S` and `E`
- **WHEN** the sentence is parsed
- **THEN** latitude is negative and longitude is positive

### Requirement: Residual generation for valid fixes only

The system SHALL emit one `gps_time_offset` sample and one
`gps_position_error` sample per valid RMC fix, and SHALL emit no samples for
a void (status `V`) fix so that outages surface via staleness rather than
fabricated zeros.

#### Scenario: Valid fix produces two residuals

- **GIVEN** a valid RMC fix and the local clock reading at arrival
- **WHEN** the sample factory processes the sentence
- **THEN** it returns a time-offset sample (GPS UTC minus local clock) and a
  position-error sample (haversine meters to the surveyed site), both
  timestamped with the local clock reading

#### Scenario: Void fix produces nothing

- **GIVEN** an RMC sentence with status `V`
- **WHEN** the sample factory processes the sentence
- **THEN** it returns an empty list

### Requirement: GSV satellite-view parsing

The system SHALL parse GSV sentences into per-satellite views (PRN, elevation,
azimuth, C/N₀), reading satellite records in groups of four after the three
header fields and tolerating a short trailing group. A blank C/N₀ field means
"in view, not tracked" and SHALL be represented as `None`, never `0`. Malformed
fields SHALL raise `NmeaParseError`.

#### Scenario: Blank SNR is missing, not zero

- **GIVEN** a GSV sentence with a satellite whose C/N₀ field is blank
- **WHEN** the sentence is parsed
- **THEN** that satellite's C/N₀ is `None` (excluded from statistics), not `0`
