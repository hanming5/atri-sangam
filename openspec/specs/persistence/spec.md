# persistence Specification

## Purpose

Persist samples and alarms to SQLite so the dashboard, post-incident
analysis, and long-term threshold tuning share one evidence trail — with a
schema simple enough to migrate to a server database later.

## Requirements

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
