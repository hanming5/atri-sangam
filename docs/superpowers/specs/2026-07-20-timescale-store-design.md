# TimescaleDB store — design

**Date:** 2026-07-20
**Status:** approved

## Problem

Persistence is hard-wired to `SqliteStore`: the engine, dashboard, runner,
demo, and compare all construct or type-hint it directly. SQLite is right for the
air-gapped first release, but a larger or multi-node deployment wants a real
time-series database. The persistence spec already anticipates this ("a schema
simple enough to migrate to TimescaleDB/Postgres later behind the same
interface") — but there is no shared interface yet, and no second backend.

## Goal

Add a TimescaleDB (Postgres) store behind a shared `Store` interface, selectable
in both the daemon and the dashboard, without disturbing the SQLite path or the
stdlib-only core. Offline-testable with no database server.

## Non-goals

- Migrating existing SQLite data into TimescaleDB.
- Connection pooling / async. One connection per store, matching `SqliteStore`.
- Enforcing write rejection on a read-only Timescale store (Postgres roles do
  that in real deployments); read-only here just skips schema creation.

## Design

### 1. `Store` protocol (`storage/base.py`)

A `runtime_checkable` `typing.Protocol` capturing the interface every consumer
uses: `add_sample(Sample)`, `add_alarm(Alarm)`,
`samples(channel, since=None) -> list[Sample]`,
`alarms(since=None) -> list[Alarm]`, `channels() -> list[str]`, `close()`, and
the context-manager methods. `SqliteStore` already satisfies it structurally.
`DiscrepancyEngine.store` and `dashboard.create_app(store)` are retyped from
`SqliteStore` to `Store`. `open_readonly` is a construction concern, not part of
the instance protocol.

### 2. `TimescaleStore` (`storage/timescale.py`)

Postgres + TimescaleDB via psycopg 3.

- `TimescaleStore(dsn, *, connect=None, read_only=False)`. `connect` is an
  injectable factory `() -> connection`; the default lazily imports `psycopg`
  and opens `dsn`, raising `ConfigError` (fail-fast) if the `[timescale]` extra
  is missing. Tests inject a fake connection, so all store logic runs offline.
- Write mode initialises the schema idempotently: `samples` and `alarms` tables
  (no primary key — Timescale requires the partition column in any unique
  index), each promoted with
  `create_hypertable('<t>', 'ts', chunk_time_interval => 604800, if_not_exists
  => TRUE)`, plus the same `(channel, ts)` / `(ts)` indexes as SQLite.
- `ts` is `DOUBLE PRECISION` (unix seconds) for round-trip parity with
  `Sample`/`Alarm`. Writes `execute` then `commit`; reads map rows back to the
  same value objects. Any `psycopg.Error` is wrapped in `StorageError`.
- `open_readonly(dsn, *, connect=None)` builds the store without creating the
  schema (Postgres serves concurrent reads natively — no WAL/lock dance).

### 3. Store factory (`storage/factory.py`)

`open_store(kind, target, *, read_only=False) -> Store`:

- `sqlite`: `SqliteStore(target)` (or `.open_readonly(target)`),
- `timescale`: `TimescaleStore(target, read_only=read_only)` (target = DSN),
- anything else: `ConfigError`.

Replaces direct store construction in the runner and dashboard.

### 4. Wiring

- Runner (`runner/cli.py`): `--store {sqlite,timescale}` (default `sqlite`) and
  `--dsn`; `build_monitor` calls `open_store(args.store, dsn_or_db)`. The engine
  and monitor are typed to `Store`.
- Dashboard (`dashboard/app.py`): `build_serve` gains `--store`/`--dsn` and calls
  `open_store(store, target, read_only=True)` instead of the SQLite-specific
  `open_readonly`.

### 5. Packaging

New optional extra: `timescale = ["psycopg[binary]>=3.1"]`. Core stays
standard-library only.

## Testing (TDD, offline)

- `Store` protocol: `SqliteStore` and `TimescaleStore` are `isinstance(_, Store)`.
- `TimescaleStore` with an injected fake connection (records executed SQL +
  params, returns canned rows):
  - schema init issues `create_hypertable` for both tables;
  - `add_sample`/`add_alarm` issue the correct INSERT with params and commit;
  - `samples`/`alarms`/`channels` issue the correct SELECT (including the
    `since` filter) and map rows back to `Sample`/`Alarm`;
  - `open_readonly` creates no schema;
  - a driver error becomes `StorageError`.
- Factory: `sqlite` → `SqliteStore`; unknown kind → `ConfigError`; `timescale`
  without psycopg → `ConfigError`.
- Live integration (`pytest.importorskip("psycopg")` + `ATRI_SANGAM_TEST_DSN`
  env): a real round-trip; skipped in CI.

## Docs

- README "Running as a service": a TimescaleDB example + the `[timescale]` extra.
- `openspec/specs/persistence/spec.md`: pluggable-backend + hypertable
  requirement.
- CHANGELOG `[Unreleased]`.
