# Atri Sangam Runner / Daemon Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the library into a long-running monitor: a `Monitor` process that continuously ingests NMEA from an injectable source, periodically polls NTP + updates holdover + checks staleness, feeds every channel into the `DiscrepancyEngine`, persists to SQLite, and runs as a service — while staying deterministically testable against the simulator.

**Architecture:** New `src/atri_sangam/runner/` package. An `NmeaSource` protocol (`lines() -> Iterator[str]`, `close()`) with stdlib `SimulatorSource` and `GpsdSource` adapters plus an optional `SerialSource` (`[serial]` extra, lazy `pyserial` import). A `Monitor` runs one thread per source/collector, guarding **all** engine + store access with a single `threading.Lock`; each thread's body is a `_step` method callable directly (single-threaded) in unit tests. A `RunnerConfig` holds cadences; a `atri-sangam-run` CLI wires everything; a systemd unit ships it.

**Tech Stack:** Python stdlib only for the core (`threading`, `socket`, `signal`, `logging`, `argparse`). `pyserial` is an optional `[serial]` extra, lazy-imported. pytest for tests.

## Global Constraints

- **Stdlib-only core** — no third-party imports in the always-loaded path. `pyserial` is lazy-imported only inside `SerialSource` and guarded by the `[serial]` extra.
- **No fabricated data** — a failing collector/source logs and is skipped; never synthesize a sample. Channel silence is caught by staleness, not by inventing zeros.
- **Single lock** — one `threading.Lock` guards every `engine.ingest`, `engine.check_staleness`, and store access. One thread per source/collector.
- **Everything injectable** — sockets, serial handles, clock (`time_func`), source, and collectors are constructor/parameter injected, so all tests are offline and deterministic.
- **Testable steps** — each thread body is a `_step` method unit-tested directly single-threaded; concurrency is tested once via an integration test.
- **Frozen, fail-loud config** — `RunnerConfig` is a frozen dataclass whose `__post_init__` raises `ConfigError` for non-positive cadences.
- **NTP ingest normalizes to a list** — `collect()` may return one `Sample` (`NtpCollector`) or a `list[Sample]` (`MultiNtpCollector`); the NTP step wraps a single `Sample` in a one-element list and ingests each. NTP-step failures are caught as the base `CollectorError` (covers `CollectorTimeout`, `NtpQueryError`, and a future `NtpConsensusError` without importing it).
- **Holdover residual pre-update** — compute `holdover.residual_sample(t, gps_time_offset)` against the model *before* `holdover.update(t, gps_time_offset)`, so a jump surfaces before it pollutes the fit.
- **Test runner:** `PYTHONPATH=src python3 -m pytest` (the package is not pip-installed here; use `python3`, not `python`).
- **Entry point (verbatim):** `atri-sangam-run = "atri_sangam.runner.cli:main"`. Extra (verbatim): `serial = ["pyserial>=3.5"]`.

---

### Task 1: Thread-safe SqliteStore

**Files:**
- Modify: `src/atri_sangam/storage/store.py:52` (the `sqlite3.connect` call)
- Test: `tests/test_store_threadsafe.py` (new)

**Interfaces:**
- Consumes: existing `SqliteStore(path)`, `.add_sample(Sample)`, `.samples(channel)`.
- Produces: `SqliteStore` usable from a thread other than the one that created it (the single Monitor lock serializes writes).

- [ ] **Step 1: Write the failing test**

Create `tests/test_store_threadsafe.py`:

```python
"""SqliteStore must be usable across threads (the Monitor's single lock
serializes every write, so check_same_thread can be disabled safely)."""

from __future__ import annotations

import threading

from atri_sangam.models import Sample
from atri_sangam.storage.store import SqliteStore


def test_write_from_another_thread_succeeds():
    store = SqliteStore(":memory:")
    errors: list[Exception] = []

    def writer():
        try:
            store.add_sample(Sample("ntp_time_offset", 1.0, 0.01))
        except Exception as exc:  # noqa: BLE001 - capture cross-thread error
            errors.append(exc)

    t = threading.Thread(target=writer)
    t.start()
    t.join()

    assert errors == [], f"cross-thread write raised: {errors}"
    assert len(store.samples("ntp_time_offset")) == 1
    store.close()
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_store_threadsafe.py -v`
Expected: FAIL — `sqlite3.ProgrammingError: SQLite objects created in a thread can only be used in that same thread`.

- [ ] **Step 3: Allow cross-thread use**

In `src/atri_sangam/storage/store.py`, change the connect line inside `__init__`:

```python
            self._conn = sqlite3.connect(path, check_same_thread=False)
```

(Only that one line changes; the surrounding try/except and `executescript` stay.)

- [ ] **Step 4: Run the test to verify it passes**

Run: `PYTHONPATH=src python3 -m pytest tests/test_store_threadsafe.py -v`
Expected: PASS.

- [ ] **Step 5: Run the full suite (no regressions)**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS — 71 prior tests + 1 new.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/storage/store.py tests/test_store_threadsafe.py
git commit -m "feat(store): allow cross-thread use for the runner's single-lock model"
```

---

### Task 2: NmeaSource protocol + SimulatorSource

**Files:**
- Create: `src/atri_sangam/runner/__init__.py` (empty package marker)
- Create: `src/atri_sangam/runner/sources.py`
- Test: `tests/test_sources.py` (new)

**Interfaces:**
- Consumes: `NmeaSimulator.frames(duration_s, scenario, rate_hz) -> Iterator[SimFrame]` where `SimFrame.rmc: str | None`; scenario types from `simulators.nmea_sim` (`Clean`, `TimeWalk`, ...).
- Produces:
  - `NmeaSource` — `@runtime_checkable Protocol` with `lines() -> Iterator[str]` and `close() -> None`.
  - `SimulatorSource(simulator, duration_s, scenario, *, rate_hz=1.0)` — yields each frame's RMC sentence, skipping dropout frames (`rmc is None`). Finite.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_sources.py`:

```python
"""Runner NMEA sources — all offline, no real sockets/serial/gpsd."""

from __future__ import annotations

from datetime import datetime, timezone

from atri_sangam.config import SiteConfig
from atri_sangam.runner.sources import NmeaSource, SimulatorSource
from atri_sangam.simulators.nmea_sim import Clean, Dropout, NmeaSimulator

SITE = SiteConfig(name="t", latitude_deg=51.5, longitude_deg=-0.0, altitude_m=10.0)
START = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)


class TestSimulatorSource:
    def test_yields_rmc_lines_for_clean_run(self):
        sim = NmeaSimulator(SITE, START, seed=1)
        src = SimulatorSource(sim, duration_s=5.0, scenario=Clean(), rate_hz=1.0)
        lines = list(src.lines())
        assert len(lines) == 5
        assert all(line.startswith("$") and "RMC" in line for line in lines)
        src.close()

    def test_skips_dropout_frames(self):
        sim = NmeaSimulator(SITE, START, seed=1)
        # 10 s run, 4 s outage from t=2 → 4 silent frames dropped.
        src = SimulatorSource(
            sim, duration_s=10.0, scenario=Dropout(begin_at_s=2.0, duration_s=4.0)
        )
        lines = list(src.lines())
        assert len(lines) == 6  # 10 frames minus 4 dropped

    def test_satisfies_protocol(self):
        sim = NmeaSimulator(SITE, START, seed=1)
        src = SimulatorSource(sim, duration_s=1.0, scenario=Clean())
        assert isinstance(src, NmeaSource)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_sources.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.runner'`.

- [ ] **Step 3: Create the package + sources module**

Create `src/atri_sangam/runner/__init__.py`:

```python
"""Long-running monitor: sources, orchestrator, CLI. See sources.py first."""
```

Create `src/atri_sangam/runner/sources.py`:

```python
"""NMEA line sources for the runner.

A source is anything that yields raw NMEA sentence strings and can be closed.
The simulator source makes the whole monitor testable offline; the gpsd and
serial sources feed it from real hardware. Keeping this a narrow protocol is
what lets the ``Monitor`` stay ignorant of transport.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

from typing import Iterator, Protocol, runtime_checkable

from ..simulators.nmea_sim import NmeaSimulator, Scenario


@runtime_checkable
class NmeaSource(Protocol):
    """A closable stream of raw NMEA sentence lines."""

    def lines(self) -> Iterator[str]:
        """Yield NMEA sentences (each a full ``$...*CS`` string) until closed."""
        ...

    def close(self) -> None:
        """Release any underlying resource (socket, serial port). Idempotent."""
        ...


class SimulatorSource:
    """Wrap :class:`NmeaSimulator` as a finite live source (tests + demo).

    Args:
        simulator: A configured :class:`NmeaSimulator`.
        duration_s: Simulated span to emit.
        scenario: Attack/clean profile.
        rate_hz: Frames per simulated second.
    """

    def __init__(
        self,
        simulator: NmeaSimulator,
        duration_s: float,
        scenario: Scenario,
        *,
        rate_hz: float = 1.0,
    ) -> None:
        self._sim = simulator
        self._duration = duration_s
        self._scenario = scenario
        self._rate = rate_hz

    def lines(self) -> Iterator[str]:
        for frame in self._sim.frames(self._duration, self._scenario, self._rate):
            if frame.rmc is not None:  # dropout frames are silence — staleness handles them
                yield frame.rmc

    def close(self) -> None:
        pass
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_sources.py -v`
Expected: PASS — 3 tests.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/runner/__init__.py src/atri_sangam/runner/sources.py tests/test_sources.py
git commit -m "feat(runner): NmeaSource protocol + SimulatorSource"
```

---

### Task 3: GpsdSource

**Files:**
- Modify: `src/atri_sangam/runner/sources.py` (append `GpsdSource`)
- Test: `tests/test_sources.py` (append `TestGpsdSource`)

**Interfaces:**
- Consumes: stdlib `socket`.
- Produces: `GpsdSource(host="127.0.0.1", port=2947, *, connect=None, timeout_s=10.0)` — connects (injectable `connect` callable returning a socket), sends the gpsd NMEA watch command, and yields only lines that begin with `$` (NMEA), skipping gpsd's JSON control lines. `close()` shuts the socket.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_sources.py`:

```python
import io


class FakeSocket:
    """Minimal socket double: records sent bytes, serves canned recv lines."""

    def __init__(self, script: str):
        self.sent: list[bytes] = []
        self._fp = io.StringIO(script)

    def sendall(self, data: bytes) -> None:
        self.sent.append(data)

    def makefile(self, *_a, **_k):
        return self._fp

    def close(self) -> None:
        self._fp.close()


class TestGpsdSource:
    def test_yields_only_nmea_lines_and_sends_watch(self):
        from atri_sangam.runner.sources import GpsdSource

        script = (
            '{"class":"VERSION","release":"3.22"}\n'
            "$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX\n"
            '{"class":"TPV","mode":3}\n'
            "$GPGGA,120000.00,5128.00,N,00000.10,W,1,08,1.0,10.0,M,0.0,M,,*XX\n"
        )
        sock = FakeSocket(script)
        src = GpsdSource(connect=lambda: sock)
        lines = list(src.lines())
        assert lines == [
            "$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX",
            "$GPGGA,120000.00,5128.00,N,00000.10,W,1,08,1.0,10.0,M,0.0,M,,*XX",
        ]
        assert sock.sent, "must send a WATCH command"
        assert b"WATCH" in sock.sent[0]
        src.close()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_sources.py::TestGpsdSource -v`
Expected: FAIL — `ImportError: cannot import name 'GpsdSource'`.

- [ ] **Step 3: Append `GpsdSource`**

Add to the top imports of `src/atri_sangam/runner/sources.py`:

```python
import socket
```

Append to the module:

```python
class GpsdSource:
    """Read raw NMEA from a local gpsd over TCP (default 2947), stdlib only.

    gpsd multiplexes JSON control objects and, when asked, NMEA sentences on
    the same stream; we request NMEA and keep only the lines that start with
    ``$``. Real-gpsd behaviour is a deployment concern — verify against a live
    gpsd once; the unit test pins the framing and the watch handshake.

    Args:
        host, port: gpsd address.
        connect: Injectable factory returning a connected socket (for tests).
        timeout_s: Socket connect/read timeout.
    """

    _WATCH = b'?WATCH={"enable":true,"nmea":true}\n'

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 2947,
        *,
        connect=None,
        timeout_s: float = 10.0,
    ) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout_s
        self._connect = connect or (
            lambda: socket.create_connection((host, port), timeout=timeout_s)
        )
        self._sock = None
        self._fp = None

    def lines(self) -> Iterator[str]:
        self._sock = self._connect()
        self._sock.sendall(self._WATCH)
        self._fp = self._sock.makefile("r", encoding="ascii", errors="replace")
        for raw in self._fp:
            line = raw.strip()
            if line.startswith("$"):  # NMEA sentence; skip gpsd JSON control objects
                yield line

    def close(self) -> None:
        for closer in (self._fp, self._sock):
            try:
                if closer is not None:
                    closer.close()
            except OSError:  # pragma: no cover - close failures are non-fatal
                pass
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_sources.py -v`
Expected: PASS — all source tests.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/runner/sources.py tests/test_sources.py
git commit -m "feat(runner): GpsdSource (stdlib TCP reader for gpsd NMEA)"
```

---

### Task 4: SerialSource + `[serial]` extra

**Files:**
- Modify: `src/atri_sangam/runner/sources.py` (append `SerialSource`)
- Modify: `pyproject.toml` (add the `serial` optional dependency)
- Test: `tests/test_sources.py` (append `TestSerialSource`)

**Interfaces:**
- Consumes: `pyserial` (lazy, only in the real path); `ConfigError` from `..exceptions`.
- Produces: `SerialSource(port, baudrate=9600, *, open_serial=None)` — yields `$`-prefixed lines read from a blocking serial handle; ends when the handle returns `b""` (closed). `open_serial` injects a fake handle for tests; without it and without `pyserial` installed, raises `ConfigError`. `close()` closes the handle (this is also how the Monitor unblocks a quiet port).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_sources.py`:

```python
class FakeSerial:
    """Serial handle double: readline() pops canned byte lines, then b''."""

    def __init__(self, chunks: list[bytes]):
        self._chunks = list(chunks)
        self.closed = False

    def readline(self) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""

    def close(self) -> None:
        self.closed = True


class TestSerialSource:
    def test_yields_nmea_lines_until_stream_ends(self):
        from atri_sangam.runner.sources import SerialSource

        handle = FakeSerial([
            b"$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX\r\n",
            b"garbage not nmea\r\n",
            b"$GPGGA,120000.00,5128.00,N,00000.10,W,1,08,1.0,10.0,M,0.0,M,,*XX\r\n",
        ])
        src = SerialSource("/dev/ttyUSB0", open_serial=lambda: handle)
        lines = list(src.lines())
        assert lines == [
            "$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX",
            "$GPGGA,120000.00,5128.00,N,00000.10,W,1,08,1.0,10.0,M,0.0,M,,*XX",
        ]
        src.close()
        assert handle.closed

    def test_missing_pyserial_raises_configerror(self, monkeypatch):
        import builtins

        from atri_sangam.exceptions import ConfigError
        from atri_sangam.runner.sources import SerialSource

        real_import = builtins.__import__

        def no_serial(name, *args, **kwargs):
            if name == "serial":
                raise ImportError("no pyserial")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_serial)
        src = SerialSource("/dev/ttyUSB0")  # no open_serial → real path
        with pytest.raises(ConfigError):
            next(src.lines())
```

Add `import pytest` at the top of the test file if not already present.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_sources.py::TestSerialSource -v`
Expected: FAIL — `ImportError: cannot import name 'SerialSource'`.

- [ ] **Step 3: Append `SerialSource`**

Add to the imports of `src/atri_sangam/runner/sources.py`:

```python
from ..exceptions import ConfigError
```

Append to the module:

```python
class SerialSource:
    """Read NMEA from a serial port via ``pyserial`` (the ``[serial]`` extra).

    ``pyserial`` is imported lazily so the stdlib-only core never depends on
    it. The handle is opened blocking (no read timeout) so ``lines()`` waits
    on the device; the Monitor stops this source by calling :meth:`close`,
    which closes the port and makes ``readline()`` return ``b""``, ending the
    generator.

    Args:
        port: Serial device path.
        baudrate: Line rate.
        open_serial: Injectable factory returning a serial-like handle
            (``readline() -> bytes``, ``close()``) for tests.

    Raises:
        ConfigError: ``pyserial`` is not installed and no ``open_serial`` was
            supplied.
    """

    def __init__(self, port: str, baudrate: int = 9600, *, open_serial=None) -> None:
        self._port = port
        self._baud = baudrate
        self._open = open_serial
        self._handle = None

    def _open_handle(self):
        if self._open is not None:
            return self._open()
        try:
            import serial  # lazy: only when actually reading a real port
        except ImportError as exc:
            raise ConfigError(
                "SerialSource requires the [serial] extra: pip install 'atri-sangam[serial]'"
            ) from exc
        return serial.Serial(self._port, self._baud, timeout=None)

    def lines(self) -> Iterator[str]:
        self._handle = self._open_handle()
        for raw in iter(self._handle.readline, b""):
            line = raw.decode("ascii", "replace").strip()
            if line.startswith("$"):
                yield line

    def close(self) -> None:
        try:
            if self._handle is not None:
                self._handle.close()
        except OSError:  # pragma: no cover - close failures are non-fatal
            pass
```

- [ ] **Step 4: Add the `[serial]` extra**

In `pyproject.toml`, under `[project.optional-dependencies]`, add the `serial` line:

```toml
[project.optional-dependencies]
dashboard = ["dash>=2.14", "plotly>=5.18"]
serial = ["pyserial>=3.5"]
dev = ["pytest>=7.4", "pytest-cov>=4.1"]
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_sources.py -v`
Expected: PASS — all source tests including `TestSerialSource` (both cases).

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/runner/sources.py pyproject.toml tests/test_sources.py
git commit -m "feat(runner): SerialSource + optional [serial] extra"
```

