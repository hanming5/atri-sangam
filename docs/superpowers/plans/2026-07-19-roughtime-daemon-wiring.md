# Roughtime Daemon Wiring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Wire the existing Roughtime collector into `atri-sangam-run` as an opt-in, cryptographically-verified time channel, driven by explicit `--roughtime-server` / `--roughtime-pubkey` flags.

**Architecture:** Mirror the daemon's existing opt-in-collector pattern. A new CLI builder constructs a `RoughtimeCollector` (or `None`); the `Monitor` gains a `roughtime_collector` param plus a `_roughtime_step` / `_roughtime_loop` pair and spawns its poll thread only when the collector is set. The step/loop follow the **NTP** shape (periodic network poll, swallow `CollectorError` and keep looping) — NOT the WWVB shape (finite edge stream that breaks on `CollectorTimeout`).

**Tech Stack:** Python (stdlib core), `argparse`, `threading`; Ed25519 verification via the existing `[roughtime]` extra (`cryptography`). Existing classes reused unchanged: `RoughtimeClient`, `RoughtimeCollector` (`collectors/roughtime.py`), `default_verify` (`collectors/roughtime_ed25519.py`).

## Global Constraints

- **Opt-in, off by default.** No `--roughtime-server` → channel disabled, no thread spawned. Same as NTP/WWVB.
- **Explicit trust only.** The server's Ed25519 public key is operator-supplied via `--roughtime-pubkey` (base64). Never hardcoded; no trust-all fallback.
- **Key validation is fail-fast at startup.** A server without a pubkey, a non-base64 key, a key whose decoded length ≠ 32 bytes, or a missing `[roughtime]` extra all raise `ConfigError` from `build_monitor` — before any thread starts. Never mid-run.
- **No fabricated data.** A failed poll (timeout or verification failure) is logged at `warning` and produces no sample; staleness detection covers the silence. Both `CollectorTimeout` and `RoughtimeError` subclass `CollectorError`, so one `except CollectorError` covers them.
- **Everything injectable.** Collector/client are constructor params; all tests are offline and deterministic via stub collectors — no network, no real sockets.
- **Defaults:** `--roughtime-port` = `2002`; `--roughtime-poll-s` = `300.0` (gentle Roughtime cadence).
- **Channel constant:** `CH_ROUGHTIME_TIME` (already in `models.py`), the channel `RoughtimeCollector.collect()` emits.

---

### Task 1: RunnerConfig gains `roughtime_poll_s`

**Files:**
- Modify: `src/atri_sangam/runner/config.py`
- Test: `tests/test_runner.py` (class `TestRunnerConfig`)

**Interfaces:**
- Produces: `RunnerConfig(roughtime_poll_s: float = 300.0)`, validated `> 0` like the other cadences.

- [ ] **Step 1: Write the failing test**

Add to the existing `TestRunnerConfig` class in `tests/test_runner.py`:

```python
    def test_rejects_nonpositive_roughtime_poll(self):
        from atri_sangam.exceptions import ConfigError

        with pytest.raises(ConfigError):
            RunnerConfig(roughtime_poll_s=0.0)

    def test_roughtime_poll_defaults_to_300(self):
        assert RunnerConfig().roughtime_poll_s == 300.0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestRunnerConfig -v`
Expected: FAIL — `TypeError: __init__() got an unexpected keyword argument 'roughtime_poll_s'` and `AttributeError`.

- [ ] **Step 3: Write minimal implementation**

In `src/atri_sangam/runner/config.py`, add the field and include it in the validation loop. The class becomes:

```python
    ntp_poll_s: float = 64.0
    staleness_check_s: float = 1.0
    join_timeout_s: float = 5.0
    roughtime_poll_s: float = 300.0

    def __post_init__(self) -> None:
        for name in ("ntp_poll_s", "staleness_check_s", "join_timeout_s", "roughtime_poll_s"):
            value = getattr(self, name)
            if value <= 0:
                raise ConfigError(f"{name} must be > 0, got {value!r}")
```

