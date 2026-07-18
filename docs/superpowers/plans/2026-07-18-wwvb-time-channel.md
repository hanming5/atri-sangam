# WWVB Time Channel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an auditable WWVB (60 kHz) radio-time channel: decode the amplitude-modulated frame ourselves into UTC, and emit a `wwvb_time_offset` residual (WWVB UTC − local clock) that is independent of both GPS and the network.

**Architecture:** A pure, dependency-free decoder in `collectors/wwvb.py` (like `nmea.py`): pulse-width → `Symbol`, 60-symbol frame → UTC `datetime`, a marker-syncing `SymbolFrameReceiver`, and a `WwvbCollector` that turns a decoded reading into a `Sample` (like `NtpCollector`). New channel constant, exception, and detector defaults. The real hardware edge-capture adapter and runner/CLI wiring are explicitly out of scope (a follow-up).

**Tech Stack:** Python stdlib only (`dataclasses`, `datetime`, `enum`). pytest.

## Global Constraints

- **Stdlib-only** — no third-party imports.
- **No fabricated data** — decode/timeout failures raise typed exceptions; never synthesize a sample. Silence is left to staleness.
- **Auditable decoder** — pure functions, typed `WwvbDecodeError`, in the style of `collectors/nmea.py`.
- **Frozen dataclasses** for value objects; typed exceptions derive from `AtriSangamError` (`WwvbDecodeError` → `CollectorError`).
- **Channel constant (verbatim):** `CH_WWVB_TIME = "wwvb_time_offset"`.
- **Symbol thresholds (verbatim):** ~200 ms → ZERO, ~500 ms → ONE, ~800 ms → MARKER, tolerance ±100 ms.
- **Markers at seconds:** 0, 9, 19, 29, 39, 49, 59. **Reserved-zero seconds:** 4, 10, 11, 14, 20, 21, 24, 34, 35, 44, 54.
- **Detector default (verbatim):** step threshold 1.0, cusum k=0.05 h=1.0, max_sample_age_s 150.0.
- **Test runner:** `PYTHONPATH=src python3 -m pytest` (package not pip-installed; use `python3`).

---

### Task 1: WwvbDecodeError + Symbol + symbol_from_low_ms

**Files:**
- Modify: `src/atri_sangam/exceptions.py` (add `WwvbDecodeError` after `NtpQueryError`)
- Create: `src/atri_sangam/collectors/wwvb.py`
- Test: `tests/test_wwvb.py` (new)

**Interfaces:**
- Consumes: `CollectorError` from `..exceptions`.
- Produces: `WwvbDecodeError(CollectorError)`; `Symbol` (Enum: `ZERO`, `ONE`, `MARKER`); `symbol_from_low_ms(low_ms, *, tolerance_ms=100.0) -> Symbol`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_wwvb.py`:

```python
"""WWVB decoder tests — pure, offline, no radio."""

from __future__ import annotations

import pytest

from atri_sangam.collectors.wwvb import Symbol, symbol_from_low_ms
from atri_sangam.exceptions import WwvbDecodeError


class TestSymbolFromLowMs:
    def test_nominal_widths_map_to_symbols(self):
        assert symbol_from_low_ms(200) is Symbol.ZERO
        assert symbol_from_low_ms(500) is Symbol.ONE
        assert symbol_from_low_ms(800) is Symbol.MARKER

    def test_within_tolerance(self):
        assert symbol_from_low_ms(250) is Symbol.ZERO
        assert symbol_from_low_ms(560) is Symbol.ONE
        assert symbol_from_low_ms(730) is Symbol.MARKER

    def test_out_of_band_raises(self):
        with pytest.raises(WwvbDecodeError):
            symbol_from_low_ms(350)
        with pytest.raises(WwvbDecodeError):
            symbol_from_low_ms(1000)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.collectors.wwvb'`.

- [ ] **Step 3: Add the exception**

In `src/atri_sangam/exceptions.py`, immediately after the `NtpQueryError` class, add:

```python
class WwvbDecodeError(CollectorError):
    """A WWVB pulse width or time-code frame was invalid."""
```

- [ ] **Step 4: Create the module with `Symbol` + `symbol_from_low_ms`**

Create `src/atri_sangam/collectors/wwvb.py`:

```python
"""WWVB (60 kHz) time-code decoder — an independent radio time channel.

We decode the amplitude-modulated WWVB frame ourselves (like ``nmea.py``): a
"dumb" receiver module gives only the demodulated envelope, so we turn each
second's carrier-reduction duration into a symbol and a 60-symbol minute into a
UTC datetime. Pure and dependency-free — the whole decode path is auditable and
unit-testable with no radio.

Spec: ``openspec/specs/wwvb-time/spec.md``.
"""

from __future__ import annotations

from enum import Enum

from ..exceptions import WwvbDecodeError


class Symbol(Enum):
    """One WWVB second-symbol, distinguished by carrier-reduction duration."""

    ZERO = "0"
    ONE = "1"
    MARKER = "M"


_SYMBOL_MS = ((200.0, Symbol.ZERO), (500.0, Symbol.ONE), (800.0, Symbol.MARKER))


def symbol_from_low_ms(low_ms: float, *, tolerance_ms: float = 100.0) -> Symbol:
    """Map a carrier-reduction duration (ms) to its WWVB symbol.

    Args:
        low_ms: Duration the carrier was reduced within the second.
        tolerance_ms: Max deviation from the nominal 200/500/800 ms.

    Raises:
        WwvbDecodeError: The duration matches no symbol within tolerance.
    """
    for nominal, symbol in _SYMBOL_MS:
        if abs(low_ms - nominal) <= tolerance_ms:
            return symbol
    raise WwvbDecodeError(f"pulse width {low_ms}ms matches no WWVB symbol")
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb.py -v`
Expected: PASS — 3 `TestSymbolFromLowMs` tests.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/exceptions.py src/atri_sangam/collectors/wwvb.py tests/test_wwvb.py
git commit -m "feat(wwvb): Symbol + pulse-width mapping + WwvbDecodeError"
```

---

### Task 2: decode_frame

**Files:**
- Modify: `src/atri_sangam/collectors/wwvb.py` (append the frame decoder)
- Test: `tests/test_wwvb.py` (append `TestDecodeFrame` + an `encode_frame` helper)

**Interfaces:**
- Consumes: `Symbol` (Task 1); `WwvbDecodeError`.
- Produces:
  - Module-level field tables `_MINUTE`, `_HOUR`, `_DOY`, `_YEAR` (tuples of `(weight, second_index)`), `_MARKERS`, `_RESERVED_ZEROS`.
  - `decode_frame(symbols: Sequence[Symbol]) -> datetime` — aware UTC at the top of the encoded minute (second 0).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_wwvb.py`:

```python
from datetime import datetime, timezone

from atri_sangam.collectors.wwvb import (
    _DOY, _HOUR, _MINUTE, _YEAR, decode_frame,
)


def encode_frame(minute: int, hour: int, doy: int, year2: int) -> list[Symbol]:
    """Build a 60-symbol WWVB frame (test helper, independent of decode_frame)."""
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


class TestDecodeFrame:
    def test_decodes_known_utc(self):
        # 2026-07-18 is day-of-year 199; the frame encodes the top of the minute.
        frame = encode_frame(minute=0, hour=12, doy=199, year2=26)
        assert decode_frame(frame) == datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)

    def test_decodes_nonzero_minute_hour(self):
        frame = encode_frame(minute=59, hour=23, doy=1, year2=26)
        assert decode_frame(frame) == datetime(2026, 1, 1, 23, 59, tzinfo=timezone.utc)

    def test_wrong_length_raises(self):
        with pytest.raises(WwvbDecodeError):
            decode_frame([Symbol.MARKER] * 59)

    def test_missing_marker_raises(self):
        frame = encode_frame(0, 12, 199, 26)
        frame[9] = Symbol.ZERO  # P1 marker corrupted
        with pytest.raises(WwvbDecodeError):
            decode_frame(frame)

    def test_nonzero_reserved_raises(self):
        frame = encode_frame(0, 12, 199, 26)
        frame[4] = Symbol.ONE  # reserved-zero second 4
        with pytest.raises(WwvbDecodeError):
            decode_frame(frame)

    def test_marker_in_data_position_raises(self):
        frame = encode_frame(0, 12, 199, 26)
        frame[1] = Symbol.MARKER  # a data bit can't be a marker
        with pytest.raises(WwvbDecodeError):
            decode_frame(frame)

    def test_out_of_range_hour_raises(self):
        # Force hour = 20+8 = 28 (invalid) via the hour bits directly.
        frame = encode_frame(0, 0, 199, 26)
        for weight, idx in _HOUR:
            if weight in (20, 8):
                frame[idx] = Symbol.ONE
        with pytest.raises(WwvbDecodeError):
            decode_frame(frame)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb.py::TestDecodeFrame -v`
