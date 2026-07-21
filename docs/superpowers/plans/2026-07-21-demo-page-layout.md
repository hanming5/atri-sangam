# Demo Page Layout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the published demo readable — site-consistent layout, an acronym table on the index, and a variable/source/description/formula panel under every chart.

**Architecture:** Channel documentation moves into a Plotly-free `docs_registry.py` with a completeness test, so it cannot silently fall behind the code. `export.py` grows a shared stylesheet borrowed from `/mentible`'s type scale, a branded index, and per-chart panels on the scenario pages.

**Tech Stack:** Python 3.10+, stdlib-only core, Plotly behind the `[dashboard]` extra, pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-07-21-demo-page-layout-design.md`

## Global Constraints

- **The registry is Plotly-free**, like `figures.py` and `palette.py`, so it is testable without the `[dashboard]` extra.
- **Formulas come from source, with the location recorded.** Do not paraphrase an algorithm into something tidier than what runs.
- **Thresholds are never duplicated into the registry.** They are published by the daemon and read from the store; a second copy can drift.
- **Lookup must resolve the `*_cn0_spread` suffix**, mirroring `MonitorConfig.detector_for`. The demo renders `glonass_cn0_spread` today, so exact-name-only keying is a bug, not a simplification.
- **Index is branded; scenario pages are not.** The gradient accent belongs on the front door only — the dashboard spec rejects decoration competing with charts.
- **Every page keeps the replay banner first.** A monitor with no receiver attached must not read as a live installation.
- **`ruff check .` must stay green** — the gate landed in PR #30. New modules need docstrings on public classes and functions.
- **Do NOT merge, and do NOT publish into `mambakkam-net`.** Task 6 renders and looks; publishing is a separate operator decision because merging there deploys.

## Confirmed before planning

All four demo pages render the same six channels: `gps_time_offset`,
`gps_position_error`, `gps_cn0_spread`, `glonass_cn0_spread`, `ntp_time_offset`,
`roughtime_time_offset`. `/mentible` uses `max-width: 64rem`, `padding: 0 1.25rem`
on its wrap, and `clamp()` type scales — those values are reused below.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/atri_sangam/dashboard/docs_registry.py` | **Create.** `ChannelDoc`, the registry, `doc_for()` with suffix resolution, and the terms glossary. No Plotly. |
| `src/atri_sangam/dashboard/export.py` | **Modify.** Shared stylesheet, branded index with terms table, per-chart panels. |
| `tests/test_docs_registry.py` | **Create.** Registry completeness and lookup. |
| `tests/test_export.py` | **Extend.** Page content assertions. |

---

### Task 1: The channel registry

**Files:**
- Create: `src/atri_sangam/dashboard/docs_registry.py`
- Test: `tests/test_docs_registry.py`

**Interfaces:**
- Produces: `ChannelDoc` (frozen dataclass: `variable`, `source`, `description`, `formula`), `doc_for(channel: str) -> ChannelDoc`, `CHANNEL_DOCS: Mapping[str, ChannelDoc]`, `DETECTOR_DOCS: tuple[tuple[str, str, str], ...]`, and `TERMS: tuple[tuple[str, str, str], ...]`. Tasks 3–5 consume them.

- [ ] **Step 1: Write the failing test**

Create `tests/test_docs_registry.py`:

```python
"""Channel documentation — complete, and resolving like the detector config."""

from __future__ import annotations

import pytest

from atri_sangam.dashboard.docs_registry import (
    CHANNEL_DOCS,
    DETECTOR_DOCS,
    TERMS,
    ChannelDoc,
    doc_for,
)


def test_exact_channels_resolve():
    doc = doc_for("gps_time_offset")
    assert isinstance(doc, ChannelDoc)
    assert "gps_time_offset" in doc.variable
    assert doc.formula


def test_cn0_family_resolves_by_suffix():
    """The demo renders glonass_cn0_spread; exact-name keying would miss it."""
    gps = doc_for("gps_cn0_spread")
    glonass = doc_for("glonass_cn0_spread")
    galileo = doc_for("galileo_cn0_spread")
    assert gps.formula == glonass.formula == galileo.formula
    assert "pstdev" in gps.formula


def test_an_unknown_channel_raises_rather_than_rendering_blank():
    with pytest.raises(KeyError, match="no documentation"):
        doc_for("totally_made_up_channel")


def test_every_field_is_populated():
    for channel, doc in CHANNEL_DOCS.items():
        for field in ("variable", "source", "description", "formula"):
            assert getattr(doc, field).strip(), f"{channel}.{field} is empty"


def test_the_three_detectors_are_documented():
    names = {name for name, _rule, _src in DETECTOR_DOCS}
    assert names == {"step", "cusum", "staleness"}


def test_terms_cover_the_acronyms_the_pages_use():
    keys = {term for term, _expansion, _meaning in TERMS}
    for expected in ("GNSS", "PNT", "C/N₀", "CUSUM", "NMEA 0183", "Roughtime",
                     "WWVB", "Marzullo"):
        assert expected in keys, f"{expected} missing from TERMS"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_docs_registry.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.dashboard.docs_registry'`

