# Dashboard status & threshold publishing — design

**Date:** 2026-07-21
**Status:** approved
**Supersedes a non-goal of:** `2026-07-20-dashboard-live-store-design.md`, which
deferred per-site threshold persistence as "future work". This is that work.

## Problem

The dashboard is a separate process reading the daemon's SQLite file. Two
things it needs live only in the daemon's memory, so it invents substitutes:

1. **Channel health.** `DiscrepancyEngine.status()` (`discrepancy/engine.py:142-167`)
   computes a proper three-way `OK` / `ALARM` / `STALE` per channel and resets on
   new data. The dashboard never sees it. Instead `dashboard/app.py:83` computes
   `status = "alarm" if ch in alarmed else "ok"` from the **entire unbounded alarm
   history**.
2. **Detector thresholds.** `build_serve` (`dashboard/app.py:169-171`) fabricates
   `MonitorConfig(site=SiteConfig(name=args.name, latitude_deg=0.0,
   longitude_deg=0.0))` and draws bands from whatever defaults that yields.

### Defect status — stated precisely

| # | Defect | Evidence | Active or latent |
|---|---|---|---|
| 1 | Binary status from full alarm history — a channel that alarmed once and recovered stays red forever | `app.py:83` | **Active** |
| 2 | `_STATUS_COLORS["stale"]` is unreachable; the STALE state is never rendered | `app.py:28`, and nothing assigns `"stale"` | **Active** |
| 3 | `store.samples(ch)` / `store.alarms()` called every `refresh_ms` (default 2 s) with no `since`, despite the API supporting it (`storage/base.py:27,29`) — an unbounded and growing scan | `app.py:79-80` | **Active** |
| 4 | Drawn threshold bands are not provably the enforced ones | `app.py:169-171` | **Latent** |

Defect 4 is **latent, not active**. `runner/cli.py:329` currently builds
`MonitorConfig(site=site)` with default detectors, and the dashboard's fabricated
config resolves those same defaults — so today the bands coincide with what fired.
It becomes a real defect the moment a deployment populates
`MonitorConfig.detectors`, documented at `config.py:215` as the "deployment
override", and which the README's deploy guide instructs operators to do ("Tune
thresholds. Defaults are sane... use the simulator to red-team your own
settings"). A monitoring UI whose displayed threshold can silently diverge from
the enforced one is the failure worth closing before it happens, not after.

## Goal

The dashboard displays only values the daemon actually produced. No invented
config, no second implementation of the status rule.

## Non-goals

- Persisting CUSUM's internal S⁺/S⁻ statistic to draw a CUSUM chart. That is a
  per-sample write for a visualization. Alarms already carry `detector`
  (`models.py:34-73`), which distinguishes the three layers at zero storage cost.
  Deliberate YAGNI; revisit if operators ask to see the accumulator.
- Authentication, remote access hardening, multi-database aggregation
  (unchanged from the prior dashboard design).
- A CLI flag for threshold overrides. This design makes overrides *visible* when
  they exist; wiring a way to *set* them from the command line is separate work.

## Design

### 1. Two new tables

```sql
CREATE TABLE IF NOT EXISTS channel_status (
  channel TEXT PRIMARY KEY,
  status TEXT NOT NULL,              -- ChannelStatus value: 'ok' | 'alarm' | 'stale'
  last_value REAL,
  last_ts REAL,
  sample_count INTEGER NOT NULL,
  alarm_count INTEGER NOT NULL,
  updated_ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS channel_thresholds (
  channel TEXT PRIMARY KEY,
  step_threshold REAL NOT NULL,
  cusum_k REAL NOT NULL,
  cusum_h REAL NOT NULL,
  staleness_limit_s REAL NOT NULL
);
```

