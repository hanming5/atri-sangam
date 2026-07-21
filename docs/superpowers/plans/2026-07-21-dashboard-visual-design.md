# Dashboard Visual Design Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the instrument-restrained dashboard — GPS against a consensus envelope, stacked strips on one shared time axis, thresholds and staleness drawn rather than annotated.

**Architecture:** All computation moves into two new **Plotly-free** modules (`dashboard/palette.py`, `dashboard/figures.py`) holding pure functions over store records. `app.py` keeps its Dash import and turns those specs into traces. The dashboard extra stays optional, and every visual decision becomes unit-testable without a browser.

**Tech Stack:** Python 3.10+, stdlib-only core, Plotly/Dash behind the `[dashboard]` extra, pytest.

**Spec:** `docs/superpowers/specs/2026-07-21-dashboard-visual-design.md`

## Global Constraints

- **The core stays standard-library only.** `pyproject.toml` has `dependencies = []`. `palette.py` and `figures.py` must import **no** Plotly or Dash — that is what makes them testable without the extra.
- **The drama is the phenomenon, never an effect.** No motion, glow, gradients or sonification. Every visual element must be something the data is actually doing.
- **The sangam plot carries exactly three marks** — GPS trace, consensus median, envelope band. Five overlaid references hard-fail the all-pairs normal-vision floor at ΔE 12.9, which secondary encoding does not excuse. Individual references get their own single-series strips.
- **Never two scales on one strip.** Strips are grouped by unit: seconds, metres, dB-Hz, count.
- **Dark is the primary mode**, a selected mode with its own steps — not an automatic inversion. Light mode's aqua sits at 2.74:1, which **obligates** direct labels or the table view; it is not dismissable.
- **Status colours are reserved** (`good`/`warning`/`serious`/`critical`), never reused as a series hue, always with an icon and label so state is never carried by colour alone.
- **Bands come from published `channel_thresholds`**, centred on `step_target` — never on zero, never on assumed defaults.
- **Do NOT merge to `main`.** Push the branch and open a PR.

## Verified before planning

`make_subplots(rows=N, cols=1, shared_xaxes=True)`, `hovermode="x unified"`, `template="plotly_dark"` and `fill="tonexty"` all work in the installed Plotly 6.9 / Dash 4.4. The shared crosshair and the envelope band need no custom JavaScript.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/atri_sangam/dashboard/palette.py` | **Create.** Validated hex values for both modes, status colours, series slots. No logic beyond lookup. |
| `src/atri_sangam/dashboard/figures.py` | **Create.** Pure computation: consensus envelope, staleness gaps, alarm marks, last-agreement. No Plotly. |
| `src/atri_sangam/dashboard/app.py` | **Modify.** Render specs into a `make_subplots` figure; hero tile; table view. |
| `tests/test_palette.py`, `tests/test_figures.py` | **Create.** Cover both new modules without the `[dashboard]` extra. |
| `openspec/specs/anomaly-detection/spec.md`, `README.md`, `CHANGELOG.md` | **Modify.** |

## Deferred from the spec — named, not silently dropped

Three items in the spec's §§6–7 are **not** in this iteration. Recording them
here so the plan does not imply the spec shipped whole:

| Spec item | Status | Why |
|---|---|---|
| Window control "in one row above the charts" (§6) | **Deferred.** `--window-s` remains a CLI flag | A UI control adds a second callback input and re-render path; the flag covers the operator case today |
| Table view of the current window (§7) | **Deferred** | It is the named relief for light mode's sub-3:1 aqua. This iteration carries that relief with direct subplot titles and glyph-plus-label status instead — legitimate under the relief rule, but the table is the fuller answer |
| Texture fill for CVD / print / `forced-colors` (§7) | **Deferred** | No Plotly-native equivalent of the hand-drawn fill; needs its own investigation |

The accessibility floor this iteration *does* meet: every status carries a glyph
and a label so colour is never the only channel, alarm markers are shaped by
detector, each strip is directly titled rather than relying on a legend, and both
modes use validated values against their own surfaces.

**Natural split point:** Tasks 1–3 are the Plotly-free computation layer and could ship alone; Tasks 4–5 are the rendering that consumes them. Kept as one plan because the computation has no user-visible value until it is drawn.

---

### Task 1: The palette module

**Files:**
- Create: `src/atri_sangam/dashboard/palette.py`
- Test: `tests/test_palette.py`

**Interfaces:**
- Produces: `Palette` (frozen dataclass) and `palette_for(mode: str) -> Palette`, where `mode` is `"dark"` or `"light"`. Fields: `surface`, `ink`, `muted`, `grid`, `series` (a 3-tuple), `band_fill`, `status` (a mapping), `stale_fill`. Tasks 4 and 5 consume it.

- [ ] **Step 1: Write the failing test**

Create `tests/test_palette.py`:

```python
"""The dashboard palette — validated values, not chosen ones."""

from __future__ import annotations

import pytest

from atri_sangam.dashboard.palette import Palette, palette_for


def test_both_modes_resolve():
    assert isinstance(palette_for("dark"), Palette)
    assert isinstance(palette_for("light"), Palette)


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError, match="unknown palette mode"):
        palette_for("sepia")


def test_exactly_three_series_slots():
    """Five overlaid references fail the all-pairs normal-vision floor, so the
    sangam plot is capped at three marks. The palette must not offer a fourth."""
    for mode in ("dark", "light"):
        assert len(palette_for(mode).series) == 3