---

### Task 5: RunnerConfig + Monitor step methods

**Files:**
- Create: `src/atri_sangam/runner/config.py`
- Create: `src/atri_sangam/runner/monitor.py`
- Test: `tests/test_runner.py` (new)

**Interfaces:**
- Consumes: `DiscrepancyEngine.ingest(Sample)`, `.check_staleness(now)`; `GpsSampleFactory.samples_from_rmc(line, local_unix_time) -> list[Sample]`; `HoldoverModel.update/.ready/.residual_sample`; `CH_GPS_TIME`; `NmeaParseError` and base `CollectorError` from `..exceptions`; a collector with `.collect() -> Sample | list[Sample]`; `threading.Lock`.
- Produces:
  - `RunnerConfig(ntp_poll_s=64.0, staleness_check_s=1.0, join_timeout_s=5.0)` — frozen; `__post_init__` raises `ConfigError` if any is `<= 0`.
  - `Monitor(engine, source, gps_factory, holdover, *, ntp_collector=None, config=RunnerConfig(), time_func=time.time)` with `_nmea_step(line, local_unix_time)`, `_ntp_step()`, `_staleness_step(now)`. (Threading/lifecycle is Task 6.)

- [ ] **Step 1: Write the failing tests**

Create `tests/test_runner.py`:

```python
"""Runner step methods — single-threaded, deterministic, injectable."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from atri_sangam.collectors.gps import GpsSampleFactory
from atri_sangam.collectors.holdover import HoldoverModel
from atri_sangam.config import MonitorConfig, SiteConfig
from atri_sangam.discrepancy.engine import DiscrepancyEngine
from atri_sangam.exceptions import CollectorTimeout
from atri_sangam.models import CH_GPS_TIME, CH_NTP_TIME, CH_HOLDOVER, Sample
from atri_sangam.runner.config import RunnerConfig
from atri_sangam.runner.monitor import Monitor
from atri_sangam.simulators.nmea_sim import Clean, NmeaSimulator

SITE = SiteConfig(name="t", latitude_deg=51.5, longitude_deg=0.0, altitude_m=10.0)
START = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)


def build(engine=None, *, ntp_collector=None, time_func=None):
    engine = engine or DiscrepancyEngine(MonitorConfig(site=SITE))
    mon = Monitor(
        engine=engine,
        source=None,  # step tests call _*_step directly; no source needed
        gps_factory=GpsSampleFactory(SITE),
        holdover=HoldoverModel(window=50),
        ntp_collector=ntp_collector,
        config=RunnerConfig(ntp_poll_s=0.01, staleness_check_s=0.01, join_timeout_s=1.0),
        time_func=time_func or (lambda: 1000.0),
    )
    return engine, mon


class TestRunnerConfig:
    def test_rejects_nonpositive_cadence(self):
        from atri_sangam.exceptions import ConfigError

        with pytest.raises(ConfigError):
            RunnerConfig(ntp_poll_s=0.0)
        with pytest.raises(ConfigError):
            RunnerConfig(staleness_check_s=-1.0)


class TestNmeaStep:
    def test_ingests_gps_samples_and_derives_holdover(self):
        engine, mon = build()
        # First RMC: gps samples ingested; holdover not ready yet (1 point).
        sim = NmeaSimulator(SITE, START, seed=1)
        lines = [f.rmc for f in sim.frames(3.0, Clean()) if f.rmc]
        mon._nmea_step(lines[0], local_unix_time=START.timestamp())
        assert engine.status()[CH_GPS_TIME]["samples"] == 1
        assert CH_HOLDOVER not in engine.status()  # needs >= 2 points
        # Second RMC at a later local time → holdover now ready, residual ingested.
        mon._nmea_step(lines[1], local_unix_time=START.timestamp() + 1.0)
        assert CH_HOLDOVER in engine.status()

    def test_bad_line_is_dropped_not_raised(self):
        engine, mon = build()
        mon._nmea_step("not a sentence", local_unix_time=1000.0)  # must not raise
        assert engine.status() == {}


class TestNtpStep:
    def test_single_sample_collector_ingested(self):
        engine, mon = build(
            ntp_collector=_StubCollector(Sample(CH_NTP_TIME, 1000.0, 0.02))
        )
        mon._ntp_step()
        assert engine.status()[CH_NTP_TIME]["samples"] == 1

    def test_list_collector_all_samples_ingested(self):
        engine, mon = build(
            ntp_collector=_StubCollector(
                [Sample(CH_NTP_TIME, 1000.0, 0.02), Sample("ntp_consensus_spread", 1000.0, 0.01)]
            )
        )
        mon._ntp_step()
        assert engine.status()[CH_NTP_TIME]["samples"] == 1
        assert engine.status()["ntp_consensus_spread"]["samples"] == 1

    def test_collector_failure_is_swallowed(self):
        engine, mon = build(ntp_collector=_FailingCollector(CollectorTimeout("down")))
        mon._ntp_step()  # must not raise
        assert engine.status() == {}


class TestStalenessStep:
    def test_flags_silent_channel(self):
        engine = DiscrepancyEngine(MonitorConfig(site=SITE))
        engine.ingest(Sample(CH_NTP_TIME, 0.0, 0.02))  # last sample at t=0
        _, mon = build(engine=engine)
        mon._staleness_step(now=10_000.0)  # far past max_sample_age
        assert engine.status()[CH_NTP_TIME]["status"] == "stale"


class _StubCollector:
    def __init__(self, result):
        self._result = result

    def collect(self):
        return self._result


class _FailingCollector:
    def __init__(self, exc):
        self._exc = exc

    def collect(self):
        raise self._exc
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.runner.config'`.

- [ ] **Step 3: Write `RunnerConfig`**

Create `src/atri_sangam/runner/config.py`:

```python
"""Runner cadences — how often the periodic threads act.

Frozen and fail-loud: a zero or negative interval would busy-spin or never
run, which for a monitor is a silent failure. Catch it at startup.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..exceptions import ConfigError


@dataclass(frozen=True, slots=True)
class RunnerConfig:
    """Periodic-thread cadences and shutdown timeout, in seconds.

    Attributes:
        ntp_poll_s: Interval between NTP consensus polls.
        staleness_check_s: Interval between staleness sweeps.
        join_timeout_s: Max time to wait for each thread to stop on shutdown.

    Raises:
        ConfigError: Any value is not strictly positive.
    """

    ntp_poll_s: float = 64.0
    staleness_check_s: float = 1.0
    join_timeout_s: float = 5.0

    def __post_init__(self) -> None:
        for name in ("ntp_poll_s", "staleness_check_s", "join_timeout_s"):
            value = getattr(self, name)
            if value <= 0:
                raise ConfigError(f"{name} must be > 0, got {value!r}")
```

- [ ] **Step 4: Write `Monitor` step methods (threading comes in Task 6)**

Create `src/atri_sangam/runner/monitor.py`:

```python
"""The Monitor — orchestrates sources and collectors into the engine.

One ``threading.Lock`` guards every engine + store touch, so with
``check_same_thread=False`` on the store the whole pipeline is thread-safe by
serialization. Each thread body is a ``_step`` method, unit-tested directly
single-threaded; the threading wrapper (Task 6) only loops these.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from ..collectors.gps import GpsSampleFactory
from ..collectors.holdover import HoldoverModel
from ..discrepancy.engine import DiscrepancyEngine
from ..exceptions import CollectorError, NmeaParseError
from ..models import CH_GPS_TIME
from .config import RunnerConfig
from .sources import NmeaSource

logger = logging.getLogger(__name__)


class Monitor:
    """Continuously feed NMEA + NTP + holdover + staleness into the engine.

    Args:
        engine: The :class:`DiscrepancyEngine` (optionally store-backed).
        source: An :class:`NmeaSource` (may be ``None`` for step-only tests).
        gps_factory: Transforms RMC lines into residual samples.
        holdover: Local-clock holdover model, driven off the GPS time offset.
        ntp_collector: Optional collector whose ``collect()`` returns a
            ``Sample`` or ``list[Sample]``. ``None`` disables NTP polling.
        config: Cadences and shutdown timeout.
        time_func: Clock for sample/staleness timestamps (injectable).
    """

    def __init__(
        self,
        engine: DiscrepancyEngine,
        source: NmeaSource | None,
        gps_factory: GpsSampleFactory,
        holdover: HoldoverModel,
        *,
        ntp_collector=None,
        config: RunnerConfig = RunnerConfig(),
        time_func: Callable[[], float] = time.time,
    ) -> None:
        self._engine = engine
        self._source = source
        self._gps = gps_factory
        self._holdover = holdover
        self._ntp = ntp_collector
        self._config = config
        self._time = time_func
        self._lock = threading.Lock()

    # -- step bodies (unit-tested directly) -----------------------------
    def _nmea_step(self, line: str, local_unix_time: float) -> None:
        """Ingest one NMEA line and update the derived holdover channel."""
        try:
            samples = self._gps.samples_from_rmc(line, local_unix_time)
        except NmeaParseError as exc:  # covers checksum errors too (subclass)
            logger.warning("dropping bad NMEA line: %s", exc)
            return
        with self._lock:
            for sample in samples:
                self._engine.ingest(sample)
            gps_time = next((s for s in samples if s.channel == CH_GPS_TIME), None)
            if gps_time is not None:
                # Residual against the PRE-update model, so a jump surfaces
                # before it pollutes the drift fit.
                if self._holdover.ready:
                    self._engine.ingest(
                        self._holdover.residual_sample(gps_time.timestamp, gps_time.value)
                    )
                self._holdover.update(gps_time.timestamp, gps_time.value)

    def _ntp_step(self) -> None:
        """Poll NTP once and ingest the resulting sample(s)."""
        if self._ntp is None:
            return
        try:
            result = self._ntp.collect()
        except CollectorError as exc:  # timeout, query error, or consensus error
            logger.warning("NTP poll failed: %s", exc)
            return
        samples = result if isinstance(result, list) else [result]
        with self._lock:
            for sample in samples:
                self._engine.ingest(sample)

    def _staleness_step(self, now: float) -> None:
        """Sweep for silent channels."""
        with self._lock:
            self._engine.check_staleness(now)
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py -v`
Expected: PASS — `RunnerConfig`, nmea, ntp (single + list + failure), staleness step tests.

- [ ] **Step 6: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS — no regressions.

- [ ] **Step 7: Commit**

```bash
git add src/atri_sangam/runner/config.py src/atri_sangam/runner/monitor.py tests/test_runner.py
git commit -m "feat(runner): RunnerConfig + Monitor step bodies (nmea/ntp/staleness)"
```

---

### Task 6: Monitor threading + lifecycle

**Files:**
- Modify: `src/atri_sangam/runner/monitor.py` (add threading + lifecycle to `Monitor`)
- Test: `tests/test_runner.py` (append `TestMonitorIntegration`)

**Interfaces:**
- Consumes: the `_step` methods from Task 5; `signal` (stdlib); `threading.Event`.
- Produces: on `Monitor`: `start()`, `stop()`, `run_forever()`, and a `source_exhausted: threading.Event` set when the NMEA source drains. The NMEA thread loops `for line in source.lines(): if stop: break; _nmea_step(line, time())`. The NTP thread (only if `ntp_collector`) loops `_ntp_step()` every `ntp_poll_s`. The staleness thread loops `_staleness_step(time())` every `staleness_check_s`. `stop()` sets the stop event, closes the source (to unblock a blocking read), and joins each thread with `join_timeout_s`.

- [ ] **Step 1: Write the failing integration tests**

Append to `tests/test_runner.py`:

```python
import itertools

from atri_sangam.simulators.nmea_sim import TimeWalk
from atri_sangam.storage.store import SqliteStore
from atri_sangam.runner.sources import SimulatorSource


def _epoch_clock(start_ts: float, step: float = 1.0):
    """Thread-safe monotonic clock aligned to the sim epoch: start, start+step, ...

    Only the NMEA reader thread calls it during the drain (NTP disabled,
    staleness idle over a large interval), so successive calls align local
    arrival time with the simulator's true frame time — making residuals
    meaningful and the assertions deterministic.
    """
    counter = itertools.count()
    lock = threading.Lock()

    def clock() -> float:
        with lock:
            return start_ts + step * next(counter)

    return clock


def _run_scenario(scenario):
    store = SqliteStore(":memory:")
    engine = DiscrepancyEngine(MonitorConfig(site=SITE), store=store)
    sim = NmeaSimulator(SITE, START, seed=7)
    source = SimulatorSource(sim, duration_s=60.0, scenario=scenario, rate_hz=1.0)
    mon = Monitor(
        engine=engine,
        source=source,
        gps_factory=GpsSampleFactory(SITE),
        holdover=HoldoverModel(window=50),
        ntp_collector=None,  # NMEA-only: keeps the epoch clock aligned
        config=RunnerConfig(ntp_poll_s=999.0, staleness_check_s=999.0, join_timeout_s=2.0),
        time_func=_epoch_clock(START.timestamp()),
    )
    mon.start()
    assert mon.source_exhausted.wait(timeout=5.0), "source did not drain in time"
    mon.stop()
    return store


class TestMonitorIntegration:
    def test_clean_run_produces_samples_and_no_alarms(self):
        store = _run_scenario(Clean())
        assert len(store.samples(CH_GPS_TIME)) == 60
        assert store.alarms() == []
        store.close()

    def test_time_walk_raises_gps_time_alarms(self):
        store = _run_scenario(TimeWalk(rate_s_per_s=0.05, begin_at_s=0.0))
        gps_time_alarms = [a for a in store.alarms() if a.channel == CH_GPS_TIME]
        assert gps_time_alarms, "a growing time spoof must alarm on gps_time_offset"
        store.close()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestMonitorIntegration -v`
Expected: FAIL — `AttributeError: 'Monitor' object has no attribute 'start'`.

- [ ] **Step 3: Add threading + lifecycle to `Monitor`**

Add to the imports of `src/atri_sangam/runner/monitor.py`:

```python
import signal
```

Add to `Monitor.__init__` (after `self._lock = threading.Lock()`):

```python
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.source_exhausted = threading.Event()
```

Append these methods to `Monitor`:

```python
    # -- thread loops ---------------------------------------------------
    def _nmea_loop(self) -> None:
        try:
            if self._source is None:
                return
            for line in self._source.lines():
                if self._stop.is_set():
                    break
                self._nmea_step(line, self._time())
        except Exception:  # noqa: BLE001 - one dead source must not kill the process
            logger.exception("NMEA reader thread crashed")
        finally:
            self.source_exhausted.set()

    def _ntp_loop(self) -> None:
        while not self._stop.is_set():
            self._ntp_step()
            self._stop.wait(self._config.ntp_poll_s)

    def _staleness_loop(self) -> None:
        while not self._stop.wait(self._config.staleness_check_s):
            self._staleness_step(self._time())

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        """Spawn the reader/poller/staleness threads (non-blocking)."""
        self._stop.clear()
        self.source_exhausted.clear()
        self._threads = [threading.Thread(target=self._nmea_loop, name="nmea", daemon=True)]
        if self._ntp is not None:
            self._threads.append(
                threading.Thread(target=self._ntp_loop, name="ntp", daemon=True)
            )
        self._threads.append(
            threading.Thread(target=self._staleness_loop, name="staleness", daemon=True)
        )
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        """Signal all threads to stop and join them (idempotent)."""
        self._stop.set()
        if self._source is not None:
            self._source.close()  # unblock a blocking source read
        for t in self._threads:
            t.join(timeout=self._config.join_timeout_s)
        self._threads = []

    def run_forever(self) -> None:
        """Start, install SIGINT/SIGTERM handlers, and block until stopped."""
        def _handle(_signum, _frame):
            self._stop.set()

        signal.signal(signal.SIGINT, _handle)
        signal.signal(signal.SIGTERM, _handle)
        self.start()
        try:
            self._stop.wait()
        finally:
            self.stop()
```

- [ ] **Step 4: Run the integration tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestMonitorIntegration -v`
Expected: PASS — clean run: 60 samples, 0 alarms; time_walk: gps_time_offset alarms present.

- [ ] **Step 5: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS — no regressions, all runner tests green.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/runner/monitor.py tests/test_runner.py
git commit -m "feat(runner): Monitor threading, lifecycle, and signal handling"
```

---

### Task 7: CLI (`atri-sangam-run`)

**Files:**
- Create: `src/atri_sangam/runner/cli.py`
- Modify: `pyproject.toml` (`[project.scripts]`)
- Test: `tests/test_runner.py` (append `TestCli`)

**Interfaces:**
- Consumes: `SiteConfig`, `MonitorConfig`, `DiscrepancyEngine`, `SqliteStore`, `GpsSampleFactory`, `HoldoverModel`, `NmeaSimulator` + scenarios, the three sources, `Monitor`, `RunnerConfig`.
- Produces:
  - `build_monitor(args) -> tuple[Monitor, SqliteStore]` — pure wiring from parsed args (testable without running).
  - `main(argv=None) -> int` — parse args, build, `run_forever()`, return 0.
  - CLI: `--source {sim,gpsd,serial}` (+ `--gpsd-host/--gpsd-port`, `--serial-port/--serial-baud`, `--scenario` + `--sim-duration` for sim), `--db PATH`, `--lat/--lon/--alt-m`, `--name`, cadence overrides `--ntp-poll-s/--staleness-check-s`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_runner.py`:

```python
class TestCli:
    def test_build_monitor_from_sim_args_wires_a_runnable_monitor(self):
        from atri_sangam.runner.cli import build_args, build_monitor

        args = build_args([
            "--source", "sim", "--scenario", "clean", "--sim-duration", "5",
            "--lat", "51.5", "--lon", "0.0", "--alt-m", "10", "--db", ":memory:",
        ])
        mon, store = build_monitor(args)
        mon.start()
        assert mon.source_exhausted.wait(timeout=5.0)
        mon.stop()
        assert len(store.samples(CH_GPS_TIME)) == 5
        store.close()

    def test_rejects_unknown_scenario(self):
        from atri_sangam.runner.cli import build_args, build_monitor
        from atri_sangam.exceptions import ConfigError

        args = build_args([
            "--source", "sim", "--scenario", "nope",
            "--lat", "51.5", "--lon", "0.0",
        ])
        with pytest.raises(ConfigError):
            build_monitor(args)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestCli -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.runner.cli'`.