`channel_status` is upserted by the daemon when a channel's status changes —
not on every ingest, so the write amplification is bounded by transitions rather
than sample rate. `channel_thresholds` is written once at daemon startup, one
row per channel the engine knows about, resolved through
`MonitorConfig.detector_for()` so the `*_cn0_spread` and fallback resolution
rules are captured as applied rather than re-derived.

### 2. Two frozen dataclasses

Matching the existing `Sample` / `Alarm` style — frozen, slotted, validated in
`__post_init__` consistent with the rest of `config.py` and `models.py`:

```python
@dataclass(frozen=True, slots=True)
class ChannelStatusRecord:
    channel: str
    status: ChannelStatus
    last_value: float | None
    last_timestamp: float | None
    sample_count: int
    alarm_count: int
    updated_timestamp: float

@dataclass(frozen=True, slots=True)
class ChannelThresholds:
    channel: str
    step_threshold: float
    cusum_k: float
    cusum_h: float
    staleness_limit_s: float
```

### 3. Four methods on the `Store` protocol

```python
def set_channel_status(self, record: ChannelStatusRecord) -> None: ...
def channel_statuses(self) -> list[ChannelStatusRecord]: ...
def set_channel_thresholds(self, record: ChannelThresholds) -> None: ...
def channel_thresholds(self) -> list[ChannelThresholds]: ...
```

Implemented in **both** `SqliteStore` and `TimescaleStore`. The protocol is the
contract; a backend satisfying half of it is a lie, and the persistence spec
already requires cross-backend parity. Read-only stores reject both setters with
`StorageError`, exactly as they reject `add_sample`.

### 4. Daemon publishes

At startup, after building the engine, the runner writes one
`ChannelThresholds` row per channel present in `MonitorConfig.detectors`. During
the run, when `engine.status()` reports a channel whose status differs from the
last published value, the runner upserts that channel's `ChannelStatusRecord`.

**Lazily-registered channels.** `DiscrepancyEngine` builds a channel's detector
pair on first sample (`engine.py:54-64`), and unknown channel names auto-register
against `FALLBACK_DETECTOR` (`config.py:150-153`) — a deliberate extensibility
seam. A startup-only threshold write would leave every such channel band-less,
which is worst precisely where the operator most needs to see what rule is being
applied. So the runner publishes a channel's thresholds when it **first appears
in `engine.status()`** as well as at startup, resolving them through
`detector_for()`. Startup publication remains, so configured channels have bands
before their first sample arrives.

Publishing lives in the runner, not the engine: the engine stays a pure referee
that already takes a store for samples and alarms, and status publication is a
deployment concern the daemon owns.

### 5. Dashboard reads instead of inventing

- **Pills** from `channel_statuses()` — three-way, so defect 2's dead code
  becomes reachable and a recovered channel goes green again (defect 1).
- **Bands** from `channel_thresholds()` — provably the enforced numbers (defect 4).
- **Windowed reads** — new `--window-s` (default 900). `samples(ch, since=now-window)`
  and `alarms(since=now-window)` (defect 3).
- **Three detector layers visible** using data already persisted: step / CUSUM /
  staleness alarms render as distinct markers, each strip captions its `k`, `h`
  and staleness limit, and a channel in STALE shades its trailing gap.
- **`build_serve` stops fabricating `SiteConfig`.** The removal of that
  invention is the point of the change, not a side effect.

### 6. Databases predating this change

A read-only dashboard opening an older database finds neither table. Consistent
with this repo's fail-loud posture (`config.py:43-113` validates at
construction), it raises a typed error naming the remedy — "database predates
channel-status publishing; restart the daemon to migrate" — rather than
silently falling back to the current wrong-but-pretty behaviour. Silent
degradation is how defects 1 and 2 survived this long.

### Reconciliation with the implementation

Four corrections, each verified against the code during implementation. Where
this section differs from the sections above, this section is correct.

- `staleness_limit_s` does not exist; the field is `DetectorConfig.max_sample_age_s`
  (`config.py:28`). Records and columns use that name.