Also add `roughtime_poll_s: Interval between Roughtime polls.` to the docstring's Attributes list.

- [ ] **Step 4: Run test to verify it passes**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestRunnerConfig -v`
Expected: PASS (all four tests in the class).

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/runner/config.py tests/test_runner.py
git commit -m "feat(runner): add roughtime_poll_s cadence to RunnerConfig"
```

---

### Task 2: Monitor gains the Roughtime step, loop, and thread

**Files:**
- Modify: `src/atri_sangam/runner/monitor.py`
- Test: `tests/test_runner.py` (new class `TestRoughtimeRunner`)

**Interfaces:**
- Consumes: `RunnerConfig.roughtime_poll_s` (Task 1); `CH_ROUGHTIME_TIME` from `..models`; `CollectorError` (already imported in monitor.py).
- Produces: `Monitor(..., roughtime_collector=None)` stored as `self._roughtime`; `_roughtime_step()`; `_roughtime_loop()`; a daemon thread named `"roughtime"` spawned in `start()` only when `self._roughtime is not None`.

**Design note:** Follow `_ntp_step` / `_ntp_loop`, NOT `_wwvb_step` / `_wwvb_loop`. Roughtime is a periodic network poll: a `CollectorTimeout` is transient (retry next interval), never end-of-stream. So the step swallows all `CollectorError` and the loop never breaks on timeout. No `roughtime_exhausted` event (that concept is WWVB-only, for a finite edge file).

- [ ] **Step 1: Write the failing test**

Add a new class to `tests/test_runner.py` (after `TestWwvbRunner`). It reuses the existing module-level `build`, `_StubCollector`, and `_FailingCollector` helpers:

```python
class TestRoughtimeRunner:
    def test_roughtime_step_ingests_sample(self):
        from atri_sangam.models import CH_ROUGHTIME_TIME

        engine = DiscrepancyEngine(MonitorConfig(site=SITE))
        _, mon = build(engine=engine)
        mon._roughtime = _StubCollector(Sample(CH_ROUGHTIME_TIME, 1000.0, 0.003))
        mon._roughtime_step()
        assert engine.status()[CH_ROUGHTIME_TIME]["samples"] == 1

    def test_roughtime_step_swallows_collector_error(self):
        engine = DiscrepancyEngine(MonitorConfig(site=SITE))
        _, mon = build(engine=engine)
        mon._roughtime = _FailingCollector(CollectorTimeout("roughtime down"))
        mon._roughtime_step()  # must not raise
        assert engine.status() == {}

    def test_roughtime_step_noop_when_disabled(self):
        engine = DiscrepancyEngine(MonitorConfig(site=SITE))
        _, mon = build(engine=engine)
        assert mon._roughtime is None
        mon._roughtime_step()  # must not raise
        assert engine.status() == {}

    def test_roughtime_thread_spawned_only_when_enabled(self):
        from atri_sangam.models import CH_ROUGHTIME_TIME

        engine = DiscrepancyEngine(MonitorConfig(site=SITE))
        _, mon = build(engine=engine)
        mon._roughtime = _StubCollector(Sample(CH_ROUGHTIME_TIME, 1000.0, 0.003))
        mon.start()
        try:
            names = {t.name for t in mon._threads}
            assert "roughtime" in names
        finally:
            mon.stop()
        # at least one poll happened within the 0.01s cadence before stop
        assert engine.status()[CH_ROUGHTIME_TIME]["samples"] >= 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestRoughtimeRunner -v`
Expected: FAIL — `AttributeError: 'Monitor' object has no attribute '_roughtime'` / `_roughtime_step`.

- [ ] **Step 3: Write minimal implementation**

In `src/atri_sangam/runner/monitor.py`:

(a) Add the constructor keyword param and store it. In `__init__`, after the `wwvb_collector=None,` param add `roughtime_collector=None,`, and after `self._wwvb = wwvb_collector` add:

```python
        self._roughtime = roughtime_collector
```

(b) Add the step body after `_ntp_step` (it mirrors `_ntp_step`, single-sample only):