def test_status_colours_are_mode_invariant_and_reserved():
    dark, light = palette_for("dark"), palette_for("light")
    assert dark.status == light.status
    assert set(dark.status) == {"good", "warning", "serious", "critical"}
    # A status colour must never double as a series hue.
    for mode in (dark, light):
        assert not set(mode.status.values()) & set(mode.series)


def test_dark_and_light_differ_where_they_must():
    dark, light = palette_for("dark"), palette_for("light")
    assert dark.surface != light.surface
    assert dark.ink != light.ink
    # Dark is a selected mode with its own steps, not an inversion.
    assert dark.series != light.series
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_palette.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.dashboard.palette'`

- [ ] **Step 3: Write the module**

Create `src/atri_sangam/dashboard/palette.py`:

```python
"""Validated colour values for the dashboard.

Every value here was produced by running the data-viz validator, not chosen by
eye. The series slots are capped at three because five overlaid time references
hard-fail the all-pairs normal-vision floor (ΔE 12.9, below the 15 minimum) —
indistinguishable even with full colour vision, which secondary encoding does
not excuse. That cap is why individual references get their own strips.

Deliberately free of Plotly imports so it is testable without the
``[dashboard]`` extra.

Spec: ``docs/superpowers/specs/2026-07-21-dashboard-visual-design.md`` §4.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True, slots=True)
class Palette:
    """One mode's resolved colours.

    Attributes:
        surface: Chart surface.
        page: Page plane behind the chart.
        ink: Primary text.
        muted: Axis labels and secondary text.
        grid: Hairline gridlines.
        series: Exactly three categorical slots — GPS, consensus median, and
            one spare. Validated all-pairs in both modes.
        band_fill: Translucent fill for the consensus envelope.
        stale_fill: Translucent fill for a staleness gap.
        status: good / warning / serious / critical. Mode-invariant and
            reserved: never reused as a series hue.
    """

    surface: str
    page: str
    ink: str
    muted: str
    grid: str
    series: tuple[str, str, str]
    band_fill: str
    stale_fill: str
    status: Mapping[str, str]


_STATUS = {
    "good": "#0ca30c",
    "warning": "#fab219",
    "serious": "#ec835a",
    "critical": "#d03b3b",
}

# Slots 1-3 of the reference categorical theme. Validated 2026-07-21:
# dark  --pairs all: CVD ΔE 9.4, normal-vision 20.9, all ≥3:1 on #1a1a19
# light --pairs all: CVD ΔE 9.2, normal-vision 24.0 (aqua 2.74:1 → relief rule)
_DARK = Palette(
    surface="#1a1a19",
    page="#0d0d0d",
    ink="#ffffff",
    muted="#898781",
    grid="#2c2c2a",
    series=("#3987e5", "#d95926", "#199e70"),
    band_fill="rgba(57,135,229,0.18)",
    stale_fill="rgba(250,178,25,0.14)",
    status=_STATUS,
)

_LIGHT = Palette(
    surface="#fcfcfb",
    page="#f9f9f7",
    ink="#0b0b0b",
    muted="#898781",
    grid="#e1e0d9",
    series=("#2a78d6", "#eb6834", "#1baf7a"),
    band_fill="rgba(42,120,214,0.16)",
    stale_fill="rgba(250,178,25,0.18)",
    status=_STATUS,
)

_MODES = {"dark": _DARK, "light": _LIGHT}


def palette_for(mode: str) -> Palette:
    """Resolve a mode name to its validated palette.

    Raises:
        ValueError: If ``mode`` is neither ``"dark"`` nor ``"light"``.
    """
    try:
        return _MODES[mode]
    except KeyError:
        raise ValueError(
            f"unknown palette mode {mode!r}; choose 'dark' or 'light'"
        ) from None
```

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_palette.py -q`
Expected: 5 PASS.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/dashboard/palette.py tests/test_palette.py
git commit -m "feat(dashboard): add the validated colour palette

Values produced by running the data-viz validator, not chosen by eye,
with the run's results recorded in the module docstring.

Capped at three series slots on purpose: five overlaid time references
hard-fail the all-pairs normal-vision floor at delta-E 12.9, below the
15 minimum, which means indistinguishable even with full colour vision.
Secondary encoding does not excuse that, so the cap is structural and
the individual references get their own strips instead.

No Plotly import, so it is testable without the [dashboard] extra."
```

---

### Task 2: The consensus envelope

**Files:**
- Create: `src/atri_sangam/dashboard/figures.py`
- Test: `tests/test_figures.py`

**Interfaces:**
- Consumes: `Sample` from `atri_sangam.models`.
- Produces: `EnvelopeSeries` (frozen dataclass with `timestamps`, `low`, `high`, `median` — all `list[float]`) and `consensus_envelope(series_by_channel: Mapping[str, list[Sample]]) -> EnvelopeSeries`. Task 4 draws it; Task 5's hero tile consumes it via `last_agreement`.

**The alignment problem, and the chosen answer.** The independent references sample at wildly different cadences — NTP every 64 s, Roughtime every 300 s, holdover per GPS fix. To get an envelope you need all of them valued at the same instants. This uses **step interpolation (forward fill)**: at time `t`, each channel contributes its most recent sample at or before `t`. That is the honest reading of a time reference — its last measurement holds until it is measured again — and it introduces no invented intermediate values, which a linear interpolation would.

