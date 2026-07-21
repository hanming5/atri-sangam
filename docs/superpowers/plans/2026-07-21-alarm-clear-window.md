# Alarm Clear Window Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `ALARM` mean "alarmed recently" instead of "alarmed ever", so a channel that recovers returns to `OK`.

**Architecture:** One new per-channel config field (`alarm_clear_s`) and one new piece of per-channel state (`last_alarm_ts`). `status()` compares the channel's newest sample timestamp against its newest alarm timestamp — the sample clock, so no wall clock and no signature change. `STALE` keeps precedence.

**Tech Stack:** Python 3.10+, standard library only in the core (`dependencies = []`), pytest.

**Spec:** `docs/superpowers/specs/2026-07-21-alarm-clear-window-design.md`

## Global Constraints

- **The core stays standard-library only.** `pyproject.toml` has `dependencies = []`.
- **No new argument on `status()`.** Recency is measured on the sample clock precisely so the ~21 existing `status()` call sites stay unchanged. If you find yourself adding `now`, stop — that was considered and rejected in the spec.
- **`STALE` keeps precedence over `ALARM`.** This is load-bearing: a silent channel produces no samples and so cannot advance its own clear window. Do not reorder the branches.
- **`alarm_count` stays** in `_ChannelState` and in the published record. It is context, not status. Do not remove it or reset it.
- **Do not change `CusumDetector.reset_on_alarm`.** Its behaviour is deliberate; the design routes around it.
- **Fail loudly at construction** — `alarm_clear_s` is validated in `DetectorConfig.__post_init__`, matching every other threshold in `config.py`.
- **Do NOT merge to `main`.** Push the branch and open a PR.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/atri_sangam/config.py` | **Modify.** `alarm_clear_s` on `DetectorConfig` + validation; explicit values across `_default_detectors()`, `CN0_DETECTOR`, `FALLBACK_DETECTOR`. |
| `src/atri_sangam/discrepancy/engine.py` | **Modify.** `_ChannelState.last_alarm_ts` and `.alarm_clear_s`; set the timestamp in `ingest()` and `check_staleness()`; new rule in `status()`. |
| `openspec/specs/anomaly-detection/spec.md` | **Modify.** New requirement + scenarios. |
| `README.md`, `CHANGELOG.md` | **Modify.** Delete the "Known issues" entries — the limitation is gone. |

Two code tasks, split because a reviewer could accept the config surface while rejecting the status rule, and each has its own test cycle.

---

### Task 1: The `alarm_clear_s` config field

**Files:**
- Modify: `src/atri_sangam/config.py` — `DetectorConfig` (around line 23), `_default_detectors()` (around line 123), `CN0_DETECTOR`, `FALLBACK_DETECTOR`
- Test: `tests/test_alarm_window.py` (create)

**Interfaces:**
- Consumes: `StepConfig`, `CusumConfig`, `ThresholdConfigError` (all in `config.py`).
- Produces: `DetectorConfig.alarm_clear_s: float`, defaulting to `300.0`, validated `> 0`. Task 2 reads it via `MonitorConfig.detector_for(channel).alarm_clear_s`.

**Why a field default when the spec says "explicit per channel":** `max_sample_age_s: float = 10.0` already carries a default for the same reason — tests and ad-hoc deployments construct `DetectorConfig` directly and should not have to name every knob. Explicit values still go in the table for every shipped channel.

- [ ] **Step 1: Write the failing test**

Create `tests/test_alarm_window.py`:

```python
"""Alarm state clears after a quiet window instead of latching forever."""

from __future__ import annotations

import pytest

from atri_sangam import models
from atri_sangam.config import (
    CN0_DETECTOR,
    FALLBACK_DETECTOR,
    CusumConfig,
    DetectorConfig,
    MonitorConfig,
    SiteConfig,
    StepConfig,
)
from atri_sangam.exceptions import ThresholdConfigError

SITE = SiteConfig(name="t", latitude_deg=51.5, longitude_deg=0.0)


def test_detector_config_rejects_non_positive_alarm_clear():
    with pytest.raises(ThresholdConfigError):
        DetectorConfig(
            step=StepConfig(threshold=1.0),
            cusum=CusumConfig(k=0.1, h=1.0),
            alarm_clear_s=0.0,
        )


