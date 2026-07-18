# Atri Sangam Runner — Design (handoff)

**Status:** Design agreed in a prior session (brainstorming complete, all key decisions made). Pending: final confirmation → `writing-plans` → TDD implementation. Not yet implemented.
**Date:** 2026-07-18
**Prereq done:** SNTP anti-spoof fix already merged to `main` (`be19c81`); 71 tests / 90 % coverage.

## Goal

Turn the library into a long-running **monitor**: a process that continuously ingests NMEA, periodically polls NTP + updates holdover + checks staleness, feeds every channel into the `DiscrepancyEngine`, persists to SQLite, and runs as a service — while staying **testable against the deterministic simulator**. This closes critique **Priority Action #2** ("no runner/daemon — it's a library, not a monitor").

## Decisions (settled)

1. **NMEA ingestion — injectable line-source + stdlib adapters.** Define an `NmeaSource` protocol (`lines() -> Iterator[str]`, `close()`). Ship stdlib adapters: **`GpsdSource`** (reads raw NMEA from a local gpsd over TCP 2947 — stdlib `socket`, no dep) and **`SimulatorSource`** (wraps `NmeaSimulator`; a live source for tests/demo). **`SerialSource`** (direct serial via `pyserial`) is an **optional `[serial]` extra**, lazy-imported like Dash. Core stays **stdlib-only**.
2. **Concurrency — multi-threaded + locking** (user's explicit choice). One `threading.Lock` guards **all** engine + store access. One thread per source/collector. `SqliteStore` gains `check_same_thread=False` — safe because the lock serializes every write (this also closes the critique's SqliteStore thread-safety note). Each thread's body is factored into a testable `_step()` callable directly (single-threaded) in unit tests.
3. **v1 scope — all four optional pieces in:** gpsd TCP adapter, pyserial `[serial]` extra, `systemd` unit file, and NTP + holdover periodic collectors wired (not just NMEA).

## Architecture

New package `src/atri_sangam/runner/`:
- `sources.py` — `NmeaSource` protocol + `SimulatorSource`, `GpsdSource`, `SerialSource`.
- `monitor.py` — the `Monitor` orchestrator (threads, lock, lifecycle).
- `config.py` — `RunnerConfig` (frozen, fail-loud `__post_init__`): `ntp_poll_s=64.0`, `staleness_check_s=1.0`, `join_timeout_s=5.0` (all must be > 0).
- `cli.py` — `atri-sangam-run` entrypoint.
- `deploy/atri-sangam.service` — sample systemd unit + a short README deploy note.

**Threads** (each loops until a `stop: threading.Event`, each wraps work in `try/except` so one failing collector never wedges the others):
1. **NMEA reader** — per line: `gps_factory.samples_from_rmc()` → ingest under lock. Also, in this same path (holdover is *derived* from GPS, not an I/O collector): `holdover.update(t, gps_time_offset)` and, when `holdover.ready`, ingest `holdover.residual_sample(t, gps_time_offset)` — compute the residual against the pre-update model so a jump surfaces before it pollutes the fit.
2. **NTP poller** — every `ntp_poll_s`: `ntp_collector.collect()` → ingest. Typed failures (`CollectorTimeout`, `NtpQueryError`) logged; staleness covers the gap (no fabricated data).
3. **Staleness** — every `staleness_check_s`: `engine.check_staleness(now)` under lock.

**Lifecycle:** `start()` spawns threads; `run_forever()` installs SIGINT/SIGTERM handlers → set stop → join with `join_timeout_s`. Stdlib `logging` throughout.

**Key interfaces already verified in-code:**
- `GpsSampleFactory.samples_from_rmc(sentence, local_unix_time) -> [gps_time_offset, gps_position_error]` (`collectors/gps.py:29`); `gps.py`'s own docstring reserves the runner as its home.
- `HoldoverModel.update(t, offset)`, `.ready`, `.residual_sample(t, observed_offset)` (`collectors/holdover.py`).
- `NtpCollector.collect() -> Sample` (`collectors/ntp.py:143`).
- `DiscrepancyEngine.ingest(sample)`, `.check_staleness(now)`, `.status()` (`discrepancy/engine.py`).

## CLI (`atri-sangam-run`)

Args: `--source {sim,gpsd,serial}` (+ `--gpsd-host/--gpsd-port`, `--serial-port/--serial-baud`, `--scenario` for sim), `--db PATH`, site survey (`--lat/--lon/--alt-m` or `--site-file`), cadence overrides. Builds `SiteConfig`, engine, source, collectors, `Monitor`; calls `run_forever()`. Register in `pyproject` `[project.scripts]`: `atri-sangam-run = "atri_sangam.runner.cli:main"`. Add `[serial]` extra.

## Testing (TDD, matching repo discipline)

- Unit-test each `_step()` directly (single-threaded, injectable clock + fakes) — deterministic.
- Integration test: run the real `Monitor` against a **finite `SimulatorSource`** (e.g. `time_walk`), stop after drain, assert CUSUM alarms land in the store. Assert on outcomes, not timing; short cadences + fast/mock clock.
- Add `openspec/specs/runner/spec.md` (specs-as-contracts) mirrored by acceptance tests; new `tests/test_runner.py`, `tests/test_sources.py`.

## Files to add / change

Add: `runner/{__init__,sources,monitor,config,cli}.py`, `deploy/atri-sangam.service`, `openspec/specs/runner/spec.md`, `tests/test_runner.py`, `tests/test_sources.py`.
Modify: `storage/store.py` (`check_same_thread=False`), `pyproject.toml` (`[serial]` extra + `atri-sangam-run` script), `README.md` (runner usage + deploy note).

## Related

- Hardware/wiring/cost reference (informs source choice — gpsd vs serial, networked NTP availability, holdover oscillator): artifact at https://claude.ai/code/artifact/dc74918e-0c68-4972-b932-07225bc98592
- Public critique Priority Action #2 (the driver for this work) lives in the `project-critique` repo (`atri-sangam-critique.md`).

## Next step for the new session

Confirm this design (it's essentially settled), then invoke `writing-plans` to produce the implementation plan, then implement via TDD. Start with `sources.py` (protocol + `SimulatorSource`) since everything else depends on it and it's the seam the tests drive.