- `ChannelThresholds` also carries `step_target` and `cusum_target`. The step
  rule is `abs(value - target) > threshold` and the target is not always zero —
  the C/N₀ detector uses `target=6.0` (`config.py:106`) — so a viewer given only
  the threshold would draw that band 6 dB-Hz off. This turned out to be the
  most substantive fix in the change.
- `TimescaleStore(read_only=True)` skips schema creation but has no client-side
  write guard (`timescale.py:86-88`); write rejection there is a Postgres
  permission concern. Only SQLite's read-only rejection is asserted in tests.
- C/N₀ channels are **not** in `MonitorConfig.detectors`; they resolve through
  `detector_for`'s `*_cn0_spread` suffix rule, because which constellations
  exist is only discoverable from data. They are published on first appearance,
  not at startup — confirmed live, where `glonass_cn0_spread` appeared mid-run
  and received its bands on that sweep.

### Correction: the red-forever latch is NOT fixed by this design

§5 of this design claimed the three-way status would make "a recovered channel
go green again". **That is false, and the claim is withdrawn.**

`DiscrepancyEngine.status()` resolves `ALARM` from `state.alarm_count > 0`
(`engine.py:154`), and `ingest()` increments that counter without ever resetting
it (`engine.py:91`) — only `state.stale` is reset on new data (`engine.py:85`).
So the engine's own model latches on first alarm exactly as the dashboard's
re-derivation did. Publishing the engine's verdict makes the rule
**single-sourced and authoritative**; it does not make it correct.

What this design does deliver: bands that provably match the enforced
thresholds, a reachable `stale` state, windowed reads, and the removal of the
viewer's second status implementation.

Fixing the latch means changing what `ALARM` *means* — alarms within a recent
window, or a decay — which touches the anomaly-detection contract rather than
persistence, and belongs in its own design cycle.

## Data flow

```
atri-sangam-run --db live.db
  startup   -> channel_thresholds  (one row per channel, written once)
  on change -> channel_status      (upsert per transition)
  per ingest-> samples, alarms     (unchanged)
                     |
                  live.db (WAL)
                     |
atri-sangam-dashboard --db live.db --window-s 900
  read-only: channel_statuses() -> pills
             channel_thresholds() -> bands + captions
             samples(ch, since) / alarms(since) -> windowed strips + log
```

## Testing (TDD)

Mirroring the repo's existing discipline — hand-derived assertions, both
backends, spec scenarios mirrored by tests:

- Round-trip of `ChannelStatusRecord` and `ChannelThresholds` in `SqliteStore`
  **and** `TimescaleStore`.
- Upsert semantics: writing the same channel twice updates rather than duplicates.
- A read-only store raises `StorageError` on `set_channel_status` and
  `set_channel_thresholds`.
- The runner publishes thresholds once at startup for every configured channel.
- A channel that only appears at runtime (auto-registered against
  `FALLBACK_DETECTOR`) gets its thresholds published on first appearance, with
  the fallback values — asserted against `detector_for()` for that name.
- The runner upserts status on transition and **not** on every ingest — assert
  the write count across a run with a single transition.
- `build_serve` returns real thresholds read from the store, and no longer
  constructs a `SiteConfig`.
- Opening a database without the new tables raises the typed migration error.
- The Dash callback stays `# pragma: no cover` (browser-exercised).

## Spec and docs

- `openspec/specs/persistence/spec.md` — new requirement, "Channel status and
  thresholds are published to viewers", with scenarios for upsert-on-change,
  read-only rejection, and cross-backend parity.
- README — document `--window-s` and note that the dashboard shows the daemon's
  own thresholds.
- CHANGELOG — new unreleased section.

## Follow-on (not this spec)

The public demo of this dashboard on mambakkam.net is a separate design cycle,
deliberately sequenced after this one so the demo does not showcase a
permanently-red channel, an unreachable STALE state, or unwindowed reads.
