# Public demo export — design

**Date:** 2026-07-21
**Status:** approved
**Consumes:** `2026-07-21-dashboard-visual-design.md`, whose non-goals state that
"the demo is a static export of **these same Plotly figures** — one
implementation, no drift."

## Problem

The dashboard now has a designed view worth showing publicly, and the product
page at `mambakkam.net/work/atri-sangam` has nothing to link to. Two obstacles
stand between here and a demo.

**Dash is a server.** Mentible's precedent does not transfer: its demo is a
static Expo export *plus* a FastAPI backend proxied at `/mentible-api/` on the
VPS, because Mentible genuinely needs one. Standing up a Dash container would
add a process, an attack surface and ongoing ops for a view whose data is a
finished replay.

**The demo has no consensus band.** `run_scenario` produces GPS and C/N₀
channels only; `holdover_residual` is derived in `Monitor`, which the demo path
does not use, and NTP/Roughtime/WWVB are opt-in. A naive export would showcase
the empty-state message instead of the centrepiece.

## Design

### 1. One figure builder, two presentations

The figure is currently constructed inside the Dash callback, so a static
exporter would have to rebuild it — the precise duplication that produced the
diverged status models this project already paid to fix.

Extract `build_figure(store, window_s, mode) -> go.Figure` from the callback.
The live dashboard calls it; the exporter calls it. Neither owns a second copy.

The hero and pills need no equivalent: they already come from pure, Plotly-free
functions (`worst_status`, `last_agreement`, `palette_for`), so the exporter
renders them as plain HTML from the same computation rather than as Dash
components.

This refactor is worth having independently. A callback that both fetches and
renders is why the render path sits under `# pragma: no cover`; splitting it
makes the live view's figure testable for the first time.

### 2. Demo data: composition, not new machinery

`compare.py` already ingests synthetic `ntp_time_offset` and
`roughtime_time_offset` beside simulated GPS, via `_honest_ntp(rng)` — "an
honest NTP reference: offset ~0, independent of the GPS spoof". Seeded, offline,
and under a spoof GPS diverges while the references hold flat.

The exporter composes what exists:

1. `run_scenario(name, store=store)` — the simulated GPS pipeline
2. Ingest `ntp_time_offset` and `roughtime_time_offset` from `_honest_ntp`
3. Publish status and thresholds with `StatusPublisher`, as `build_demo` does
4. `build_figure(...)` → `write_html(include_plotlyjs="directory")`

Two independent references plus GPS produce a band that is a hairline on `clean`
and fans open on `time_walk` — the product's argument, visible in one flip
between two pages. No network at build time, deterministic by seed.

### 3. Four pages, one shared runtime

```
public/demos/atri-sangam/
  index.html          nav + what this is
  clean.html          hairline band, everything green
  time-walk.html      band fans open; CUSUM catches what a threshold misses
  position-jump.html  step alarm on gps_position_error
  dropout.html        staleness shading — the outage
  plotly.min.js       4.85 MB, shared by all four
```

`include_plotlyjs="directory"` writes one shared `plotly.min.js` and leaves each
page at ~7.5 KB. Self-hosted deliberately: a CDN would make every visitor
request a third party to view a product page, on a site that declines
non-essential cookies, and would break the demo if the CDN did. Inlining instead
would commit ~19 MB of near-duplicate JavaScript.

Each page carries the hero line, the status pills, the figure, a one-sentence
caption naming what to look at, a nav strip across the four scenarios, and a
link back to `/work/atri-sangam`.

### 4. Delivery follows the Mentible precedent

Generated in `atri-sangam` by a new console script,
`atri-sangam-export-demo --out <dir>`. The output is committed into
`mambakkam-net/public/demos/atri-sangam/` with a
`deploy(atri-sangam): publish demo from main@<sha>` commit, the same shape as
the existing `deploy(mentible)` commits.

Astro copies `public/` into `dist/`, so **no nginx rule is required** — these
are plain static files, unlike Mentible's SPA which needs a history fallback.
The generated assets join `.prettierignore` and the eslint ignore list, as the
Mentible export already does.

### 5. It must say what it is

Every page carries a banner: **a recorded replay of simulated data, not a live
installation.** The site has a standing rule against present-tense overselling,
and this is a monitor with no receiver attached — precisely the claim that could
mislead a reader who skims.

## What static export costs, and what it does not

Polling is lost. **All Plotly interactivity survives** — hover, zoom, pan, the
unified crosshair across strips. Since the demo replays a finished dataset,
polling was theatre; everything that lets a visitor interrogate the data is
client-side and unaffected.

## Testing

- `build_figure` produces the same trace count for the same store whether called
  by the exporter or the callback path.
- The exporter writes exactly the five HTML files and one `plotly.min.js`.
- Each generated page references `plotly.min.js` relatively, never an absolute
  local path and never a CDN URL.
- Each page contains the replay banner text.
- The `clean` export contains a consensus band trace; a store with no
  independent references produces the empty-state annotation instead.
- Exports are byte-stable across runs given the same seed, so a rebuild produces
  no spurious diff.

## Out of scope

- Running Dash on the VPS. Considered and rejected above.
- Live data of any kind. The demo replays; a real installation is what the
  daemon is for.
- The deferred dashboard items — UI window control, table view, texture fill.
  They are absent from the live view, so they are absent here.
