# simulation Specification

## Purpose

Generate deterministic, checksum-valid NMEA streams for a fixed site under
injectable attack scenarios (Clean, TimeWalk, PositionJump, Dropout,
Cn0Uniform). The simulator is simultaneously the test suite's mock-data source,
the demo driver, and a red-team tool for validating deployed thresholds.

## Requirements

### Requirement: Valid and deterministic output

The simulator SHALL emit RMC/GGA/GSV sentences with correct checksums, and the
same (site, start time, seed, scenario) inputs SHALL produce byte-identical
streams. GSV SHALL cover multiple constellations (`$GPGSV` + `$GLGSV`). Cn0Uniform
SHALL flatten per-satellite C/N₀ from its start for the constellations named by
its optional `talkers` filter (all when unset); other scenarios SHALL emit an
elevation-dependent (wide) C/N₀ spread.

#### Scenario: Reproducible stream

- **GIVEN** two simulators constructed with identical parameters and seed
- **WHEN** each generates 20 frames
- **THEN** the sentence lists are identical, and differ for a different seed

### Requirement: Scenario semantics

TimeWalk SHALL add `rate_s_per_s * (elapsed - begin_at_s)` to reported time
after its start (preserved at centisecond resolution); PositionJump SHALL
displace reported fixes by the configured east/north meters from its start
instant; Dropout SHALL emit frames with no sentences during its window.
Scenario parameters SHALL be validated at construction (`SimulationError`).

#### Scenario: Dropout window is silent

- **GIVEN** a Dropout from t=10 s lasting 10 s in a 30 s run
- **WHEN** frames are generated
- **THEN** frames 10-19 carry no sentences and all others carry sentences

### Requirement: Realistic in-control noise

Clean-scenario position noise SHALL remain below the default 15 m step
threshold so that the clean scenario produces zero alarms end to end.

#### Scenario: Clean run is alarm-free

- **GIVEN** the demo pipeline with default detectors
- **WHEN** the clean scenario runs for 180 s
- **THEN** the engine raises no alarms