- [ ] **Step 3: Write the module**

Create `src/atri_sangam/dashboard/docs_registry.py`:

```python
"""What each channel means, where its number comes from, and how it is computed.

Every formula here was read out of the implementation, with the source location
recorded beside it, so a reader can check the page against the code rather than
trusting it. Thresholds are deliberately absent: the daemon publishes those and
viewers read them from the store, so duplicating them here would create a second
copy that can drift.

Plotly-free, like :mod:`~atri_sangam.dashboard.figures` and
:mod:`~atri_sangam.dashboard.palette`, so it is testable without the
``[dashboard]`` extra.

Spec: ``docs/superpowers/specs/2026-07-21-demo-page-layout-design.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

CN0_SUFFIX = "_cn0_spread"


@dataclass(frozen=True, slots=True)
class ChannelDoc:
    """Reader-facing documentation for one measurement channel.

    Attributes:
        variable: Channel name and its unit.
        source: Where the number physically comes from.
        description: What it means, and what makes it move.
        formula: How it is computed, as implemented.
    """

    variable: str
    source: str
    description: str
    formula: str


CHANNEL_DOCS: Mapping[str, ChannelDoc] = {
    "gps_time_offset": ChannelDoc(
        variable="gps_time_offset — seconds",
        source="The time field of each $GPRMC sentence, against the receiving "
               "host's own clock.",
        description="How far GPS-reported UTC sits from local time. A time "
                    "spoof drags this away while the independent references "
                    "stay put — which is the disagreement the monitor exists "
                    "to notice.",
        formula="gps_time_offset = gps_utc − local_unix_time   (collectors/gps.py:54)",
    ),
    "gps_position_error": ChannelDoc(
        variable="gps_position_error — metres",
        source="The latitude/longitude of each $GPRMC fix, against the site's "
               "surveyed antenna position.",
        description="Distance between where the receiver says it is and where "
                    "it actually is. The antenna does not move, so anything "
                    "but noise here is the fix being wrong.",
        formula="gps_position_error = haversine_m(fix, surveyed_site)   "
                "(collectors/gps.py:55, geo.py:10)",
    ),
    "ntp_time_offset": ChannelDoc(
        variable="ntp_time_offset — seconds",
        source="An SNTP exchange with one or more network time servers "
               "(RFC 4330). With two or more, a Marzullo consensus of them.",
        description="Network time minus local time — a reference that does not "
                    "come from the sky. A GPS spoofer would also have to own "
                    "the network to move this.",
        formula="offset = ((t2 − t1) + (t3 − t4)) / 2   (collectors/ntp.py:153)",
    ),
    "ntp_consensus_spread": ChannelDoc(
        variable="ntp_consensus_spread — seconds",
        source="The offsets reported by every configured NTP server in one "
               "polling round.",
        description="How far apart the time servers are. Small means they "
                    "agree; large means at least one is lying or broken, and "
                    "the consensus itself is less trustworthy.",
        formula="spread = max(abs(offsetᵢ − consensus))   "
                "(collectors/ntp_consensus.py:111)",
    ),
    "roughtime_time_offset": ChannelDoc(
        variable="roughtime_time_offset — seconds",
        source="A Roughtime server's signed response, verified with Ed25519 "
               "and a Merkle inclusion proof for our nonce.",
        description="Cryptographically verified time minus local time. An "
                    "attacker cannot forge this without the server's private "
                    "key, which is what separates it from plain NTP.",
        formula="roughtime_time_offset = verified_midpoint − local_unix_time   "
                "(collectors/roughtime.py)",
    ),
    "roughtime_consensus_spread": ChannelDoc(
        variable="roughtime_consensus_spread — seconds",
        source="The midpoints reported by every configured Roughtime server in "
               "one round.",
        description="Disagreement among cryptographically verified clocks. "
                    "Each is individually authentic, so a wide spread means "
                    "one authentic server is wrong.",
        formula="spread = max(abs(midpointᵢ − consensus))   "
                "(collectors/consensus.py, shared Marzullo core)",
    ),
    "roughtime_verify_failures": ChannelDoc(
        variable="roughtime_verify_failures — count",
        source="Responses in one round that failed signature or Merkle-proof "
               "verification.",
        description="A count, not a residual. Anything above zero means a "
                    "response claiming to be signed time was not — which is an "
                    "attack signature, not noise.",
        formula="count of responses failing Ed25519 or Merkle verification",
    ),
    "wwvb_time_offset": ChannelDoc(
        variable="wwvb_time_offset — seconds",
        source="The NIST WWVB 60 kHz time code, decoded from receiver envelope "
               "edges.",
        description="Terrestrial radio time minus local time. It needs no "
                    "network at all, so it survives exactly the conditions "
                    "that take NTP and Roughtime away.",
        formula="wwvb_time_offset = decoded_wwvb_utc − local_unix_time",
    ),
    "holdover_residual": ChannelDoc(
        variable="holdover_residual — seconds",
        source="The local oscillator's own drift model, fitted to recent GPS "
               "time offsets and then asked to predict the current one.",
        description="Observed minus predicted. The oscillator drifts "
                    "predictably; a manipulation that tracks nothing physical "
                    "shows up as the model and reality parting company.",
        formula="holdover_residual = observed_offset − predict(t)   "
                "(collectors/holdover.py:74)",
    ),
    "solar_elevation_residual": ChannelDoc(
        variable="solar_elevation_residual — degrees",
        source="A sun sensor, against the solar elevation predicted for the "
               "surveyed site and the current time.",
        description="Observed minus predicted sun angle. Roadmap: the "
                    "predictor exists and is tested, but no collector feeds "
                    "this channel in the daemon yet.",
        formula="solar_elevation_residual = observed_elevation − "
                "solar_position(site, t)",
    ),
    CN0_SUFFIX: ChannelDoc(
        variable="<constellation>_cn0_spread — dB-Hz",
        source="The per-satellite carrier-to-noise values in each $GPSGSV "
               "cycle, one channel per constellation.",
        description="Spread of signal strength across the satellites in view. "
                    "A real sky fades with elevation, so healthy spread is "
                    "wide; a simulator transmitting every channel at equal "
                    "power collapses it toward zero.",
        formula="cn0_spread = pstdev(per-satellite C/N₀)   (collectors/cn0.py:106)",
    ),
}


# name, rule, source location — shared by every strip.
DETECTOR_DOCS: tuple[tuple[str, str, str], ...] = (
    ("step",
     "alarm when abs(x − target) > threshold",
     "discrepancy/step.py:31"),
    ("cusum",
     "S⁺ = max(0, S⁺ + (x − target − k)); S⁻ = max(0, S⁻ + (target − x − k)); "
     "alarm when max(S⁺, S⁻) > h, then reset",
     "discrepancy/cusum.py:55-58"),
    ("staleness",
     "alarm when now − last_sample.timestamp > max_sample_age_s",
     "discrepancy/engine.py:126"),
)


# term, expansion, what it means here
TERMS: tuple[tuple[str, str, str], ...] = (
    ("GNSS", "Global Navigation Satellite System",
     "The family of constellations — GPS, GLONASS, Galileo, BeiDou. This "
     "monitor watches whichever ones the receiver reports."),
    ("PNT", "Positioning, Navigation and Timing",
     "What a GNSS receiver provides, and what this system checks for "
     "integrity. Most infrastructure depends on the T more than the PN."),
    ("NMEA 0183", "National Marine Electronics Association standard 0183",
     "The sentence format a receiver speaks. Each line is one record with a "
     "checksum, capped at 82 characters."),
    ("RMC / GGA / GSV", "Recommended Minimum / Global positioning fix / "
     "Satellites in View",
     "The three sentence types read here: fix and time, fix quality, and "
     "per-satellite signal strength."),
    ("C/N₀", "Carrier-to-Noise density ratio",
     "Per-satellite signal strength in dB-Hz. Its spread across satellites is "
     "a spoofing tell."),
    ("CUSUM", "Cumulative Sum control chart",
     "A detector that accumulates small deviations, so a drift too gradual to "
     "trip a threshold still gets caught."),
    ("SNTP / NTP", "(Simple) Network Time Protocol",
     "Time over the network, RFC 4330. Independent of the sky, but not of the "
     "network."),
    ("Roughtime", "—",
     "Cryptographically signed time: an Ed25519 signature over a response that "
     "includes a Merkle proof for the nonce we sent."),
    ("WWVB", "NIST radio station WWVB, 60 kHz",
     "A terrestrial time broadcast. Needs no network, so it survives outages "
     "that remove every other reference."),
    ("Holdover", "—",
     "The local oscillator's own drift model, used to predict what the clock "
     "should be doing without any external reference."),
    ("Marzullo", "Marzullo's algorithm",
     "Picks the interval the largest number of sources agree on, so a minority "
     "of lying servers is out-voted rather than averaged in."),
)


def doc_for(channel: str) -> ChannelDoc:
    """Documentation for a channel, resolving the C/N0 family by suffix.

    Mirrors :meth:`~atri_sangam.config.MonitorConfig.detector_for`: an exact
    entry wins, then any ``*_cn0_spread`` channel falls back to the shared C/N0
    entry, so a new constellation needs no new documentation.

    Raises:
        KeyError: The channel has no documentation. Raising beats rendering an
            empty panel, which would look like the channel had nothing to say.
    """
    exact = CHANNEL_DOCS.get(channel)
    if exact is not None:
        return exact
    if channel.endswith(CN0_SUFFIX):
        return CHANNEL_DOCS[CN0_SUFFIX]
    raise KeyError(f"no documentation for channel {channel!r}")
```

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_docs_registry.py -q`
Expected: 6 PASS.

Run: `ruff check .`
Expected: no output — the new module needs its docstrings, and the gate is live.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/dashboard/docs_registry.py tests/test_docs_registry.py
git commit -m "feat(dashboard): add the channel documentation registry

What each channel means, where its number comes from, and how it is
computed — with the source location beside every formula, so a reader
can check the page against the code rather than trusting it.

Lookup resolves the *_cn0_spread family by suffix, mirroring
detector_for. Exact-name keying would miss glonass_cn0_spread, which the
demo renders today, and would need a new entry per constellation.

An unknown channel raises rather than returning a blank, because an
empty panel looks like a channel with nothing to say.

Thresholds are deliberately absent: the daemon publishes those and
viewers read them from the store, so a copy here could drift."
```