A channel contributes nothing before its first sample, so the envelope narrows as references come online rather than pretending they were always there.

- [ ] **Step 1: Write the failing test**

Create `tests/test_figures.py`:

```python
"""Pure figure computation — no Plotly, no browser."""

from __future__ import annotations

import pytest

from atri_sangam.dashboard.figures import EnvelopeSeries, consensus_envelope
from atri_sangam.models import Sample


def _s(channel, ts, value):
    return Sample(channel, ts, value)


def test_empty_input_gives_an_empty_envelope():
    env = consensus_envelope({})
    assert env == EnvelopeSeries([], [], [], [])


def test_agreeing_references_give_a_hairline_band():
    env = consensus_envelope({
        "ntp_time_offset": [_s("ntp_time_offset", 10.0, 0.01)],
        "wwvb_time_offset": [_s("wwvb_time_offset", 10.0, 0.01)],
    })
    assert env.timestamps == [10.0]
    assert env.high[0] - env.low[0] == pytest.approx(0.0)


def test_one_diverging_reference_fans_the_band_open():
    env = consensus_envelope({
        "ntp_time_offset": [_s("ntp_time_offset", 10.0, 0.01),
                            _s("ntp_time_offset", 20.0, 0.01)],
        "wwvb_time_offset": [_s("wwvb_time_offset", 10.0, 0.01),
                             _s("wwvb_time_offset", 20.0, 5.00)],
    })
    assert env.high[0] - env.low[0] == pytest.approx(0.0)      # agreed at t=10
    assert env.high[1] - env.low[1] == pytest.approx(4.99)     # fanned at t=20


def test_a_sparse_reference_holds_its_last_value():
    """Step interpolation: a reference measured rarely still contributes."""
    env = consensus_envelope({
        "ntp_time_offset": [_s("ntp_time_offset", 10.0, 0.0),
                            _s("ntp_time_offset", 11.0, 0.0),
                            _s("ntp_time_offset", 12.0, 0.0)],
        "roughtime_time_offset": [_s("roughtime_time_offset", 10.0, 1.0)],
    })
    # Roughtime has one sample but must bound the band at every later instant.
    assert env.timestamps == [10.0, 11.0, 12.0]
    assert env.high == pytest.approx([1.0, 1.0, 1.0])


def test_a_reference_contributes_nothing_before_its_first_sample():
    env = consensus_envelope({
        "ntp_time_offset": [_s("ntp_time_offset", 10.0, 0.0),
                            _s("ntp_time_offset", 20.0, 0.0)],
        "wwvb_time_offset": [_s("wwvb_time_offset", 20.0, 9.0)],
    })
    assert env.high[0] == pytest.approx(0.0)   # t=10: WWVB not yet online
    assert env.high[1] == pytest.approx(9.0)   # t=20: it is


def test_median_is_the_middle_reference():
    env = consensus_envelope({
        "a": [_s("a", 1.0, 0.0)],
        "b": [_s("b", 1.0, 1.0)],
        "c": [_s("c", 1.0, 10.0)],
    })
    assert env.median == pytest.approx([1.0])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_figures.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.dashboard.figures'`

- [ ] **Step 3: Write the module**

Create `src/atri_sangam/dashboard/figures.py`:

```python
"""Pure computation behind the dashboard's figures.

Every function here maps store records to plain numbers. Nothing imports Plotly
or Dash, so the visual decisions are unit-testable without the ``[dashboard]``
extra and without a browser — the same discipline the collectors follow.

Spec: ``docs/superpowers/specs/2026-07-21-dashboard-visual-design.md``.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Mapping, Sequence

from ..models import Sample


@dataclass(frozen=True, slots=True)
class EnvelopeSeries:
    """The consensus of the independent time references, over time.

    Attributes:
        timestamps: Union of every contributing sample time, ascending.
        low: Minimum across references at each timestamp.
        high: Maximum across references at each timestamp.
        median: Median across references at each timestamp.
    """

    timestamps: list[float]
    low: list[float]
    high: list[float]
    median: list[float]


def consensus_envelope(
    series_by_channel: Mapping[str, Sequence[Sample]],
) -> EnvelopeSeries:
    """Bound the independent time references at every instant they were read.

    Uses step interpolation: at time ``t`` a channel contributes its most recent
    sample at or before ``t``. That is the honest reading of a time reference —
    its last measurement holds until the next one — and it invents no
    intermediate values, which linear interpolation would. A channel contributes
    nothing before its first sample, so the band narrows as references come
    online rather than pretending they were always present.

    Args:
        series_by_channel: Samples per independent reference channel, each
            ascending in time.

    Returns:
        An :class:`EnvelopeSeries`; empty when there is nothing to bound.
    """
    ordered = {ch: list(s) for ch, s in series_by_channel.items() if s}
    if not ordered:
        return EnvelopeSeries([], [], [], [])

    timestamps = sorted({sample.timestamp for s in ordered.values() for sample in s})
    cursors = {ch: 0 for ch in ordered}
    held: dict[str, float] = {}

    low: list[float] = []
    high: list[float] = []
    median: list[float] = []
    for t in timestamps:
        for ch, samples in ordered.items():
            i = cursors[ch]
            while i < len(samples) and samples[i].timestamp <= t:
                held[ch] = samples[i].value
                i += 1
            cursors[ch] = i
        live = list(held.values())
        low.append(min(live))
        high.append(max(live))
        median.append(statistics.median(live))
    return EnvelopeSeries(timestamps, low, high, median)
```

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_figures.py -q`
Expected: 6 PASS.

Then the full suite: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/dashboard/figures.py tests/test_figures.py
git commit -m "feat(dashboard): compute the consensus envelope

The band spanning min-max of the independent time references, with their
median. A healthy site draws a hairline; a spoof fans it open. The drama
is the geometry, and it needs no new stored data — it is derived from
channels already persisted.

References sample at wildly different cadences (NTP 64s, Roughtime 300s,
holdover per fix), so the values are aligned by step interpolation: at
time t a channel contributes its most recent sample at or before t. That
is what a time reference actually means between readings, and it invents
no intermediate values the way linear interpolation would.

A channel contributes nothing before its first sample, so the band
narrows as references come online rather than pretending they were
always there. Pure and Plotly-free, so it is tested without the extra."
```

