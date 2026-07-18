# Project Context

## Purpose

Atri Sangam is a fixed-site GPS/PNT integrity monitor. It does not replace
GPS; it detects when GPS is degraded, jammed, or spoofed by cross-checking
GPS-reported time and position against independent channels (NTP, local
clock holdover, celestial prediction) and raising explainable alarms.

## Tech Stack

- Python >= 3.10, standard library only in the core (degraded-environment
  requirement). Optional extras: Dash/Plotly for the dashboard.
- SQLite for persistence (migration path to TimescaleDB behind the same
  interface).
- pytest for testing.

## Project Conventions

### Code Style

- `src/` layout; one capability per subpackage.
- Frozen dataclasses for all value objects and configuration; validation in
  `__post_init__` raising typed exceptions.
- Google-style docstrings on every public symbol, including `Raises:`
  sections. Module docstrings reference the governing spec file.

### Architecture Patterns

- Collectors are pure transformers (sentence/packet in, `Sample` out); I/O
  loops are thin shells around them.
- All external dependencies of a component (sockets, clocks, stores) are
  constructor-injected so tests can substitute deterministic fakes.
- Channels are plain strings; the engine auto-registers unknown channels
  with a fallback detector bundle so third parties can add channels without
  modifying this package.

### Testing Strategy

- Unit tier: parsers, detectors, models — deterministic, no I/O.
- Integration tier: simulator -> collector -> engine -> store, asserting the
  project's core promises (no false alarms on clean data; each attack class
  caught by its intended detector).
- All randomness is seeded. All network interaction is faked. Mock data
  lives in `tests/fixtures/` and in the deterministic simulator.

### Git Workflow

- `main` is protected; changes land via PR with CI green.
- Numerical behaviour is part of the public contract: changing a default
  threshold or an astronomy constant is a breaking change under SemVer even
  when no API signature changes.

## Domain Context

- "Channel": one scalar residual stream (e.g. `gps_time_offset`).
- "Residual": observed value minus what a trusted reference predicts.
- Step detectors catch jumps (jamming, crude spoofing); CUSUM detectors
  catch slow walks; staleness checks catch silence (outage/jamming).
- Precision hierarchy: GPS ns > radio time ms > celestial observation s.
  The mission is anomaly detection, not replacing GPS timing precision.

## Important Constraints

- Core must run air-gapped: no mandatory network or third-party packages.
- Every alarm must carry provenance (channel, detector, value, threshold).
- No fabricated data: when a channel fails, the failure propagates and
  staleness logic covers the gap.

## External Dependencies

- Optional: `dash`, `plotly` (dashboard extra); `pytest` (dev extra).