```python
    def _roughtime_step(self) -> None:
        """Poll Roughtime once and ingest the verified-time sample."""
        if self._roughtime is None:
            return
        try:
            sample = self._roughtime.collect()
        except CollectorError as exc:  # timeout or verification/parse failure
            logger.warning("Roughtime poll failed: %s", exc)
            return
        with self._lock:
            self._engine.ingest(sample)
```

(c) Add the loop after `_ntp_loop` (mirrors `_ntp_loop` exactly):

```python
    def _roughtime_loop(self) -> None:
        while not self._stop.is_set():
            self._roughtime_step()
            self._stop.wait(self._config.roughtime_poll_s)
```

(d) In `start()`, add the thread spawn after the `if self._wwvb is not None:` block and before the staleness thread append:

```python
        if self._roughtime is not None:
            self._threads.append(
                threading.Thread(target=self._roughtime_loop, name="roughtime", daemon=True)
            )
```

(e) Add `roughtime_collector: Optional collector whose collect() returns a Roughtime time-offset Sample. None disables Roughtime polling.` to the `__init__` docstring Args list.

- [ ] **Step 4: Run test to verify it passes**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestRoughtimeRunner -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/runner/monitor.py tests/test_runner.py
git commit -m "feat(runner): Monitor Roughtime poll step, loop, and thread"
```

---

### Task 3: CLI flags + collector builder + wiring

**Files:**
- Modify: `src/atri_sangam/runner/cli.py`
- Test: `tests/test_runner.py` (new class `TestRoughtimeCli`)

**Interfaces:**
- Consumes: `Monitor(roughtime_collector=...)` (Task 2); `RunnerConfig(roughtime_poll_s=...)` (Task 1); `RoughtimeClient`, `RoughtimeCollector` (`collectors/roughtime.py`); `default_verify` (`collectors/roughtime_ed25519.py`); `ConfigError`.
- Produces: CLI flags `--roughtime-server`, `--roughtime-pubkey`, `--roughtime-port`, `--roughtime-poll-s`; helper `_build_roughtime_collector(server, pubkey_b64, port)`; wiring in `build_monitor` that passes the built collector and `roughtime_poll_s` into `Monitor`/`RunnerConfig`.

**A valid 32-byte base64 test key** (decodes to exactly 32 bytes; use verbatim):
`gD63hSj3ScS+wuOeGrubXlq35N1c5Lby/S+T7MNTjxo=`

- [ ] **Step 1: Write the failing test**

Add a new class to `tests/test_runner.py`:

```python
class TestRoughtimeCli:
    BASE = ["--source", "sim", "--scenario", "clean", "--lat", "51.5",
            "--lon", "0.0", "--db", ":memory:"]
    KEY = "gD63hSj3ScS+wuOeGrubXlq35N1c5Lby/S+T7MNTjxo="  # decodes to 32 bytes

    def test_no_roughtime_server_disables_channel(self):
        from atri_sangam.runner.cli import build_args, build_monitor

        mon, store = build_monitor(build_args(self.BASE))
        assert mon._roughtime is None
        store.close()

    def test_server_and_pubkey_wire_collector(self):
        from atri_sangam.collectors.roughtime import RoughtimeCollector
        from atri_sangam.runner.cli import build_args, build_monitor

        mon, store = build_monitor(build_args(
            self.BASE + ["--roughtime-server", "roughtime.example.org",
                         "--roughtime-pubkey", self.KEY]
        ))
        assert isinstance(mon._roughtime, RoughtimeCollector)
        store.close()

    def test_server_without_pubkey_raises(self):
        from atri_sangam.exceptions import ConfigError
        from atri_sangam.runner.cli import build_args, build_monitor

        args = build_args(self.BASE + ["--roughtime-server", "roughtime.example.org"])
        with pytest.raises(ConfigError):
            build_monitor(args)

    def test_bad_base64_pubkey_raises(self):
        from atri_sangam.exceptions import ConfigError
        from atri_sangam.runner.cli import build_args, build_monitor

        args = build_args(self.BASE + ["--roughtime-server", "r.example.org",
                                       "--roughtime-pubkey", "not!base64!"])
        with pytest.raises(ConfigError):
            build_monitor(args)

    def test_wrong_length_pubkey_raises(self):
        import base64

        from atri_sangam.exceptions import ConfigError
        from atri_sangam.runner.cli import build_args, build_monitor

        short = base64.b64encode(b"tooshort").decode()  # 8 bytes, not 32
        args = build_args(self.BASE + ["--roughtime-server", "r.example.org",
                                       "--roughtime-pubkey", short])
        with pytest.raises(ConfigError):
            build_monitor(args)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestRoughtimeCli -v`
Expected: FAIL — `AttributeError: 'Namespace' object has no attribute 'roughtime_server'` (the args don't exist yet).

- [ ] **Step 3: Write minimal implementation**

In `src/atri_sangam/runner/cli.py`:

(a) Add `import base64` after `import argparse` (keep alphabetical-ish with existing stdlib imports: `argparse`, `base64`, `logging`, `os`).

(b) Add the imports for the Roughtime classes, after the `from ..collectors.ntp_consensus import MultiNtpCollector` line:

```python
from ..collectors.roughtime import RoughtimeClient, RoughtimeCollector
```

(c) Add the four flags in `build_args`, after the `--wwvb-edge-source` argument block (before `return p.parse_args(argv)`):

```python
    p.add_argument(
        "--roughtime-server",
        default=None,
        metavar="HOST",
        help="Roughtime server hostname; enables the cryptographically-verified "
        "time channel. Requires --roughtime-pubkey. Omit to run without Roughtime.",
    )
    p.add_argument(
        "--roughtime-pubkey",
        default=None,
        metavar="BASE64",
        help="the server's long-term Ed25519 public key (base64, 32 bytes). "
        "Required with --roughtime-server.",
    )
    p.add_argument("--roughtime-port", type=int, default=2002)
    p.add_argument("--roughtime-poll-s", type=float, default=300.0)
