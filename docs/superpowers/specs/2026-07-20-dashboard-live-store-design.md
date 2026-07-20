# Dashboard live-store wiring — design

**Date:** 2026-07-20
**Status:** approved

## Problem

The Plotly Dash dashboard (`src/atri_sangam/dashboard/app.py`) can only display a
freshly simulated scenario: `main()` builds an in-memory `SqliteStore`, runs a
demo scenario into it, and serves that. There is no way to view the data the
live daemon (`atri-sangam-run`) is writing to its on-disk `--db`. The viewer
exists but is not wired to the monitor.

## Goal

Let a user point the dashboard at the daemon's on-disk store and watch real,
live data — without disturbing the writer.

## Non-goals

- Persisting full site config (lat/lon/altitude) for the viewer. The dashboard
  needs only the site *name* (title) and detector thresholds, and thresholds
  come from `MonitorConfig` defaults — identical to what the daemon applied.
  Per-site threshold persistence is future work.
- Authentication, remote access hardening, multi-db aggregation.

## Design

`create_app(store, config, refresh_ms)` is already store-agnostic and needs no
change. The work is a new launch path plus two store-layer safety changes.

### 1. Read-only store open

Add `SqliteStore.open_readonly(path)` classmethod:

- Connect via SQLite URI `file:{path}?mode=ro` with `uri=True`,
  `check_same_thread=False`.
- Does **not** run `executescript(_SCHEMA)` — a viewer must not create or
  migrate the writer's schema.
- `mode=ro` refuses a nonexistent path (raises → wrapped in `StorageError`), so
  pointing at the wrong file fails fast instead of silently creating an empty
  db as the normal constructor would.
- Writes through this connection raise `StorageError`.

Implementation note: factor connection setup so `__init__` and `open_readonly`
share the object shape (both set `self._conn`).

### 2. WAL on the writer

The daemon's `SqliteStore.__init__` sets `PRAGMA journal_mode=WAL` once after
connecting. Rationale: with the default rollback journal, a reader and the
frequently-committing daemon contend on a single write lock, producing transient
`database is locked` errors that surface in the dashboard as flashing "store
error" panels. WAL permits one writer and many concurrent readers. One pragma;
no schema or interface change. `:memory:` ignores WAL harmlessly.

### 3. New `serve_main(argv)` + console script

Add `serve_main(argv)` to `app.py`:

- Parse `--db` (required), `--name` (default "site"), `--port` (default 8050),
  `--refresh-ms` (default 2000).
- `store = SqliteStore.open_readonly(args.db)`.
- `config = MonitorConfig(site=SiteConfig(name=args.name, latitude_deg=0.0,
  longitude_deg=0.0, altitude_m=0.0))`.
- `create_app(store, config, refresh_ms=args.refresh_ms).run(port=args.port)`.

Register console script in `pyproject.toml`:
`atri-sangam-dashboard = "atri_sangam.dashboard.app:serve_main"`.

Existing `main()` (sim demo, `python -m atri_sangam.dashboard.app --scenario`)
is left unchanged.

## Data flow

```
atri-sangam-run --db live.db      ->  writes samples/alarms (WAL)
                                        |
                                     live.db  (shared file)
                                        |
atri-sangam-dashboard --db live.db <-  opens read-only, dcc.Interval polls
                                        channels()/samples()/alarms() -> panels
```

## Testing (TDD)

- `open_readonly` reads rows written by a normal store to the same path.
- `open_readonly` on a missing path raises `StorageError` (fail-fast).
- A write through an `open_readonly` connection raises `StorageError`.
- A fresh on-disk `SqliteStore` reports `journal_mode == "wal"`.
- `serve_main` argument parsing builds store + config correctly without
  launching the server (guard/inject the `.run()` call).
- The Dash callback stays `# pragma: no cover` (browser-exercised, unchanged).

## Docs

- README: add the live command next to the demo command in the dashboard
  section.
- `openspec/specs/persistence/spec.md`: note read-only viewer access.
- CHANGELOG: new `## [0.1.2]` (unreleased) section — live dashboard wiring.
