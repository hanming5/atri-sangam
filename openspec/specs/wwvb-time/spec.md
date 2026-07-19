# wwvb-time Specification

## Purpose

Provide an independent radio time reference by decoding the 60 kHz WWVB
amplitude-modulated time code ourselves, producing `wwvb_time_offset` samples
(WWVB UTC minus local clock, seconds) — a check independent of both GPS and the
network.

## Requirements

### Requirement: Auditable frame decode

The system SHALL decode a 60-symbol WWVB minute into UTC, mapping each second's
carrier-reduction duration to a symbol (~200 ms zero, ~500 ms one, ~800 ms
marker) and validating markers at seconds 0, 9, 19, 29, 39, 49, 59 and the
reserved-zero positions, raising `WwvbDecodeError` on any structural or
range violation.

#### Scenario: A known frame decodes to its UTC

- **GIVEN** a valid 60-symbol frame encoding minute 0, hour 12, day-of-year 199, year 26
- **WHEN** it is decoded
- **THEN** the result is 2026-07-18 12:00:00 UTC

#### Scenario: A corrupt marker is rejected

- **GIVEN** an otherwise-valid frame with a data bit where a marker belongs
- **WHEN** it is decoded
- **THEN** `WwvbDecodeError` is raised

### Requirement: Minute-boundary synchronization

The system SHALL align frames in a continuous symbol stream by syncing on the
consecutive markers at second 59 and second 0, discarding symbols before the
first sync.

#### Scenario: Frames align on the double-marker

- **GIVEN** a stream of leading noise followed by two aligned minutes
- **WHEN** it is framed
- **THEN** exactly the two 60-symbol minutes are emitted in order

### Requirement: No fabricated samples

The collector SHALL propagate decode/timeout failures rather than emitting a
placeholder sample, so channel silence is handled by staleness detection.

#### Scenario: Decode failure produces no sample

- **GIVEN** a receiver whose read raises `WwvbDecodeError`
- **WHEN** the collector's `collect()` is called
- **THEN** the exception propagates and no sample is produced
