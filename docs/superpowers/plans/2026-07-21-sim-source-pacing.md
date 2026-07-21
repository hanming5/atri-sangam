# Simulator Source Pacing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `--source sim` replay at real time, so a clean scenario stops producing ~118 false alarms.

**Architecture:** Optional pacing inside `SimulatorSource`, scheduled against a fixed origin so per-frame work cannot accumulate drift. Defaults off, so the five test call-sites are untouched; the daemon CLI turns it on. `sleep` and `clock` are injectable, so pacing is asserted without any real waiting.

**Tech Stack:** Python 3.10+, standard library only in the core (`dependencies = []`), pytest.

**Spec:** `docs/superpowers/specs/2026-07-21-sim-source-pacing-design.md`

## Global Constraints

- **The core stays standard-library only.** `pyproject.toml` has `dependencies = []`.
- **`paced` defaults to `False`.** `SimulatorSource` has six construction sites, five of them tests (`tests/test_runner.py:158`, `tests/test_cn0_wiring.py:44,62`, `tests/test_sources.py:20,32,41`). None may get slower.
- **Inject `sleep` and `clock`.** The repo injects every socket, clock and store; pacing must be assertable with zero real waiting.
- **Do not change the `NmeaSource` protocol.** It stays `lines() -> Iterator[str]`, so all three source types keep one contract. `SimFrame.true_unix_time` stays discarded.
- **Do not change how `Monitor` obtains time.** `_staleness_loop` calls `self._time()` on its own thread (`monitor.py:224`); a stepping simulated clock would desync across threads.
- **Do NOT merge to `main`.** Push the branch and open a PR.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/atri_sangam/runner/sources.py` | **Modify.** `SimulatorSource` gains `paced`, `sleep`, `clock`; pacing runs before the RMC guard. |
| `src/atri_sangam/runner/cli.py:343` | **Modify.** Construct the sim source with `paced=True`. |
| `tests/test_sources.py` | **Extend.** Pacing tests with injected doubles. |
| `openspec/specs/runner/spec.md` | **Modify.** New requirement + scenarios. |
| `CHANGELOG.md`, `README.md` | **Modify.** Record the fix and the duration expectation. |

Two tasks: the paced source (testable alone), then the CLI wiring plus docs (where the end-to-end proof lives).

---

### Task 1: Pacing in `SimulatorSource`

**Files:**
- Modify: `src/atri_sangam/runner/sources.py` — `SimulatorSource.__init__` and `.lines()`
- Test: `tests/test_sources.py` (extend)

**Interfaces:**
- Consumes: `NmeaSimulator.frames(duration_s, scenario, rate_hz) -> Iterator[SimFrame]`, where `SimFrame` has `rmc: str | None` and `gsv: list[str]`.
- Produces: `SimulatorSource(simulator, duration_s, scenario, *, rate_hz=1.0, paced=False, sleep=time.sleep, clock=time.monotonic)`. Task 2 constructs it with `paced=True`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_sources.py`:

```python
class _FakeClock:
    """Monotonic clock double: advances a fixed step on every read."""

    def __init__(self, step: float = 0.0):
        self.now = 0.0
        self._step = step

    def __call__(self) -> float:
        value = self.now
        self.now += self._step
        return value


class TestSimulatorPacing:
    """Paced replay makes wall time agree with simulated time."""

    def _source(self, **kw):
        sim = NmeaSimulator(SITE, START, seed=1)
        return SimulatorSource(sim, duration_s=5.0, scenario=Clean(), rate_hz=1.0, **kw)

    def test_unpaced_never_sleeps(self):
        slept: list[float] = []
        src = self._source(sleep=slept.append, clock=_FakeClock())
        list(src.lines())
        assert slept == [], "the default path must stay fast for tests and demos"

    def test_paced_sleeps_once_per_frame_after_the_first(self):
        slept: list[float] = []
        src = self._source(paced=True, sleep=slept.append, clock=_FakeClock())
        list(src.lines())
        # Frame 0's target is the origin itself, so its delay is 0 and the
        # `if delay > 0` guard skips it: 5 frames, 4 sleeps.
        assert len(slept) == 4

    def test_paced_targets_a_fixed_origin(self):
        # A clock frozen at 0 means each frame's target is i / rate_hz.
        slept: list[float] = []
        src = self._source(paced=True, sleep=slept.append, clock=_FakeClock())
        list(src.lines())
        assert slept == pytest.approx([1.0, 2.0, 3.0, 4.0])

    def test_paced_does_not_sleep_negative_when_the_consumer_is_slow(self):
        # A clock running far ahead of the schedule must not rewind.
        slept: list[float] = []
        src = self._source(paced=True, sleep=slept.append, clock=_FakeClock(step=10.0))
        list(src.lines())
        assert all(d >= 0 for d in slept), f"negative sleep: {slept}"

    def test_paced_sleeps_for_silent_dropout_frames(self):
        """An outage must cost wall time, or staleness never fires for real."""
        sim = NmeaSimulator(SITE, START, seed=1)
        slept: list[float] = []
        src = SimulatorSource(
            sim, duration_s=10.0,
            scenario=Dropout(begin_at_s=2.0, duration_s=4.0),
            rate_hz=1.0, paced=True, sleep=slept.append, clock=_FakeClock(),
        )
        lines = list(src.lines())
        assert len([ln for ln in lines if "RMC" in ln]) == 6   # 4 frames dropped
        # 10 frames, 9 sleeps (frame 0 needs none) — the 4 silent ones included.
        assert len(slept) == 9, "silent frames must be paced too, not skipped"
```