---

### Task 2: Completeness — the registry cannot fall behind

**Files:**
- Test: `tests/test_docs_registry.py` (extend)

**Interfaces:**
- Consumes: `doc_for` (Task 1), `build_demo_store` and `SCENARIOS` from `dashboard/export.py`.

**Why this is its own task.** The registry's value is not the prose — it is that a channel cannot ship undocumented. That guarantee needs its own test, and a reviewer could accept the registry while rejecting how completeness is enforced.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_docs_registry.py`:

```python
class TestCompleteness:
    """A channel the demo renders must never ship undocumented."""

    def test_every_demo_channel_is_documented(self):
        pytest.importorskip("plotly", reason="needs the [dashboard] extra")
        from atri_sangam.dashboard.export import SCENARIOS, build_demo_store

        undocumented = []
        for scenario in SCENARIOS:
            store, _meta = build_demo_store(scenario)
            try:
                for record in store.channel_statuses():
                    try:
                        doc_for(record.channel)
                    except KeyError:
                        undocumented.append(f"{scenario}:{record.channel}")
            finally:
                store.close()
        assert not undocumented, f"undocumented channels: {undocumented}"

    def test_every_configured_channel_is_documented(self):
        """Not just what the demo happens to emit — everything a site can run."""
        from atri_sangam.config import MonitorConfig, SiteConfig

        site = SiteConfig(name="t", latitude_deg=0.0, longitude_deg=0.0)
        missing = []
        for channel in MonitorConfig(site=site).detectors:
            try:
                doc_for(channel)
            except KeyError:
                missing.append(channel)
        assert not missing, f"configured but undocumented: {missing}"
```

