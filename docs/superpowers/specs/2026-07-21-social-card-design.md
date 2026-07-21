# Social card for the public demo — design

**Date:** 2026-07-21
**Status:** approved
**Builds on:** `2026-07-21-public-demo-export-design.md` (the export) and
`2026-07-21-demo-page-layout-design.md` (the pages).

## Problem

`https://mambakkam.net/demos/atri-sangam/` posted to a social platform renders
as a bare URL. The site's Astro pages already emit a full card — `/mentible`
carries `og:title`, `og:description`, `og:image` (1200×628) and
`twitter:card=summary_large_image` — but the demo pages are static files under
`public/`, written by `export.py`, and never pass through the Astro layout.
Nginx serves them verbatim, so they carry no Open Graph tags at all.

## Constraints this design answers to

1. **`export.py` emits only relative links today**, which is what makes its
   output portable and testable. `og:image` and `og:url` must be absolute.
2. **Pillow is not a dependency.** On the development machine it resolves to
   `/usr/lib/python3/dist-packages/PIL` — the system apt package, not the
   virtualenv. Code that assumes it is present works on one box and nowhere
   else.
3. **Social platforms cache scraped images aggressively.** Overwriting an image
   in place does not invalidate what X, LinkedIn or Facebook already hold.
4. **CI has no browser and no image library**, and should not need either to
   verify the card is correct.

## Design

### 1. The card is a committed asset, not a build product

Generation lives in a new `src/atri_sangam/dashboard/og_card.py`. `export.py`
only **copies** the finished PNG into the output directory, exactly as
`_copy_plotly_runtime` already copies `plotly.min.js`.

This keeps Pillow off the export path entirely: exporting the demo, and every
test that exercises it, needs nothing new. The extra is required only when the
card design itself changes, which is rare and always a deliberate act.

- New optional extra: `og = ["pillow>=10"]`, alongside `dashboard`,
  `roughtime`, `serial`, `gpio`, `timescale`.
- New script: `atri-sangam-og-card = "atri_sangam.dashboard.og_card:main"`.
- Committed asset: `src/atri_sangam/dashboard/assets/og-card-v1.png`.

### 2. The filename carries a version

`og-card-v1.png`, never `og-card.png`. Platforms cache by URL and hold scraped
images for a long time; replacing the bytes at a stable path leaves the old
card in circulation indefinitely. Bumping the filename is the only reliable
invalidation, so the version is part of the design rather than an afterthought.

### 3. `--base-url`, or no tags at all

`export.py` gains `--base-url` (for example `https://mambakkam.net`). Given, it
emits the Open Graph block on all five pages and copies the card. Omitted, the
export behaves exactly as it does now and stays host-neutral.

**If `--base-url` is given and the card asset is missing, `main` raises.** A
silently omitted meta tag would look identical to a working export while
producing bare links — the same class of failure as a critique that describes
code which no longer exists.

### 4. Tags, and where their text comes from

Per page, with no new prose written for the purpose:

| Tag | Source |
|---|---|
| `og:title` | `_NAV` label — `Atri Sangam — Time Walk — demo`. The index reuses its own `<title>`, `Atri Sangam — GPS/PNT integrity monitor — demo`. |
| `og:description` | `_INTROS[scenario]`, truncated at a sentence boundary. The index truncates its existing `.lede` paragraph the same way. |
| `og:url` | `base_url` + page path |
| `og:type` | `website` |
| `og:image` | `base_url` + `/demos/atri-sangam/og-card-v1.png` |
| `og:image:width` / `:height` | `1200` / `630` |
| `og:image:alt` | fixed description of the card |
| `og:site_name` | `Mambakkam` |
| `twitter:card` | `summary_large_image` |

The `_INTROS` strings run 300–400 characters; `og:description` truncates near
200 in most clients. Rather than author a second, shorter set — which would
drift from the first, the exact failure `docs_registry.py` exists to prevent —
a `_short(text, limit=200)` helper accumulates whole sentences while they fit,
and falls back to a word-boundary cut with an ellipsis if even the first
sentence is too long. One source of truth, mechanically derived.