Expected: FAIL — `ImportError: cannot import name 'decode_frame'` (and `_MINUTE` etc.).

- [ ] **Step 3: Append the decoder**

Add to the imports of `src/atri_sangam/collectors/wwvb.py`:

```python
from datetime import datetime, timedelta, timezone
from typing import Sequence
```

Append to the module:

```python
_MARKERS = (0, 9, 19, 29, 39, 49, 59)
_RESERVED_ZEROS = (4, 10, 11, 14, 20, 21, 24, 34, 35, 44, 54)
# (weight, second-index) per BCD field, per the WWVB amplitude-modulated code.
_MINUTE = ((40, 1), (20, 2), (10, 3), (8, 5), (4, 6), (2, 7), (1, 8))
_HOUR = ((20, 12), (10, 13), (8, 15), (4, 16), (2, 17), (1, 18))
_DOY = ((200, 22), (100, 23), (80, 25), (40, 26), (20, 27), (10, 28),
        (8, 30), (4, 31), (2, 32), (1, 33))
_YEAR = ((80, 45), (40, 46), (20, 47), (10, 48), (8, 50), (4, 51), (2, 52), (1, 53))


def _bcd(symbols: Sequence[Symbol], field) -> int:
    """Sum the weights of the ONE bits in a field; a MARKER there is invalid."""
    total = 0
    for weight, idx in field:
        sym = symbols[idx]
        if sym is Symbol.MARKER:
            raise WwvbDecodeError(f"unexpected marker at data second {idx}")
        if sym is Symbol.ONE:
            total += weight
    return total


def decode_frame(symbols: Sequence[Symbol]) -> datetime:
    """Decode a 60-symbol WWVB minute into its on-time UTC (second 0).

    Args:
        symbols: Exactly 60 symbols, aligned so index 0 is the frame reference
            marker.

    Returns:
        Aware UTC ``datetime`` at the top of the encoded minute.

    Raises:
        WwvbDecodeError: Wrong length, a misplaced marker, a non-zero reserved
            position, or an out-of-range time field.
    """
    if len(symbols) != 60:
        raise WwvbDecodeError(f"frame must be 60 symbols, got {len(symbols)}")
    for i in _MARKERS:
        if symbols[i] is not Symbol.MARKER:
            raise WwvbDecodeError(f"expected marker at second {i}, got {symbols[i].name}")
    for i in _RESERVED_ZEROS:
        if symbols[i] is not Symbol.ZERO:
            raise WwvbDecodeError(f"reserved second {i} must be 0, got {symbols[i].name}")

    minute = _bcd(symbols, _MINUTE)
    hour = _bcd(symbols, _HOUR)
    doy = _bcd(symbols, _DOY)
    year = 2000 + _bcd(symbols, _YEAR)
    if minute > 59 or hour > 23 or not 1 <= doy <= 366:
        raise WwvbDecodeError(
            f"out-of-range time: year={year} doy={doy} {hour:02d}:{minute:02d}"
        )
    return datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(
        days=doy - 1, hours=hour, minutes=minute
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb.py -v`
Expected: PASS — the known-frame decode plus all structural-failure cases.

- [ ] **Step 5: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS — no regressions.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/collectors/wwvb.py tests/test_wwvb.py
git commit -m "feat(wwvb): auditable 60-symbol time-code frame decoder"
```

---

### Task 3: SymbolFrameReceiver (marker sync)

**Files:**
- Modify: `src/atri_sangam/collectors/wwvb.py` (append `SymbolFrameReceiver`)
- Test: `tests/test_wwvb.py` (append `TestSymbolFrameReceiver`)

**Interfaces:**
- Consumes: `Symbol`.
- Produces: `SymbolFrameReceiver` with `frames(symbols: Iterable[Symbol]) -> Iterator[list[Symbol]]`, syncing on the consecutive markers at seconds 59 and 0.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_wwvb.py`:

```python
from atri_sangam.collectors.wwvb import SymbolFrameReceiver


class TestSymbolFrameReceiver:
    def test_syncs_on_double_marker_and_emits_one_frame(self):
        good = encode_frame(0, 12, 199, 26)  # 60 symbols, index 0 is a MARKER
        # Leading junk, then a lone MARKER (acts as the prior minute's second 59),
        # then the aligned frame whose index 0 is also a MARKER → sync boundary.
        stream = [Symbol.ZERO, Symbol.ONE, Symbol.MARKER] + good
        frames = list(SymbolFrameReceiver().frames(iter(stream)))
        assert len(frames) == 1
        assert frames[0] == good
        assert decode_frame(frames[0]) == datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)

    def test_emits_consecutive_minutes(self):
        m1 = encode_frame(0, 12, 199, 26)
        m2 = encode_frame(1, 12, 199, 26)
        # m1 ends with a MARKER (second 59); m2 starts with a MARKER (second 0)
        # → the boundary between them is the double-marker sync.
        stream = [Symbol.MARKER] + m1 + m2
        frames = list(SymbolFrameReceiver().frames(iter(stream)))
        assert frames == [m1, m2]

    def test_no_frame_without_sync(self):
        # A run with no consecutive markers never yields a frame.
        stream = [Symbol.ZERO, Symbol.ONE] * 100
        assert list(SymbolFrameReceiver().frames(iter(stream))) == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb.py::TestSymbolFrameReceiver -v`
Expected: FAIL — `ImportError: cannot import name 'SymbolFrameReceiver'`.

- [ ] **Step 3: Append the receiver**

Add `Iterable, Iterator` to the `typing` import in `src/atri_sangam/collectors/wwvb.py` (making it `from typing import Iterable, Iterator, Sequence`). Append to the module:

```python
class SymbolFrameReceiver:
    """Emit aligned 60-symbol frames from a continuous WWVB symbol stream.

    The only place two markers occur back-to-back is the minute boundary —
    second 59 (the previous minute's end marker) immediately followed by second
    0 (this minute's reference marker). We sync on that double-marker: the
    second marker begins a frame. Symbols before the first sync are discarded.
    """

    def frames(self, symbols: Iterable[Symbol]) -> Iterator[list[Symbol]]:
        prev_marker = False
        frame: list[Symbol] | None = None
        for sym in symbols:
            if frame is not None:
                frame.append(sym)
                if len(frame) == 60:
                    yield frame
                    # The last symbol (second 59) is a marker; the next symbol
                    # is second 0 of the following minute — continue framing.
                    frame = None
                    prev_marker = sym is Symbol.MARKER
                continue
            if sym is Symbol.MARKER and prev_marker:
                frame = [sym]  # this marker is second 0 of a new frame
            prev_marker = sym is Symbol.MARKER
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb.py -v`
Expected: PASS — sync-one-frame, consecutive-minutes, no-sync-no-frame.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/collectors/wwvb.py tests/test_wwvb.py
git commit -m "feat(wwvb): marker-syncing SymbolFrameReceiver"
```

---

### Task 4: Channel constant, detector default, WwvbReading + WwvbCollector

**Files:**
- Modify: `src/atri_sangam/models.py` (add `CH_WWVB_TIME` after `CH_SOLAR`)
- Modify: `src/atri_sangam/config.py` (add a default `DetectorConfig` for `CH_WWVB_TIME`)
- Modify: `src/atri_sangam/collectors/wwvb.py` (append `WwvbReading` + `WwvbCollector`)
- Test: `tests/test_wwvb.py` (append `TestWwvbCollector`)

**Interfaces:**
- Consumes: `Sample`, `CH_WWVB_TIME` from `..models`; `WwvbDecodeError`; a receiver with `read() -> WwvbReading`.
- Produces:
  - `CH_WWVB_TIME = "wwvb_time_offset"`.
  - `WwvbReading(utc: datetime, local_unix_time: float)` — frozen.
  - `WwvbCollector(receiver)` with `channel = CH_WWVB_TIME` and `collect() -> Sample`.
  - A `_default_detectors` entry for `CH_WWVB_TIME`.

- [ ] **Step 1: Add the channel constant**

In `src/atri_sangam/models.py`, immediately after the `CH_SOLAR = ...` line, add:

```python
CH_WWVB_TIME = "wwvb_time_offset"       # seconds: WWVB radio UTC minus local clock
```

- [ ] **Step 2: Add the detector default**

In `src/atri_sangam/config.py`, inside the `_default_detectors()` mapping (after the `CH_SOLAR` entry), add:

```python
            models.CH_WWVB_TIME: DetectorConfig(
                step=StepConfig(threshold=1.0),          # coarse ~1 s radio time
                cusum=CusumConfig(k=0.05, h=1.0),
                max_sample_age_s=150.0,                  # one frame/minute; tolerate ~2 misses
            ),
