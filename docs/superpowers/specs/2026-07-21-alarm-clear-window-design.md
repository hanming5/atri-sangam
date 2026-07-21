# Alarm clear window — design

**Date:** 2026-07-21
**Status:** approved
**Fixes:** the alarm latch — §7 of `project-critique/atri-sangam-critique.md` v2.0, and its
top priority action.

## Problem

A channel that alarms once reports `alarm` for the lifetime of the process.

`DiscrepancyEngine.status()` resolves `ALARM` from `state.alarm_count > 0`
(`engine.py:154`), and `ingest()` increments that counter without ever resetting
or decaying it (`engine.py:91`). Only `state.stale` is cleared on new data
(`engine.py:85`).

Confirmed empirically: replaying the `dropout` scenario ends with every channel
reporting `alarm`, including channels whose data resumed.

This matters for this product specifically. The pitch is that "an operator sees
an explainable event, not a red light" — and a pill that can never return to
green is exactly a red light. It also makes channel status useless for the
obvious downstream consumer, alerting: you cannot page on a signal that never
clears.

### Why the recent dashboard work did not fix it

`2026-07-21-dashboard-status-publishing-design.md` removed the dashboard's
duplicate status rule and made the engine's verdict authoritative. That was
correct and necessary, but the engine's rule has the same defect the viewer's
re-derivation did, so the behaviour did not change. That work made the rule
single-sourced; this design makes it correct.

## The insight this design is built on

**The codebase already contains the right pattern — for one detector out of
three.**

```python
state.stale = False                 # a CONDITION, cleared when data resumes
state.alarm_count += len(alarms)    # an EVENT count, never cleared
```

`check_staleness` even documents the intent: "A channel alarms once per outage
(the flag resets when data resumes)." Staleness is modelled as a condition;
step and CUSUM are modelled as events and counted forever. `status()` then reads
one of each as though both were conditions.

The fix is to give step and CUSUM the same condition-like treatment, not to
invent a new mechanism.

## Design

### 1. `ALARM` means "alarmed recently"

A channel is `ALARM` when an alarm fired within `alarm_clear_s` of its most
recent sample; otherwise `OK`. `STALE` still takes precedence.

Chosen over the alternatives:

- **Condition currently holds** (last sample outside the step band, CUSUM
  statistic above `h`) is more physically honest but collides with
  `CusumDetector(reset_on_alarm=True)`, which deliberately zeroes the
  accumulator on firing "so a sustained fault re-alarms periodically instead of
  saturating" (`cusum.py`). The statistic is therefore *lowest* just after the
  channel misbehaved most, so it cannot be read as "currently drifting" without
  inventing extra state purely to work around a deliberate feature.
- **Clear after K consecutive clean samples** needs no clock, but channel
  cadences differ by two orders of magnitude (GPS ~1 Hz, Roughtime every 300 s),
  so a fixed K means wildly different real-world clear times. Sample count is
  the wrong unit.
- **Latch plus operator acknowledge** is right for some safety systems, but
  needs a UI action, a store write path and an identity story. This product has
  no operator-action concept at all.

### 2. Recency is measured on the sample clock

The window is `state.last_sample.timestamp - state.last_alarm_ts`, not
wall-clock now.

- No new argument on `status()`, which keeps ~21 existing call sites unchanged.
- Deterministic offline, consistent with the repo's injected-clock discipline —
  a wall-clock default inside `status()` would make it non-deterministic for
  every caller that omitted the argument.
- Consistent with every other value in the published record, which is
  sample-timestamped.

**Clock consistency is a requirement on callers, and both existing paths already
satisfy it.** Staleness alarms are stamped with the `now` handed to
`check_staleness`, while samples carry their own timestamps, so the subtraction
is only meaningful if those are the same clock. In the daemon both are local
unix time — `GpsSampleFactory.samples_from_rmc(sentence, local_unix_time)` and
`Monitor._staleness_step(self._time())` share `time.time()`. In the demo both
are simulated time — `run_scenario` ingests sim-stamped samples and calls
`check_staleness(frame.true_unix_time)` (`demo.py:87`). A caller that mixes the
two would get meaningless windows; the spec states this explicitly rather than
leaving it to be discovered.

