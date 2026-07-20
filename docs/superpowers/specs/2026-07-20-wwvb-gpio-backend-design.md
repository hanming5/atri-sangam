# WWVB GPIO backend — design

**Date:** 2026-07-20
**Status:** approved

## Problem

The WWVB channel decodes a `(timestamp, is_low)` envelope-edge stream
(`WwvbCaptureReceiver`), but the only edge source today is `EdgeRecordSource`,
which reads `"<ts> <0|1>"` text records from a file/FIFO. Driving it from real
hardware requires an *external* script that reads a GPIO pin and writes those
records. There is no first-class backend that reads the receiver module's
demodulated envelope directly off a GPIO line.

## Goal

Add a GPIO edge source that reads a WWVB module's envelope pin directly and
yields the same `(timestamp, is_low)` stream the existing receiver consumes —
so no external bridge script is needed. Optional (`[gpio]` extra), fail-fast on
misconfiguration, and offline-testable via an injected reader.

## Non-goals

- Changing the decoder/receiver. The GPIO source is a drop-in alternative edge
  source; `WwvbCaptureReceiver` is untouched.
- Supporting multiple GPIO libraries. One backend, libgpiod v2.
- Software debounce/glitch filtering. The decoder already resyncs on bad pulse
  widths; a glitch filter can come later if a real deployment needs it.

## Design

### Edge source (`collectors/wwvb_gpio.py`)

`GpioEdgeSource(chip, line, *, invert=False, reader=None)` implements the edge
source interface `WwvbCaptureReceiver` expects — `edges() -> Iterator[(ts,
is_low)]` and `close()`.

- Envelope mapping: a **falling** pin edge is carrier reduced (top of second) →
  `is_low=True`; a **rising** edge → `is_low=False`. `invert=True` flips this for
  modules whose output polarity is opposite.
- `reader`: an injectable object with `events() -> Iterator[(ts_seconds,
  is_rising)]` and `close()`. Tests inject a fake; production uses the
  libgpiod-backed reader below.

### libgpiod v2 reader (`_GpiodReader`, lazy)

Resolved only when no `reader` is injected. Imports `gpiod` (raising
`ConfigError` with an actionable message if the `[gpio]` extra is absent) and
requests `line` on `chip` for both-edge events with **`event_clock =
REALTIME`** — the reading's on-time reference must be wall-clock, because
`wwvb_time_offset = decoded_UTC - local_reference`; a monotonic clock would make
the offset meaningless. `events()` blocks in `read_edge_events()` and yields
`(event.timestamp_ns / 1e9, event.event_type == RISING_EDGE)`.

### Fail-fast

Resolving the reader (import + line request) happens at `GpioEdgeSource`
construction, so a missing extra or an unavailable chip/line fails at daemon
startup, not mid-run — mirroring the Roughtime trust-anchor resolution. An
injected `reader` bypasses resolution entirely.

### Packaging

New optional extra: `gpio = ["gpiod>=2.1"]`. Core stays standard-library only.

### Runner wiring (`runner/cli.py`)

New arguments:

- `--wwvb-gpio-chip` (default `/dev/gpiochip0`),
- `--wwvb-gpio-line INT` (its presence enables the GPIO backend),
- `--wwvb-gpio-invert` (flag).

`--wwvb-gpio-line` and `--wwvb-edge-source` are **mutually exclusive** →
`ConfigError` if both are given. When the GPIO line is set, build
`WwvbCollector(WwvbCaptureReceiver(GpioEdgeSource(chip, line, invert=...)))`;
otherwise the existing edge-source path (or WWVB disabled) is unchanged.

## Data flow

```
WWVB module envelope --> GPIO line --> _GpiodReader.events() (ts, is_rising)
                                          |
                        GpioEdgeSource.edges() -> (ts, is_low)   [same as EdgeRecordSource]
                                          |
                        WwvbCaptureReceiver.read() -> WwvbReading -> wwvb_time_offset
```

## Testing (TDD, offline; `gpiod` absent in CI)

- `GpioEdgeSource` with an injected fake reader: `(ts, is_rising)` maps to
  `(ts, is_low)` correctly; `invert` flips the polarity; `close()` closes the
  reader.
- End-to-end: a synthetic full WWVB minute (reuse `encode_frame`/`edges_for`
  from the existing WWVB capture tests, converted to raw `(ts, is_rising)`) fed
  through a fake reader → `GpioEdgeSource` → `WwvbCaptureReceiver.read()` decodes
  the expected reading with its wall-clock reference.
- Fail-fast: the real path (no injected reader) with `gpiod` not installed
  raises `ConfigError`.
- Runner: `--wwvb-gpio-line` together with `--wwvb-edge-source` raises
  `ConfigError`; `--wwvb-gpio-line` alone without `gpiod` raises `ConfigError` at
  build. The happy-path GPIO wiring (needs hardware) is guarded with
  `pytest.importorskip("gpiod")`.

## Docs

- README "Running as a service": a GPIO backend example next to the edge-source
  one; document the `[gpio]` extra.
- `openspec/specs/wwvb-capture/spec.md`: a GPIO-backend requirement.
- CHANGELOG `[Unreleased]`.
