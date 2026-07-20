# C/N₀ spread spoofing tell — design

**Date:** 2026-07-20
**Status:** approved

## Problem

A GPS simulator or spoofer typically transmits every satellite channel at
roughly equal power. Genuine sky signals do not: per-satellite carrier-to-noise
density (C/N₀) varies strongly with elevation — low satellites are attenuated,
high ones are stronger — so a healthy constellation shows a wide C/N₀ spread
(~8–15 dB-Hz std-dev). Under a spoof the spread collapses toward zero. The
monitor does not yet look at C/N₀ at all: the NMEA parser and simulator handle
only RMC and GGA, and C/N₀ lives in GSV sentences.

## Goal

Add a `gps_cn0_spread` integrity channel — the std-dev of per-SV C/N₀ across the
in-view constellation — so the collapse toward uniform power raises an
explainable alarm, testable offline against the simulator with no hardware.

## Non-goals

- Per-constellation (GPS/GLONASS/Galileo) separation. First cut treats one
  talker's GSV cycle as the constellation.
- A one-sided detector. The tell is a downward collapse; the existing symmetric
  step + two-sided CUSUM catch it. An unusually *high* spread also tripping the
  step detector is accepted (rare; arguably worth flagging) and documented.
- Any new CLI flag. C/N₀ rides the existing NMEA source: present whenever the
  receiver emits GSV, absent otherwise.

## Design

### Channel

`gps_cn0_spread` — population standard deviation of per-SV C/N₀ (dB-Hz) over the
satellites reporting a valid SNR in one GSV cycle. One sample per cycle. Value
near a healthy baseline = normal; a collapse toward 0 = the tell.

### 1. GSV parsing (`collectors/nmea.py`)

Add `parse_gsv(sentence) -> GsvMessage` with `msg_count`, `msg_num`, and a list
of `SatView(prn, elevation_deg, azimuth_deg, snr_dbhz)`. A blank SNR field means
"not tracked" and is represented as `None` — **not** zero (a blank is missing
data, not 0 dB-Hz). Reuses the existing `validate_sentence` checksum/framing.
Malformed fields raise `NmeaParseError`, consistent with `parse_rmc`.

### 2. Cn0 collector (`collectors/cn0.py`, new)

Stateful `Cn0Collector`:

- `feed(sentence: str) -> list[Sample]` — parse a GSV, append its SVs to the
  in-progress cycle.
- Cycle completes when `msg_num == msg_count`: compute the std-dev over SVs with
  a non-`None` SNR, emit one `gps_cn0_spread` `Sample`, reset.
- Fewer than `min_sats` (default 4) SVs with a valid SNR → emit nothing for that
  cycle (too few to judge; channel silence is left to staleness).
- Robustness: an unexpected `msg_num` (gap, out-of-order, or a new cycle
  starting mid-stream) discards the partial cycle and resyncs on `msg_num == 1`.

Kept separate from the pure `GpsSampleFactory` because cycle assembly is
stateful; the factory stays a pure transformer.

### 3. Simulator (`simulators/nmea_sim.py`)

- `SimFrame` gains `gsv: tuple[str, ...]` — the GSV sentences for the epoch
  (empty during a dropout).
- Healthy scenarios synthesize C/N₀ as a function of elevation plus small
  seeded noise, giving a realistic wide spread.
- New `cn0_uniform` scenario emits every SV at ~46 dB-Hz → spread ≈ 0. Seeded
  and deterministic like the existing scenarios.

### 4. Wiring

- `SimulatorSource.lines()` yields the GSV sentences alongside RMC.
- **Monitor** NMEA loop dispatches by sentence id: `…RMC` → `gps_factory`
  (unchanged), `…GSV` → `cn0_collector.feed()`. Cycle state lives only in the
  collector; both paths persist through the same single lock.
- **Config**: add `gps_cn0_spread` to the `detector_for` defaults — step ≈ 4
  dB-Hz, CUSUM tuned to a collapse, staleness a few epochs. Values red-teamed
  with the simulator (`cn0_uniform` must alarm, healthy must not).
- **Runner**: no new flag; the collector is wired whenever an NMEA source is.
- **Dashboard**: automatic — a new channel with a detector bundle renders with
  no dashboard change.

## Data flow

```
GSV sentences (per epoch)  ->  Cn0Collector.feed  ->  gps_cn0_spread sample/cycle
                                                          |
   healthy sky -> wide spread -> near baseline -> no alarm
   spoof       -> ~uniform     -> spread -> 0   -> step + CUSUM alarm
                                                          v
                                       DiscrepancyEngine -> SQLite -> dashboard
```

## Testing (TDD)

- `parse_gsv`: full sentence parsed; blank SNR → `None` (skipped, not 0);
  bad checksum / malformed field raises; multi-sentence count/num fields.
- `Cn0Collector`: full cycle → one sample; wide input → high spread; uniform
  input → ~0; partial or out-of-order cycle discarded and resynced;
  `< min_sats` valid SNR → no sample.
- Simulator: `cn0_uniform` yields low-spread GSV, a healthy scenario yields a
  wide spread.
- End-to-end (mirrors the time-walk test): the `cn0_uniform` scenario through
  the `Monitor` persists `gps_cn0_spread` alarms; a clean run persists none.
- Monitor dispatch: a GSV line yields C/N₀ samples, an RMC line still yields GPS
  samples.

## Docs

- README: note the channel in the architecture diagram + detector context.
- `openspec/specs/nmea-ingestion/spec.md`: GSV parsing requirement.
- New `openspec/specs/cn0-integrity/spec.md`: the spread channel + collapse tell.
- CHANGELOG `[Unreleased]`.