`SITE`, `START`, `NmeaSimulator`, `SimulatorSource`, `Clean` and `Dropout` are
already imported at the top of `tests/test_sources.py:9-11`; `pytest` is
imported at line 6. Add nothing.

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_sources.py -k SimulatorPacing -q`
Expected: FAIL — `TypeError: SimulatorSource.__init__() got an unexpected keyword argument 'sleep'`

- [ ] **Step 3: Add the parameters**

In `src/atri_sangam/runner/sources.py`, add `import time` to the imports
alongside `import socket`, then replace `SimulatorSource.__init__` and its
docstring:

```python
class SimulatorSource:
    """Wrap :class:`NmeaSimulator` as a finite live source (tests + demo).

    Args:
        simulator: A configured :class:`NmeaSimulator`.
        duration_s: Simulated span to emit.
        scenario: Attack/clean profile.
        rate_hz: Frames per simulated second.
        paced: When true, emit in real time — sleep so that wall-clock elapsed
            tracks simulated elapsed. The daemon needs this: it stamps samples
            with the wall clock, so an unpaced replay makes GPS-reported time
            race ahead of local time and every channel alarms on a clean
            scenario. Defaults to false so tests and demos stay fast.
        sleep: Injectable sleep (for tests).
        clock: Injectable monotonic clock (for tests).
    """

    def __init__(
        self,
        simulator: NmeaSimulator,
        duration_s: float,
        scenario: Scenario,
        *,
        rate_hz: float = 1.0,
        paced: bool = False,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        self._sim = simulator
        self._duration = duration_s
        self._scenario = scenario
        self._rate = rate_hz
        self._paced = paced
        self._sleep = sleep
        self._clock = clock
```

- [ ] **Step 4: Pace the loop**

Replace `SimulatorSource.lines()`:

```python
    def lines(self) -> Iterator[str]:
        started = self._clock()
        for i, frame in enumerate(
            self._sim.frames(self._duration, self._scenario, self._rate)
        ):
            if self._paced:
                # Absolute target, not a per-frame sleep: per-frame work would
                # otherwise accumulate into drift, which is the same failure
                # this fixes, only smaller.
                delay = (started + i / self._rate) - self._clock()
                if delay > 0:
                    self._sleep(delay)
            # Pacing happens BEFORE this guard on purpose: a dropout frame
            # yields nothing but must still cost wall time, or a simulated
            # outage passes instantly and staleness never fires.
            if frame.rmc is not None:  # dropout frames are silence — staleness handles them
                yield frame.rmc
                yield from frame.gsv  # satellites-in-view cycle (C/N0 channel)
```

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_sources.py -q`
Expected: all pass, including the pre-existing simulator, gpsd and serial tests.

Then the full suite: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass, and **no slower than before** — nothing enables pacing yet.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/runner/sources.py tests/test_sources.py
git commit -m "feat(sources): optional real-time pacing for the simulator source

The daemon stamps samples with the wall clock, so an unpaced replay
makes GPS-reported time race ahead of local time and every channel
alarms on a clean scenario. Pacing makes wall time agree with simulated
time instead of plumbing simulated time through a protocol that carries
only strings.

Scheduled against a fixed origin rather than sleeping per frame, so
per-frame work cannot accumulate into drift. Paced before the RMC guard,
so a silent dropout frame still costs wall time and staleness fires for
a real reason.

Defaults off: five of the six construction sites are tests, and none of
them should get slower. The CLI wiring follows."
```

---

### Task 2: Enable it in the daemon, and prove it

**Files:**
- Modify: `src/atri_sangam/runner/cli.py:343`
- Modify: `openspec/specs/runner/spec.md`
- Modify: `CHANGELOG.md`, `README.md`

**Interfaces:**
- Consumes: `SimulatorSource(..., paced=True)` from Task 1. Produces: nothing.

- [ ] **Step 1: Wire the CLI**

In `src/atri_sangam/runner/cli.py`, replace line 343:

```python
        source = SimulatorSource(sim, duration_s=args.sim_duration, scenario=_SCENARIOS[args.scenario]())
```

with:

```python
        # Paced: the daemon stamps samples with the wall clock, so an unpaced
        # replay would make GPS time race ahead of local time and alarm on a
        # clean scenario. `atri-sangam-demo` is the fast, unpaced path.
        source = SimulatorSource(
            sim,
            duration_s=args.sim_duration,
            scenario=_SCENARIOS[args.scenario](),
            paced=True,
        )
```

- [ ] **Step 2: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`

Expected: all pass. `tests/test_runner.py::TestCli` builds a monitor through
`build_monitor` with `--sim-duration 5`, so it now takes ~5 real seconds where
it took milliseconds. That is expected and acceptable; if any test *fails*
rather than merely slows, read it before changing anything.

- [ ] **Step 3: Prove the fix end to end**

This is the whole point of the change — the run that produced ~118 alarms:

```bash
cd /tmp && rm -f paced.db*
PYTHONPATH=<repo>/src timeout 90 python3 -c \
  "import sys; from atri_sangam.runner.cli import main; sys.exit(main())" \
  --source sim --scenario clean --sim-duration 60 \
  --staleness-check-s 1.0 --lat 51.5 --lon -0.001 --db paced.db > paced.log 2>&1
# exit=124 expected: run_forever() blocks until the timeout kills it.
python3 -c "
import sqlite3
c = sqlite3.connect('file:/tmp/paced.db?mode=ro', uri=True)
print('samples:', c.execute('SELECT count(*) FROM samples').fetchone()[0])
print('alarms :', c.execute('SELECT count(*) FROM alarms').fetchone()[0])
print('status :', c.execute('SELECT channel, status FROM channel_status ORDER BY channel').fetchall())
print('max |gps_time_offset|:', c.execute(
    'SELECT max(abs(value)) FROM samples WHERE channel=\"gps_time_offset\"').fetchone()[0])
"
```

Expected: **zero `step` and zero `cusum` alarms** — those are the false ones —
and `max |gps_time_offset|` well under the 0.5 s step threshold, hovering near
zero instead of growing linearly. The sample timestamp span should be ~60 s
wall for 60 s simulated, which is the pacing itself.

**Staleness alarms are expected and correct here**, so do not assert zero total
alarms: the simulator source is finite, and `timeout 90` keeps the daemon
running for ~30 s after the 60 s replay ends. Data genuinely stops, so each
channel goes `stale` about `max_sample_age_s` later. Break the count down by
detector rather than totalling it:

```bash
python3 -c "
import sqlite3
c = sqlite3.connect('file:/tmp/paced.db?mode=ro', uri=True)
print(c.execute('SELECT detector, count(*) FROM alarms GROUP BY detector').fetchall())
"
```

Expected: `[('staleness', 5)]` — no `step`, no `cusum`. Record the numbers in
the commit message.

- [ ] **Step 4: Add the spec requirement**

Append to `openspec/specs/runner/spec.md`:

```markdown
### Requirement: The simulator source replays in real time for the daemon

When the daemon runs against the simulator source, the source SHALL emit frames
in real time — wall-clock elapsed tracking simulated elapsed — because the
daemon stamps samples with the wall clock and an unpaced replay would make
GPS-reported time race ahead of local time until every channel alarms. Pacing
SHALL apply to silent frames as well, so a simulated outage costs real time and
staleness fires for the reason the scenario exercises. Pacing SHALL be optional
and default to off, so offline tests and the demo path stay fast.

#### Scenario: A clean simulated run raises no alarms

- **GIVEN** the daemon running against the simulator source on the clean scenario
- **WHEN** the run completes
- **THEN** no alarms are raised and every channel reports `ok`

#### Scenario: A simulated outage costs real time

- **GIVEN** a paced simulator source whose scenario contains a dropout
- **WHEN** its frames are emitted
- **THEN** the silent frames are paced like any other frame

#### Scenario: Pacing is off by default

- **GIVEN** a simulator source constructed without pacing
- **WHEN** its frames are emitted
- **THEN** it never sleeps
```

- [ ] **Step 5: Update the changelog and README**

In `CHANGELOG.md`, under `## [Unreleased]`, add to `### Fixed`:

```markdown
- **`atri-sangam-run --source sim` no longer alarms on a clean scenario.** The
  simulator source replayed as fast as it could while the daemon stamped
  samples with the wall clock, so GPS-reported time raced ahead of local time
  (~3× real) and the growing offset tripped step and CUSUM — roughly 118 alarms
  over a 60-second clean run, from the command the README recommends for
  smoke-testing an install. The daemon now replays in real time. A simulated
  outage also costs real time, so staleness fires for the reason the dropout
  scenario exercises rather than being skipped.
```

In `README.md`, in the "Running as a service" section where
`atri-sangam-run --source sim` is shown, add after that command block:

```markdown
The simulated source runs in **real time** when driven by the daemon, so
`--sim-duration 60` takes 60 seconds and a clean scenario raises no alarms —
which is what makes it a usable smoke test. For a fast replay, use
`atri-sangam-demo`.
```

- [ ] **Step 6: Run the full suite one last time**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass.

- [ ] **Step 7: Commit and push**

```bash
git add src/atri_sangam/runner/cli.py openspec/specs/runner/spec.md CHANGELOG.md README.md
# Fill the alarm count and max offset from Step 3's output into the body below.
git commit -m "fix(runner): pace the simulator source in the daemon

--source sim --scenario clean produced ~118 alarms because the replay
ran ~3x faster than real time while samples were stamped with the wall
clock. The README recommends that exact command to smoke-test an
install, so a new operator's first run reported a healthy site as
compromised.

Costs real time by design — --sim-duration 60 now takes 60 seconds,
which is what smoke-testing a live daemon should look like.
atri-sangam-demo remains the fast path."

git push -u origin fix/sim-source-pacing
```

**Do NOT merge.** Open a PR and hand it over.

---

## Not in this plan

- Threading `SimFrame.true_unix_time` through the `NmeaSource` protocol.
- Pacing `atri-sangam-demo` / `run_scenario`, which are meant to be fast and
  already use one consistent simulated clock throughout.
- Any change to how `Monitor` obtains time.
- The remaining critique priorities: the ruff/mypy gate, `ingest()`
  store-transactionality, and parser fuzz tests.