def test_alarm_clear_defaults_to_300():
    d = DetectorConfig(step=StepConfig(threshold=1.0), cusum=CusumConfig(k=0.1, h=1.0))
    assert d.alarm_clear_s == 300.0


def test_every_shipped_channel_has_a_positive_alarm_clear():
    for channel, detector in MonitorConfig(site=SITE).detectors.items():
        assert detector.alarm_clear_s > 0, channel
    assert CN0_DETECTOR.alarm_clear_s > 0
    assert FALLBACK_DETECTOR.alarm_clear_s > 0


def test_clear_windows_span_the_channel_cadence():
    """A channel must not be able to clear between two of its own observations,
    so the window is set above that channel's staleness limit."""
    detectors = MonitorConfig(site=SITE).detectors
    for channel in (
        models.CH_ROUGHTIME_TIME,
        models.CH_ROUGHTIME_SPREAD,
        models.CH_ROUGHTIME_VERIFY_FAIL,
        models.CH_WWVB_TIME,
        models.CH_NTP_SPREAD,
    ):
        d = detectors[channel]
        assert d.alarm_clear_s > d.max_sample_age_s, channel
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_alarm_window.py -q`
Expected: FAIL — `TypeError: DetectorConfig.__init__() got an unexpected keyword argument 'alarm_clear_s'`

- [ ] **Step 3: Add the field and its validation**

In `src/atri_sangam/config.py`, `DetectorConfig` becomes:

```python
@dataclass(frozen=True, slots=True)
class DetectorConfig:
    """Per-channel detector bundle (step + CUSUM + staleness).

    Attributes:
        step: Instantaneous-jump detector settings.
        cusum: Slow-walk detector settings.
        max_sample_age_s: Silence beyond this raises a staleness alarm.
        alarm_clear_s: How long after its newest alarm a channel keeps
            reporting ALARM. Measured on the sample clock: the channel returns
            to OK once its newest sample is more than this far past its newest
            alarm. Set above the channel's own observation cadence so it cannot
            clear between two consecutive observations of itself.
    """

    step: StepConfig
    cusum: CusumConfig
    max_sample_age_s: float = 10.0
    alarm_clear_s: float = 300.0

    def __post_init__(self) -> None:
        if self.max_sample_age_s <= 0:
            raise ThresholdConfigError(
                f"max_sample_age_s must be > 0, got {self.max_sample_age_s!r}"
            )
        if self.alarm_clear_s <= 0:
            raise ThresholdConfigError(
                f"alarm_clear_s must be > 0, got {self.alarm_clear_s!r}"
            )
```

- [ ] **Step 4: Set explicit values for every shipped channel**

In `_default_detectors()`, add `alarm_clear_s` to each entry. The values, and the existing `max_sample_age_s` for context:

| Channel | keep `max_sample_age_s` | add `alarm_clear_s` |
|---|---|---|
| `CH_GPS_TIME` | (default 10) | `60.0` |
| `CH_GPS_POSITION` | (default 10) | `60.0` |
| `CH_NTP_TIME` | (default 10) | `300.0` |
| `CH_NTP_SPREAD` | `200.0` | `300.0` |
| `CH_HOLDOVER` | (default 10) | `60.0` |
| `CH_SOLAR` | (default 10) | `300.0` |
| `CH_WWVB_TIME` | `150.0` | `600.0` |
| `CH_ROUGHTIME_TIME` | `900.0` | `1800.0` |
| `CH_ROUGHTIME_SPREAD` | `900.0` | `1800.0` |
| `CH_ROUGHTIME_VERIFY_FAIL` | `900.0` | `1800.0` |

So for example the first two entries become:

```python
            models.CH_GPS_TIME: DetectorConfig(
                step=StepConfig(threshold=0.5),          # 0.5 s jump
                cusum=CusumConfig(k=0.02, h=0.5),        # catches ~ms/s walks
                alarm_clear_s=60.0,                      # ~1 Hz: 60 clean samples
            ),
            models.CH_GPS_POSITION: DetectorConfig(
                step=StepConfig(threshold=15.0),         # 15 m excursion
                cusum=CusumConfig(k=5.0, h=50.0),
                alarm_clear_s=60.0,
            ),