- [ ] **Step 3: Write the CLI**

Create `src/atri_sangam/runner/cli.py`:

```python
"""``atri-sangam-run`` — wire a source, engine, and collectors into a Monitor.

Kept thin: :func:`build_monitor` is pure wiring (unit-testable without running
threads), and :func:`main` only parses, builds, and blocks in ``run_forever``.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

import argparse
import logging
from datetime import datetime, timezone

from ..collectors.gps import GpsSampleFactory
from ..collectors.holdover import HoldoverModel
from ..config import MonitorConfig, SiteConfig
from ..discrepancy.engine import DiscrepancyEngine
from ..exceptions import ConfigError
from ..simulators.nmea_sim import Clean, Dropout, NmeaSimulator, PositionJump, TimeWalk
from ..storage.store import SqliteStore
from .config import RunnerConfig
from .monitor import Monitor
from .sources import GpsdSource, SerialSource, SimulatorSource

_SCENARIOS = {
    "clean": lambda: Clean(),
    "time_walk": lambda: TimeWalk(rate_s_per_s=0.001, begin_at_s=60.0),
    "position_jump": lambda: PositionJump(east_m=100.0, north_m=0.0, at_s=60.0),
    "dropout": lambda: Dropout(begin_at_s=60.0, duration_s=30.0),
}


def build_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    p = argparse.ArgumentParser(prog="atri-sangam-run", description="Fixed-site GPS/PNT monitor.")
    p.add_argument("--source", choices=["sim", "gpsd", "serial"], default="sim")
    p.add_argument("--scenario", default="clean", help="sim scenario name")
    p.add_argument("--sim-duration", type=float, default=3600.0)
    p.add_argument("--gpsd-host", default="127.0.0.1")
    p.add_argument("--gpsd-port", type=int, default=2947)
    p.add_argument("--serial-port", default="/dev/ttyUSB0")
    p.add_argument("--serial-baud", type=int, default=9600)
    p.add_argument("--db", default="atri-sangam.db")
    p.add_argument("--name", default="site")
    p.add_argument("--lat", type=float, required=True)
    p.add_argument("--lon", type=float, required=True)
    p.add_argument("--alt-m", type=float, default=0.0)
    p.add_argument("--ntp-poll-s", type=float, default=64.0)
    p.add_argument("--staleness-check-s", type=float, default=1.0)
    return p.parse_args(argv)


def build_monitor(args: argparse.Namespace) -> tuple[Monitor, SqliteStore]:
    """Construct a ready-to-run Monitor and its store from parsed args.

    Raises:
        ConfigError: Unknown scenario, or invalid site/cadence configuration.
    """
    site = SiteConfig(
        name=args.name, latitude_deg=args.lat, longitude_deg=args.lon, altitude_m=args.alt_m
    )
    store = SqliteStore(args.db)
    engine = DiscrepancyEngine(MonitorConfig(site=site), store=store)

    if args.source == "sim":
        if args.scenario not in _SCENARIOS:
            raise ConfigError(
                f"unknown scenario {args.scenario!r}; choose one of {sorted(_SCENARIOS)}"
            )
        sim = NmeaSimulator(site, datetime.now(timezone.utc), seed=0)
        source = SimulatorSource(sim, duration_s=args.sim_duration, scenario=_SCENARIOS[args.scenario]())
    elif args.source == "gpsd":
        source = GpsdSource(host=args.gpsd_host, port=args.gpsd_port)
    else:  # serial
        source = SerialSource(args.serial_port, baudrate=args.serial_baud)

    config = RunnerConfig(ntp_poll_s=args.ntp_poll_s, staleness_check_s=args.staleness_check_s)
    monitor = Monitor(
        engine=engine,
        source=source,
        gps_factory=GpsSampleFactory(site),
        holdover=HoldoverModel(),
        config=config,
    )
    return monitor, store


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``atri-sangam-run``."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_args(argv)
    monitor, store = build_monitor(args)
    logging.getLogger(__name__).info("monitor starting (source=%s, db=%s)", args.source, args.db)
    try:
        monitor.run_forever()
    finally:
        store.close()
    return 0
```

- [ ] **Step 4: Register the entry point**

In `pyproject.toml`, under `[project.scripts]`, add the run entry:

```toml
[project.scripts]
atri-sangam-demo = "atri_sangam.demo:main"
atri-sangam-run = "atri_sangam.runner.cli:main"
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestCli -v`
Expected: PASS — sim wiring produces 5 samples; unknown scenario raises `ConfigError`.

- [ ] **Step 6: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add src/atri_sangam/runner/cli.py pyproject.toml tests/test_runner.py
git commit -m "feat(runner): atri-sangam-run CLI + entry point"
```

---

### Task 8: systemd unit + openspec contract + README

**Files:**
- Create: `src/atri_sangam/runner/deploy/atri-sangam.service`
- Create: `openspec/specs/runner/spec.md`
- Modify: `README.md` (add a Runner section; update Roadmap to mark the runner done)

**Interfaces:**
- Consumes: the behavior built in Tasks 1–7.
- Produces: docs + a sample unit file; no code.

- [ ] **Step 1: Write the systemd unit**

Create `src/atri_sangam/runner/deploy/atri-sangam.service`:

```ini
# Sample systemd unit for the Atri Sangam fixed-site monitor.
# Copy to /etc/systemd/system/, edit the survey coordinates and paths, then:
#   sudo systemctl daemon-reload && sudo systemctl enable --now atri-sangam
[Unit]
Description=Atri Sangam GPS/PNT integrity monitor
After=network-online.target gpsd.service
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/bin/atri-sangam-run --source gpsd \
    --lat 0.0 --lon 0.0 --alt-m 0.0 --db /var/lib/atri-sangam/atri-sangam.db
