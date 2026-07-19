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

### Requirement: Opt-in daemon wiring

The runner SHALL enable the WWVB channel only when `--wwvb-edge-source` names a
record stream, running a blocking reader thread that ingests each decoded
reading under the monitor's single lock, and SHALL leave the channel disabled
otherwise.

#### Scenario: No edge source leaves WWVB off

- **GIVEN** no `--wwvb-edge-source` argument
- **WHEN** the monitor is built
- **THEN** no WWVB collector is wired
