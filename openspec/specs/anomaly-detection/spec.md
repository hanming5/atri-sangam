# anomaly-detection Specification

## Purpose

Decide, from per-channel residual streams, whether GPS is behaving —
catching jumps (step detection), slow walks (CUSUM), and silence
(staleness) — and emit alarms with full provenance.

## Requirements

### Requirement: Step detection

The system SHALL raise a `step` alarm when a single sample deviates from the
channel target by more than the configured threshold. Thresholds SHALL be
validated at construction (`ThresholdConfigError` for values <= 0).

#### Scenario: Position jump caught

- **GIVEN** the default 15 m step threshold on `gps_position_error`
- **WHEN** a simulated 100 m position jump is ingested
- **THEN** a `step` alarm is raised at or after the jump instant and never
  before it

### Requirement: Slow-walk detection

The system SHALL run a two-sided tabular CUSUM per channel
(`S+ = max(0, S+ + (x - target - k))`, mirrored for `S-`) and alarm when
either statistic exceeds `h`, detecting drifts that remain below the step
threshold. Statistics SHALL reset after an alarm by default so sustained
faults re-alarm. Parameters SHALL be validated (`k >= 0`, `h > 0`).

#### Scenario: Sub-threshold time walk caught by CUSUM only

- **GIVEN** default detectors for `gps_time_offset` (step 0.5 s, CUSUM
  k=0.02, h=0.5)
- **WHEN** a 0.002 s/s time walk runs for 180 s (peak offset ~0.34 s)
- **THEN** no step alarm fires and at least one `cusum` alarm fires

#### Scenario: In-control noise stays silent

- **GIVEN** zero-mean noise well below the CUSUM slack
- **WHEN** 2000 samples are ingested
- **THEN** no alarm is raised

### Requirement: Staleness detection

The system SHALL raise one `staleness` alarm per channel per outage when no
sample has arrived within the channel's `max_sample_age_s`, and SHALL reset
the stale flag when data resumes. Silence is an anomaly: jamming and
receiver failure both look like absent data.

#### Scenario: Dropout alarms once per channel

- **GIVEN** a 45 s GPS dropout against a 10 s staleness limit
- **WHEN** the outage window passes
- **THEN** exactly one staleness alarm is raised for each GPS channel

### Requirement: Alarm provenance

Every alarm SHALL record channel, timestamp, detector name (`step`,
`cusum`, or `staleness`), observed value (decision statistic for CUSUM),
the threshold exceeded, and a human-readable message, so the dashboard can
present explainable events.

#### Scenario: Provenance fields populated

- **GIVEN** any alarm raised by any detector
- **WHEN** the alarm is inspected
- **THEN** value exceeds threshold and the message names the channel

### Requirement: Evidence-trail persistence

When a store is attached, the engine SHALL persist every sample and every
alarm, and SHALL propagate `StorageError` on write failure rather than
silently dropping evidence.

#### Scenario: Persisted counts match

- **GIVEN** an engine with an attached store
- **WHEN** a scenario is ingested
- **THEN** the store contains one row per ingested sample and per alarm

### Requirement: Channel alarm state clears after a quiet window

A channel's health SHALL report `alarm` only while an alarm is recent, never
because one occurred at any point in the past. Recency SHALL be measured on the
sample clock: a channel reports `alarm` while its newest sample is within
`alarm_clear_s` of its newest alarm, and `ok` thereafter. `stale` SHALL continue
to take precedence over `alarm`, because a silent channel produces no samples
with which to advance its own window. The cumulative alarm count SHALL be
retained and published as context, and SHALL NOT determine status.

Sample timestamps and the value passed to staleness checking SHALL come from the
same clock; the window is otherwise meaningless.

#### Scenario: A recovered channel returns to OK

- **GIVEN** a channel that raised an alarm
- **WHEN** it produces a clean sample more than `alarm_clear_s` after that alarm
- **THEN** its status is `ok`

#### Scenario: A recently alarmed channel stays alarmed

- **GIVEN** a channel that raised an alarm
- **WHEN** it produces a clean sample within `alarm_clear_s` of that alarm
- **THEN** its status is `alarm`

#### Scenario: A further alarm restarts the window

- **GIVEN** a channel that alarmed and then alarmed again later
- **WHEN** a clean sample arrives within `alarm_clear_s` of the second alarm
- **THEN** its status is `alarm`

#### Scenario: Silence outranks a recent alarm

- **GIVEN** a channel that alarmed and then went silent past `max_sample_age_s`
- **WHEN** its status is read
- **THEN** its status is `stale`

#### Scenario: The alarm count survives a clear

- **GIVEN** a channel that alarmed and has since returned to `ok`
- **WHEN** its published record is read
- **THEN** the cumulative alarm count is unchanged and non-zero