- [ ] **Step 2: Run test to verify it fails or passes honestly**

Run: `PYTHONPATH=src:.venv/lib/python3.12/site-packages python3 -m pytest tests/test_docs_registry.py -q`

Expected: both pass if Task 1's registry is complete. **If
`test_every_configured_channel_is_documented` fails, that is the test working** —
add the missing entry to `CHANNEL_DOCS` rather than narrowing the test.

Note `.venv` has plotly and dash but no pytest, so the bridge on `PYTHONPATH` is
how the export-dependent test runs.

- [ ] **Step 3: Commit**

```bash
git add tests/test_docs_registry.py
git commit -m "test: assert no channel ships undocumented

Two checks: every channel the demo actually renders, and every channel a
configured site can run. Documentation that can silently fall behind the
code is the same failure as a critique claiming a runner does not exist
— the test is what makes it noticeable."
```

---

### Task 3: The shared stylesheet

**Files:**
- Modify: `src/atri_sangam/dashboard/export.py`

**Interfaces:**
- Consumes: `palette_for` from `dashboard/palette.py`.
- Produces: `_stylesheet(pal, branded: bool) -> str`. Tasks 4 and 5 call it.

**Values taken from `/mentible`:** wrap `max-width: 64rem`, `padding: 0 1.25rem`, `margin: 0 auto`; titles on `clamp()` scales; `letter-spacing: -0.02em` on the large headline.

- [ ] **Step 1: Replace the inline styles with one builder**

In `src/atri_sangam/dashboard/export.py`, add above `_page_html`:

```python
def _stylesheet(pal, branded: bool = False) -> str:
    """CSS shared by every demo page.

    Borrows the site's own measure and type scale from ``/mentible`` — a 64rem
    wrap, clamped headings — so the demo sits in the same visual family. The
    gradient accent is gated behind ``branded`` and used only on the index: the
    dashboard design rejects decoration that competes with the charts, and the
    scenario pages are where the charts live.

    Args:
        pal: A :class:`~atri_sangam.dashboard.palette.Palette`.
        branded: Include the front-door treatment.

    Returns:
        The contents of a ``<style>`` element.
    """
    base = f"""
 *,*::before,*::after{{box-sizing:border-box}}
 body{{background:{pal.page};color:{pal.ink};margin:0;
       font-family:system-ui,-apple-system,"Segoe UI",sans-serif;
       line-height:1.6;-webkit-font-smoothing:antialiased}}
 .wrap{{max-width:64rem;margin:0 auto;padding:0 1.25rem}}
 a{{color:{pal.series[0]};text-decoration:none}}
 a:hover{{text-decoration:underline}}
 h1{{font-size:clamp(2rem,5vw,3rem);line-height:1.1;letter-spacing:-0.02em;
     font-weight:700;margin:0 0 .3rem}}
 h2{{font-size:clamp(1.3rem,2.6vw,1.7rem);letter-spacing:-0.01em;
     font-weight:600;margin:2.5rem 0 .6rem}}
 p{{margin:.6rem 0}}
 .lede{{font-size:1.05rem;color:{pal.muted};max-width:46rem}}
 .banner{{background:{pal.surface};border-left:4px solid {pal.status['warning']};
          padding:.7rem 1rem;margin:0 0 1.5rem;color:{pal.muted};
          font-size:.92rem;border-radius:0 .4rem .4rem 0}}
 nav.scenarios{{display:flex;flex-wrap:wrap;gap:.5rem;margin:1rem 0 1.5rem}}
 nav.scenarios a{{background:{pal.surface};padding:.4rem .8rem;
                  border-radius:.4rem;font-size:.9rem}}
 nav.scenarios a.here{{background:{pal.series[0]};color:#fff}}
 .hero-status{{font-size:2.4rem;font-weight:700;line-height:1.1}}
 .sub{{color:{pal.muted}}}
 .pills{{display:flex;flex-wrap:wrap;gap:.4rem;margin:1rem 0}}
 .pill{{padding:.3rem .7rem;border-radius:.5rem;font-weight:600;
        font-size:.82rem;color:#0b0b0b}}
 .ok{{background:{pal.status['good']};color:#fff}}
 .alarm{{background:{pal.status['critical']};color:#fff}}
 .stale{{background:{pal.status['warning']}}}
 table{{border-collapse:collapse;width:100%;margin:1rem 0;font-size:.93rem}}
 th,td{{text-align:left;padding:.55rem .7rem;
        border-bottom:1px solid {pal.grid};vertical-align:top}}
 th{{color:{pal.muted};font-weight:600;font-size:.82rem;
     text-transform:uppercase;letter-spacing:.04em}}
 code,.mono{{font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:.88em}}
 .panel{{background:{pal.surface};border:1px solid {pal.grid};
         border-radius:.5rem;padding:.9rem 1.1rem;margin:.2rem 0 2rem}}
 .panel dl{{display:grid;grid-template-columns:7.5rem 1fr;gap:.45rem .9rem;
            margin:0}}
 .panel dt{{color:{pal.muted};font-size:.78rem;text-transform:uppercase;
            letter-spacing:.04em;font-weight:600;padding-top:.15rem}}
 .panel dd{{margin:0}}
 .panel .formula{{font-family:ui-monospace,"SF Mono",Menlo,monospace;
                  font-size:.85rem;color:{pal.series[2]};word-break:break-word}}
 footer{{margin:3rem 0 2rem;padding-top:1.2rem;
         border-top:1px solid {pal.grid};color:{pal.muted};font-size:.9rem}}
 @media (max-width:36rem){{.panel dl{{grid-template-columns:1fr;gap:.15rem}}
   .panel dt{{margin-top:.5rem}}}}
"""
    if not branded:
        return base
    return base + f"""
 .front{{padding:3.5rem 0 1rem}}
 .eyebrow{{text-transform:uppercase;letter-spacing:.14em;font-size:.78rem;
           color:{pal.muted};margin:0 0 .5rem}}
 .grad{{background:linear-gradient(100deg,{pal.series[0]},{pal.series[2]} 55%,
        {pal.status['warning']});-webkit-background-clip:text;
        background-clip:text;color:transparent}}
 .cards{{display:grid;gap:.9rem;grid-template-columns:repeat(auto-fit,
         minmax(15rem,1fr));margin:1.5rem 0}}
 .card{{background:{pal.surface};border:1px solid {pal.grid};
        border-radius:.6rem;padding:1.1rem}}
 .card h3{{margin:0 0 .35rem;font-size:1.02rem}}
 .card p{{margin:0;color:{pal.muted};font-size:.9rem}}
"""
```

The mobile rule matters: the panel's two-column `dl` collapses to one column
under 36rem, or the formula column becomes unreadable on a phone.

- [ ] **Step 2: Verify it is syntactically sound before wiring it in**

```bash
PYTHONPATH=src:.venv/lib/python3.12/site-packages python3 -c "
from atri_sangam.dashboard.export import _stylesheet
from atri_sangam.dashboard.palette import palette_for
pal = palette_for('dark')
for branded in (False, True):
    css = _stylesheet(pal, branded)
    assert '{' in css and css.count('{') == css.count('}'), 'unbalanced braces'
    print('branded' if branded else 'plain', len(css), 'chars, braces balanced')
"
```