```

(d) Add the builder after `_build_ntp_collector`:

```python
def _build_roughtime_collector(server: str | None, pubkey_b64: str | None, port: int):
    """Build a RoughtimeCollector from explicit server + base64 Ed25519 key.

    Returns ``None`` when no server is given (channel disabled). Fails fast at
    startup — never mid-run — on a missing/invalid key or a missing [roughtime]
    extra, so a misconfigured trust anchor cannot silently disable verification.

    Raises:
        ConfigError: Server without a pubkey; non-base64 or non-32-byte key; or
            the [roughtime] extra (Ed25519 verifier) is unavailable.
    """
    if server is None:
        return None
    if pubkey_b64 is None:
        raise ConfigError("--roughtime-pubkey is required with --roughtime-server")
    try:
        key = base64.b64decode(pubkey_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ConfigError(f"--roughtime-pubkey is not valid base64: {exc}") from exc
    if len(key) != 32:
        raise ConfigError(
            f"--roughtime-pubkey must decode to 32 bytes, got {len(key)}"
        )
    # Resolve the Ed25519 verifier now so a missing [roughtime] extra fails at
    # startup, not on the first poll. default_verify() raises ConfigError itself.
    from ..collectors.roughtime_ed25519 import default_verify

    client = RoughtimeClient(server, key, port=port, verify=default_verify())
    return RoughtimeCollector(client)
```

Note: `base64.b64decode(..., validate=True)` raises `binascii.Error` (a `ValueError` subclass) on invalid input — add `import binascii` alongside `import base64` to name it explicitly in the `except`.

(e) In `build_monitor`, after the `wwvb_collector` block and before the `config = RunnerConfig(...)` line, add:

```python
    roughtime_collector = _build_roughtime_collector(
        args.roughtime_server, args.roughtime_pubkey, args.roughtime_port
    )
```

(f) Change the `config = RunnerConfig(...)` line to include the new cadence:

```python
    config = RunnerConfig(
        ntp_poll_s=args.ntp_poll_s,
        staleness_check_s=args.staleness_check_s,
        roughtime_poll_s=args.roughtime_poll_s,
    )
```

(g) Add `roughtime_collector=roughtime_collector,` to the `Monitor(...)` call, after `wwvb_collector=wwvb_collector,`.

- [ ] **Step 4: Run test to verify it passes**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py::TestRoughtimeCli -v`
Expected: PASS (5 tests).

- [ ] **Step 5: Run the full suite (no regressions)**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS — previous 171 + the new tests, zero failures.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/runner/cli.py tests/test_runner.py
git commit -m "feat(runner): --roughtime-server CLI wiring (explicit base64 pubkey)"
```

---

### Task 4: Documentation — README + CHANGELOG

**Files:**
- Modify: `README.md`
- Create: entry in `CHANGELOG.md`

**Interfaces:** none (docs only).

- [ ] **Step 1: Update the README "Running as a service" section**

In `README.md`, in the `atri-sangam-run` examples block, add a Roughtime example after the NTP example (around the existing `--ntp-server` block):

```markdown
# Add the Roughtime channel (opt-in): cryptographically-verified network time.
# Needs the server's long-term Ed25519 public key (base64) — no trust-all
# fallback. Requires the [roughtime] extra.
pip install -e .[roughtime]
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> \
    --roughtime-server roughtime.cloudflare.com \
    --roughtime-pubkey gD63hSj3ScS+wuOeGrubXlq35N1c5Lby/S+T7MNTjxo=
```

- [ ] **Step 2: Update the Roughtime prose + Roadmap in the README**

Replace the sentence `Daemon CLI wiring (\`--roughtime-server\`) is a follow-up.` (in the Roughtime paragraph under "Running as a service") with:

```markdown
The daemon exposes it live via `--roughtime-server` + `--roughtime-pubkey`.
```

In the Roadmap bullet for Roughtime, change the trailing `daemon \`--roughtime-server\` CLI wiring is a follow-up` to `daemon \`--roughtime-server\` CLI wiring **implemented**`.

- [ ] **Step 3: Add the CHANGELOG entry**

In `CHANGELOG.md`, add a new section directly above the `## [0.1.0]` section:

```markdown
## [0.1.1] — 2026-07-19

### Added
- **Roughtime in the daemon.** `atri-sangam-run` now exposes the
  cryptographically-verified Roughtime time channel live via
  `--roughtime-server` + `--roughtime-pubkey` (base64 Ed25519 key, no trust-all
  fallback), with `--roughtime-port` (default 2002) and `--roughtime-poll-s`
  (default 300). Opt-in and off by default; invalid or missing keys, and a
  missing `[roughtime]` extra, fail fast at startup. Previously Roughtime was
  available only in the `atri-sangam-compare` demo.

[0.1.1]: https://github.com/wegofwd2020-hub/atri-sangam/releases/tag/v0.1.1
```

- [ ] **Step 4: Commit**

```bash
git add README.md CHANGELOG.md
git commit -m "docs: document --roughtime-server daemon wiring for 0.1.1"
```

---

## Self-Review (author checklist, completed)

- **Spec coverage:** CLI flags + builder (Task 3), monitor step/loop/thread (Task 2), config cadence (Task 1), error table (fail-fast `ConfigError` cases in Task 3; runtime swallow in Task 2), tests (all four tasks), docs (Task 4) — every spec section maps to a task.
- **Placeholder scan:** none — every code step contains the exact code.
- **Type consistency:** `_roughtime` attribute name, `roughtime_collector` param, `roughtime_poll_s` config field, and `CH_ROUGHTIME_TIME` channel are used identically across Tasks 1–3. Builder signature `_build_roughtime_collector(server, pubkey_b64, port)` matches its call site in `build_monitor`.
- **Correctness note carried:** step/loop follow the NTP (periodic-poll, swallow-`CollectorError`) pattern, explicitly NOT the WWVB (finite-stream, break-on-timeout) pattern — called out in Task 2 so the implementer does not copy the wrong neighbor.
