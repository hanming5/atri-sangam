# Simulator source pacing — design

**Date:** 2026-07-21
**Status:** approved
**Fixes:** priority action 4 of `project-critique/atri-sangam-critique.md` v2.1 —
`--source sim` produces false alarms on a clean scenario.

## Problem

`atri-sangam-run --source sim --scenario clean` produces roughly **118 alarms**
over a 60-second replay. The README recommends that exact command to smoke-test
an install, so a new operator's first run reports a healthy site as compromised.

Measured on `main` at `8f251d1`:

```
gps_time_offset:  +0.81, +1.54, +0.62, +1.12, +1.52, +2.06, +2.64 ...
sample ts span:   18.7 s wall for 60 s of simulated time  (~3x real time)
alarms:           59 step + 59 cusum, zero parse failures
```

### Cause

`SimulatorSource.lines()` yields sentences as fast as the generator produces
them, and **discards `frame.true_unix_time`** — documented as "ground-truth
local clock at emission", which is exactly the value the daemon should stamp
with:

```python
for frame in self._sim.frames(self._duration, self._scenario, self._rate):
    if frame.rmc is not None:
        yield frame.rmc
        yield from frame.gsv
```

The `NmeaSource` protocol is `lines() -> Iterator[str]`, so it carries only
text. The simulated clock is structurally unable to reach the `Monitor`, which
stamps samples with `self._time()` — the wall clock. GPS-reported time advances
one simulated second per frame while wall time advances ~0.3 s, so
`gps_time_offset` grows linearly until step and CUSUM fire.

### The mirror-image bug

The reported symptom is *false* alarms on `clean`. The same discarded clock
causes *missing* alarms on `dropout`: a simulated outage currently costs no wall
time, so the staleness detector never fires for the reason the scenario exists to
exercise. Both are the same defect.

## Design

Make wall time agree with simulated time, rather than plumbing simulated time
through the protocol.

### 1. Pacing lives in `SimulatorSource`, opt-in

```python
def __init__(self, simulator, duration_s, scenario, *, rate_hz=1.0,
             paced: bool = False, sleep=time.sleep, clock=time.monotonic):
```

`paced=False` by default. `SimulatorSource` has six construction sites, five of
them tests; defaulting to off leaves every one untouched and fast.

`sleep` and `clock` are injectable, consistent with the repo's discipline of
injecting every socket, clock and store — and it is what lets the pacing itself
be tested without any real waiting.

### 2. Schedule against a fixed origin

```python
started = clock()
for i, frame in enumerate(frames):
    if paced:
        delay = (started + i / rate_hz) - clock()
        if delay > 0:
            sleep(delay)
```

Absolute targets, not `sleep(1 / rate_hz)` per frame. Per-frame processing time
would otherwise accumulate into drift — the replay falling progressively behind
wall time, which is the same failure being fixed, only smaller.

### 3. Every frame is paced, including silent ones

The pacing runs **before** the `if frame.rmc is not None` guard. A dropout frame
yields nothing, but it must still consume its share of wall time, so a simulated
four-second outage takes four real seconds and staleness fires for a real reason.
This is what fixes the mirror-image bug.

### 4. The CLI enables it; no new flag

`runner/cli.py` constructs `SimulatorSource(..., paced=True)` for `--source sim`.

No `--sim-paced` flag: the daemon's simulator source exists to smoke-test the
daemon, and an unpaced daemon run is the broken behaviour. A fast replay is
already available as `atri-sangam-demo`.

The cost is that `--sim-duration 60` now takes 60 real seconds. That is what
smoke-testing a live daemon should look like.

### 5. Nothing else changes

`SimFrame.true_unix_time` stays discarded and the `NmeaSource` protocol is
unchanged, so all three source types keep the same `lines() -> Iterator[str]`
contract. The `Monitor` keeps using the wall clock on every thread, so
`_staleness_loop` — which calls `self._time()` on a thread of its own
(`monitor.py:224`) — continues to work without coordination.

That last point is why pacing was chosen over feeding the `Monitor` a simulated
clock. The integration test does inject a stepping clock
(`_epoch_clock` in `tests/test_runner.py`), but only gets away with it by
disabling staleness (`staleness_check_s=999.0`, commented "Only the NMEA reader
thread calls it during the drain"). Two threads sharing a stepping counter
desync, so that approach would require reworking how the `Monitor` obtains time
— a larger change than this defect warrants.

## Testing

- An unpaced source sleeps zero times (the default path, and the one every
  existing test takes).
- A paced source sleeps once per frame, with delays tracking `i / rate_hz`
  against an injected stepping clock.
- A paced source sleeps for dropout frames too, even though they yield no
  sentences — the mirror-image bug.
- Pacing never sleeps a negative duration when the clock has already passed the
  target (a slow consumer must not rewind).
- End-to-end: the daemon smoke run that produced ~118 alarms on `clean` produces
  **zero**.

## Out of scope

- Threading `SimFrame.true_unix_time` through the `NmeaSource` protocol. A
  source knowing when its data was emitted is genuinely useful, but it changes a
  protocol three source types implement, for a problem pacing alone solves.
- Real-time pacing for `atri-sangam-demo` / `run_scenario`, which are meant to
  be fast and already use a consistent simulated clock throughout.
- Any change to `Monitor`'s time source.