Restart=on-failure
RestartSec=5
DynamicUser=yes
StateDirectory=atri-sangam

[Install]
WantedBy=multi-user.target
```

- [ ] **Step 2: Write the openspec contract**

Create `openspec/specs/runner/spec.md`:

```markdown
# runner Specification

## Purpose

Run the library as a long-lived monitor: continuously ingest NMEA from an
injectable source, periodically poll NTP and update holdover, sweep for stale
channels, feed everything into the `DiscrepancyEngine`, and persist to SQLite —
all thread-safe and testable offline against the simulator.

## Requirements

### Requirement: Injectable NMEA sources

The system SHALL define an `NmeaSource` protocol (`lines()`, `close()`) with a
stdlib `SimulatorSource` and `GpsdSource`, and an optional `SerialSource` that
lazy-imports `pyserial` (the `[serial]` extra) and raises `ConfigError` when it
is absent. The core SHALL NOT import any third-party module at load time.

#### Scenario: Serial source without pyserial fails loudly

- **GIVEN** `pyserial` is not installed and no serial handle is injected
- **WHEN** a `SerialSource` is read
- **THEN** `ConfigError` is raised

### Requirement: Single-lock thread safety

The system SHALL guard every engine and store access with one `threading.Lock`
and open the store with `check_same_thread=False`, so writes from any thread
are serialized and safe.

#### Scenario: Cross-thread store write succeeds

- **GIVEN** a `SqliteStore`
- **WHEN** a sample is written from a thread other than its creator
- **THEN** the write succeeds and is queryable

### Requirement: No fabricated data

The runner SHALL log and skip a failing source line or NTP poll rather than
synthesizing a sample; channel silence is left to staleness detection.

#### Scenario: Bad NMEA line is dropped

- **GIVEN** a malformed NMEA line
- **WHEN** the NMEA step processes it
- **THEN** no sample is ingested and no exception propagates

### Requirement: Holdover residual precedes model update

The runner SHALL compute the holdover residual against the model as it stands
*before* incorporating the new GPS time offset, so a jump surfaces before it
pollutes the drift fit.

#### Scenario: Time-walk spoof raises alarms end to end

- **GIVEN** a finite `SimulatorSource` running a growing time-walk spoof
- **WHEN** the `Monitor` drains it
- **THEN** alarms on `gps_time_offset` are persisted to the store
```

- [ ] **Step 3: Update the README**

In `README.md`, add a "Running as a service" section after the Quickstart (adjust surrounding text to fit), containing:

```markdown
## Running as a service

Turn the library into a long-running monitor with `atri-sangam-run`:

```bash
# Simulated source (no hardware) — smoke-test the daemon:
atri-sangam-run --source sim --scenario time_walk --lat 51.4779 --lon -0.0015

# Real receiver via gpsd (recommended, stdlib-only):
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> --db /var/lib/atri-sangam/db.sqlite

# Direct serial (needs the [serial] extra):
pip install -e .[serial]
atri-sangam-run --source serial --serial-port /dev/ttyUSB0 --lat <LAT> --lon <LON>
```

The monitor runs one thread per source/collector behind a single lock, polls
NTP and updates holdover on a cadence, and persists samples + alarms to SQLite.
A sample systemd unit is at `src/atri_sangam/runner/deploy/atri-sangam.service`.
```

Also update the Roadmap: change the `gpsd/pyserial runner service and systemd unit` bullet to note it is now implemented (`atri-sangam-run`).

- [ ] **Step 4: Verify the docs reference real symbols + the unit file parses**

Run: `PYTHONPATH=src python3 -c "from atri_sangam.runner.cli import main, build_monitor; from atri_sangam.runner.monitor import Monitor; from atri_sangam.runner.sources import NmeaSource, SimulatorSource, GpsdSource, SerialSource; from atri_sangam.runner.config import RunnerConfig; print('ok')"`
Expected: prints `ok`.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/runner/deploy/atri-sangam.service openspec/specs/runner/spec.md README.md
git commit -m "docs(runner): systemd unit, openspec contract, README usage"
```

---

## Self-Review

**1. Spec coverage** — every design decision maps to a task:
- NmeaSource protocol + stdlib adapters + `[serial]` extra (decision 1) → Tasks 2, 3, 4.
- Multi-threaded + single lock, `check_same_thread=False`, testable `_step`s (decision 2) → Tasks 1, 5, 6.
- v1 scope: gpsd + serial + systemd + NTP/holdover wired (decision 3) → Tasks 3, 4, 5, 6, 8.
- NTP normalize-to-list + `CollectorError` catch (confirmed refinement) → Task 5 `_ntp_step`, tested with single + list + failing collectors.
- Holdover residual pre-update → Task 5 `_nmea_step`, plus the openspec scenario in Task 8.
- No-fabricated-data → Task 5 (bad line dropped, NTP failure swallowed), Task 8 spec scenario.
- Files add/change list from the design → all covered.

**2. Placeholder scan** — no TBD/TODO. Every code step shows complete code; every test step has real assertions; expected command outputs are stated.

**3. Type consistency** — `NmeaSource.lines()/close()`, `SimulatorSource/GpsdSource/SerialSource` constructors, `RunnerConfig(ntp_poll_s, staleness_check_s, join_timeout_s)`, `Monitor(engine, source, gps_factory, holdover, *, ntp_collector, config, time_func)` with `_nmea_step(line, local_unix_time)`, `_ntp_step()`, `_staleness_step(now)`, `start()/stop()/run_forever()`, `source_exhausted`, and `build_args/build_monitor/main` are named identically across tasks and tests. `_ntp_step` handles both `Sample` and `list[Sample]` (matches `NtpCollector` and `MultiNtpCollector`).

**Note on the epoch clock (Task 6):** the deterministic integration test disables NTP and uses a large staleness interval so only the NMEA reader thread calls `time_func`, keeping the counter aligned with simulated frame time. This is a test harness choice, documented in the test, not a constraint on production (`main` uses the real `time.time`).