```

- [ ] **Step 3: Write the failing collector tests**

Append to `tests/test_wwvb.py`:

```python
from atri_sangam.collectors.wwvb import WwvbCollector, WwvbReading
from atri_sangam.models import CH_WWVB_TIME


class _FakeReceiver:
    def __init__(self, result):
        self._result = result

    def read(self):
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class TestWwvbCollector:
    def test_emits_offset_sample(self):
        utc = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)
        local = utc.timestamp() - 0.3  # local clock is 0.3 s behind WWVB
        collector = WwvbCollector(_FakeReceiver(WwvbReading(utc, local)))
        sample = collector.collect()
        assert sample.channel == CH_WWVB_TIME
        assert sample.timestamp == local
        assert sample.value == pytest.approx(0.3, abs=1e-6)

    def test_decode_failure_propagates_no_sample(self):
        collector = WwvbCollector(_FakeReceiver(WwvbDecodeError("bad frame")))
        with pytest.raises(WwvbDecodeError):
            collector.collect()
```

- [ ] **Step 4: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb.py::TestWwvbCollector -v`
Expected: FAIL — `ImportError: cannot import name 'WwvbCollector'`.

- [ ] **Step 5: Append `WwvbReading` + `WwvbCollector`**

Add to the imports of `src/atri_sangam/collectors/wwvb.py`:

```python
from dataclasses import dataclass

from ..models import CH_WWVB_TIME, Sample
```

Append to the module:

```python
@dataclass(frozen=True, slots=True)
class WwvbReading:
    """A decoded WWVB time paired with the local clock at its on-time reference.

    Attributes:
        utc: Aware UTC decoded from the frame (top of the minute).
        local_unix_time: Local clock (Unix seconds) at that reference instant.
    """

    utc: datetime
    local_unix_time: float


class WwvbCollector:
    """Adapter turning a WWVB receiver's reading into a ``wwvb_time_offset`` sample.

    Args:
        receiver: Object with ``read() -> WwvbReading`` that raises
            ``WwvbDecodeError`` / ``CollectorTimeout`` on failure. No clock is
            needed here — the reading already carries its reference time.
    """

    channel = CH_WWVB_TIME

    def __init__(self, receiver) -> None:
        self._receiver = receiver

    def collect(self) -> Sample:
        """Read one WWVB frame and return the offset sample.

        Raises:
            WwvbDecodeError, CollectorTimeout: Propagated from the receiver so
                the engine's staleness logic (not fake data) covers the gap.
        """
        reading = self._receiver.read()
        offset = reading.utc.timestamp() - reading.local_unix_time
        return Sample(self.channel, reading.local_unix_time, offset)
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_wwvb.py -v`
Expected: PASS — offset sample correct; decode failure propagates with no sample.

- [ ] **Step 7: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS — no regressions.

- [ ] **Step 8: Commit**

```bash
git add src/atri_sangam/models.py src/atri_sangam/config.py \
        src/atri_sangam/collectors/wwvb.py tests/test_wwvb.py
git commit -m "feat(wwvb): CH_WWVB_TIME channel, detector default, WwvbCollector"
```

---

### Task 5: openspec contract + README

**Files:**
- Create: `openspec/specs/wwvb-time/spec.md`
- Modify: `README.md` (roadmap: WWVB decoder landed)

**Interfaces:**
- Consumes: the behavior from Tasks 1–4.
- Produces: docs; no code.

- [ ] **Step 1: Write the openspec contract**

Create `openspec/specs/wwvb-time/spec.md`:

```markdown
# wwvb-time Specification

## Purpose

Provide an independent radio time reference by decoding the 60 kHz WWVB
amplitude-modulated time code ourselves, producing `wwvb_time_offset` samples
(WWVB UTC minus local clock, seconds) — a check independent of both GPS and the
network.

## Requirements

### Requirement: Auditable frame decode

The system SHALL decode a 60-symbol WWVB minute into UTC, mapping each second's
carrier-reduction duration to a symbol (~200 ms zero, ~500 ms one, ~800 ms
marker) and validating markers at seconds 0, 9, 19, 29, 39, 49, 59 and the
reserved-zero positions, raising `WwvbDecodeError` on any structural or
range violation.

#### Scenario: A known frame decodes to its UTC

- **GIVEN** a valid 60-symbol frame encoding minute 0, hour 12, day-of-year 199, year 26
- **WHEN** it is decoded
- **THEN** the result is 2026-07-18 12:00:00 UTC

#### Scenario: A corrupt marker is rejected

- **GIVEN** an otherwise-valid frame with a data bit where a marker belongs
- **WHEN** it is decoded
- **THEN** `WwvbDecodeError` is raised

### Requirement: Minute-boundary synchronization

The system SHALL align frames in a continuous symbol stream by syncing on the
consecutive markers at second 59 and second 0, discarding symbols before the
first sync.

#### Scenario: Frames align on the double-marker

- **GIVEN** a stream of leading noise followed by two aligned minutes
- **WHEN** it is framed
- **THEN** exactly the two 60-symbol minutes are emitted in order

### Requirement: No fabricated samples

The collector SHALL propagate decode/timeout failures rather than emitting a
placeholder sample, so channel silence is handled by staleness detection.

#### Scenario: Decode failure produces no sample

- **GIVEN** a receiver whose read raises `WwvbDecodeError`
- **WHEN** the collector's `collect()` is called
- **THEN** the exception propagates and no sample is produced
```

- [ ] **Step 2: Update the README roadmap**

In `README.md`, update the WWVB roadmap bullet to reflect that the decoder now exists but hardware capture + runner wiring are still to come. Replace the existing line:

```markdown
- WWVB (60 kHz) receiver channel — best value-per-dollar independent time
```

with:

```markdown
- WWVB (60 kHz) receiver channel — auditable time-code **decoder + `wwvb_time_offset`
  channel implemented** (`collectors/wwvb.py`); real edge-capture adapter and
  runner/CLI wiring still to come
```

- [ ] **Step 3: Verify the docs reference real symbols**

Run: `PYTHONPATH=src python3 -c "from atri_sangam.collectors.wwvb import Symbol, symbol_from_low_ms, decode_frame, SymbolFrameReceiver, WwvbCollector, WwvbReading; from atri_sangam.models import CH_WWVB_TIME; from atri_sangam.exceptions import WwvbDecodeError; print('ok')"`
Expected: prints `ok`.

- [ ] **Step 4: Commit**

```bash
git add openspec/specs/wwvb-time/spec.md README.md
git commit -m "docs(wwvb): openspec contract + README roadmap update"
```

---

## Self-Review

**1. Spec coverage** — every design decision maps to a task:
- Auditable decoder (decision 1) → Tasks 1 (symbols), 2 (frame decode).
- Offline-testable core, defer wiring (decision 2) → Tasks 1–4 build the core; no runner/CLI/capture code appears (out of scope, noted in Task 5 README).
- Time-offset residual channel (decision 3) → Task 4 (`WwvbCollector`, `CH_WWVB_TIME`).
- Marker sync → Task 3. Detector defaults → Task 4. Exception → Task 1. Spec contract → Task 5.
- Files add/change list from the design → all covered.

**2. Placeholder scan** — no TBD/TODO; every code step shows complete code; the `encode_frame` test helper is independent of `decode_frame` (it sets bits from values; the decoder converts bits→calendar, so the known-UTC assertion genuinely tests the day-of-year→date math). Expected command outputs stated.

**3. Type consistency** — `Symbol` (ZERO/ONE/MARKER), `symbol_from_low_ms(low_ms, *, tolerance_ms)`, `decode_frame(symbols) -> datetime`, `_MINUTE/_HOUR/_DOY/_YEAR` tables, `SymbolFrameReceiver.frames(...) -> Iterator[list[Symbol]]`, `WwvbReading(utc, local_unix_time)`, `WwvbCollector(receiver).collect() -> Sample`, `CH_WWVB_TIME`, `WwvbDecodeError` are named identically across tasks and tests.

**Note (documented leniency):** `decode_frame` range-checks `doy` as `1..366` without cross-checking the leap-year bit, so a malformed frame claiming day 366 in a non-leap year yields a valid-but-wrong datetime rather than an error — acceptable because the resulting offset anomaly is itself caught by the step/cusum detector, and WWVB never transmits that combination.
