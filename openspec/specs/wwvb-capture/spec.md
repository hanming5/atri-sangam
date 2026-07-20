# wwvb-capture Specification

## Purpose

Turn a WWVB module's demodulated envelope into decoded `wwvb_time_offset`
samples and run the channel in the daemon — capturing per-second pulse widths
from envelope edges, decoding minutes, and feeding them to the monitor, with no
hardware dependency in the core (edges arrive as records from an injectable
stream).

## Requirements

### Requirement: Edge-driven capture

The system SHALL decode a WWVB reading from a stream of `(timestamp, is_low)`
envelope transitions, pairing each falling edge (carrier reduced) with the
following rising edge to measure the second's reduction width, and taking the
falling edge of second 0 as the reading's on-time reference. A pulse width or
frame that fails validation SHALL reset synchronization and continue; an
exhausted edge stream SHALL raise `CollectorTimeout` (no fabricated reading).

#### Scenario: One minute decodes with its reference timestamp

- **GIVEN** envelope edges encoding an aligned WWVB minute for 2026-07-18 12:00 UTC starting at t=1001
- **WHEN** the capture receiver reads
- **THEN** the reading is 2026-07-18 12:00 UTC with local reference 1001

#### Scenario: An exhausted stream times out

- **GIVEN** an edge stream that never completes a frame
- **WHEN** the receiver reads
- **THEN** `CollectorTimeout` is raised

### Requirement: Backend-agnostic edge records

The system SHALL read `"<timestamp> <0|1>"` records (1 = carrier reduced) from
an injectable text stream, skipping malformed lines, so any capture backend can
drive the channel by appending records to a file, FIFO, or serial device.

#### Scenario: Malformed records are skipped

- **GIVEN** a stream mixing valid records and malformed lines
- **WHEN** its edges are read
- **THEN** only the valid `(timestamp, is_low)` edges are yielded

### Requirement: GPIO edge-source backend

The system SHALL provide a GPIO backend that reads a WWVB module's envelope pin
directly and yields the same `(timestamp, is_low)` edge stream as the record
source, so no external bridge script is required. A falling edge SHALL map to
carrier-reduced (`is_low`) unless inverted. The hardware library (libgpiod v2,
the `[gpio]` extra) SHALL be resolved lazily and only when no reader is injected,
raising `ConfigError` at construction if the extra is missing or the chip/line
is unavailable (fail-fast). Edge timestamps SHALL use the wall-clock (REALTIME)
event clock, so the decoded reading's on-time reference is comparable to the
local clock. The backend SHALL be offline-testable via an injected reader.

#### Scenario: GPIO source drives the decoder

- **GIVEN** a fake reader emitting the raw `(timestamp, is_rising)` edges of an
  aligned WWVB minute
- **WHEN** the GPIO edge source feeds the capture receiver
- **THEN** the minute decodes with the falling edge of second 0 as its reference

#### Scenario: Missing GPIO extra fails fast

- **GIVEN** the `[gpio]` extra is not installed and no reader is injected
- **WHEN** the GPIO edge source is constructed
- **THEN** `ConfigError` is raised

### Requirement: Opt-in daemon wiring

The runner SHALL enable the WWVB channel over either backend — a
`--wwvb-edge-source` record stream or a `--wwvb-gpio-line` GPIO pin — running a
blocking reader thread that ingests each decoded reading under the monitor's
single lock. The two backends are mutually exclusive, and the channel SHALL be
disabled when neither is given.

#### Scenario: No edge source leaves WWVB off

- **GIVEN** neither `--wwvb-edge-source` nor `--wwvb-gpio-line`
- **WHEN** the monitor is built
- **THEN** no WWVB collector is wired

#### Scenario: Both backends is a configuration error

- **GIVEN** both `--wwvb-edge-source` and `--wwvb-gpio-line`
- **WHEN** the monitor is built
- **THEN** `ConfigError` is raised
