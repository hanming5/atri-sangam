# runner Specification

## Purpose

Run the library as a long-lived monitor: continuously ingest NMEA from an
injectable source, periodically poll NTP and update holdover, sweep for stale
channels, feed everything into the `DiscrepancyEngine`, and persist to SQLite —
all thread-safe and testable offline against the simulator.

## Requirements

### Requirement: Injectable NMEA sources

The system SHALL define an `NmeaSource` protocol (`lines()`, `close()`) with a
stdlib `SimulatorSource` and `GpsdSource`, and an optional `SerialSource` that
lazy-imports `pyserial` (the `[serial]` extra) and raises `ConfigError` when it
is absent. The core SHALL NOT import any third-party module at load time.

#### Scenario: Serial source without pyserial fails loudly

- **GIVEN** `pyserial` is not installed and no serial handle is injected
- **WHEN** a `SerialSource` is read
- **THEN** `ConfigError` is raised

### Requirement: Single-lock thread safety

The system SHALL guard every engine and store access with one `threading.Lock`
and open the store with `check_same_thread=False`, so writes from any thread
are serialized and safe.

#### Scenario: Cross-thread store write succeeds

- **GIVEN** a `SqliteStore`
- **WHEN** a sample is written from a thread other than its creator
- **THEN** the write succeeds and is queryable

### Requirement: No fabricated data

The runner SHALL log and skip a failing source line or NTP poll rather than
synthesizing a sample; channel silence is left to staleness detection.

#### Scenario: Bad NMEA line is dropped

- **GIVEN** a malformed NMEA line
- **WHEN** the NMEA step processes it
- **THEN** no sample is ingested and no exception propagates

### Requirement: Holdover residual precedes model update

The runner SHALL compute the holdover residual against the model as it stands
*before* incorporating the new GPS time offset, so a jump surfaces before it
pollutes the drift fit.

#### Scenario: Time-walk spoof raises alarms end to end

- **GIVEN** a finite `SimulatorSource` running a growing time-walk spoof
- **WHEN** the `Monitor` drains it
- **THEN** alarms on `gps_time_offset` are persisted to the store

### Requirement: Opt-in NTP channel by server count

The runner SHALL enable the NTP channel only when one or more `--ntp-server`
hosts are supplied: zero servers leaves NTP disabled (air-gapped), exactly one
uses a single `NtpCollector`, and two or more use a `MultiNtpCollector`
(Byzantine consensus). An out-of-range `--ntp-min-agreement` SHALL raise
`ConfigError`.

#### Scenario: Two or more servers select consensus

- **GIVEN** `--ntp-server` supplied twice or more
- **WHEN** the monitor is built
- **THEN** its NTP collector is a `MultiNtpCollector`

#### Scenario: No server leaves NTP off

- **GIVEN** no `--ntp-server` argument
- **WHEN** the monitor is built
- **THEN** no NTP collector is wired and the NTP thread does not start
