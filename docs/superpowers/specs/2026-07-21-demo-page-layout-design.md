# Demo page layout and channel documentation — design

**Date:** 2026-07-21
**Status:** approved
**Builds on:** `2026-07-21-public-demo-export-design.md` (the pages) and
`2026-07-21-dashboard-visual-design.md` (the charts).

## Problem

The published demo at `mambakkam.net/demos/atri-sangam/` works but reads as raw
output. Three gaps:

1. **The layout is unstyled** next to the rest of the site. `/mentible` is a
   967-line hand-built page with a considered visual language — wordmark,
   gradient accent, sectioned rhythm, a wrap container, a generous type scale.
   The demo has none of it.
2. **The index assumes vocabulary the reader may not have.** GNSS, PNT, C/N₀,
   CUSUM, Marzullo, Roughtime, WWVB, RMC/GGA/GSV all appear with no definition.
3. **The charts are unexplained.** A strip labelled `holdover_residual` tells a
   visitor nothing about where the number came from or how it is computed.

## The tension this resolves

`/mentible`'s aurora blobs and gradient headline are decoration. The dashboard
visual-design spec explicitly rejects decoration — *"the drama is the
phenomenon, never an effect"* — a principle taken from surveying SWPC,
earth.nullschool, the IRIS helicorder and GPSPATRON.

Both hold if the split is by **purpose**: the index is a front door for someone
deciding whether to look; the scenario pages are instruments for someone
reading data. The index gets the branded treatment. The scenario pages take
`/mentible`'s typography, spacing and container widths but keep the instrument
surface, so nothing competes with the charts.

## Design

### 1. Channel documentation is a registry with a completeness test

New `src/atri_sangam/dashboard/docs_registry.py`, Plotly-free like `figures.py`
and `palette.py`. Each entry carries four fields:

```python
@dataclass(frozen=True, slots=True)
class ChannelDoc:
    variable: str      # channel name and unit
    source: str        # where the number physically comes from
    description: str   # what it means, and what moves it
    formula: str       # as implemented, not as idealised
```

Lookup mirrors `MonitorConfig.detector_for`: an exact match first, then the
`*_cn0_spread` suffix, so `glonass_cn0_spread` resolves without enumerating
every constellation. That suffix rule is not optional — the demo renders
`glonass_cn0_spread` today.

**A test asserts every channel the demo emits has an entry.** Documentation that
can silently fall behind the code is the same failure as a critique that says a
runner does not exist; the test is what makes it noticeable.

Thresholds are deliberately **not** duplicated into the registry. They are
already published by the daemon and read from the store, so a panel shows the
enforced numbers rather than a second copy that can drift.

### 2. Formulas are taken from the code

Every formula was read out of source, with the location recorded so it can be
re-checked:

| Channel | Formula | Source |
|---|---|---|
| `gps_time_offset` | `gps_utc − local_unix_time` | `collectors/gps.py:54` |
| `gps_position_error` | `haversine_m(fix, surveyed site)` | `collectors/gps.py:55`, `geo.py:10` |
| `<constellation>_cn0_spread` | `pstdev(per-SV C/N₀)` | `collectors/cn0.py:106` |
| `ntp_time_offset` | `((t2 − t1) + (t3 − t4)) / 2` | `collectors/ntp.py:153` |
| `ntp_consensus_spread` | `max(abs(oᵢ − consensus))` | `collectors/ntp_consensus.py:111` |
| `roughtime_time_offset` | `verified_midpoint − local_unix_time` | `collectors/roughtime.py` |
| `holdover_residual` | `observed_offset − predict(t)` | `collectors/holdover.py:74` |

And the three detectors, which every strip shares:

| Detector | Rule | Source |
|---|---|---|
| step | alarm iff `abs(x − target) > threshold` | `discrepancy/step.py:31` |
| CUSUM | `S⁺ = max(0, S⁺ + (x − target − k))`, `S⁻ = max(0, S⁻ + (target − x − k))`; alarm iff `max(S⁺, S⁻) > h`, then reset | `discrepancy/cusum.py:55-58` |
| staleness | alarm iff `now − last_sample.timestamp > max_sample_age_s` | `discrepancy/engine.py:126` |

### 3. Index page

Branded front door: wordmark, gradient accent, sectioned rhythm, the four
scenario cards each with its one-line story, then a **terms table** covering
GNSS, PNT, NMEA 0183, C/N₀, CUSUM, SNTP/NTP, Roughtime, WWVB, holdover,
Marzullo, and the RMC/GGA/GSV sentence types — each with what it stands for and
what it means *here*, which is the column a glossary usually omits.

The replay banner stays first, above everything.

### 4. Scenario pages

An opening paragraph naming what this replay does and what to watch for, then
beneath **each** chart a four-row panel:

> **Variable** `gps_time_offset` — seconds
> **Source** `$GPRMC` sentence time field vs the receiving host's clock
> **Description** How far GPS-reported UTC sits from local time. A spoof moves
> this; the independent references do not follow.
> **Formula** `gps_time_offset = gps_utc − local_unix_time`

Panels sit directly under the strip they explain, so the shape and its
explanation are read together. Formulas render as plain monospace text — no
KaTeX, no new dependency, consistent with a page that self-hosts its only
runtime.

All four pages currently render the same six channels: `gps_time_offset`,
`gps_position_error`, `gps_cn0_spread`, `glonass_cn0_spread`,
`ntp_time_offset`, `roughtime_time_offset`.

### 5. Shared layout language

A wrap container, `/mentible`'s type scale, section rhythm and font stack across
all five pages. The index adds the gradient accent; the scenario pages do not.

## Known cost

The panels roughly double each scenario page's length — five strips plus the
sangam row means six panels. If the result reads as documentation with charts
embedded rather than charts with documentation attached, the fix is collapsible
panels, and that decision is better made after seeing one rendered than
predicted here.

## Testing

- Every channel the demo emits resolves to a `ChannelDoc`, including
  `glonass_cn0_spread` via the suffix rule.
- An unknown channel raises rather than rendering an empty panel.
- Each scenario page contains a panel for each of its channels.
- The index contains the terms table and every acronym it promises.
- Formulas appear as literal text — no unrendered markup.
- The replay banner still appears on every page.
- Exports remain byte-stable across runs.

## Out of scope

- Restyling `/work/atri-sangam`, which is Astro content and already consistent
  with the site.
- Any change to the charts themselves. This is layout and prose around figures
  that are already approved.
- The deferred dashboard items — UI window control, table view, texture fill.
