# WWVB Capture Adapter + Runner/CLI Wiring — Design

**Status:** Approved (brainstorming complete, decisions settled). Pending: spec review → `writing-plans` → TDD. Not yet implemented.
**Date:** 2026-07-19

## Goal

Make the WWVB channel *runnable*: capture the demodulated envelope into a decoded time reading, and wire it into the daemon. The pure decoder (`symbol_from_low_ms`, `decode_frame`, `SymbolFrameReceiver`, `WwvbCollector`) already exists on `main`; this adds the concrete receiver that feeds it and the runner/CLI plumbing. Closes the deferred follow-up from the WWVB channel PR.

## Decisions (settled)

1. **Edge-transition input.** The capture adapter consumes a stream of `(timestamp, is_low)` envelope transitions and owns the falling→rising → `low_ms` timing itself, feeding the existing symbol/frame/decode pipeline. Auditable and offline-testable; the falling-edge timestamp of second 0 becomes the reading's on-time reference.
2. **Stdlib edge-record source.** Ship a backend-agnostic `EdgeRecordSource` that reads `"<timestamp> <0|1>"` records from an injectable text stream (file / FIFO / serial). Pure stdlib, no GPIO dependency; any capture backend (a tiny GPIO script, the module's serial output) writes these records. A native `RPi.GPIO`/`lgpio` binding stays a thin follow-up.

## Domain

A "dumb" WWVB module drives a digital line following the AM envelope: the carrier is **reduced at the top of each second** (a falling edge on the "carrier-low" signal), stays reduced for ~0.2 / 0.5 / 0.8 s, then returns (rising edge). So per second, `low_ms = (t_rising − t_falling) · 1000`, and `t_falling` is the on-time mark for that second.

## Module `collectors/wwvb_capture.py` (new)

`wwvb.py` stays the pure decoder; this module holds the capture/timing adapter and the record source.

### `EdgeRecordSource`

```python
class EdgeRecordSource:
    def __init__(self, stream)              # injectable text stream (has readline/iter + close)
    def edges(self) -> Iterator[tuple[float, bool]]
    def close(self) -> None
```
`edges()` reads `"<ts> <level>"` lines; yields `(float(ts), level == "1")` where **`1` means carrier-reduced (envelope low)**. Malformed lines are logged and skipped (never raise mid-stream). `close()` closes the stream. Backend-agnostic: a capture backend appends these records to a file/FIFO; a serial module that already emits them can be read directly.

### `WwvbCaptureReceiver`

```python
class WwvbCaptureReceiver:
    def __init__(self, edge_source)         # object with edges()->iter[(ts,is_low)] and close()
    def read(self) -> WwvbReading
    def close(self) -> None
```
`read()` drives the pipeline until one frame decodes, then returns a `WwvbReading`. It is **stateful across calls** (holds the edge iterator). Per rising edge it forms one `(symbol, ref_ts)` where `ref_ts` is that second's falling-edge timestamp; it runs the **same 59/0 double-marker sync as `SymbolFrameReceiver`, but over `(symbol, ts)` pairs** so it can recover the timestamp of the frame's second 0 (a small, deliberate duplication for timestamp alignment). On a completed 60-symbol frame it calls `decode_frame` and returns `WwvbReading(utc, ref_ts_of_second_0)`.

**Robustness (fail-soft on a live stream):**
- A pulse width that `symbol_from_low_ms` rejects, or a completed frame that `decode_frame` rejects, **resets the in-progress frame + sync state and continues** — a single glitch costs at most one minute; staleness (150 s) tolerates it.
- An **unpaired rising edge** (rising with no pending falling) is skipped.
- When the edge iterator is exhausted (`StopIteration`), `read()` raises **`CollectorTimeout`** — no fabricated reading; the runner logs and staleness covers the gap.

`close()` closes the edge source (used by the runner to unblock a blocked read on shutdown).

## `WwvbCollector.close()` (modify `collectors/wwvb.py`)

Add a passthrough so the runner can stop the channel cleanly:
```python
def close(self) -> None:
    closer = getattr(self._receiver, "close", None)
    if closer is not None:
        closer()
```
Backward compatible — receivers without `close` are unaffected.

## Runner wiring (`runner/monitor.py`)

- `Monitor.__init__` gains `wwvb_collector=None`.
- A new **`_wwvb_loop`** — a blocking-reader thread, mirroring `_nmea_loop`: repeatedly `wwvb_collector.collect()` → ingest under the single lock; `CollectorError` (decode/timeout) is logged and the loop continues. Wrapped in `try/except` so one failure never wedges the process.
- `start()` spawns the WWVB thread only when `wwvb_collector is not None`.
- `stop()` closes the WWVB collector if it exposes `close()` (unblocks a blocked `collect()`), then joins with `join_timeout_s`. Daemon threads + join timeout are the backstop, matching the gpsd/serial precedent.

## CLI wiring (`runner/cli.py`)

- New flag `--wwvb-edge-source PATH` — a file / FIFO / serial device emitting edge records. Opt-in; absent → WWVB disabled.
- `build_monitor`: when set, `open(path)` → `EdgeRecordSource` → `WwvbCaptureReceiver` → `WwvbCollector`, passed as `wwvb_collector` to the `Monitor`.

## Files

- **Add:** `collectors/wwvb_capture.py`, `tests/test_wwvb_capture.py`, `openspec/specs/wwvb-capture/spec.md`.
- **Modify:** `collectors/wwvb.py` (+`WwvbCollector.close()`), `runner/monitor.py` (wwvb thread + lifecycle), `runner/cli.py` (`--wwvb-edge-source` + wiring), `tests/test_runner.py` (wwvb integration + CLI), `README.md` (usage + a ~10-line GPIO→FIFO capture recipe).

## Testing (TDD, offline)

- **`EdgeRecordSource`**: parse `"<ts> <0|1>"` records from a `StringIO` → correct `(ts, is_low)` edges; a malformed line is skipped; `close()` closes the stream.
- **`WwvbCaptureReceiver`**: a canned edge list encoding one clean minute (60 falling/rising pairs at the right low durations, past a sync boundary) → `read()` returns the expected `WwvbReading` (UTC + the second-0 falling-edge `ref_ts`); a bad pulse mid-stream resyncs and the next good minute still decodes; an exhausted edge stream → `CollectorTimeout`.
- **Runner**: a `Monitor` driven by a finite `EdgeRecordSource` drains → `wwvb_time_offset` samples land in the store (mirrors the NMEA integration test; wait on an exhaustion signal, not sleeps).
- **CLI**: `--wwvb-edge-source <path>` wires a `WwvbCollector` into the built `Monitor` (`mon._wwvb` is a `WwvbCollector`); absent → `None`.

## Out of scope

- A native `RPi.GPIO` / `lgpio` edge backend — users point `--wwvb-edge-source` at a FIFO a small capture script writes (recipe in the README). Keeps the core stdlib and fully offline-testable.
- Propagation-delay correction (~ms), already below the channel's ~1 s precision.

## Related

- WWVB decoder design/plan: `docs/superpowers/specs/2026-07-18-wwvb-time-design.md`, `docs/superpowers/plans/2026-07-18-wwvb-time-channel.md`.
- NTP-wiring precedent (opt-in flag + build_monitor construction): `runner/cli.py` `_build_ntp_collector`; blocking-reader thread precedent: `Monitor._nmea_loop`.