### 3. A silent channel cannot clear itself — and that is correct

A channel with no new samples cannot advance its own window, so it would stay
`ALARM` indefinitely. It does not, because `max_sample_age_s` fires first by
construction and `STALE` takes precedence.

This makes the `STALE`-before-`ALARM` precedence **load-bearing** for the first
time. Previously it merely shadowed a latched `ALARM`; now it is the only thing
preventing a silent channel from being stuck. Any future change to that
precedence must preserve this property.

### 4. New state and config

```python
# engine.py — _ChannelState
last_alarm_ts: float | None = None    # newest alarm's timestamp, any detector

# config.py — DetectorConfig
alarm_clear_s: float                  # validated > 0 in __post_init__
```

`last_alarm_ts` is set wherever an alarm is created: the step and CUSUM paths in
`ingest()`, and `check_staleness()`.

`alarm_count` **stays** in the state and in the published record. It is genuine
context — how noisy a channel has been over the run — and only ever wrong as a
*status* input.

### 5. Per-channel windows, explicit

`alarm_clear_s` is set explicitly for every channel in `_default_detectors()`,
matching the table's existing style of spelling out every threshold. Each is
roughly 2–4× the channel's own observation cadence, so a channel can never clear
between two consecutive observations of itself:

| Channel | `max_sample_age_s` | `alarm_clear_s` | Rationale |
|---|---|---|---|
| `gps_time_offset` | 10 | **60** | ~1 Hz; ~60 clean samples before clearing |
| `gps_position_error` | 10 | **60** | ~1 Hz |
| `holdover_residual` | 10 | **60** | derived per GPS fix |
| `CN0_DETECTOR` (`*_cn0_spread`) | 10 | **60** | per GSV cycle |
| `ntp_time_offset` | 10 | **300** | 64 s poll default |
| `ntp_consensus_spread` | 200 | **300** | 64 s poll |
| `solar_elevation_residual` | 10 | **300** | predictor cadence |
| `wwvb_time_offset` | 150 | **600** | one frame per minute |
| `roughtime_time_offset` | 900 | **1800** | 300 s poll — must span several |
| `roughtime_consensus_spread` | 900 | **1800** | 300 s poll |
| `roughtime_verify_failures` | 900 | **1800** | 300 s poll |
| `FALLBACK_DETECTOR` | 10 | **300** | unknown cadence; middle ground |

These are consumer-grade defaults in the same sense as the thresholds: a
starting point for tuning, not a calibrated value.

### 6. Nothing downstream changes

- The dashboard already renders `record.status` — no change.
- `StatusPublisher` already writes on transition; it simply sees more
  transitions, because `ALARM → OK` becomes possible for the first time.
- No store schema change, no `Store` protocol change.

## Testing

- A channel that alarms, then produces clean samples past `alarm_clear_s`,
  reports `OK`.
- The same channel within the window still reports `ALARM`.
- A silent channel reports `STALE`, not `ALARM`, even with a recent alarm.
- `alarm_count` still increments across a clear — the context survives the
  status change.
- Every channel in `_default_detectors()`, plus `CN0_DETECTOR` and
  `FALLBACK_DETECTOR`, has a positive `alarm_clear_s`.
- `DetectorConfig` rejects a non-positive `alarm_clear_s` at construction.
- The `dropout` scenario no longer ends with every channel latched — the
  regression test for the original defect.

## Spec and docs

- `openspec/specs/anomaly-detection/spec.md` gains a requirement with scenarios
  mirroring the tests above.
- The **Known issues** entries in `README.md` and `CHANGELOG.md` are **deleted**,
  not edited — the limitation is gone.
- `project-critique/atri-sangam-critique.md` §7 and priority action 1 will need
  updating at the next review; that repo is not touched by this change.

## Out of scope

- Changing `CusumDetector.reset_on_alarm`. Its behaviour is deliberate and this
  design routes around it rather than altering detector semantics.
- Alert delivery, acknowledgement, or any operator-action concept.
- Hysteresis beyond the single clear window (no separate raise/clear
  thresholds).