```

and the Roughtime ones keep their existing `max_sample_age_s` alongside:

```python
            models.CH_ROUGHTIME_TIME: DetectorConfig(
                step=StepConfig(threshold=0.25),         # ms-class network time
                cusum=CusumConfig(k=0.01, h=0.3),
                max_sample_age_s=900.0,                  # ~3 missed polls at the 300s default
                alarm_clear_s=1800.0,                    # must span several 300s polls
            ),
```

Then `CN0_DETECTOR` and `FALLBACK_DETECTOR`:

```python
CN0_DETECTOR = DetectorConfig(
    step=StepConfig(threshold=3.0, target=6.0),
    cusum=CusumConfig(k=0.5, h=4.0, target=6.0),
    max_sample_age_s=10.0,
    alarm_clear_s=60.0,                                  # per GSV cycle, ~1 Hz
)

# Fallback for channels registered at runtime without explicit config.
FALLBACK_DETECTOR = DetectorConfig(
    step=StepConfig(threshold=1.0),
    cusum=CusumConfig(k=0.05, h=1.0),
    alarm_clear_s=300.0,                                 # unknown cadence; middle ground
)
```

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_alarm_window.py -q`
Expected: 4 PASS.

Then the whole suite: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass. This task adds a defaulted field, so nothing existing should break.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/config.py tests/test_alarm_window.py
git commit -m "feat(config): add per-channel alarm_clear_s

How long after its newest alarm a channel keeps reporting ALARM, so the
state can clear instead of latching. Validated > 0 at construction like
every other threshold.

Set explicitly per channel at roughly 2-4x that channel's own
observation cadence, so a channel can never clear between two
consecutive observations of itself: 60s for the ~1 Hz GPS-derived
channels, 300s for NTP-class, 600s for WWVB, 1800s for the 300s-poll
Roughtime channels.

The status rule that consumes it follows."
```

---

### Task 2: The clear window in the engine

**Files:**
- Modify: `src/atri_sangam/discrepancy/engine.py` — `_ChannelState` (around line 22), `_state_for` (line 54), `ingest` (around line 83), `check_staleness` (around line 102), `status` (line 150)
- Test: `tests/test_alarm_window.py` (extend)

**Interfaces:**
- Consumes: `DetectorConfig.alarm_clear_s` from Task 1.
- Produces: no signature change. `status()` returns the same dict shape; only the `"status"` value's derivation changes.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_alarm_window.py`:

```python
from atri_sangam.discrepancy.engine import DiscrepancyEngine
from atri_sangam.models import Sample

CH = models.CH_GPS_TIME  # step threshold 0.5, alarm_clear_s 60


def _engine():
    return DiscrepancyEngine(MonitorConfig(site=SITE))


def _status(engine, channel=CH):
    return engine.status()[channel]["status"]


def test_channel_alarms_then_clears_after_the_window():
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 0.0))     # clean
    engine.ingest(Sample(CH, 1001.0, 5.0))     # 5s offset -> step alarm
    assert _status(engine) == "alarm"

    engine.ingest(Sample(CH, 1062.0, 0.0))     # 61s later, clean: past the 60s window
    assert _status(engine) == "ok"


def test_channel_stays_alarmed_inside_the_window():
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 5.0))     # alarm at t=1000
    engine.ingest(Sample(CH, 1030.0, 0.0))     # 30s later, clean: still inside 60s
    assert _status(engine) == "alarm"


def test_clearing_preserves_the_alarm_count():
    """alarm_count is context, not status — it must survive the clear."""
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 5.0))
    before = engine.status()[CH]["alarms"]
    engine.ingest(Sample(CH, 1062.0, 0.0))
    assert _status(engine) == "ok"
    assert engine.status()[CH]["alarms"] == before
    assert before > 0


def test_stale_takes_precedence_over_a_recent_alarm():
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 5.0))     # alarm
    engine.check_staleness(1000.0 + 10_000)    # far past max_sample_age_s
    assert _status(engine) == "stale"


def test_a_cleared_channel_that_goes_silent_becomes_stale():
    """Clearing must not make a channel immune to the staleness check."""
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 5.0))     # alarm
    engine.ingest(Sample(CH, 1062.0, 0.0))     # clears
    assert _status(engine) == "ok"
    engine.check_staleness(1062.0 + 10_000)    # then goes silent
    assert _status(engine) == "stale"


def test_a_second_alarm_restarts_the_window():
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 5.0))     # alarm
    engine.ingest(Sample(CH, 1050.0, 5.0))     # alarm again at t=1050
    engine.ingest(Sample(CH, 1080.0, 0.0))     # 30s after the SECOND alarm
    assert _status(engine) == "alarm"
    engine.ingest(Sample(CH, 1111.0, 0.0))     # 61s after the second alarm
    assert _status(engine) == "ok"


def test_recovery_after_staleness_returns_to_ok():
    """The original defect, end to end: outage, then recovery, then green."""
    engine = _engine()
    engine.ingest(Sample(CH, 1000.0, 0.0))
    engine.check_staleness(1000.0 + 100)       # goes stale
    assert _status(engine) == "stale"
    engine.ingest(Sample(CH, 1200.0, 0.0))     # data resumes, clean
    assert _status(engine) == "ok"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_alarm_window.py -q`
