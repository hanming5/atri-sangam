# WWVB Capture Adapter + Runner/CLI Wiring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the existing WWVB channel runnable — capture the demodulated envelope into decoded `WwvbReading`s and wire the channel into the daemon (`atri-sangam-run --wwvb-edge-source`).

**Architecture:** A new `collectors/wwvb_capture.py` holds the I/O-facing adapter: `EdgeRecordSource` (reads `"<ts> <0|1>"` records from an injectable stream) and `WwvbCaptureReceiver` (pairs falling/rising envelope edges into per-second widths, maps them to symbols with the existing `symbol_from_low_ms`, marker-syncs a minute carrying each symbol's timestamp, and `decode_frame`s it). The pure decoder in `wwvb.py` is unchanged except a small `WwvbCollector.close()` passthrough. The `Monitor` gains a blocking WWVB reader thread (like `_nmea_loop`), and the CLI gains an opt-in `--wwvb-edge-source` flag.

**Tech Stack:** Python stdlib only. pytest.

## Global Constraints

- **Stdlib-only** — no third-party imports; no GPIO library (users feed a FIFO/file of edge records).
- **No fabricated data** — decode/stream failures raise; never synthesize a sample or reading.
- **Fail-soft capture** — a bad pulse width or a frame that fails `decode_frame` resets sync and continues (one glitch ≤ one lost minute; staleness at 150 s tolerates it). An **exhausted edge stream raises `CollectorTimeout`**.
- **Edge-record format (verbatim):** whitespace-separated `"<timestamp_seconds> <level>"`, where **`level == "1"` means the carrier is reduced (envelope low)**. Malformed lines are logged and skipped, never raised.
- **On-time reference:** a reading's `local_unix_time` is the **falling-edge timestamp of second 0** of its frame.
- **Single lock** — every engine access in the runner stays inside `Monitor`'s existing `threading.Lock`.
- **Everything injectable** — the edge stream and edge source are constructor-injected; all tests run offline with no hardware.
- **Test runner:** `PYTHONPATH=src python3 -m pytest` (package not pip-installed; use `python3`).

---

### Task 1: EdgeRecordSource

**Files:**
- Create: `src/atri_sangam/collectors/wwvb_capture.py`
- Test: `tests/test_wwvb_capture.py` (new)

**Interfaces:**
- Consumes: nothing from the package (pure parsing over an injectable stream).
- Produces: `EdgeRecordSource(stream)` with `edges() -> Iterator[tuple[float, bool]]` (yields `(ts, is_low)`, `is_low == (level == "1")`) and `close()`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_wwvb_capture.py`:

```python
"""WWVB envelope-capture tests — offline, no hardware."""

from __future__ import annotations

import io

import pytest

from atri_sangam.collectors.wwvb_capture import EdgeRecordSource


class TestEdgeRecordSource:
    def test_parses_records(self):
        stream = io.StringIO("1000.0 1\n1000.2 0\n1001.0 1\n1001.5 0\n")
        edges = list(EdgeRecordSource(stream).edges())
        assert edges == [(1000.0, True), (1000.2, False), (1001.0, True), (1001.5, False)]

    def test_skips_malformed_lines(self):
        stream = io.StringIO("1000.0 1\ngarbage line here\n\nNaNoops x\n1000.2 0\n")
        edges = list(EdgeRecordSource(stream).edges())
        assert edges == [(1000.0, True), (1000.2, False)]

    def test_close_closes_stream(self):
        stream = io.StringIO("")
        src = EdgeRecordSource(stream)
        src.close()
        assert stream.closed
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb_capture.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.collectors.wwvb_capture'`.

- [ ] **Step 3: Create the module with `EdgeRecordSource`**

Create `src/atri_sangam/collectors/wwvb_capture.py`:

```python
"""WWVB envelope capture — turn demodulated edges into decoded time readings.

The pure decoder in ``wwvb.py`` needs symbols; a "dumb" WWVB module gives only
the AM envelope. This module owns the timing: it pairs each second's falling
edge (carrier reduced, top of the second) with the following rising edge to
measure the reduction width, maps it to a symbol, marker-syncs a minute, and
decodes it. The edge stream is injectable, so the whole path is offline-testable
with no hardware; a real capture backend just writes edge records.

Spec: ``openspec/specs/wwvb-capture/spec.md``.
"""

from __future__ import annotations

import logging
from typing import Iterator

logger = logging.getLogger(__name__)


class EdgeRecordSource:
    """Read ``"<ts> <0|1>"`` envelope-edge records from a text stream.

    Each record is a timestamp (seconds) and a level, where ``1`` means the
    carrier is reduced (envelope low). Any capture backend — a GPIO edge
    script, the module's serial output — appends these lines to a file / FIFO /
    serial device.

    Args:
        stream: A text stream (iterable of lines, with ``close()``).
    """

    def __init__(self, stream) -> None:
        self._stream = stream

    def edges(self) -> Iterator[tuple[float, bool]]:
        for line in self._stream:
            parts = line.split()
            if len(parts) != 2:
                if line.strip():
                    logger.warning("skipping malformed edge record: %r", line)
                continue
            try:
                ts = float(parts[0])
            except ValueError:
                logger.warning("skipping edge record with bad timestamp: %r", line)
                continue
            yield ts, parts[1] == "1"

    def close(self) -> None:
        try:
            self._stream.close()
        except OSError:  # pragma: no cover - close failures are non-fatal
            pass
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb_capture.py -v`
Expected: PASS — 3 tests.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/collectors/wwvb_capture.py tests/test_wwvb_capture.py
git commit -m "feat(wwvb): EdgeRecordSource (stdlib envelope-edge record reader)"
```

---

### Task 2: WwvbCaptureReceiver

**Files:**
- Modify: `src/atri_sangam/collectors/wwvb_capture.py` (append the receiver)
- Test: `tests/test_wwvb_capture.py` (append `TestWwvbCaptureReceiver` + frame/edge helpers)

**Interfaces:**
- Consumes: `Symbol`, `WwvbReading`, `decode_frame`, `symbol_from_low_ms` from `.wwvb`; `CollectorTimeout`, `WwvbDecodeError` from `..exceptions`; an `edge_source` with `edges()` and `close()`.
- Produces: `WwvbCaptureReceiver(edge_source)` with `read() -> WwvbReading` (raises `CollectorTimeout` on stream end) and `close()`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_wwvb_capture.py`:

```python
from datetime import datetime, timezone

from atri_sangam.collectors.wwvb import _DOY, _HOUR, _MINUTE, _YEAR, Symbol
from atri_sangam.collectors.wwvb_capture import WwvbCaptureReceiver
from atri_sangam.exceptions import CollectorTimeout

_LOW_S = {Symbol.ZERO: 0.2, Symbol.ONE: 0.5, Symbol.MARKER: 0.8}


def encode_frame(minute: int, hour: int, doy: int, year2: int) -> list[Symbol]:
    frame = [Symbol.ZERO] * 60
    for i in (0, 9, 19, 29, 39, 49, 59):
        frame[i] = Symbol.MARKER

    def put(value: int, field) -> None:
        for weight, idx in field:
            if value >= weight:
                frame[idx] = Symbol.ONE
                value -= weight

    put(minute, _MINUTE)
    put(hour, _HOUR)
    put(doy, _DOY)
    put(year2, _YEAR)
    return frame


def edges_for(symbols, start=1000.0):
    """Edge records for a symbol list: falling at each second top, rising after low_s."""
    edges = []
    for i, sym in enumerate(symbols):
        t = start + i
        edges.append((t, True))                    # carrier reduced (falling)
        edges.append((t + _LOW_S[sym], False))     # carrier restored (rising)
    return edges


class _ListEdgeSource:
    def __init__(self, edges):
        self._edges = edges

    def edges(self):
        return iter(self._edges)

    def close(self):
        pass


class TestWwvbCaptureReceiver:
    def test_reads_one_minute_with_reference_timestamp(self):
        frame = encode_frame(0, 12, 199, 26)
        # A lone leading marker (prior minute's second 59), then the aligned
        # frame whose second 0 is a marker → sync boundary; frame starts at t=1001.
        edges = edges_for([Symbol.MARKER] + frame, start=1000.0)
        receiver = WwvbCaptureReceiver(_ListEdgeSource(edges))
        reading = receiver.read()
        assert reading.utc == datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)
        assert reading.local_unix_time == pytest.approx(1001.0)  # second-0 falling edge

    def test_bad_pulse_resyncs_and_next_minute_decodes(self):
        frame = encode_frame(1, 12, 199, 26)
        edges = (
            [(1000.0, True), (1000.35, False)]      # 350 ms → invalid symbol
            + edges_for([Symbol.MARKER] + frame, start=1005.0)
        )
        receiver = WwvbCaptureReceiver(_ListEdgeSource(edges))
        reading = receiver.read()
        assert reading.utc == datetime(2026, 7, 18, 12, 1, tzinfo=timezone.utc)

    def test_exhausted_stream_raises_timeout(self):
        edges = edges_for([Symbol.ZERO, Symbol.ONE, Symbol.ZERO])  # never a frame
        receiver = WwvbCaptureReceiver(_ListEdgeSource(edges))
        with pytest.raises(CollectorTimeout):
            receiver.read()

    def test_close_closes_source(self):
        closed = {"v": False}

        class _Src:
            def edges(self):
                return iter(())

            def close(self):
                closed["v"] = True

        WwvbCaptureReceiver(_Src()).close()
        assert closed["v"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb_capture.py::TestWwvbCaptureReceiver -v`
Expected: FAIL — `ImportError: cannot import name 'WwvbCaptureReceiver'`.

- [ ] **Step 3: Append the receiver**

Add to the imports of `src/atri_sangam/collectors/wwvb_capture.py`:

```python
from ..exceptions import CollectorTimeout, WwvbDecodeError
from .wwvb import Symbol, WwvbReading, decode_frame, symbol_from_low_ms
```

Append to the module:

```python
class WwvbCaptureReceiver:
    """Decode WWVB readings from an envelope edge stream.

    Pairs each falling edge (carrier reduced, top of the second) with the next
    rising edge to get the reduction width, maps it to a symbol, and marker-syncs
    a 60-symbol minute — the same 59/0 double-marker rule as
    :class:`~atri_sangam.collectors.wwvb.SymbolFrameReceiver`, carried alongside
    each symbol's on-time timestamp so the frame's second-0 falling edge becomes
    the reading's reference. Stateful across ``read()`` calls.

    Args:
        edge_source: Object with ``edges() -> Iterator[(ts, is_low)]`` and
            ``close()``.
    """

    def __init__(self, edge_source) -> None:
        self._source = edge_source
        self._edges: Iterator[tuple[float, bool]] | None = None
        self._prev_marker = False
        self._frame: list[Symbol] | None = None
        self._frame_ref_ts = 0.0
        self._falling_ts: float | None = None

    def read(self) -> WwvbReading:
        """Drive the edge stream until one frame decodes; return its reading.

        Raises:
            CollectorTimeout: The edge stream ended before a frame completed.
        """
        if self._edges is None:
            self._edges = self._source.edges()
        for ts, is_low in self._edges:
            if is_low:
                self._falling_ts = ts               # top of a second
                continue
            if self._falling_ts is None:
                continue                            # unpaired rising edge
            low_ms = (ts - self._falling_ts) * 1000.0
            ref_ts = self._falling_ts
            self._falling_ts = None
            try:
                symbol = symbol_from_low_ms(low_ms)
            except WwvbDecodeError:
                self._reset_frame()                 # glitch → resync
                continue
            reading = self._accept(symbol, ref_ts)
            if reading is not None:
                return reading
        raise CollectorTimeout("WWVB edge stream ended before a frame completed")

    def _accept(self, symbol: Symbol, ref_ts: float) -> WwvbReading | None:
        """Feed one (symbol, ref_ts) through marker sync; decode on a full frame."""
        if self._frame is not None:
            self._frame.append(symbol)
            if len(self._frame) == 60:
                frame, ref = self._frame, self._frame_ref_ts
                self._frame = None
                self._prev_marker = symbol is Symbol.MARKER
                try:
                    return WwvbReading(decode_frame(frame), ref)
                except WwvbDecodeError:
                    return None                     # bad frame → drop, keep syncing
            return None
        if symbol is Symbol.MARKER and self._prev_marker:
            self._frame = [symbol]                  # second 0 of a new frame
            self._frame_ref_ts = ref_ts
        self._prev_marker = symbol is Symbol.MARKER
        return None

    def _reset_frame(self) -> None:
        self._frame = None
        self._prev_marker = False

    def close(self) -> None:
        self._source.close()
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb_capture.py -v`
Expected: PASS — record source + receiver (reference-timestamp, bad-pulse resync, stream-end timeout, close).

- [ ] **Step 5: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS — no regressions.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/collectors/wwvb_capture.py tests/test_wwvb_capture.py
git commit -m "feat(wwvb): WwvbCaptureReceiver (edge stream -> decoded reading)"
```

---

### Task 3: WwvbCollector.close() + Monitor WWVB thread

**Files:**
- Modify: `src/atri_sangam/collectors/wwvb.py` (add `WwvbCollector.close()`)
- Modify: `src/atri_sangam/runner/monitor.py` (wwvb step/loop/lifecycle)
- Test: `tests/test_runner.py` (append `TestWwvbRunner`)

**Interfaces:**
- Consumes: `CollectorTimeout`, `CollectorError` from `..exceptions`; a `wwvb_collector` with `collect() -> Sample`, optional `close()`.
- Produces: `WwvbCollector.close()`; on `Monitor`: `wwvb_collector` param, `self._wwvb`, `self.wwvb_exhausted`, `_wwvb_step()`, `_wwvb_loop()`, and start/stop integration.

- [ ] **Step 1: Add `WwvbCollector.close()`**

In `src/atri_sangam/collectors/wwvb.py`, append to the `WwvbCollector` class (after `collect`):

```python
    def close(self) -> None:
        """Close the underlying receiver if it supports it (for clean shutdown)."""
        closer = getattr(self._receiver, "close", None)
        if closer is not None:
            closer()
```

- [ ] **Step 2: Write the failing runner tests**

Append to `tests/test_runner.py`:

```python
class _StubWwvbCollector:
    """WwvbCollector double: yields preset samples, then raises CollectorTimeout."""

    def __init__(self, samples):
        self._samples = list(samples)
        self.closed = False

    def collect(self):
        from atri_sangam.exceptions import CollectorTimeout

        if self._samples:
            return self._samples.pop(0)
        raise CollectorTimeout("edge stream ended")

    def close(self):
        self.closed = True


class TestWwvbRunner:
    def test_wwvb_step_ingests_sample(self):
        from atri_sangam.models import CH_WWVB_TIME

        engine = DiscrepancyEngine(MonitorConfig(site=SITE))
        _, mon = build(engine=engine)
        mon._wwvb = _StubWwvbCollector([Sample(CH_WWVB_TIME, 1000.0, 0.4)])
        mon._wwvb_step()
        assert engine.status()[CH_WWVB_TIME]["samples"] == 1

    def test_wwvb_step_swallows_collector_error(self):
        from atri_sangam.exceptions import NtpQueryError

        engine = DiscrepancyEngine(MonitorConfig(site=SITE))
        _, mon = build(engine=engine)

        class _Failing:
            def collect(self):
                raise NtpQueryError("boom")

        mon._wwvb = _Failing()
        mon._wwvb_step()  # must not raise
        assert engine.status() == {}

    def test_wwvb_thread_drains_and_exhausts(self):
        from atri_sangam.models import CH_WWVB_TIME

        engine = DiscrepancyEngine(MonitorConfig(site=SITE))
        _, mon = build(engine=engine)
        mon._wwvb = _StubWwvbCollector(
            [Sample(CH_WWVB_TIME, 1000.0, 0.4), Sample(CH_WWVB_TIME, 1060.0, 0.4)]
        )
        mon.start()
        assert mon.wwvb_exhausted.wait(timeout=5.0)
        mon.stop()
        assert engine.status()[CH_WWVB_TIME]["samples"] == 2
```

Note: `build(...)` (already defined earlier in the file) constructs a `Monitor` with `source=None`; setting `mon._wwvb` directly exercises the WWVB path without the CLI. The `build` helper passes `source=None`, so `source_exhausted` fires immediately and the nmea thread exits at once.

- [ ] **Step 3: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestWwvbRunner -v`
Expected: FAIL — `AttributeError: 'Monitor' object has no attribute '_wwvb_step'` (and `wwvb_exhausted`).

- [ ] **Step 4: Wire WWVB into the Monitor**

In `src/atri_sangam/runner/monitor.py`:

Change the exceptions import to add `CollectorTimeout`:

```python
from ..exceptions import CollectorError, CollectorTimeout, NmeaParseError
```

Add the `wwvb_collector` parameter to `__init__` (after `ntp_collector=None,`):

```python
        wwvb_collector=None,
```

In `__init__`'s body, after `self._ntp = ntp_collector`, add:

```python
        self._wwvb = wwvb_collector
```

And after `self.source_exhausted = threading.Event()`, add:

```python
        self.wwvb_exhausted = threading.Event()
```

Add the step + loop methods (after `_staleness_step`):

```python
    def _wwvb_step(self) -> None:
        """Read one WWVB frame and ingest it; swallow transient collector errors.

        Lets ``CollectorTimeout`` (edge stream ended) propagate so the loop can
        exit; other collector errors (a bad frame) are logged and skipped.
        """
        if self._wwvb is None:
            return
        try:
            sample = self._wwvb.collect()
        except CollectorTimeout:
            raise
        except CollectorError as exc:
            logger.warning("WWVB read failed: %s", exc)
            return
        with self._lock:
            self._engine.ingest(sample)
```

Add the loop (after `_staleness_loop`):

```python
    def _wwvb_loop(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    self._wwvb_step()
                except CollectorTimeout:
                    break  # edge stream ended
        except Exception:  # noqa: BLE001 - one dead reader must not kill the process
            logger.exception("WWVB reader thread crashed")
        finally:
            self.wwvb_exhausted.set()
```

In `start()`, clear the event and spawn the thread. After `self.source_exhausted.clear()` add:

```python
        self.wwvb_exhausted.clear()
```

After the `if self._ntp is not None:` block that appends the ntp thread, add:

```python
        if self._wwvb is not None:
            self._threads.append(
                threading.Thread(target=self._wwvb_loop, name="wwvb", daemon=True)
            )
```

In `stop()`, after the `if self._source is not None:` block, add:

```python
        if self._wwvb is not None:
            close = getattr(self._wwvb, "close", None)
            if close is not None:
                close()  # unblock a blocked WWVB read
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestWwvbRunner -v`
Expected: PASS — step ingest, error swallow, thread drains 2 samples + sets `wwvb_exhausted`.

- [ ] **Step 6: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS — no regressions.

- [ ] **Step 7: Commit**

```bash
git add src/atri_sangam/collectors/wwvb.py src/atri_sangam/runner/monitor.py tests/test_runner.py
git commit -m "feat(runner): WWVB reader thread + WwvbCollector.close()"
```

---

### Task 4: CLI `--wwvb-edge-source`

**Files:**
- Modify: `src/atri_sangam/runner/cli.py`
- Test: `tests/test_runner.py` (append `TestWwvbCli`)

**Interfaces:**
- Consumes: `WwvbCollector` from `..collectors.wwvb`; `EdgeRecordSource`, `WwvbCaptureReceiver` from `..collectors.wwvb_capture`.
- Produces: `--wwvb-edge-source PATH` arg; `build_monitor` wires a `WwvbCollector` into the `Monitor` when set.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_runner.py`:

```python
class TestWwvbCli:
    def test_no_wwvb_flag_disables_wwvb(self):
        from atri_sangam.runner.cli import build_args, build_monitor

        mon, store = build_monitor(build_args(
            ["--source", "sim", "--scenario", "clean", "--lat", "51.5", "--lon", "0.0", "--db", ":memory:"]
        ))
        assert mon._wwvb is None
        store.close()

    def test_wwvb_edge_source_wires_collector(self, tmp_path):
        from atri_sangam.collectors.wwvb import WwvbCollector
        from atri_sangam.runner.cli import build_args, build_monitor

        edge_file = tmp_path / "edges.txt"
        edge_file.write_text("1000.0 1\n1000.2 0\n")
        mon, store = build_monitor(build_args([
            "--source", "sim", "--scenario", "clean", "--lat", "51.5", "--lon", "0.0",
            "--db", ":memory:", "--wwvb-edge-source", str(edge_file),
        ]))
        assert isinstance(mon._wwvb, WwvbCollector)
        mon._wwvb.close()
        store.close()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestWwvbCli -v`
Expected: FAIL — `test_wwvb_edge_source_wires_collector` errors on the unrecognized `--wwvb-edge-source` argument.

- [ ] **Step 3: Add the flag + wiring**

In `src/atri_sangam/runner/cli.py`, add the imports (with the other collector imports near the top):

```python
from ..collectors.wwvb import WwvbCollector
from ..collectors.wwvb_capture import EdgeRecordSource, WwvbCaptureReceiver
```

In `build_args`, before `return p.parse_args(argv)`, add:

```python
    p.add_argument(
        "--wwvb-edge-source",
        default=None,
        metavar="PATH",
        help="file/FIFO/serial emitting '<ts> <0|1>' WWVB envelope-edge records "
        "(1 = carrier reduced). Omit to run without the WWVB channel.",
    )
```

In `build_monitor`, after the `ntp_collector = _build_ntp_collector(...)` line, add:

```python
    wwvb_collector = None
    if args.wwvb_edge_source is not None:
        stream = open(args.wwvb_edge_source, "r", encoding="ascii", errors="replace")
        wwvb_collector = WwvbCollector(WwvbCaptureReceiver(EdgeRecordSource(stream)))
```

Add `wwvb_collector=wwvb_collector,` to the `Monitor(...)` construction (after `ntp_collector=ntp_collector,`).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestWwvbCli -v`
Expected: PASS — no flag → `None`; `--wwvb-edge-source` → a `WwvbCollector`.

- [ ] **Step 5: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/runner/cli.py tests/test_runner.py
git commit -m "feat(runner): --wwvb-edge-source CLI flag wires the WWVB channel"
```

---

### Task 5: openspec contract + README

**Files:**
- Create: `openspec/specs/wwvb-capture/spec.md`
- Modify: `README.md` (WWVB usage + a capture recipe; roadmap tick)

**Interfaces:**
- Consumes: the behavior from Tasks 1–4.
- Produces: docs; no code.

- [ ] **Step 1: Write the openspec contract**

Create `openspec/specs/wwvb-capture/spec.md`:

```markdown
# wwvb-capture Specification

## Purpose

Turn a WWVB module's demodulated envelope into decoded `wwvb_time_offset`
samples and run the channel in the daemon — capturing per-second pulse widths
from envelope edges, decoding minutes, and feeding them to the monitor, with no
hardware dependency in the core (edges arrive as records from an injectable
stream).

## Requirements

### Requirement: Edge-driven capture

The system SHALL decode a WWVB reading from a stream of `(timestamp, is_low)`
envelope transitions, pairing each falling edge (carrier reduced) with the
following rising edge to measure the second's reduction width, and taking the
falling edge of second 0 as the reading's on-time reference. A pulse width or
frame that fails validation SHALL reset synchronization and continue; an
exhausted edge stream SHALL raise `CollectorTimeout` (no fabricated reading).

#### Scenario: One minute decodes with its reference timestamp

- **GIVEN** envelope edges encoding an aligned WWVB minute for 2026-07-18 12:00 UTC starting at t=1001
- **WHEN** the capture receiver reads
- **THEN** the reading is 2026-07-18 12:00 UTC with local reference 1001

#### Scenario: An exhausted stream times out

- **GIVEN** an edge stream that never completes a frame
- **WHEN** the receiver reads
- **THEN** `CollectorTimeout` is raised

### Requirement: Backend-agnostic edge records

The system SHALL read `"<timestamp> <0|1>"` records (1 = carrier reduced) from
an injectable text stream, skipping malformed lines, so any capture backend can
drive the channel by appending records to a file, FIFO, or serial device.

#### Scenario: Malformed records are skipped

- **GIVEN** a stream mixing valid records and malformed lines
- **WHEN** its edges are read
- **THEN** only the valid `(timestamp, is_low)` edges are yielded

### Requirement: Opt-in daemon wiring

The runner SHALL enable the WWVB channel only when `--wwvb-edge-source` names a
record stream, running a blocking reader thread that ingests each decoded
reading under the monitor's single lock, and SHALL leave the channel disabled
otherwise.

#### Scenario: No edge source leaves WWVB off

- **GIVEN** no `--wwvb-edge-source` argument
- **WHEN** the monitor is built
- **THEN** no WWVB collector is wired
```

- [ ] **Step 2: Update the README**

In `README.md`, in the "Running as a service" section, add a WWVB example after the serial example (adjust surrounding text to fit):

```markdown
# Add the WWVB radio-time channel (opt-in). A tiny capture backend writes
# "<timestamp> <0|1>" edge records (1 = carrier reduced) to a FIFO; point the
# monitor at it:
mkfifo /run/wwvb.edges          # your GPIO/serial capture script appends records here
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> --wwvb-edge-source /run/wwvb.edges
```

And update the WWVB roadmap bullet to note the capture adapter + CLI wiring now exist (edge-record source; native GPIO backend remains a thin user script).

- [ ] **Step 3: Verify the docs reference real symbols**

Run: `PYTHONPATH=src python3 -c "from atri_sangam.collectors.wwvb_capture import EdgeRecordSource, WwvbCaptureReceiver; from atri_sangam.collectors.wwvb import WwvbCollector; from atri_sangam.runner.cli import build_monitor; print('ok')"`
Expected: prints `ok`.

- [ ] **Step 4: Commit**

```bash
git add openspec/specs/wwvb-capture/spec.md README.md
git commit -m "docs(wwvb): capture spec + README edge-source recipe"
```

---

## Self-Review

**1. Spec coverage** — every design decision maps to a task:
- Edge-transition input + falling/rising timing (decision 1) → Task 2 (`WwvbCaptureReceiver`).
- Stdlib edge-record source (decision 2) → Task 1 (`EdgeRecordSource`).
- Fail-soft resync + `CollectorTimeout` on stream end → Task 2 (tested: bad-pulse resync, exhausted-stream timeout).
- Runner blocking-reader thread + close-on-stop → Task 3 (`_wwvb_loop`, `stop()` close, `WwvbCollector.close()`).
- Opt-in `--wwvb-edge-source` → Task 4. Spec contract + recipe → Task 5.
- Files add/change list from the design → all covered.

**2. Placeholder scan** — no TBD/TODO; every code step shows complete code; test steps have real assertions; expected outputs stated. The `encode_frame`/`edges_for` helpers in Task 2's test are local test utilities (the frame builder mirrors the WWVB layout tables it imports; the receiver under test converts edges→symbols→calendar, so the assertions are not tautological).

**3. Type consistency** — `EdgeRecordSource(stream).edges()/close()`, `WwvbCaptureReceiver(edge_source).read()/close()`, `WwvbReading(utc, local_unix_time)`, `WwvbCollector.close()`, `Monitor(..., wwvb_collector=None)` with `_wwvb`, `_wwvb_step`, `_wwvb_loop`, `wwvb_exhausted`, and the `--wwvb-edge-source` arg / `mon._wwvb` are named identically across tasks and tests.

**Deliberate small duplication (documented):** `WwvbCaptureReceiver._accept` repeats the 59/0 marker-sync of `SymbolFrameReceiver` because it must carry each symbol's on-time timestamp (which the pure symbol-only framer does not); this is the timestamp-alignment trade-off approved in the design.
