# Public Demo Export Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish a static, four-scenario demo of the dashboard that the product page can link to, with no server.

**Architecture:** Extract the whole view derivation out of the Dash callback into one `build_view` returning a `ViewData` bundle, so the live view and the exporter share one implementation and one pass over the store. A new `dashboard/export.py` composes the existing demo replay with `compare.py`'s honest NTP/Roughtime references — giving the consensus band something to bound — and writes one HTML page per scenario against a single shared `plotly.min.js`.

**Tech Stack:** Python 3.10+, stdlib-only core, Plotly behind the `[dashboard]` extra, pytest.

**Spec:** `docs/superpowers/specs/2026-07-21-public-demo-export-design.md`

## Global Constraints

- **One implementation, no drift.** The exporter must call the same `build_view` the live callback does. Rebuilding the figure is the duplication this project already paid to remove once.
- **No network at build time.** Reference channels come from `compare.py`'s seeded `_honest_ntp`, never a real NTP server. Exports must be byte-stable across runs.
- **Self-hosted Plotly.** `include_plotlyjs="directory"` — never `"cdn"`, which would make every visitor request a third party to view a product page.
- **Every page states it is a replay.** A monitor with no receiver attached must not read as a live installation.
- **The core stays standard-library only.** `pyproject.toml` has `dependencies = []`; the exporter lives behind the `[dashboard]` extra like the rest of `dashboard/`.
- **Do NOT merge to `main`, and do NOT commit anything into `mambakkam-net`.** Task 5 produces the artifacts and stops; publishing is the operator's call because merging there deploys the live site.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/atri_sangam/dashboard/app.py` | **Modify.** Extract `build_view` returning a `ViewData` bundle; the callback calls it. |
| `src/atri_sangam/dashboard/export.py` | **Create.** Build demo stores with reference channels; render pages; write the directory. |
| `tests/test_export.py` | **Create.** Exporter behaviour, run without a browser. |
| `pyproject.toml` | **Modify.** Register `atri-sangam-export-demo`. |
| `README.md`, `CHANGELOG.md` | **Modify.** |

---

### Task 1: Extract the view builder from the callback

**Files:**
- Modify: `src/atri_sangam/dashboard/app.py` — `create_app` (line 102), `_refresh` (line 158)
- Test: `tests/test_export.py` (create)

**Interfaces:**
- Produces: `ViewData` (frozen dataclass: `figure`, `statuses`, `gps`, `envelope`, `tolerance`, `alarms`, `now`) and `build_view(store, window_s, mode="dark", now=None) -> ViewData`, module-level and importable without starting Dash. Task 3 calls it.

**Why a bundle rather than just the figure.** The hero needs the envelope, the
GPS series and the GPS tolerance; the log needs the alarms. If `build_view`
returned only a figure, both callers would re-read the store for the rest —
doubling the reads per poll and putting the same derivation in two places, which
is the duplication this whole change exists to avoid.

**Why `now` is a parameter.** The callback uses wall-clock `time.time()`, but the exporter renders a finished replay whose samples are simulated-epoch stamped. Without an injected `now`, every exported staleness gap would stretch from the replay to today.

- [ ] **Step 1: Write the failing test**

Create `tests/test_export.py`:

```python
"""Static demo export — no browser, no network."""

from __future__ import annotations

import pytest

pytest.importorskip("plotly", reason="needs the [dashboard] extra")


def _demo_store(scenario="clean"):
    from atri_sangam.dashboard.export import build_demo_store

    return build_demo_store(scenario)


class TestBuildView:
    def test_build_view_is_importable_without_starting_dash(self):
        from atri_sangam.dashboard.app import build_view

        assert callable(build_view)

    def test_it_draws_a_trace_per_channel_plus_the_sangam_row(self):
        from atri_sangam.dashboard.app import build_view

        store, meta = _demo_store()
        view = build_view(store, window_s=float("inf"), now=meta.now)
        assert view.figure.data, "a demo store must produce traces"
        store.close()

    def test_the_same_store_gives_the_same_figure_twice(self):
        """One implementation: repeated calls must not diverge."""
        from atri_sangam.dashboard.app import build_view

        store, meta = _demo_store()
        a = build_view(store, window_s=float("inf"), now=meta.now).figure
        b = build_view(store, window_s=float("inf"), now=meta.now).figure
        assert len(a.data) == len(b.data)
        assert [t.name for t in a.data] == [t.name for t in b.data]
        store.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_export.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.dashboard.export'`