Expected: the four config tests PASS; the new ones FAIL — `test_channel_alarms_then_clears_after_the_window` asserts `"ok"` and gets `"alarm"`, because the latch is still in place.

- [ ] **Step 3: Add the state**

In `src/atri_sangam/discrepancy/engine.py`, `_ChannelState` gains two fields:

```python
@dataclass
class _ChannelState:
    """Mutable per-channel bookkeeping (internal)."""

    step: StepDetector
    cusum: CusumDetector
    max_sample_age_s: float
    alarm_clear_s: float
    last_sample: Sample | None = None
    sample_count: int = 0
    alarm_count: int = 0
    alarms: list[Alarm] = field(default_factory=list)
    stale: bool = False
    last_alarm_ts: float | None = None
```

and `_state_for` passes it through:

```python
    def _state_for(self, channel: str) -> _ChannelState:
        state = self._channels.get(channel)
        if state is None:
            det = self._config.detector_for(channel)
            state = _ChannelState(
                step=StepDetector(det.step),
                cusum=CusumDetector(det.cusum),
                max_sample_age_s=det.max_sample_age_s,
                alarm_clear_s=det.alarm_clear_s,
            )
            self._channels[channel] = state
        return state
```

- [ ] **Step 4: Record the alarm timestamp on both alarm paths**

In `ingest()`, after `state.alarms.extend(alarms)`:

```python
        state.alarm_count += len(alarms)
        state.alarms.extend(alarms)
        if alarms:
            # Step and CUSUM alarms carry this sample's timestamp, so the
            # window is anchored on the sample clock — see the design doc.
            state.last_alarm_ts = sample.timestamp
```

In `check_staleness()`, beside the existing `state.alarm_count += 1`:

```python
            state.alarm_count += 1
            state.last_alarm_ts = now
            state.alarms.append(alarm)
```

- [ ] **Step 5: Replace the status rule**

In `status()`, replace the three-branch block:

```python
        out: dict[str, dict[str, object]] = {}
        for channel, state in self._channels.items():
            if state.stale:
                status = ChannelStatus.STALE
            elif self._recently_alarmed(state):
                status = ChannelStatus.ALARM
            else:
                status = ChannelStatus.OK
```

and add the helper as a static method on `DiscrepancyEngine`:

```python
    @staticmethod
    def _recently_alarmed(state: _ChannelState) -> bool:
        """Whether a channel alarmed within its clear window.

        Measured on the sample clock: the channel clears once its newest
        sample is more than ``alarm_clear_s`` past its newest alarm. A channel
        with no new samples cannot advance its own window, which is why STALE
        takes precedence in :meth:`status` — that ordering is load-bearing.
        """
        if state.last_alarm_ts is None or state.last_sample is None:
            return False
        return state.last_sample.timestamp - state.last_alarm_ts <= state.alarm_clear_s
```

Update the `status()` docstring's summary line to say the verdict is
`OK`/`ALARM`/`STALE` with `ALARM` meaning "alarmed within the channel's clear
window".

- [ ] **Step 6: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_alarm_window.py -q`
Expected: all 11 PASS.

Then the whole suite: `PYTHONPATH=src python3 -m pytest -q`

Expected: all pass. Watch for tests that asserted a channel was `"alarm"` long
after its alarm — those encoded the latch. If any fail, read them before
changing them: a test that ingests an alarm and then clean samples far in the
future *should* now report `ok`, and updating its expectation is correct. A test
failing for any other reason is a real problem.

- [ ] **Step 7: Check the scenarios by hand**

```bash
PYTHONPATH=src python3 -c "
from atri_sangam.dashboard.app import build_demo
for sc in ('clean','time_walk','position_jump','dropout'):
    store, title, port = build_demo(['--scenario', sc])
    print(f'{sc:<15}', sorted((s.channel, s.status.value) for s in store.channel_statuses()))
    store.close()