Expected: two lines, braces balanced. An f-string with CSS is exactly where a
stray unescaped brace hides, so count them before rendering anything.

- [ ] **Step 3: Commit**

```bash
git add src/atri_sangam/dashboard/export.py
git commit -m "style(dashboard): one stylesheet for the demo pages

Borrows the site's own measure and type scale from /mentible — a 64rem
wrap, clamped headings — so the demo stops looking like raw output.

The gradient accent is gated behind a branded flag and used only on the
index. The dashboard design rejects decoration competing with charts,
and the scenario pages are where the charts are."
```

---

### Task 4: The index — front door and terms table

**Files:**
- Modify: `src/atri_sangam/dashboard/export.py` — the index writer inside `export_demo`
- Test: `tests/test_export.py` (extend)

**Interfaces:**
- Consumes: `_stylesheet` (Task 3), `TERMS` (Task 1).

- [ ] **Step 1: Write the failing test**

Append to `tests/test_export.py`:

```python
class TestIndexPage:
    def test_it_carries_the_terms_table(self, tmp_path):
        from atri_sangam.dashboard.docs_registry import TERMS
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "index.html").read_text(encoding="utf-8")
        for term, _expansion, _meaning in TERMS:
            assert term in page, f"{term} missing from the index"

    def test_it_links_every_scenario(self, tmp_path):
        from atri_sangam.dashboard.export import SCENARIOS, export_demo

        export_demo(tmp_path)
        page = (tmp_path / "index.html").read_text(encoding="utf-8")
        for scenario in SCENARIOS:
            assert f'{scenario.replace("_", "-")}.html' in page

    def test_the_replay_banner_comes_before_the_content(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "index.html").read_text(encoding="utf-8")
        assert page.index("recorded replay") < page.index("<h1")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src:.venv/lib/python3.12/site-packages python3 -m pytest tests/test_export.py -k IndexPage -q`
Expected: FAIL — the terms are not on the page yet.

- [ ] **Step 3: Rewrite the index**

Replace the `index.write_text(...)` call inside `export_demo` with:

```python
    terms_rows = "".join(
        f"<tr><td><strong>{term}</strong></td><td>{expansion}</td>"
        f"<td>{meaning}</td></tr>"
        for term, expansion, meaning in TERMS
    )
    cards = "".join(
        f'<a class="card" href="{slug}.html"><h3>{label}</h3>'
        f"<p>{_CAPTIONS[s]}</p></a>"
        for s, slug, label in _NAV
    )
    index = out / "index.html"
    index.write_text(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Atri Sangam — GPS/PNT integrity monitor — demo</title>
<style>{_stylesheet(pal, branded=True)}</style>
</head><body>
<div class="wrap front">
  <p class="banner">{_BANNER}</p>
  <p class="eyebrow">Fixed-site GNSS integrity monitoring</p>
  <h1>Atri Sangam — <span class="grad">the assembly that notices
      when the sky goes dark</span></h1>
  <p class="lede">A GPS receiver cannot audit itself. This monitor cross-checks
     it against references that do not come from the sky — network time,
     cryptographically signed time, radio time, the drift of the local clock —
     and watches for the moment they stop agreeing.</p>

  <h2>Four replays</h2>
  <p class="lede">A healthy site, and the three shapes an attack takes.</p>
  <div class="cards">{cards}</div>

  <h2>Terms used on these pages</h2>
  <table>
    <thead><tr><th>Term</th><th>Stands for</th><th>What it means here</th></tr>
    </thead>
    <tbody>{terms_rows}</tbody>
  </table>

  <footer>
    <a href="{_ABOUT}">About Atri Sangam</a> · source code is private
  </footer>
</div>
</body></html>
""", encoding="utf-8")
```

Add `from .docs_registry import TERMS, doc_for` to the module imports.

- [ ] **Step 4: Verify**

Run: `PYTHONPATH=src:.venv/lib/python3.12/site-packages python3 -m pytest tests/test_export.py -q`
Expected: all pass.

Run: `ruff check .`
Expected: no output.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/dashboard/export.py tests/test_export.py
git commit -m "feat(dashboard): a front door for the demo index

Wordmark, gradient accent and scenario cards, then a terms table
covering every acronym the pages use — GNSS, PNT, NMEA 0183, C/N0,
CUSUM, SNTP, Roughtime, WWVB, holdover, Marzullo, RMC/GGA/GSV.

Each term carries what it stands for and what it means *here*, which is
the column a glossary usually leaves out and the one a reader actually
needs."
```

---

### Task 5: Scenario pages — paragraph and per-chart panels

**Files:**
- Modify: `src/atri_sangam/dashboard/export.py` — `_page_html`
- Test: `tests/test_export.py` (extend)

**Interfaces:**
- Consumes: `_stylesheet` (Task 3), `doc_for` and `DETECTOR_DOCS` (Task 1), `ViewData` from `dashboard/app.py`.

**Drop the now-unused `store` parameter** from `_page_html` while rewriting it.
Everything it used to read — statuses, GPS series, envelope, tolerance — now
arrives on `ViewData`, so the parameter is dead weight and its caller in
`export_demo` must be updated to match.

**Panel order must match chart order.** The figure draws the sangam row first, then one strip per channel in `statuses` order excluding `gps_time_offset`. The panels must follow the same order or they will describe the wrong chart.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_export.py`:

```python
class TestScenarioPanels:
    def test_each_channel_gets_a_panel(self, tmp_path):
        from atri_sangam.dashboard.export import build_demo_store, export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        store, _meta = build_demo_store("clean")
        try:
            for record in store.channel_statuses():
                assert record.channel in page
        finally:
            store.close()
        assert page.count('class="panel"') >= 6

    def test_panels_carry_all_four_fields(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        for label in ("Variable", "Source", "Description", "Formula"):
            assert f"<dt>{label}</dt>" in page

    def test_formulas_appear_as_literal_text(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        assert "gps_utc − local_unix_time" in page
        assert "pstdev(per-satellite C/N₀)" in page

    def test_the_detector_rules_are_explained_once(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        assert "max(S⁺, S⁻) &gt; h" in page or "max(S⁺, S⁻) > h" in page
        assert "max_sample_age_s" in page

    def test_the_opening_paragraph_is_present(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "time-walk.html").read_text(encoding="utf-8")
        assert 'class="lede"' in page
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src:.venv/lib/python3.12/site-packages python3 -m pytest tests/test_export.py -k ScenarioPanels -q`
Expected: FAIL — no panels exist yet.

- [ ] **Step 3: Add the intros and the panel renderer**

In `src/atri_sangam/dashboard/export.py`, add beside `_CAPTIONS`:

```python
_INTROS = {
    "clean": "This is what a healthy fixed site looks like. Every reference "
             "agrees, so the consensus band stays a hairline and GPS sits "
             "inside it. Nothing here alarms — which is the point: a monitor "
             "that cries wolf on a good day is worse than none.",
    "time_walk": "A slow time spoof. GPS is dragged away a few milliseconds "
                 "per second — gently enough that no single reading looks "
                 "wrong. Watch the gap open between the GPS trace and the "
                 "consensus band, and note which detector catches it: the "
                 "step threshold never trips, but CUSUM accumulates the drift "
                 "until it does.",
    "position_jump": "A crude spoof. The reported position leaps away from the "
                     "surveyed antenna, which cannot physically move. The step "
                     "detector fires on the first bad fix, and the time "
                     "channels stay clean — telling you the attack is on "
                     "position, not on the clock.",
    "dropout": "An outage. The receiver goes silent, and silence is the one "
               "thing a line chart cannot show by drawing a line — so the gap "
               "is shaded instead. Jamming looks exactly like this, which is "
               "why absence is treated as an anomaly in its own right rather "
               "than as missing data.",
}


def _panel_html(channel: str) -> str:
    """The variable / source / description / formula block for one chart."""
    doc = doc_for(channel)
    return (
        '<div class="panel"><dl>'
        f"<dt>Variable</dt><dd><code>{doc.variable}</code></dd>"
        f"<dt>Source</dt><dd>{doc.source}</dd>"
        f"<dt>Description</dt><dd>{doc.description}</dd>"
        f'<dt>Formula</dt><dd class="formula">{doc.formula}</dd>'
        "</dl></div>"
    )


def _detectors_html() -> str:
    """The three detector rules, stated once per page."""
    rows = "".join(
        f"<tr><td><strong>{name}</strong></td>"
        f'<td class="mono">{rule}</td><td class="mono">{src}</td></tr>'
        for name, rule, src in DETECTOR_DOCS
    )
    return (
        "<h2>How every channel is judged</h2>"
        "<p class='lede'>The same three detectors run on every channel above. "
        "Thresholds are per channel and are the ones the daemon actually "
        "applied — the dotted bands on each chart are drawn from them.</p>"
        "<table><thead><tr><th>Detector</th><th>Rule</th><th>Source</th></tr>"
        f"</thead><tbody>{rows}</tbody></table>"
    )
```

Add `DETECTOR_DOCS` to the `docs_registry` import.

- [ ] **Step 4: Rewrite `_page_html` to interleave charts and panels**

The figure is one `make_subplots` object, so it cannot be split between panels.
Render the figure first, then the panels in the same order the rows were drawn,
each labelled with its channel so the pairing is unambiguous:

```python
def _page_html(scenario: str, view, meta, pal) -> str:
    """One standalone page: banner, intro, hero, pills, figure, panels, nav."""
    from .figures import last_agreement, worst_status

    statuses = view.statuses
    agreed_at = last_agreement(view.gps, view.envelope, view.tolerance)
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
    nav = "".join(
        f'<a class="{"here" if s == scenario else ""}" href="{slug}.html">'
        f"{label}</a>"
        for s, slug, label in _NAV
    )
    ordered = [CH_GPS_TIME] + [
        s.channel for s in statuses if s.channel != CH_GPS_TIME
    ]
    panels = "".join(
        f"<h3><code>{channel}</code></h3>{_panel_html(channel)}"
        for channel in ordered
    )
    body = view.figure.to_html(
        include_plotlyjs="directory", full_html=False,
        config={"displaylogo": False}, div_id=f"chart-{scenario}",
    )
    title = scenario.replace("_", " ")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Atri Sangam — {title} — demo</title>
<style>{_stylesheet(pal)}</style>
</head><body>
<div class="wrap">
  <p class="banner">{_BANNER}</p>
  <nav class="scenarios">{nav}<a href="index.html">Index</a></nav>
  <h1>{title}</h1>
  <p class="lede">{_INTROS[scenario]}</p>

  <div class="hero-status" style="color:{pal.status[_STATUS_ROLE[worst]]}">
    {worst.upper()}</div>
  <p class="sub">{agreement}</p>
  <div class="pills">{pills}</div>

  {body}

  <h2>What each chart shows</h2>
  <p class="lede">Every formula below is the one the code runs, with its
     source location. Thresholds are not repeated here — they come from the
     daemon's own published settings.</p>
  {panels}

  {_detectors_html()}

  <footer><a href="{_ABOUT}">About Atri Sangam</a> ·
    <a href="index.html">All four replays</a> · source code is private
  </footer>
</div>
</body></html>
"""
```

Add to the module imports:

```python
from ..models import CH_GPS_TIME
from .app import _STATUS_ROLE
```

`_STATUS_ROLE` is imported, not copied. Two copies of a status mapping is
exactly how the viewer/engine divergence started, and this one is four entries —
small enough to duplicate carelessly, which is the danger. The module-level
import is safe: `app.py` imports Plotly lazily inside its functions, so nothing
pulls the extra at import time, and `app.py` does not import `export.py`, so
there is no cycle.

- [ ] **Step 5: Verify**

Run: `PYTHONPATH=src:.venv/lib/python3.12/site-packages python3 -m pytest tests/test_export.py -q`
Expected: all pass.

Run: `PYTHONPATH=src python3 -m pytest -q` and `ruff check .`
Expected: 374+ passed with the export tests skipped; ruff silent.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/dashboard/export.py tests/test_export.py
git commit -m "feat(dashboard): explain every chart on the scenario pages

An opening paragraph naming what the replay does and what to watch, then
a variable/source/description/formula panel per channel, then the three
detector rules stated once.

Panels follow the same order the figure draws its rows, so the pairing
is unambiguous, and each is headed by its channel name.

Formulas are the ones the code runs, with source locations. Thresholds
are not repeated: they come from the daemon's published settings, and a
second copy could drift."
```

---

### Task 6: Look at it

**Files:** none — verification only.

- [ ] **Step 1: Export and serve**

```bash
cd /home/sivam/Documents/code/projects/AIStuff/STEM_studybuddy/atri-sangam
rm -rf /tmp/atri-demo2
PYTHONPATH=src:.venv/lib/python3.12/site-packages python3 -c \
  "from atri_sangam.dashboard.export import main; main(['--out','/tmp/atri-demo2'])"
python3 -m http.server 8101 --directory /tmp/atri-demo2
```

- [ ] **Step 2: Check the index**

Open `http://localhost:8101/`. Expected: replay banner first; gradient headline;
four scenario cards in a responsive grid; the terms table readable with three
columns; footer links work.

- [ ] **Step 3: Check a scenario page**

Open `time-walk.html`. Expected: banner, nav with the current page marked,
intro paragraph, hero verdict, pills, the chart, then one panel per channel with
all four rows, then the detector table. Confirm the panel order matches the
chart row order — GPS first, then the strips as drawn.

- [ ] **Step 4: Check it at phone width**

Resize to ~380px. Expected: the panel's two-column layout collapses to one, the
terms table stays readable, nothing overflows horizontally, and the chart
scrolls rather than pushing the page wide.

- [ ] **Step 5: Judge the length honestly**

Six panels roughly doubles each page. If the result reads as documentation with
charts embedded rather than charts with documentation attached, say so and
switch the panels to `<details>` — the spec names that as the fallback. Record
which it was.

- [ ] **Step 6: Push and open a PR**

```bash
PYTHONPATH=src python3 -m pytest -q && ruff check .
git push -u origin feat/demo-page-layout
```

**Do NOT merge, and do NOT publish into `mambakkam-net`.** Publishing is a
separate operator decision, because merging there deploys the live site.

---

## Not in this plan

- Publishing the regenerated demo into `mambakkam-net/public/demos/atri-sangam/`.
  That is the operator's call; the commands are in the previous cycle's PR.
- Restyling `/work/atri-sangam`, which is Astro content and already consistent.
- Any change to the charts themselves.
- The mypy `--strict` cycle: 90 errors across 15 files, 30 of 45 already passing.