Note this suite needs the `[dashboard]` extra, so run it with `.venv/bin/python`.
The `importorskip` makes it skip cleanly where the extra is absent, including CI's
plain `test` jobs.

- [ ] **Step 3: Extract the function**

In `src/atri_sangam/dashboard/app.py`, add a module-level `build_view` above
`create_app`. Move the figure-construction block out of `_refresh` verbatim —
everything from `fig = make_subplots(` through the `fig.update_yaxes(...)` call
— and wrap it:

```python
@dataclass(frozen=True, slots=True)
class ViewData:
    """Everything one render of the dashboard needs, computed once."""

    figure: object          # plotly.graph_objects.Figure
    statuses: list
    gps: list
    envelope: object        # figures.EnvelopeSeries
    tolerance: float
    alarms: list
    now: float


def build_view(store: Store, window_s: float = 900.0, mode: str = "dark",
               now: float | None = None) -> ViewData:
    """Build everything one render needs, from a single pass over the store.

    Shared by the live callback and the static exporter, so there is exactly one
    implementation of the view — the same reason channel status is published
    rather than re-derived.

    Args:
        store: Store to read.
        window_s: Seconds of history to plot.
        mode: Palette mode, ``"dark"`` or ``"light"``.
        now: Right-hand edge of the window. Defaults to wall-clock time; the
            exporter passes the replay's own end instant, because a finished
            replay stamped in simulated time would otherwise show a staleness
            gap stretching to today.

    Returns:
        A :class:`ViewData`.

    Raises:
        AtriSangamError: If the dashboard extra is not installed.
    """
    try:
        import plotly.graph_objects as go
        from plotly.subplots import make_subplots
    except ImportError as exc:
        raise AtriSangamError(
            "dashboard dependencies missing — install with"
            " `pip install atri-sangam[dashboard]`"
        ) from exc

    pal = palette_for(mode)
    if now is None:
        now = time.time()
    since = now - window_s
    statuses = store.channel_statuses()
    bands = {t.channel: t for t in store.channel_thresholds()}
    alarms = store.alarms(since=since)
    series = {s.channel: store.samples(s.channel, since=since) for s in statuses}

    envelope = consensus_envelope(
        {ch: series.get(ch, []) for ch in INDEPENDENT_TIME_CHANNELS}
    )
    gps = series.get(CH_GPS_TIME, [])
    gps_band = bands.get(CH_GPS_TIME)

    # ... the figure-construction block moves here verbatim from _refresh:
    #     everything from `fig = make_subplots(` (app.py:183) through
    #     `fig.update_yaxes(gridcolor=pal.grid, zeroline=False)`.
    #     It already uses exactly the names bound above, so it needs no edits.

    return ViewData(
        figure=fig, statuses=statuses, gps=gps, envelope=envelope,
        tolerance=gps_band.step_threshold if gps_band else 0.0,
        alarms=alarms, now=now,
    )
```

Add `from dataclasses import dataclass` to the module imports.

Then reduce `_refresh` to fetching, delegating, and formatting:

```python
    def _refresh(_n):  # pragma: no cover - exercised in browser, not unit tests
        try:
            view = build_view(store, window_s=window_s, mode=mode)
        except AtriSangamError as exc:
            err = html.Div(f"store error: {exc}",
                           style={"color": pal.status["critical"]})
            return err, [], go.Figure(), []

        log = [
            html.Div(
                f"[{a.detector:>9s}] {a.channel}  value={a.value:.4g}"
                f"  threshold={a.threshold:g} — {a.message}"
            )
            for a in reversed(view.alarms[-25:])
        ]
        return (
            _hero(view.statuses, view.gps, view.envelope, view.now, pal, html,
                  view.tolerance),
            _status_pills(view.statuses, pal, html),
            view.figure,
            log or [html.Div("no alarms")],
        )
```

The callback is now fetch-free: one call, then formatting.

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_export.py -q`
Expected: the `build_view` import test passes; the two using `build_demo_store`
still FAIL — Task 2 writes it.

Then the full suite: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass, with `tests/test_export.py` skipped (no extra under the
plain interpreter).

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/dashboard/app.py tests/test_export.py
git commit -m "refactor(dashboard): extract build_view from the callback

The static exporter must draw the same figure the live view does, and a
figure built inside a Dash callback can only be shared by rebuilding it
— the duplication this project already paid to remove when the viewer
re-derived channel status.

build_view is now module-level and importable without starting Dash, and
returns everything a render needs from a single pass over the store —
figure, statuses, envelope, GPS series, tolerance, alarms. Returning
only the figure would have left both callers re-reading the store for
the rest, doubling the reads per poll and putting the same derivation in
two places. It takes
an injected `now`: the callback passes wall-clock time, while a finished
replay stamped in simulated time would otherwise show a staleness gap
stretching to today.

Also makes the figure testable for the first time — a callback that both
fetches and renders is why the render path sits under pragma: no cover."
```

---

### Task 2: Demo stores with independent references

**Files:**
- Create: `src/atri_sangam/dashboard/export.py`
- Test: `tests/test_export.py` (extend)

**Interfaces:**
- Consumes: `run_scenario` (`demo.py`), `_honest_ntp` (`compare.py`), `StatusPublisher`, `SqliteStore`.
- Produces: `DemoMeta` (frozen dataclass: `scenario: str`, `now: float`) and `build_demo_store(scenario: str, seed: int = 7) -> tuple[SqliteStore, DemoMeta]`. Task 1's tests and Task 3 both use it.

**Why the reference channels matter.** Without them the consensus band has nothing to bound and the export showcases the empty-state annotation instead of the centrepiece. `compare.py:62` already provides `_honest_ntp(rng)` — "an honest NTP reference: offset ~0, independent of the GPS spoof" — seeded and offline.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_export.py`:

```python
class TestDemoStore:
    def test_it_publishes_independent_references(self):
        """Without these the consensus band has nothing to bound."""
        store, _meta = _demo_store("clean")
        channels = {s.channel for s in store.channel_statuses()}
        assert "ntp_time_offset" in channels
        assert "roughtime_time_offset" in channels
        assert "gps_time_offset" in channels
        store.close()

    def test_it_publishes_status_and_thresholds(self):
        store, _meta = _demo_store("clean")
        assert store.channel_statuses()
        assert store.channel_thresholds()
        store.close()

    def test_clean_leaves_gps_agreeing_with_the_assembly(self):
        from atri_sangam.dashboard.app import INDEPENDENT_TIME_CHANNELS
        from atri_sangam.dashboard.figures import consensus_envelope, last_agreement
        from atri_sangam.models import CH_GPS_TIME

        store, _meta = _demo_store("clean")
        env = consensus_envelope(
            {ch: store.samples(ch) for ch in INDEPENDENT_TIME_CHANNELS}
        )
        assert env.timestamps, "clean must produce a consensus band"
        tol = {t.channel: t for t in store.channel_thresholds()}[
            CH_GPS_TIME
        ].step_threshold
        assert last_agreement(store.samples(CH_GPS_TIME), env, tol) is not None
        store.close()

    def test_a_spoof_pushes_gps_out_of_the_band(self):
        from atri_sangam.dashboard.app import INDEPENDENT_TIME_CHANNELS
        from atri_sangam.dashboard.figures import consensus_envelope
        from atri_sangam.models import CH_GPS_TIME

        store, _meta = _demo_store("time_walk")
        env = consensus_envelope(
            {ch: store.samples(ch) for ch in INDEPENDENT_TIME_CHANNELS}
        )
        gps = store.samples(CH_GPS_TIME)
        # By the end of the walk, GPS must sit outside the band it started in.
        assert gps[-1].value > env.high[-1], "the spoof must be visible as geometry"
        store.close()

    def test_the_same_seed_gives_the_same_data(self):
        a, _ = _demo_store("clean")
        b, _ = _demo_store("clean")
        assert [s.value for s in a.samples("ntp_time_offset")] == [
            s.value for s in b.samples("ntp_time_offset")
        ]
        a.close()
        b.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_export.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.dashboard.export'`

- [ ] **Step 3: Write the module**

Create `src/atri_sangam/dashboard/export.py`:

```python
"""Static export of the dashboard for the public demo.

Renders the same figure the live dashboard draws into standalone HTML, one page
per scenario, so the demo needs no server. Dash is a server; a finished replay
is not, and standing up a container for one would add a process and an attack
surface for no gain.

Spec: ``docs/superpowers/specs/2026-07-21-public-demo-export-design.md``.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from ..compare import _honest_ntp
from ..config import MonitorConfig
from ..demo import DEMO_SITE, run_scenario
from ..models import CH_NTP_TIME, CH_ROUGHTIME_TIME, Sample
from ..runner.publisher import StatusPublisher
from ..storage.store import SqliteStore

SCENARIOS = ("clean", "time_walk", "position_jump", "dropout")


@dataclass(frozen=True, slots=True)
class DemoMeta:
    """What a rendered page needs to know about its replay.

    Attributes:
        scenario: Scenario key.
        now: The replay's last instant — the window's right-hand edge. Using
            wall-clock time instead would draw a staleness gap stretching from
            the replay to today.
    """

    scenario: str
    now: float


def build_demo_store(scenario: str, seed: int = 7) -> tuple[SqliteStore, DemoMeta]:
    """Replay a scenario with independent time references, ready to render.

    The plain demo produces GPS and C/N0 channels only, so the consensus band
    has nothing to bound. This adds honest NTP and Roughtime references the way
    ``atri-sangam-compare`` does — seeded and offline, never a real server — so
    the band is a hairline on a clean run and fans open under a spoof.

    Args:
        scenario: One of :data:`SCENARIOS`.
        seed: Reference-noise seed; fixed so exports are byte-stable.

    Returns:
        ``(store, meta)``. The caller closes the store.

    Raises:
        AtriSangamError: Unknown scenario name.
    """
    store = SqliteStore(":memory:")
    config = MonitorConfig(site=DEMO_SITE)
    engine = run_scenario(scenario, store=store)

    rng = random.Random(seed)
    honest = _honest_ntp(rng)
    gps = store.samples("gps_time_offset")
    for sample in gps:
        t = sample.timestamp
        engine.ingest(Sample(CH_NTP_TIME, t, honest(t)))
        engine.ingest(Sample(CH_ROUGHTIME_TIME, t, honest(t)))

    publisher = StatusPublisher(store, config)
    publisher.publish_thresholds(config.detectors.keys())
    publisher.publish(engine.status())

    now = gps[-1].timestamp if gps else 0.0
    return store, DemoMeta(scenario=scenario, now=now)
```

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_export.py -q`
Expected: all of Task 1's and Task 2's tests PASS.

If `test_a_spoof_pushes_gps_out_of_the_band` fails, read the values before
changing the assertion: a `time_walk` whose GPS never leaves the band would mean
the reference channels are tracking the spoof, which would be a real defect in
this composition rather than a wrong expectation.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/dashboard/export.py tests/test_export.py
git commit -m "feat(dashboard): demo stores with independent references

The plain demo produces GPS and C/N0 channels only, so the consensus
band has nothing to bound and the view falls back to its empty state —
the centrepiece missing exactly where it is easiest to look.

build_demo_store composes what already exists: the simulated GPS replay,
plus honest NTP and Roughtime references from compare.py's seeded
_honest_ntp, plus the StatusPublisher call the demo path already makes.
No network, deterministic by seed, so exports are byte-stable.

Tests assert the geometry rather than the plumbing: clean leaves GPS
agreeing with the assembly, and time_walk pushes it outside the band."
```

---

### Task 3: Render the pages

**Files:**
- Modify: `src/atri_sangam/dashboard/export.py`
- Modify: `pyproject.toml` — register the console script
- Test: `tests/test_export.py` (extend)

**Interfaces:**
- Consumes: `build_view` (Task 1), `build_demo_store` (Task 2), `worst_status`/`last_agreement`/`palette_for`.
- Produces: `export_demo(out_dir: str | Path) -> list[Path]` and `main(argv=None) -> int`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_export.py`:

```python
class TestExportDemo:
    def test_it_writes_a_page_per_scenario_and_one_runtime(self, tmp_path):
        from atri_sangam.dashboard.export import SCENARIOS, export_demo

        written = export_demo(tmp_path)
        names = {p.name for p in written}
        assert "index.html" in names
        assert len(names) == len(SCENARIOS) + 1
        assert (tmp_path / "plotly.min.js").exists(), "one shared runtime"

    def test_pages_reference_the_shared_runtime_not_a_cdn(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        assert 'src="plotly.min.js"' in page
        assert "cdn.plot.ly" not in page
        assert str(tmp_path) not in page, "no absolute local paths"

    def test_every_page_says_it_is_a_replay(self, tmp_path):
        from atri_sangam.dashboard.export import SCENARIOS, export_demo

        export_demo(tmp_path)
        for scenario in SCENARIOS:
            page = (tmp_path / f"{scenario.replace('_', '-')}.html").read_text(
                encoding="utf-8"
            )
            assert "recorded replay" in page.lower()

    def test_clean_page_carries_the_consensus_band(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        assert "consensus range" in page
        assert "no independent reference" not in page

    def test_exports_are_byte_stable(self, tmp_path):
        """A rebuild must not produce a spurious diff in the site repo."""
        from atri_sangam.dashboard.export import export_demo

        first = tmp_path / "a"
        second = tmp_path / "b"
        export_demo(first)
        export_demo(second)
        for name in ("clean.html", "time-walk.html"):
            assert (first / name).read_bytes() == (second / name).read_bytes()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_export.py -q`
Expected: FAIL — `ImportError: cannot import name 'export_demo'`

- [ ] **Step 3: Write the renderer**

Append to `src/atri_sangam/dashboard/export.py`:

```python
_CAPTIONS = {
    "clean": "A healthy site. The consensus band is a hairline and GPS sits "
             "inside it — every reference telling the same story.",
    "time_walk": "A slow spoof. GPS drifts away from the band while the "
                 "independent references hold flat. Too gradual for a "
                 "threshold alone; CUSUM catches the accumulation.",
    "position_jump": "A crude spoof. The reported position jumps away from the "
                     "surveyed antenna, and the step detector fires at once.",
    "dropout": "An outage. The channels go silent, and the shaded gaps are the "
               "absence itself — jamming looks exactly like this.",
}

_NAV = [(s, s.replace("_", "-"), s.replace("_", " ").title()) for s in SCENARIOS]

_BANNER = (
    "This is a recorded replay of simulated data, not a live installation. "
    "Every value here comes from the red-team simulator."
)


def _page_html(scenario, view, meta, pal) -> str:
    """One standalone page: banner, hero, pills, figure, caption, nav."""
    from .figures import consensus_envelope, last_agreement, worst_status

    statuses = store.channel_statuses()
    gps = store.samples("gps_time_offset")
    envelope = consensus_envelope(
        {ch: store.samples(ch) for ch in INDEPENDENT_TIME_CHANNELS}
    )
    bands = {t.channel: t for t in store.channel_thresholds()}
    gps_band = bands.get("gps_time_offset")
    agreed_at = last_agreement(
        gps, envelope, gps_band.step_threshold if gps_band else 0.0
    )
    worst = worst_status(statuses)
    agreement = (
        "no agreement in this replay" if agreed_at is None
        else f"last agreed {max(0.0, meta.now - agreed_at):,.0f}s before the end"
    )
    pills = "".join(
        f'<span class="pill {s.status.value}">{s.channel}: '
        f"{s.status.value.upper()}</span>"
        for s in statuses
    )
    nav = " · ".join(
        f'<a href="{slug}.html">{label}</a>' for _s, slug, label in _NAV
    )
    body = fig.to_html(include_plotlyjs="directory", full_html=False,
                       config={"displaylogo": False})
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Atri Sangam — {scenario.replace('_', ' ')} — demo</title>
<style>
 body{{background:{pal.page};color:{pal.ink};font-family:system-ui,sans-serif;
       margin:0;padding:1.5rem;max-width:1200px}}
 a{{color:{pal.series[0]}}}
 .banner{{background:{pal.surface};border-left:4px solid {pal.status['warning']};
          padding:.6rem .9rem;margin-bottom:1rem;color:{pal.muted}}}
 .hero{{font-size:2.2rem;font-weight:700;margin:.4rem 0}}
 .sub{{color:{pal.muted}}}
 .pill{{display:inline-block;padding:.3rem .7rem;border-radius:.5rem;
        margin:.2rem .3rem .2rem 0;font-weight:600;font-size:.85rem;color:#0b0b0b}}
 .ok{{background:{pal.status['good']};color:#fff}}
 .alarm{{background:{pal.status['critical']}}}
 .stale{{background:{pal.status['warning']}}}
 nav{{margin:1rem 0}}
</style></head><body>
<p class="banner">{_BANNER}</p>
<h1>Atri Sangam — {scenario.replace('_', ' ')}</h1>
<nav>{nav} · <a href="https://mambakkam.net/work/atri-sangam">About Atri Sangam</a></nav>
<div class="hero">{worst.upper()}</div>
<p class="sub">{agreement}</p>
<div>{pills}</div>
<p class="sub">{_CAPTIONS[scenario]}</p>
{body}
</body></html>
"""


def export_demo(out_dir) -> list:
    """Render every scenario to standalone HTML in ``out_dir``.

    Returns:
        The written page paths. ``plotly.min.js`` is written beside them once,
        shared by all pages.
    """
    from pathlib import Path

    from .app import build_view
    from .palette import palette_for

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pal = palette_for("dark")
    written = []
    for scenario in SCENARIOS:
        store, meta = build_demo_store(scenario)
        try:
            view = build_view(store, window_s=float("inf"), now=meta.now)
            page = out / f"{scenario.replace('_', '-')}.html"
            page.write_text(_page_html(scenario, view, meta, pal),
                            encoding="utf-8")
            written.append(page)
        finally:
            store.close()

    index = out / "index.html"
    links = "".join(
        f'<li><a href="{slug}.html">{label}</a> — {_CAPTIONS[s]}</li>'
        for s, slug, label in _NAV
    )
    index.write_text(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Atri Sangam — demo</title>
<style>body{{background:{pal.page};color:{pal.ink};
 font-family:system-ui,sans-serif;margin:0;padding:1.5rem;max-width:900px}}
 a{{color:{pal.series[0]}}} li{{margin:.6rem 0}}
 .banner{{background:{pal.surface};border-left:4px solid {pal.status['warning']};
  padding:.6rem .9rem;margin-bottom:1rem;color:{pal.muted}}}</style>
</head><body>
<p class="banner">{_BANNER}</p>
<h1>Atri Sangam — GPS/PNT integrity monitor</h1>
<p>Four replays: a healthy site, and the three shapes an attack takes.</p>
<ul>{links}</ul>
<p><a href="https://mambakkam.net/work/atri-sangam">About Atri Sangam</a></p>
</body></html>
""", encoding="utf-8")
    written.append(index)
    return written


def main(argv=None) -> int:
    """Entry point for ``atri-sangam-export-demo``."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="atri-sangam-export-demo",
        description="Render the dashboard demo to standalone HTML.",
    )
    parser.add_argument("--out", required=True, help="output directory")
    args = parser.parse_args(argv)
    for path in export_demo(args.out):
        print(path)
    return 0
```

Add `INDEPENDENT_TIME_CHANNELS` to the module's imports:
`from .app import INDEPENDENT_TIME_CHANNELS` inside `_page_html` (kept local so
importing `export` does not require Plotly until a render is requested).

- [ ] **Step 4: Register the console script**

In `pyproject.toml`, under `[project.scripts]`:

```toml
atri-sangam-export-demo = "atri_sangam.dashboard.export:main"
```

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_export.py -q`
Expected: all PASS.

Then the full suite under both interpreters:
`PYTHONPATH=src python3 -m pytest -q` (export tests skip) and
`PYTHONPATH=src .venv/bin/python -m pytest -q` (they run).
Expected: all pass in both.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/dashboard/export.py pyproject.toml tests/test_export.py
git commit -m "feat(dashboard): render the demo to standalone HTML

atri-sangam-export-demo writes one page per scenario plus an index,
against a single shared plotly.min.js. Each page carries the hero
verdict, the status pills, the figure, a caption naming what to look at,
and a nav strip — rendered from the same pure functions the live view
uses, so there is no second status rule.

Self-hosted runtime, never a CDN: a product page should not require its
visitor to call a third party. Exports are byte-stable, so a rebuild
produces no spurious diff in the site repo.

Every page states it is a recorded replay of simulated data. A monitor
with no receiver attached must not read as a live installation."
```

---

### Task 4: Look at it

**Files:** none — verification only.

- [ ] **Step 1: Export and open**

```bash
cd /home/sivam/Documents/code/projects/AIStuff/STEM_studybuddy/atri-sangam
rm -rf /tmp/atri-demo && PYTHONPATH=src .venv/bin/python -c \
  "from atri_sangam.dashboard.export import main; main(['--out','/tmp/atri-demo'])"
ls -la /tmp/atri-demo
python3 -m http.server 8099 --directory /tmp/atri-demo
```

Open `http://localhost:8099`. Check each of the four pages:

- **clean** — the band is a hairline, GPS inside it, every pill green
- **time-walk** — GPS climbs away from a band that stays flat; the geometry is the story
- **position-jump** — `gps_position_error` alarms with an `x` marker
- **dropout** — staleness shading on the silent channels

On every page confirm: the replay banner reads first, hover shows the unified
crosshair across strips, the nav works, and nothing overflows. Stop the server.

- [ ] **Step 2: Confirm the sizes are what was intended**

```bash
du -h /tmp/atri-demo/plotly.min.js
ls -la /tmp/atri-demo/*.html | awk '{print $5, $9}'
```

Expected: one ~4.8 MB `plotly.min.js`, five HTML files in the tens of KB.
If a page is megabytes, `include_plotlyjs` is wrong.

- [ ] **Step 3: Record what you saw**

No commit unless a fix was needed. If the render showed a problem, fix it and
commit with the observation in the message.

---

### Task 5: Docs, and hand the artifacts over

**Files:**
- Modify: `README.md`, `CHANGELOG.md`

- [ ] **Step 1: README**

In the dashboard section, after the live-viewing instructions:

```markdown
### The public demo

`atri-sangam-export-demo --out <dir>` renders the dashboard to standalone HTML —
one page per simulator scenario, sharing a single `plotly.min.js`, with no
server. Hover, zoom and the shared crosshair all work from the static files;
only live polling is absent, which a finished replay never needed.

The published copy lives at `mambakkam.net/demos/atri-sangam`.
```

- [ ] **Step 2: CHANGELOG**

Under `## [Unreleased]`, in `### Added`:

```markdown
- **A static export of the dashboard for the public demo.**
  `atri-sangam-export-demo` renders one page per scenario against a shared,
  self-hosted `plotly.min.js`, with no server and no network at build time. The
  demo replay now includes honest NTP and Roughtime references, so the
  consensus band has something to bound — a hairline on a clean run, fanning
  open under a spoof. Every page states that it is a recorded replay of
  simulated data.
```

- [ ] **Step 3: Full suite and push**

```bash
PYTHONPATH=src .venv/bin/python -m pytest -q
git add README.md CHANGELOG.md
git commit -m "docs: the public demo export"
git push -u origin feat/public-demo-export
```

**Do NOT merge, and do NOT commit anything into `mambakkam-net`.** Open a PR in
`atri-sangam` and stop. Publishing the artifacts is a separate operator
decision, because merging in the site repo deploys the live site — and it should
follow the existing `deploy(mentible)` pattern:

```bash
# For the operator, once this PR is merged:
PYTHONPATH=src .venv/bin/python -c \
  "from atri_sangam.dashboard.export import main; \
   main(['--out','../mambakkam-net/public/demos/atri-sangam'])"
# then, in mambakkam-net, on a branch:
#   git commit -m "deploy(atri-sangam): publish demo from main@<sha>"
# plus a link to /demos/atri-sangam from src/data/work/atri-sangam.md,
# and the generated assets added to .prettierignore and eslint.config.js.
```

---

## Not in this plan

- Committing anything into `mambakkam-net`, linking the demo from the product
  page, or the ignore-file entries. All of that lands in the site repo, where a
  merge deploys immediately; it is drafted above for the operator rather than
  performed here.
- Running Dash on the VPS. Considered and rejected in the design.
- The deferred dashboard items — UI window control, table view, texture fill.
