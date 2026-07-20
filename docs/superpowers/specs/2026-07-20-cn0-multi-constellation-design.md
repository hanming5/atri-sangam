# Multi-constellation C/N₀ — design

**Date:** 2026-07-20
**Status:** approved

## Problem

The `gps_cn0_spread` channel (v0.1.3) assembles GSV cycles keyed on `msg_num`
only, ignoring the talker id. A real multi-GNSS receiver interleaves talkers
(`$GPGSV`, `$GLGSV`, …); each `msg_num == 1` resets the single-stream state, so
interleaved constellations corrupt each other's cycles and the emitted spread is
whichever talker happened to close last. C/N₀ characteristics also differ per
constellation, so pooling them would be meaningless anyway.

## Goal

Compute an independent C/N₀ spread per constellation, so a spoof that flattens
one constellation is caught on that constellation's channel while the others stay
healthy — testable offline against a multi-constellation simulator.

## Non-goals

- Per-constellation detector baselines. All `*_cn0_spread` channels share one
  tuned default; deployments override per channel via the detectors mapping.
- Cross-constellation correlation logic (e.g. "all constellations collapsed
  together"). Each channel is judged independently for now.

## Design

### 1. Parser

`GsvMessage` gains `talker: str` — the two-character talker id from `f[0][:-3]`
(e.g. `"GP"`, `"GL"`). No other parser change.

### 2. Constellation → channel

A mapping from talker to a constellation slug:

| talker | slug     |
|--------|----------|
| GP     | gps      |
| GL     | glonass  |
| GA     | galileo  |
| GB, BD | beidou   |
| GQ     | qzss     |
| GN     | gnss     |

Unknown talkers fall back to the lowercased talker so nothing is dropped. The
channel is `f"{slug}_cn0_spread"`. `gps_cn0_spread` is therefore unchanged, and a
GPS-only receiver behaves exactly as in v0.1.3.

### 3. Collector

`Cn0Collector` replaces its single-stream fields with a per-talker state dict
`{talker: {expected_count, next_num, snrs}}`. The cycle-assembly and resync logic
is unchanged but now runs independently per talker. When a talker's cycle closes
with at least `min_sats` valid C/N₀ readings, it emits
`Sample("<slug>_cn0_spread", timestamp, pstdev(snrs))`. A malformed line is
dropped (its talker is unknown), leaving other talkers' partial cycles intact.
One epoch with several constellations therefore yields several samples.

### 4. Config

`detector_for(channel)` resolution order:

1. explicit `detectors` mapping entry (deployment override), else
2. any channel ending `_cn0_spread` → the shared cn0 detector default
   (step target 6 / threshold 3, CUSUM k 0.5 / h 4, staleness 10 s), else
3. `FALLBACK_DETECTOR`.

The single explicit `gps_cn0_spread` entry is removed; the prefix rule covers
every constellation with no enumeration.

### 5. Simulator

Each non-dropout frame emits a `$GPGSV` cycle and a `$GLGSV` cycle (distinct
GLONASS PRNs, same elevation→C/N₀ model, so both have a wide healthy spread).
`Cn0Uniform` gains an optional `talkers` filter: `None` (default) flattens every
emitted constellation; a set like `{"GP"}` flattens only those. The CLI/demo
`cn0_uniform` scenario flattens all (a total-power spoof → both channels alarm).
Per-constellation isolation is exercised by `Cn0Uniform(talkers={"GP"})`.

### 6. Wiring

No Monitor/demo/runner change: they already feed every `frame.gsv` line to the
collector, which now fans out by talker. The dashboard auto-shows the new
channels (each gets the cn0 detector via the prefix rule).

## Testing (TDD)

- Parser: talker extracted (`GP`, `GL`).
- Collector: interleaved `$GPGSV`+`$GLGSV` → two samples on the correct
  channels; per-talker resync is independent; GPS-only → only `gps_cn0_spread`.
- Config: `glonass_cn0_spread` and an arbitrary `*_cn0_spread` resolve the cn0
  detector, not `FALLBACK`.
- Simulator: a frame carries both talkers; healthy → both spreads wide;
  `Cn0Uniform(talkers={"GP"})` → GPS spread 0, GLONASS wide.
- End-to-end: `cn0_uniform` run alarms on both channels; an isolation run
  (`talkers={"GP"}`) alarms only `gps_cn0_spread`.
- Update existing single-constellation assertions (test_cn0_sim, test_cn0_wiring)
  for the added GLONASS channel.

## Docs

- `openspec/specs/cn0-integrity/spec.md`: replace the single-constellation
  limitation with a per-constellation requirement.
- README: channel note + diagram.
- CHANGELOG `[Unreleased]`.
