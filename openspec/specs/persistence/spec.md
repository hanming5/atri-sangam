# persistence Specification

## Purpose

Persist samples and alarms so the dashboard, post-incident analysis, and
long-term threshold tuning share one evidence trail — via a pluggable backend:
SQLite by default (stdlib-only, air-gapped) or TimescaleDB for larger and
multi-node deployments, both behind one interface.

## Requirements

### Requirement: Pluggable backend behind one interface

The system SHALL define a `Store` interface (add/read samples and alarms, list
channels, close, context manager) that every backend satisfies, and a factory
that selects a backend by name (`sqlite`, `timescale`) — raising `ConfigError`
for an unknown backend. The runner and dashboard SHALL choose the backend via
`--store` (with `--db` for SQLite, `--dsn` for TimescaleDB). The TimescaleDB
backend SHALL be optional (the `[timescale]` extra), resolved lazily so the core
stays standard-library only, and SHALL store samples/alarms as hypertables while
preserving the same `Sample`/`Alarm` round-trip and `since`-filtered,
timestamp-ordered reads as SQLite.

#### Scenario: Unknown backend is rejected

- **GIVEN** a store kind that is neither `sqlite` nor `timescale`
- **WHEN** the store factory is called
- **THEN** `ConfigError` is raised

#### Scenario: TimescaleDB backend without its extra fails fast

- **GIVEN** the `[timescale]` extra is not installed
- **WHEN** a TimescaleDB store is opened
- **THEN** `ConfigError` is raised

### Requirement: Durable round-trip

The store SHALL persist samples and alarms losslessly and return them in
timestamp order, with an optional `since` filter and channel enumeration.

#### Scenario: Sample round-trip

- **GIVEN** an in-memory store
- **WHEN** a sample is written and read back
- **THEN** the returned object equals the original

### Requirement: Typed storage failures

All read and write failures, including operations on a closed store and
unopenable paths, SHALL raise `StorageError` (never a bare `sqlite3`
exception), and `close()` SHALL be idempotent. The store SHALL support use
as a context manager.

#### Scenario: Write after close

- **GIVEN** a store that has been closed
- **WHEN** a sample write is attempted
- **THEN** `StorageError` is raised

### Requirement: Read-only viewer access

The store SHALL offer a read-only open (`open_readonly`) for viewers such as the
dashboard: it does not create or migrate the schema, refuses a nonexistent path
by raising `StorageError` (fail-fast rather than creating an empty database),
and raises `StorageError` on any write attempt. The on-disk store SHALL run in
WAL journal mode so a read-only viewer and the committing writer do not contend
on a single lock.

#### Scenario: Read-only open of a missing path

- **GIVEN** a path with no database file
- **WHEN** `open_readonly` is called on it
- **THEN** `StorageError` is raised

#### Scenario: Read-only store rejects writes

- **GIVEN** a store opened with `open_readonly`
- **WHEN** a sample write is attempted
- **THEN** `StorageError` is raised

### Requirement: Channel status and thresholds are published to viewers

The store SHALL persist, per channel, the monitor's own health verdict (`ok` /
`alarm` / `stale`, with last value, last timestamp, and sample and alarm counts)
and the detector settings actually applied (step threshold and target, CUSUM
slack, decision threshold and target, and maximum sample age), each keyed by
channel so a write updates rather than appends. Every backend SHALL implement
these accessors. A viewer reading a database written before this requirement
SHALL receive `StoreSchemaError` naming the remedy, never a silent fallback.

The step target SHALL be published alongside the step threshold: the step rule
is `abs(value - target) > threshold` and the target is not always zero, so a
threshold alone is insufficient to reconstruct the band that was enforced.

#### Scenario: Status is updated, not appended

- **GIVEN** a store holding a published status for a channel
- **WHEN** a different status is published for that same channel
- **THEN** one row remains and it carries the new status

#### Scenario: Read-only store refuses published writes

- **GIVEN** a SQLite store opened with `open_readonly`
- **WHEN** a channel status write is attempted
- **THEN** `StorageError` is raised

#### Scenario: Older database fails loudly

- **GIVEN** a database written before channel-state publishing
- **WHEN** a viewer reads channel statuses
- **THEN** `StoreSchemaError` is raised naming the remedy

#### Scenario: A lazily-registered channel still gets its thresholds

- **GIVEN** a channel with no entry in the configured detector mapping
- **WHEN** it first appears in the engine's status
- **THEN** its thresholds are published, resolved as the engine resolved them