---

### Task 3: Staleness gaps, alarm marks, and last agreement

**Files:**
- Modify: `src/atri_sangam/dashboard/figures.py`
- Test: `tests/test_figures.py` (extend)

**Interfaces:**
- Consumes: `EnvelopeSeries` from Task 2; `Alarm`, `Sample`, `ChannelStatusRecord` from `atri_sangam.models`.
- Produces:
  - `Gap` (frozen dataclass: `start: float`, `end: float`)
  - `staleness_gap(status: ChannelStatusRecord, now: float) -> Gap | None`
  - `alarm_marks(alarms: Sequence[Alarm]) -> dict[str, list[tuple[float, float]]]` keyed by detector name
  - `last_agreement(gps: Sequence[Sample], envelope: EnvelopeSeries) -> float | None`

  Task 4 draws the first two; Task 5's hero tile uses the third.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_figures.py`:

```python
from atri_sangam.dashboard.figures import (
    Gap, alarm_marks, last_agreement, staleness_gap,
)
from atri_sangam.models import Alarm, ChannelStatus, ChannelStatusRecord


def _status(status, last_ts):
    return ChannelStatusRecord(
        channel="gps_time_offset", status=status, last_value=0.0,
        last_timestamp=last_ts, sample_count=1, alarm_count=0,
        updated_timestamp=last_ts,
    )


class TestStalenessGap:
    def test_a_stale_channel_gaps_from_its_last_sample_to_now(self):
        gap = staleness_gap(_status(ChannelStatus.STALE, 100.0), now=160.0)
        assert gap == Gap(start=100.0, end=160.0)

    def test_a_healthy_channel_has_no_gap(self):
        assert staleness_gap(_status(ChannelStatus.OK, 100.0), now=160.0) is None
        assert staleness_gap(_status(ChannelStatus.ALARM, 100.0), now=160.0) is None

    def test_a_stale_channel_with_no_samples_has_no_gap(self):
        rec = ChannelStatusRecord(
            channel="c", status=ChannelStatus.STALE, last_value=None,
            last_timestamp=None, sample_count=0, alarm_count=0,
            updated_timestamp=1.0,
        )
        assert staleness_gap(rec, now=10.0) is None


class TestAlarmMarks:
    def test_marks_are_grouped_by_detector(self):
        alarms = [
            Alarm("c", 1.0, "step", 5.0, 0.5, "jump"),
            Alarm("c", 2.0, "cusum", 6.0, 0.5, "walk"),
            Alarm("c", 3.0, "step", 7.0, 0.5, "jump"),
        ]
        marks = alarm_marks(alarms)
        assert set(marks) == {"step", "cusum"}
        assert marks["step"] == [(1.0, 5.0), (3.0, 7.0)]
        assert marks["cusum"] == [(2.0, 6.0)]

    def test_no_alarms_gives_no_marks(self):
        assert alarm_marks([]) == {}


class TestLastAgreement:
    def _env(self):
        return EnvelopeSeries(
            timestamps=[1.0, 2.0, 3.0],
            low=[-0.1, -0.1, -0.1],
            high=[0.1, 0.1, 0.1],
            median=[0.0, 0.0, 0.0],
        )

    def test_the_latest_instant_gps_sat_inside_the_band(self):
        gps = [_s("gps_time_offset", 1.0, 0.0),    # inside
               _s("gps_time_offset", 2.0, 0.05),   # inside
               _s("gps_time_offset", 3.0, 9.0)]    # outside — departed
        assert last_agreement(gps, self._env()) == pytest.approx(2.0)

    def test_none_when_gps_never_agreed(self):
        gps = [_s("gps_time_offset", 1.0, 9.0)]
        assert last_agreement(gps, self._env()) is None

    def test_none_without_an_envelope(self):
        assert last_agreement([_s("gps_time_offset", 1.0, 0.0)],
                              EnvelopeSeries([], [], [], [])) is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_figures.py -q`
Expected: FAIL — `ImportError: cannot import name 'Gap'`

- [ ] **Step 3: Write the functions**

Append to `src/atri_sangam/dashboard/figures.py`:

```python
@dataclass(frozen=True, slots=True)
class Gap:
    """A span of time with no data — silence rendered as presence."""

    start: float
    end: float


def staleness_gap(status, now: float) -> "Gap | None":
    """The silent span for a channel that has gone stale.

    Absence is the one thing a line chart cannot show by drawing a line, so a
    stale channel gets its trailing gap shaded instead — the helicorder move.

    Args:
        status: A :class:`~atri_sangam.models.ChannelStatusRecord`.
        now: Right-hand edge of the plotted window.

    Returns:
        The gap, or ``None`` when the channel is not stale or never reported.
    """
    if status.status.value != "stale" or status.last_timestamp is None:
        return None
    return Gap(start=status.last_timestamp, end=now)


def alarm_marks(alarms: Sequence["Alarm"]) -> dict[str, list[tuple[float, float]]]:
    """Group alarm points by the detector that raised them.

    All three detector layers are legible from data already persisted: each
    alarm carries its detector, so step, CUSUM and staleness get distinct
    marker shapes without persisting the CUSUM accumulator.

    Returns:
        Detector name → list of ``(timestamp, value)``, in input order.
    """
    marks: dict[str, list[tuple[float, float]]] = {}
    for alarm in alarms:
        marks.setdefault(alarm.detector, []).append((alarm.timestamp, alarm.value))
    return marks


def last_agreement(
    gps: Sequence[Sample], envelope: EnvelopeSeries
) -> "float | None":
    """The most recent instant GPS sat inside the consensus band.

    This is the hero number: how long since the assembly and the satellite
    constellation last told the same story.

    Returns:
        That timestamp, or ``None`` if GPS never agreed (or there is no band).
    """
    if not envelope.timestamps or not gps:
        return None
    latest: float | None = None
    cursor = 0
    for sample in gps:
        while (
            cursor + 1 < len(envelope.timestamps)
            and envelope.timestamps[cursor + 1] <= sample.timestamp
        ):
            cursor += 1
        if envelope.timestamps[cursor] > sample.timestamp:
            continue  # the band had not started yet
        if envelope.low[cursor] <= sample.value <= envelope.high[cursor]:
            latest = sample.timestamp
    return latest
```

Add `Alarm` to the module's model import: `from ..models import Alarm, Sample`.

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_figures.py -q`
Expected: all PASS (6 from Task 2 plus 8 here).

Then the full suite: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/dashboard/figures.py tests/test_figures.py
git commit -m "feat(dashboard): staleness gaps, alarm marks, last agreement

Three more pure computations, all from data already persisted.

staleness_gap turns a stale channel's silence into a shaded span —
absence is the one thing a line chart cannot show by drawing a line.

alarm_marks groups by detector, so step, CUSUM and staleness get
distinct marker shapes without persisting the CUSUM accumulator.

last_agreement finds the most recent instant GPS sat inside the
consensus band: how long since the assembly and the constellation last
told the same story."
```

---

### Task 4: Hero verdict, status pills, worst-status

**Files:**
- Modify: `src/atri_sangam/dashboard/app.py`
- Modify: `src/atri_sangam/dashboard/figures.py` — add `worst_status`
- Test: `tests/test_figures.py` (extend)

**Interfaces:**
- Consumes: `last_agreement` (Task 3), `Palette` (Task 1).
- Produces: `worst_status(statuses) -> str`; and in `app.py`, `_hero(...)` and `_status_pills(...)` returning Dash components.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_figures.py`:

```python
class TestWorstStatus:
    def _rec(self, channel, status):
        return ChannelStatusRecord(
            channel=channel, status=status, last_value=0.0, last_timestamp=1.0,
            sample_count=1, alarm_count=0, updated_timestamp=1.0,
        )

    def test_stale_outranks_alarm_outranks_ok(self):
        from atri_sangam.dashboard.figures import worst_status

        assert worst_status([self._rec("a", ChannelStatus.OK)]) == "ok"
        assert worst_status([self._rec("a", ChannelStatus.OK),
                             self._rec("b", ChannelStatus.ALARM)]) == "alarm"
        assert worst_status([self._rec("a", ChannelStatus.ALARM),
                             self._rec("b", ChannelStatus.STALE)]) == "stale"

    def test_no_channels_reads_as_unknown(self):
        from atri_sangam.dashboard.figures import worst_status

        assert worst_status([]) == "unknown"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_figures.py -k WorstStatus -q`
Expected: FAIL — `ImportError: cannot import name 'worst_status'`

- [ ] **Step 3: Add `worst_status`**

Append to `src/atri_sangam/dashboard/figures.py`:

```python
# Severity order for the headline verdict. Silence outranks a firing alarm for
# the same reason it does in the engine: a channel that has stopped reporting
# is the more actionable condition.
_SEVERITY = {"ok": 0, "alarm": 1, "stale": 2}


def worst_status(statuses: Sequence["ChannelStatusRecord"]) -> str:
    """The most severe channel status, for the headline verdict.

    Returns:
        ``"stale"``, ``"alarm"``, ``"ok"``, or ``"unknown"`` when no channel
        has reported yet.
    """
    if not statuses:
        return "unknown"
    return max((s.status.value for s in statuses), key=lambda v: _SEVERITY.get(v, 0))
```

Add `ChannelStatusRecord` to the module's model import.

- [ ] **Step 4: Write the hero and pills helpers**

Add to `src/atri_sangam/dashboard/app.py`, above `create_app`:

```python
_STATUS_GLYPH = {"ok": "●", "alarm": "▲", "stale": "◼", "unknown": "—"}
_STATUS_ROLE = {"ok": "good", "alarm": "critical", "stale": "warning",
                "unknown": "serious"}


