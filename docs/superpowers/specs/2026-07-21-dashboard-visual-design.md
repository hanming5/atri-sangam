# Dashboard visual design — "the assembly deliberating"

**Date:** 2026-07-21
**Status:** approved
**Depends on:** `2026-07-21-dashboard-status-publishing-design.md`. The threshold
bands and the STALE shading below are only possible once the daemon publishes
`channel_thresholds` and `channel_status`. Do not implement this first.

## Problem

The dashboard is functional and plain. It is also the surface a public demo on
mambakkam.net will showcase, and the surface a GNSS or critical-infrastructure
reader will use to judge whether this project understands its domain. It needs a
deliberate visual design — one that is dramatic without being decorative.

## What comparable scientific-data publishers actually do

Surveyed 2026-07-21:

| Source | Device | Why it works |
|---|---|---|
| [SWPC Real-Time Solar Wind](https://www.spaceweather.gov/products/real-time-solar-wind) | Six stacked strips on one shared time axis; threshold shading (`Bz < −5 nT`); 27-day recurrence overlay; shift-click series isolation; resolution-adaptive min/max shading | The shading **is** the rule. The threshold is drawn, not annotated |
| [earth.nullschool.net](https://earth.nullschool.net/about) | Animated particle streamlines over a globe | Renders an **invisible field tangible**. The beauty is the physics |
| [IRIS Station Monitor](https://www.iris.edu/hq/inclass/software-web-app/station_monitor) helicorder | Drum trace, hours per row | A flat quiet baseline makes the event **enormous by contrast**. Silence is the setup |
| [GPSPATRON GP-Cloud](https://gpspatron.com/gp-cloud/) | RF spectrogram + waterfall, per-constellation C/N₀, satellite heat maps, alarm list with drill-down | Nearest competitor. Leads with the **alarm list**, not the plot |
| [USGS Latest Earthquakes](https://earthquake.usgs.gov/earthquakes/map/) | Magnitude→size, recency→color, list bound to map | Two encodings. No third |

**The principle, and this design's single constraint: in every one of them the
drama is the phenomenon, never an effect.** No glow, no gradients, no motion for
its own sake. Anything added here must be something the data is actually doing.

## The phenomenon to dramatise

Atri Sangam's subject is **agreement collapsing**. At a healthy site the
independent references lie on top of each other. Under spoofing they fan apart.
That fan already exists in the persisted data; it has simply never been drawn.

## Design

### 1. Hero — a stat tile, not a chart

Worst current channel status, plus **time since the channels last agreed**. Per
the form heuristic, a single headline value is not a plot. This is also the
number an operator actually wants first, and the one GPSPATRON leads with.

### 2. The sangam plot

GPS time offset drawn against a **consensus envelope**: a shaded band spanning
min→max of the independent time references, with their median as a line.

- Healthy site: the band is a hairline and GPS sits inside it.
- Spoofing: the band fans open, or GPS departs it. The drama is the geometry.

Three marks total — see §4 for why that number is a hard cap, not a preference.

### 3. Stacked strips, one shared time axis

SWPC's layout: strips below the sangam plot, sharing one x-axis and one
crosshair. **Grouped by unit so no strip ever carries two scales** — the
never-a-dual-axis rule:

| Strip | Unit | Series |
|---|---|---|
| Each independent reference | seconds | 1 each (own strip) |
| Position error | metres | 1 |
| C/N₀ spread | dB-Hz | 1 per constellation |
| Roughtime verify failures | count | 1 |

A single-series strip needs no legend — the title names it.

### 4. Colour — computed, not chosen

Slots from the reference categorical palette. Validated with
`scripts/validate_palette.js`; results as run on 2026-07-21:

| Configuration | Light | Dark |
|---|---|---|
| 3 series, `--pairs all` | **PASS** — CVD ΔE 9.2, normal-vision 24.0 | **PASS** — CVD ΔE 9.4, normal-vision 20.9, all ≥3:1 |
| 5 series, adjacent | PASS | **PASS** — all ≥3:1 |
| **5 series, `--pairs all`** | **FAIL** — normal-vision ΔE **12.9**, below the 15 floor | — |

**The 5-series failure is load-bearing.** Overlaid time references cross each
other constantly, so all-pairs is the honest pairlist for the sangam plot, and at
five series magenta↔orange measure ΔE 12.9 — indistinguishable **with full colour
vision**. Secondary encoding does not excuse a normal-vision failure.

Hence the design above: cap the overlay at three marks (GPS, consensus median,
envelope band) and give every individual reference its own single-series strip.
Small multiples were the better structure regardless; the validator proved it
rather than suggested it.

Dark is the primary mode — it passes contrast cleanly at both 3 and 5 slots, and
it suits the instrument idiom. It is a **selected** mode with its own steps from
the same ramps, not an automatic inversion. Light mode carries one WARN (aqua at
2.74:1 on the light surface), which **obligates** visible direct labels or the
table view; it is not dismissable.

Status colours (`good` / `warning` / `serious` / `critical`) stay reserved, never
reused as a series hue, and always ship with an icon and label so state is never
carried by colour alone.

### 5. Three drama devices, each data-faithful

1. **Threshold bands** drawn from published `channel_thresholds` — SWPC's
   shading pattern, and now provably the enforced numbers.
2. **Staleness as a shaded gap** — the helicorder move: absence rendered as
   presence. This is what finally makes the STALE state visible.
3. **Alarm markers shaped by detector** — step / CUSUM / staleness distinct at
   ≥8px, so all three layers are legible without persisting the CUSUM
   accumulator.

### 6. Interaction

Shared crosshair plus tooltip across all strips (an HTML/SVG chart is
interactive by default). Window control in one row above the charts. Legend
present wherever ≥2 series share a plot, with direct labels.

### 7. Accessibility

Legend for ≥2 series; direct labels; a table view of the current window; texture
fill available for the CVD, print, and `forced-colors` cases; both modes
validated against their own surfaces.

## Non-goals

- Motion, glow, phosphor traces, sonification. Rejected on the survey's own
  principle, and animation on a monitoring surface is a known fatigue problem.
- A second implementation for the public demo. The demo is a static export of
  **these same Plotly figures** — one implementation, no drift. Two
  implementations of one view is precisely how the status models diverged.
- Maps and RF spectrograms (GPSPATRON territory). Atri Sangam is single-site and
  has no RF front end.

## Testing

Visual work is not unit-testable, so the checks are structural:

- The palette validator re-run in CI, or its results pinned in this doc and
  re-run on any palette change.
- Figure-construction functions are pure (config + records → figure spec) and
  unit-tested on their inputs: correct band bounds, correct marker shape per
  detector, correct threshold values sourced from `channel_thresholds`.
- The Dash callback stays `# pragma: no cover`.
- Render and look at it — the validator checks colour, not layout. Screenshot
  each scenario from the simulator and eyeball for collisions and overflow.

## Follow-on

The public demo surface on mambakkam.net is a separate design cycle. It consumes
this one by exporting these figures statically; the demo's hosting model is the
open question there, since Dash is a server and Mentible's static-export
precedent does not transfer directly.