The index's lede is currently an inline literal inside the page f-string. It is
lifted to a module constant `_LEDE` and interpolated, so the visible paragraph
and the card description are the same string rather than two copies.

`og:image:alt` is set. The site's own Astro pages do not set it.

### 5. The image

1200×630 (1.905:1, inside the 1.91:1 the platforms expect). Drawn on the
**dark** palette — the instrument surface, and what reads best as a thumbnail
against both light and dark feeds.

Layout, with a 60px safe margin on all sides so platform cropping cannot eat
content:

```
┌────────────────────────────────────────────┐
│ ATRI SANGAM              GPS/PNT integrity │
│                                            │
│   ╭─────────╮                              │
│  ─╯         ╰──────────  gps ▁▁▁▁▁███████  │
│  ─────────────────────   ntp ▁▁▁▁▁▁▁▁▁▁▁▁  │
│                          rt  ▁▁▁▁▁▁▁▁▁▁▁▁  │
│                                            │
│ When the sky disagrees with everything else│
│ mambakkam.net/demos/atri-sangam    ● ALARM │
└────────────────────────────────────────────┘
```

- **Colours are imported from `palette.py`**, never redeclared. Page `#0d0d0d`,
  chart surface `#1a1a19`, ink `#ffffff`, muted `#898781`, series
  `#3987e5` / `#d95926` / `#199e70`, alarm dot `status["critical"]` `#d03b3b`.
  That palette was produced by the validator; re-picking values by eye here
  would silently opt out of it.
- **The trace is real data.** `build_demo_store("time_walk", seed=7)` is
  seeded, so it is reproducible. The card shows the product's actual output,
  not an illustration of it.

  The scenario is `time_walk`, not `position_jump`. Measured on the real
  stores: under `position_jump`, `gps_time_offset` is flat at `+0.0000` for all
  180 samples — that attack is on position, and the time channels stay clean by
  design, so a time chart of it would be three flat lines saying nothing. Under
  `time_walk`, `gps_time_offset` climbs `0 → +0.33 s` while `ntp_time_offset`
  and `roughtime_time_offset` stay inside `±0.0027 s`. On a shared axis the two
  references read as flat while GPS walks away, which is both the picture in the
  sketch and the product's actual claim: the sky is checked against references
  that do not come from it.
- **Drawn at 2× (2400×1260) and downsampled with LANCZOS**, because Pillow's
  primitives do not antialias. Thin marks are the house style and jagged ones
  would look like a rendering fault.
- **Fonts are resolved from a search list** of DejaVu and Liberation paths, and
  **raise if none match**. Pillow's `load_default()` is a bitmap face that
  would silently produce an unusable card.

### 6. Verification without Pillow

The committed card's dimensions are read straight from the PNG **IHDR chunk**
using `struct` — about eight lines of standard library. CI therefore asserts
the asset is genuinely 1200×630 and a valid PNG without installing anything.

Generation tests use `pytest.importorskip("PIL")`, matching the existing
`importorskip("plotly")` pattern, so they run where the extra is installed and
skip cleanly where it is not.

## Testing

- The card asset exists, begins with the PNG signature, and its IHDR reports
  1200×630 — all via `struct`, no extra required.
- Regenerating the card twice produces identical bytes.
- `_short` keeps whole sentences, stays under the limit, and word-truncates a
  single over-long sentence with an ellipsis.
- Every `_INTROS` entry yields a description under 200 characters.
- With `--base-url`, each of the five pages carries `og:title`, `og:url`,
  `og:image`, `og:image:alt` and `twitter:card`, and the URLs are absolute.
- With `--base-url`, the card is copied into the output directory.
- Without `--base-url`, no page contains `og:` — the current behaviour is
  preserved exactly.
- With `--base-url` and the asset removed, `main` raises rather than writing
  pages with a dangling image reference.
- Each scenario page's `og:title` and `og:description` are its own, not the
  index's.
- Exports remain byte-stable across runs.

## Out of scope

- Adding `og:image:alt` to the site's Astro pages. Worth doing; a separate
  change in a separate repo.
- Per-scenario card images. One shared image, four distinct sets of tags.
- Changing the pages' visible layout. This adds `<head>` metadata and one
  copied file.