"
```

Expected: `clean` all `ok`. The others show `alarm` on the channels their
scenario attacks. **This is an observation, not an assertion** — whether a given
channel has cleared by the end of a replay depends on where its alarms fall
relative to the window and the scenario's length, so pinning it in a test would
be brittle. The deterministic tests in Step 1 are the regression guard. Record
what you see in the commit message.

- [ ] **Step 8: Commit**

```bash
git add src/atri_sangam/discrepancy/engine.py tests/test_alarm_window.py
git commit -m "fix(engine): clear channel alarm state after a quiet window

ALARM now means 'alarmed within alarm_clear_s of the channel's newest
sample' rather than 'alarm_count > 0'. A channel that recovers returns
to OK instead of latching red for the lifetime of the process.

Recency is measured on the sample clock, so status() keeps its signature
and stays deterministic offline. STALE still takes precedence, and that
ordering is now load-bearing: a silent channel produces no samples and
so cannot advance its own window.

alarm_count is untouched and still published — it was always fine as
context and only ever wrong as a status input."
```

---

### Task 3: Spec and docs

**Files:**
- Modify: `openspec/specs/anomaly-detection/spec.md`
- Modify: `README.md` — delete the "Known limitation" block added with the dashboard work
- Modify: `CHANGELOG.md` — delete the "Known issues" entry; add Fixed/Added entries

**Interfaces:**
- Consumes: everything above. Produces: nothing.

- [ ] **Step 1: Add the requirement**

Append to `openspec/specs/anomaly-detection/spec.md`:

```markdown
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
```

- [ ] **Step 2: Delete the README limitation**

In `README.md`, delete this block in full (added when the dashboard began reading published state):

```markdown
> **Known limitation.** A channel that alarmed once and then recovered keeps
> showing `alarm`. The engine reports `ALARM` whenever a channel's cumulative
> alarm count is above zero and never decays it, so the pill latches until the
> process restarts. `stale` clears correctly on new data. Fixing the latch is a
> change to the detection model, tracked separately.
```

Replace it with nothing — the surrounding paragraph already describes the pill
correctly once the latch is gone.

- [ ] **Step 3: Update the changelog**

In `CHANGELOG.md`, under `## [Unreleased]`, **delete the entire `### Known issues` section** (the paragraph about the cumulative `alarm_count` latch), and add to the existing sections:

```markdown
### Added

- Per-channel `alarm_clear_s` — how long after its newest alarm a channel keeps
  reporting `alarm`. Defaults are set per channel at roughly 2–4× that
  channel's observation cadence.

### Fixed

- **A channel that alarmed once and then recovered no longer displays as
  alarmed forever.** Channel status now reports `alarm` only while an alarm is
  recent, measured against the channel's newest sample. The cumulative alarm
  count is still published as context, but no longer determines status.
```

- [ ] **Step 4: Run the full suite one last time**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit and push**

```bash
git add openspec/specs/anomaly-detection/spec.md README.md CHANGELOG.md
git commit -m "docs: spec and changelog for the alarm clear window

Adds the anomaly-detection requirement with scenarios the tests mirror,
including that stale outranks a recent alarm and that the cumulative
count survives a clear.

Deletes the known-limitation notes from the README and CHANGELOG rather
than editing them: the latch is gone."

git push -u origin feat/alarm-clear-window
```

**Do NOT merge.** Open a PR and hand it over.

---

## Not in this plan

- Updating `project-critique/atri-sangam-critique.md` §7 and its priority action
  1. That is a different repository and belongs to the next review pass; the
  anchor there will show the drift.
- The input-validation gaps (`_parse_latlon` degree range, unbounded NMEA
  sentence length) — the critique's priority action 2, a separate cycle.
- Any change to `CusumDetector.reset_on_alarm`, alert delivery, acknowledgement,
  or separate raise/clear thresholds. All explicitly out of scope in the spec.
