# cn0-integrity Specification

## Purpose

Read the GPS signal itself, not just the navigation solution: genuine sky
signals show per-satellite carrier-to-noise density (C/N₀) that falls off with
elevation, so a healthy constellation has a wide C/N₀ spread. A GPS simulator or
spoofer typically transmits every channel at roughly equal power, collapsing the
spread toward zero. The `gps_cn0_spread` channel exposes that collapse as an
explainable alarm, testable offline with no hardware.

## Requirements

### Requirement: Per-cycle C/N₀ spread channel

The system SHALL assemble a GSV cycle (which spans one or more sentences) and
emit one `<constellation>_cn0_spread` sample per completed cycle: the population
standard deviation of the C/N₀ of the satellites reporting a valid (non-blank)
C/N₀. Satellites with a blank C/N₀ SHALL be excluded from the statistic.

#### Scenario: Uniform power collapses the spread

- **GIVEN** a GSV cycle in which every tracked satellite reports equal C/N₀
- **WHEN** the collector closes the cycle
- **THEN** the emitted `gps_cn0_spread` value is `0`

#### Scenario: Elevation-varied power gives a wide spread

- **GIVEN** a GSV cycle whose tracked satellites report elevation-dependent C/N₀
- **WHEN** the collector closes the cycle
- **THEN** the emitted `gps_cn0_spread` value is well above zero

### Requirement: Independent per-constellation channels

The collector SHALL assemble GSV cycles independently per talker id and emit each
constellation's spread on its own channel (`gps_cn0_spread`, `glonass_cn0_spread`,
`galileo_cn0_spread`, …; unknown talkers fall back to the lowercased talker). A
GPS-only receiver SHALL produce only `gps_cn0_spread`. Every `*_cn0_spread`
channel SHALL resolve the shared C/N₀ detector by default, so a new constellation
needs no configuration. This lets a spoof that flattens one constellation alarm
on that channel while the others stay healthy.

#### Scenario: Interleaved talkers yield per-constellation samples

- **GIVEN** an epoch interleaving `$GPGSV` and `$GLGSV` cycles
- **WHEN** the collector closes both cycles
- **THEN** it emits one `gps_cn0_spread` and one `glonass_cn0_spread` sample

#### Scenario: A single-constellation spoof is isolated

- **GIVEN** a run in which only the GPS constellation is flattened to uniform C/N₀
- **WHEN** the pipeline processes it
- **THEN** `gps_cn0_spread` alarms and `glonass_cn0_spread` does not

### Requirement: Robust cycle assembly

The collector SHALL emit nothing until a cycle completes, SHALL require at least
a configurable minimum number of satellites with a valid C/N₀ (default 4) before
emitting — too few to judge uniformity is treated as silence, left to staleness
— and SHALL discard a partial cycle and resynchronise on the next first message
when a message is missing, out of order, or malformed.

#### Scenario: Too few tracked satellites emit nothing

- **GIVEN** a completed GSV cycle with fewer than the minimum tracked satellites
- **WHEN** the collector closes the cycle
- **THEN** no sample is emitted

#### Scenario: Missing message discards the partial cycle

- **GIVEN** a multi-message cycle with a message dropped mid-way
- **WHEN** the following out-of-order message arrives
- **THEN** the partial cycle is discarded and no sample is emitted until a fresh
  cycle begins

### Requirement: Downward-collapse detection

The default `gps_cn0_spread` detector SHALL be centred on a healthy-sky baseline
spread (non-zero target) so that a collapse toward uniform power trips the step
and CUSUM detectors while normal spread fluctuation stays quiet. Because the
step detector is symmetric, an unusually high spread also alarms; this is
accepted and documented rather than adding a one-sided detector. Targets and
thresholds are deployment-tunable against the receiver's in-view geometry.

#### Scenario: Collapse alarms, healthy baseline is quiet

- **GIVEN** the default detector for `gps_cn0_spread`
- **WHEN** a healthy-baseline spread sample is followed by a collapse toward zero
- **THEN** the baseline sample raises no alarm and the collapse raises an alarm
