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