def _status_pills(statuses, pal, html):
    """One pill per channel: glyph + label + colour, never colour alone."""
    pills = []
    for record in statuses:
        value = record.status.value
        pills.append(
            html.Div(
                f"{_STATUS_GLYPH[value]}  {record.channel}: {value.upper()}",
                style={
                    "background": pal.status[_STATUS_ROLE[value]],
                    "color": "#0b0b0b" if value in ("alarm", "stale") else "#ffffff",
                    "padding": "0.4rem 0.8rem",
                    "borderRadius": "0.5rem",
                    "fontWeight": "600",
                },
            )
        )
    return pills


def _hero(statuses, gps, envelope, now, pal, html):
    """The headline: worst status, and how long since GPS agreed with the assembly."""
    worst = worst_status(statuses)
    agreed_at = last_agreement(gps, envelope)
    if agreed_at is None:
        agreement = "no agreement in this window"
    else:
        elapsed = max(0.0, now - agreed_at)
        agreement = (
            "agreeing now" if elapsed < 1.0
            else f"last agreed {elapsed:,.0f}s ago"
        )
    return html.Div(
        style={"display": "flex", "alignItems": "baseline", "gap": "1.5rem",
               "margin": "0.5rem 0 1rem"},
        children=[
            html.Span(
                f"{_STATUS_GLYPH[worst]} {worst.upper()}",
                style={"fontSize": "2.5rem", "fontWeight": "700",
                       "color": pal.status[_STATUS_ROLE[worst]]},
            ),
            html.Span(agreement, style={"fontSize": "1.1rem", "color": pal.muted}),
        ],
    )
```

Import `worst_status` alongside the other `figures` imports.

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass. The helpers are not yet called by the callback — Task 5
wires them in — but `worst_status` is covered and the module imports cleanly.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/dashboard/app.py src/atri_sangam/dashboard/figures.py tests/test_figures.py
git commit -m "feat(dashboard): hero verdict, status pills, and the agreement clock

The headline is a stat tile, not a plot: worst channel status plus how
long since GPS last sat inside the consensus band. A single headline
number should not be a chart, and 'when did the assembly and the
constellation last agree' is the number an operator wants first.

Status is never carried by colour alone — every pill and the hero carry
a glyph and a label, and the status palette stays reserved.

worst_status ranks stale above alarm above ok, matching the engine's own
precedence: a channel that stopped reporting is more actionable than one
that is firing."
```

---

### Task 5: Render the sangam plot and the strips

**Files:**
- Modify: `src/atri_sangam/dashboard/app.py` — replace the per-channel `dcc.Graph` loop in `_refresh`
- Test: covered by Tasks 1–3 plus the manual render in Step 4 (the Dash callback stays `# pragma: no cover`)

**Interfaces:**
- Consumes: `palette_for` (Task 1); `consensus_envelope`, `staleness_gap`, `alarm_marks` (Tasks 2–3).
- Produces: a single `make_subplots` figure replacing the list of per-channel figures.

**Channel grouping.** The independent time references for the envelope are the seconds-unit channels other than GPS: `ntp_time_offset`, `roughtime_time_offset`, `wwvb_time_offset`, `holdover_residual`. Strips below cover every published channel, one per row, ordered: each time reference, then `gps_position_error` (m), then any `*_cn0_spread` (dB-Hz), then `roughtime_verify_failures` (count). One unit per strip, never two.

- [ ] **Step 1: Add the imports and the row plan**

At the top of `src/atri_sangam/dashboard/app.py`, alongside the existing imports:

```python
from ..models import CH_GPS_TIME
from .figures import alarm_marks, consensus_envelope, last_agreement, staleness_gap
from .palette import palette_for
```

and add the module constant:

```python
# Seconds-unit references independent of the satellite constellation. These
# form the consensus band; GPS is drawn against it, never inside it.
INDEPENDENT_TIME_CHANNELS = (
    "ntp_time_offset",
    "roughtime_time_offset",
    "wwvb_time_offset",
    "holdover_residual",
)
```

- [ ] **Step 2: Build the figure**

Replace the body of `_refresh` in `create_app` that loops building `dcc.Graph`
per channel with a single figure. The full replacement callback:

```python
    @app.callback(
        Output("hero", "children"),
        Output("health-matrix", "children"),
        Output("chart", "figure"),
        Output("event-log", "children"),
        Input("tick", "n_intervals"),
    )
    def _refresh(_n):  # pragma: no cover - exercised in browser, not unit tests
        pal = palette_for(mode)
        try:
            statuses = store.channel_statuses()
            bands = {t.channel: t for t in store.channel_thresholds()}
            now = time.time()
            since = now - window_s
            alarms = store.alarms(since=since)
            series = {
                s.channel: store.samples(s.channel, since=since) for s in statuses
            }
        except AtriSangamError as exc:
            err = html.Div(f"store error: {exc}", style={"color": pal.status["critical"]})
            return err, [], go.Figure(), []

        envelope = consensus_envelope(
            {ch: series.get(ch, []) for ch in INDEPENDENT_TIME_CHANNELS}
        )
        gps = series.get(CH_GPS_TIME, [])

        strip_channels = [s.channel for s in statuses if s.channel != CH_GPS_TIME]
        fig = make_subplots(
            rows=1 + len(strip_channels), cols=1, shared_xaxes=True,
            vertical_spacing=0.03,
            subplot_titles=["GPS vs the assembly", *strip_channels],
        )

        # Row 1 — the sangam plot: exactly three marks.
        if envelope.timestamps:
            fig.add_scatter(
                x=envelope.timestamps, y=envelope.high, mode="lines",
                line={"width": 0}, hoverinfo="skip", showlegend=False, row=1, col=1,
            )
            fig.add_scatter(
                x=envelope.timestamps, y=envelope.low, mode="lines",
                line={"width": 0}, fill="tonexty", fillcolor=pal.band_fill,
                name="consensus range", row=1, col=1,
            )
            fig.add_scatter(
                x=envelope.timestamps, y=envelope.median, mode="lines",
                line={"color": pal.series[2], "width": 2},
                name="consensus median", row=1, col=1,
            )
        fig.add_scatter(
            x=[s.timestamp for s in gps], y=[s.value for s in gps], mode="lines",
            line={"color": pal.series[0], "width": 2}, name="GPS", row=1, col=1,
        )

        # Rows 2+ — one channel per strip, one unit per strip.
        status_by_channel = {s.channel: s for s in statuses}
        for offset, channel in enumerate(strip_channels):
            row = 2 + offset
            samples = series.get(channel, [])
            fig.add_scatter(
                x=[s.timestamp for s in samples], y=[s.value for s in samples],
                mode="lines", line={"color": pal.series[0], "width": 2},
                name=channel, showlegend=False, row=row, col=1,
            )
            band = bands.get(channel)
            if band is not None:
                # Centred on the target, which is not always zero.
                for bound in (band.step_target + band.step_threshold,
                              band.step_target - band.step_threshold):
                    fig.add_hline(
                        y=bound, line_dash="dot", line_width=1,
                        line_color=pal.status["critical"], row=row, col=1,
                    )
            gap = staleness_gap(status_by_channel[channel], now)
            if gap is not None:
                fig.add_vrect(
                    x0=gap.start, x1=gap.end, fillcolor=pal.stale_fill,
                    line_width=0, row=row, col=1,
                )
            marks = alarm_marks([a for a in alarms if a.channel == channel])
            for detector, points in marks.items():
                fig.add_scatter(
                    x=[p[0] for p in points], y=[p[1] for p in points],
                    mode="markers",
                    marker={
                        "color": pal.status["critical"],
                        "size": 9,
                        "symbol": _MARKER_BY_DETECTOR.get(detector, "circle"),
                    },
                    name=detector, showlegend=False, row=row, col=1,
                )

        fig.update_layout(
            template="plotly_dark" if mode == "dark" else "plotly_white",
            paper_bgcolor=pal.page, plot_bgcolor=pal.surface,
            font={"color": pal.ink, "family": "system-ui, sans-serif"},
            hovermode="x unified",
            height=220 * (1 + len(strip_channels)),
            margin={"l": 60, "r": 20, "t": 40, "b": 40},
            legend={"orientation": "h", "y": 1.02},
        )
        fig.update_xaxes(gridcolor=pal.grid, zeroline=False)
        fig.update_yaxes(gridcolor=pal.grid, zeroline=False)

        pills = _status_pills(statuses, pal, html)
        hero = _hero(statuses, gps, envelope, now, pal, html)
        log = [
            html.Div(
                f"[{a.detector:>9s}] {a.channel}  value={a.value:.4g}"
                f"  threshold={a.threshold:g}  — {a.message}"
            )
            for a in reversed(alarms[-25:])
        ]
        return hero, pills, fig, log or [html.Div("no alarms")]
```

Add the marker mapping as a module constant, so all three detector layers are
distinguishable by shape and not by colour alone:

```python
_MARKER_BY_DETECTOR = {"step": "x", "cusum": "triangle-up", "staleness": "square"}
```

- [ ] **Step 3: Update the layout and signature**

`create_app` gains a `mode` parameter and a hero slot, and the chart becomes one
graph rather than a list:

```python
def create_app(store: Store, title: str, refresh_ms: int = 2000,
               window_s: float = 900.0, mode: str = "dark"):
```

Add `from plotly.subplots import make_subplots` to the lazy import block inside
`create_app`, and replace `app.layout` with:

```python
    pal = palette_for(mode)
    app.layout = html.Div(
        style={"fontFamily": "system-ui, sans-serif", "margin": "1.5rem",
               "background": pal.page, "color": pal.ink, "minHeight": "100vh"},
        children=[
            html.H2(f"PNT integrity — {title}"),
            html.Div(id="hero"),
            html.Div(id="health-matrix", style={"display": "flex", "gap": "0.75rem",
                                                "flexWrap": "wrap", "margin": "1rem 0"}),
            dcc.Graph(id="chart"),
            html.H3("Event log"),
            html.Div(id="event-log", style={"fontFamily": "monospace"}),
            dcc.Interval(id="tick", interval=refresh_ms),
        ],
    )
```

`_status_pills` and `_hero` already exist from Task 4, so this task runs as
soon as it is written.

- [ ] **Step 4: Run the suite, then render it**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass.

Then look at it — the validator checks colour, not layout:

```bash
PYTHONPATH=src .venv/bin/python -m atri_sangam.dashboard.app --scenario time_walk --port 8055
```

Open `http://localhost:8055`. Expected: a dark surface; the hero reading
`▲ ALARM` with a last-agreed time; pills carrying glyph + label; row 1 showing
the GPS trace departing a shaded consensus band; strips below sharing one
crosshair; dotted threshold bands centred on each channel's target; `x` markers
where step alarms fired. Check for label collisions and overflow, then stop the
server. Repeat with `--scenario dropout` and confirm the staleness shading
appears.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/dashboard/app.py
git commit -m "feat(dashboard): draw the sangam plot and stacked strips

One make_subplots figure on a shared x-axis with hovermode='x unified',
so every strip shares one crosshair — the SWPC layout.

Row 1 is the sangam plot: GPS against the consensus envelope and its
median. Exactly three marks, because five overlaid references fail the
all-pairs colour floor. Rows below are one channel per strip, one unit
per strip, never two scales on one axis.

Threshold bands come from published channel_thresholds and are centred
on each channel's target. A stale channel's silence is shaded rather
than left blank. Alarm markers are shaped by detector, so all three
layers are legible without colour alone.

The hero tile and status pills land in the next commit; this does not
run until then."
```

---

### Task 6: Spec, README, changelog

**Files:**
- Modify: `openspec/specs/anomaly-detection/spec.md`, `README.md`, `CHANGELOG.md`

- [ ] **Step 1: Add the requirement**

Append to `openspec/specs/anomaly-detection/spec.md`:

```markdown
### Requirement: The dashboard shows agreement, not just values

The dashboard SHALL present GPS against a consensus band derived from the
independent time references, so that disagreement is visible as geometry rather
than inferred by comparing separate plots. The band SHALL be computed by step
interpolation, each reference contributing its most recent value at or before
each instant, and contributing nothing before its first sample. Channels SHALL
be grouped so that no single plot carries two units. A channel reporting `stale`
SHALL have its silent span shaded, since absence cannot be shown by drawing a
line. Alarm markers SHALL be distinguishable by shape, so the three detector
layers do not rely on colour. Status SHALL never be carried by colour alone.

#### Scenario: Agreeing references draw a hairline band

- **GIVEN** two independent time references reporting the same offset
- **WHEN** the consensus envelope is computed
- **THEN** the band has zero width at that instant

#### Scenario: A diverging reference fans the band open

- **GIVEN** two references that agree and then diverge
- **WHEN** the consensus envelope is computed
- **THEN** the band widens by the amount of the disagreement

#### Scenario: A sparse reference still bounds the band

- **GIVEN** a reference sampled once and another sampled repeatedly afterwards
- **WHEN** the consensus envelope is computed
- **THEN** the sparse reference bounds the band at every later instant

#### Scenario: A stale channel's silence is shaded

- **GIVEN** a channel reporting `stale` with a known last sample
- **WHEN** its strip is drawn
- **THEN** the span from that sample to the window edge is shaded
```

- [ ] **Step 2: Update the README**

In `README.md`, replace the dashboard paragraph added with the status-publishing
work with:

```markdown
The dashboard shows the daemon's **own** verdict and settings, not its own
re-derivation. The headline is a single number — how long since GPS last agreed
with the assembly of independent references — above a plot of GPS against the
**consensus band** those references span. A healthy site draws a hairline; a
spoof fans it open, or pushes GPS outside it. Below, one strip per channel on a
shared time axis and a shared crosshair, each with the threshold band the daemon
actually enforced, centred on that channel's target. A channel that has gone
silent has its gap shaded, and alarm markers are shaped by the detector that
fired. `--window-s` bounds how much history is read and plotted, 900 s by
default.
```

- [ ] **Step 3: Update the changelog**

Under `## [Unreleased]`, add to `### Added`:

```markdown
- **The dashboard draws agreement, not just values.** GPS is plotted against a
  consensus band spanning the independent time references, with their median —
  a hairline at a healthy site, fanning open under a spoof. Below it, one strip
  per channel on a shared time axis and crosshair, grouped so no plot carries
  two units. A stale channel's silence is shaded rather than left blank, alarm
  markers are shaped by detector, and status is never carried by colour alone.
  Colours are validated values rather than chosen ones, in a dark-primary and a
  light mode.
```

- [ ] **Step 4: Run the full suite and push**

```bash
PYTHONPATH=src python3 -m pytest -q
git add openspec/specs/anomaly-detection/spec.md README.md CHANGELOG.md
git commit -m "docs: spec and changelog for the dashboard visual design

Adds the anomaly-detection requirement with scenarios the figure tests
mirror, including the step-interpolation rule the envelope depends on
and the shading of a stale channel's silence."

git push -u origin feat/dashboard-visual-design
```

**Do NOT merge.** Open a PR and hand it over.

---

## Not in this plan

- The public demo on mambakkam.net. It consumes these figures by static export,
  but its hosting is unsolved and needs its own design cycle.
- A texture fill for the CVD/print/`forced-colors` case, and a rendered table
  view of the current window. Both are named in the spec's accessibility
  section; the glyph-plus-label treatment and direct titles carry this
  iteration. Track them rather than pretending they shipped.
- The remaining critique priorities: the ruff/mypy gate, `ingest()`
  store-transactionality, and parser fuzz tests.
