# NMEA Input Bounds Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bound and range-check the one untrusted input surface — the NMEA parser and the transports that feed it.

**Architecture:** Three independent hardenings on the same surface: degree-range validation in `_parse_latlon`, a sentence-length cap in `validate_sentence`, and a per-read byte cap in the gpsd and serial transports so a stream that never sends a newline cannot make the reader buffer without limit.

**Tech Stack:** Python 3.10+, standard library only in the core (`dependencies = []`), pytest.

**Source:** `project-critique/atri-sangam-critique.md` v2.0, priority action 2 (§2 and §5). Both findings have been open since v1.0.

## Global Constraints

- **The core stays standard-library only.** `pyproject.toml` has `dependencies = []`.
- **Typed failures only.** Parser rejections raise `NmeaParseError` (or its subclass `NmeaChecksumError`) — never a bare `ValueError`. See `collectors/nmea.py` and `exceptions.py`.
- **A rejected sentence must not kill the daemon.** `Monitor._nmea_step` already catches `NmeaParseError` and logs it (`monitor.py`), so every rejection added here degrades to a dropped line, which staleness then covers if it persists.
- **Do NOT merge to `main`.** Push the branch and open a PR.
- **This branch is based on `main`, not on `feat/alarm-clear-window`.** The two are independent — different files — and PR #25 stays reviewable on its own. Do not rebase onto it.

## Why now — the escalation

v1.0 of the critique rated the unbounded sentence scan **latent**, explicitly because "no serial transport exists yet", and said to remember it when the runner was built. The runner was built. `GpsdSource.lines()` iterates a text-mode socket file object and `SerialSource.lines()` iterates `readline()`, neither bounding length, so the parser's one untrusted surface is now reachable from a real device or anything that can talk to port 2947.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/atri_sangam/collectors/nmea.py` | **Modify.** Degree-range check in `_parse_latlon`; length cap in `validate_sentence`. |
| `src/atri_sangam/runner/sources.py` | **Modify.** Bounded reads in `GpsdSource.lines()` and `SerialSource.lines()`. |
| `tests/test_nmea.py` | **Extend.** Parser rejection tests. |
| `tests/test_sources.py` | **Extend.** Transport bound tests; `FakeSerial.readline` gains a size parameter. |
| `openspec/specs/nmea-ingestion/spec.md` | **Modify.** New requirement + scenarios. |
| `CHANGELOG.md` | **Modify.** Fixed entries, including the one behaviour change. |

---

### Task 1: Degree-range validation in `_parse_latlon`

**Files:**
- Modify: `src/atri_sangam/collectors/nmea.py` — `_parse_latlon` (around line 62)
- Test: `tests/test_nmea.py` (extend)

**Interfaces:**
- Consumes: `NmeaParseError` (already imported in the module).
- Produces: no signature change. `_parse_latlon(value: str, hemi: str) -> float` still, now rejecting out-of-range degrees.

**Key design point — the hemisphere already tells us which limit applies.** `N`/`S` mean latitude (≤ 90°), `E`/`W` mean longitude (≤ 180°). The function is called as `_parse_latlon(f[3], f[4])` for latitude and `_parse_latlon(f[5], f[6])` for longitude (`nmea.py:158-159`), so no new parameter and no caller change is needed.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_nmea.py`:

```python
class TestLatLonRange:
    """Degrees are bounded, matching SiteConfig's own range checks."""

    def _rmc(self, lat_field: str, lat_hemi: str) -> str:
        return wrap(
            f"GPRMC,120000.00,A,{lat_field},{lat_hemi},"
            "00000.0900,W,0.0,0.0,180726,,,A"
        )

    def test_latitude_above_90_is_rejected(self):
        # 9130.0000 parses as 91 degrees 30 minutes = 91.5 deg — checksum-valid,
        # physically impossible, and previously accepted.
        with pytest.raises(NmeaParseError):
            nmea.parse_rmc(self._rmc("9130.0000", "N"))

    def test_valid_high_latitude_still_accepted(self):
        data = nmea.parse_rmc(self._rmc("8930.0000", "N"))
        assert data.latitude_deg == pytest.approx(89.5)

    def test_exactly_90_degrees_is_accepted(self):
        data = nmea.parse_rmc(self._rmc("9000.0000", "N"))
        assert data.latitude_deg == pytest.approx(90.0)

    def test_longitude_above_180_is_rejected(self):
        with pytest.raises(NmeaParseError):
            nmea._parse_latlon("18100.0000", "E")

    def test_the_hemisphere_letter_fixes_the_limit(self):
        # 179.5 is a fine longitude and an impossible latitude — same digits,
        # different limit, which is why the hemisphere can drive the bound.
        assert nmea._parse_latlon("17930.0000", "E") == pytest.approx(179.5)
        with pytest.raises(NmeaParseError):
            nmea._parse_latlon("17930.0000", "N")
```

These use the conventions already in `tests/test_nmea.py:17-19`: the module is
imported as `nmea`, `NmeaParseError` is already imported at the top, and
`wrap(payload)` appends a computed checksum. Note the field is
**`RmcData.latitude_deg`**, not `.latitude`.

`_parse_latlon` has exactly one caller — `parse_rmc` (`nmea.py:158-159`).
`parse_gga` reads only quality, satellite count, HDOP and altitude, so there is
no second unvalidated coordinate path to fix.

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_nmea.py -k LatLonRange -q`
Expected: `test_latitude_above_90_is_rejected`, `test_longitude_above_180_is_rejected` and the second half of `test_longitude_between_90_and_180_is_accepted` FAIL — no range check exists. The "accepted" cases pass already.

- [ ] **Step 3: Add the range check**

Replace `_parse_latlon` in `src/atri_sangam/collectors/nmea.py`:

```python
def _parse_latlon(value: str, hemi: str) -> float:
    """Convert NMEA ``ddmm.mmmm``/``dddmm.mmmm`` + hemisphere to signed degrees.

    The hemisphere letter also fixes the valid range: ``N``/``S`` are latitudes
    (|deg| <= 90), ``E``/``W`` longitudes (|deg| <= 180). Bounding here matters
    because a checksum-valid but impossible fix would otherwise flow into
    ``haversine_m()`` and produce a numerically valid, meaningless distance.

    Raises:
        NmeaParseError: On empty/invalid fields, bad hemisphere letters,
            minutes >= 60, or degrees outside the hemisphere's range.
    """
    if not value or hemi not in ("N", "S", "E", "W"):
        raise NmeaParseError(f"invalid lat/lon field: {value!r} {hemi!r}")
    try:
        raw = float(value)
    except ValueError as exc:
        raise NmeaParseError(f"non-numeric lat/lon field: {value!r}") from exc
    degrees = int(raw // 100)
    minutes = raw - degrees * 100
    if minutes >= 60:
        raise NmeaParseError(f"minutes >= 60 in lat/lon field: {value!r}")
    deg = degrees + minutes / 60.0
    limit = 90.0 if hemi in ("N", "S") else 180.0
    if deg > limit:
        raise NmeaParseError(
            f"{'latitude' if limit == 90.0 else 'longitude'} out of range: "
            f"{deg:g} deg exceeds {limit:g} ({value!r} {hemi!r})"
        )
    return -deg if hemi in ("S", "W") else deg
```

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_nmea.py -q`
Expected: all pass, including the pre-existing NMEA tests.

Then the full suite: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass. If a simulator test fails, read the generated sentence before changing anything — a simulator emitting an out-of-range fix would be a real bug in the simulator, not a reason to loosen the check.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/collectors/nmea.py tests/test_nmea.py
git commit -m "fix(nmea): reject out-of-range latitude and longitude

_parse_latlon checked the hemisphere letter and minutes < 60 but never
bounded degrees, so a checksum-valid '9130.0000,N' parsed to 91.5 deg
latitude and flowed into haversine_m() as a numerically valid,
physically meaningless distance.

The hemisphere letter already says which limit applies — N/S are
latitudes, E/W longitudes — so the bound needs no new parameter and no
caller change. This matches the range checks SiteConfig and
solar_position() have always had, in a module whose docstring claims
auditable correctness.

Open since the first review."
```

---

### Task 2: Sentence-length cap in `validate_sentence`

**Files:**
- Modify: `src/atri_sangam/collectors/nmea.py` — module constant + `validate_sentence`
- Test: `tests/test_nmea.py` (extend)

**Interfaces:**
- Consumes: `NmeaParseError`.
- Produces: module constant `MAX_SENTENCE_LEN = 82`. Task 3 references it when sizing its transport cap.

**Behaviour change to call out in review:** NMEA 0183 caps a sentence at 82 characters including the leading `$` and trailing CRLF. Sentences longer than that are out of spec and will now be rejected. A non-conforming receiver that emits longer sentences would have them dropped where previously they were parsed. This is intended — an unbounded scan on the one untrusted surface is the thing being closed — but it belongs in the CHANGELOG, which Task 4 does.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_nmea.py`:

```python
class TestSentenceLengthCap:
    """The checksum scan is bounded — the parser's one untrusted surface."""

    def test_over_long_sentence_is_rejected(self):
        # Valid framing and a real checksum, but longer than NMEA 0183 allows.
        sentence = wrap("GPRMC," + "0" * (nmea.MAX_SENTENCE_LEN + 50))
        with pytest.raises(NmeaParseError, match="too long"):
            nmea.validate_sentence(sentence)

    def test_a_sentence_at_the_limit_is_accepted(self):
        # Land exactly on the limit: '$' + payload + '*' + 2 checksum chars.
        payload = "GPRMC" + "0" * (nmea.MAX_SENTENCE_LEN - 1 - 5 - 3)
        sentence = wrap(payload)
        assert len(sentence) == nmea.MAX_SENTENCE_LEN
        assert nmea.validate_sentence(sentence) == payload

    def test_a_stream_with_no_terminator_is_rejected_not_scanned(self):
        # No '*XX' at all, and very long: refused on length, without XOR-ing
        # the whole thing first.
        with pytest.raises(NmeaParseError, match="too long"):
            nmea.validate_sentence("$" + "A" * 100_000)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_nmea.py -k SentenceLengthCap -q`
Expected: FAIL — `ImportError: cannot import name 'MAX_SENTENCE_LEN'`

- [ ] **Step 3: Add the constant and the cap**

In `src/atri_sangam/collectors/nmea.py`, add after the imports:

```python
# NMEA 0183 caps a sentence at 82 characters including the leading '$' and the
# trailing CRLF. Bounding here keeps the checksum XOR proportional to a fixed
# maximum rather than to whatever a transport hands us.
MAX_SENTENCE_LEN = 82
```

and add the check to `validate_sentence`, immediately after the strip and before any scanning:

```python
    s = sentence.strip()
    if len(s) > MAX_SENTENCE_LEN:
        raise NmeaParseError(
            f"sentence too long: {len(s)} chars exceeds the NMEA 0183 maximum "
            f"of {MAX_SENTENCE_LEN}: {s[:30]!r}..."
        )
    if not s.startswith("$"):
```

The order matters: the length check must come **before** `rfind("*")` and `compute_checksum`, so an over-long input is refused without being scanned.

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_nmea.py -q`
Expected: all pass.

Then the full suite: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass. If a GSV test fails on length, check the generated sentence — the simulator should be emitting conforming sentences, and one that exceeds 82 characters is a simulator bug worth fixing rather than a reason to raise the cap.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/collectors/nmea.py tests/test_nmea.py
git commit -m "fix(nmea): bound the sentence length before the checksum scan

validate_sentence stripped, searched for the last '*', and XOR-ed the
whole payload with no upper bound, so a corrupt or hostile stream that
never emits a terminator would be scanned proportional to whatever the
transport handed over.

Now refused above the NMEA 0183 maximum of 82 characters, checked before
any scanning. Behaviour change: a non-conforming receiver emitting
longer sentences will have them dropped.

The first review rated this latent because no serial transport existed.
It does now."
```

---

### Task 3: Bounded reads in the transports

**Files:**
- Modify: `src/atri_sangam/runner/sources.py` — `GpsdSource.lines()`, `SerialSource.lines()`
- Test: `tests/test_sources.py` (extend; `FakeSerial.readline` gains a size parameter)

**Interfaces:**
- Consumes: `MAX_SENTENCE_LEN` from Task 2.
- Produces: module constant `MAX_LINE_BYTES` in `sources.py`.

**Why the parser cap is not enough:** `validate_sentence` only sees a line after the transport has already assembled it. `GpsdSource` iterates a text-mode socket file object and `SerialSource` calls `readline()`; both buffer until a newline arrives, so a stream that never sends one grows the buffer without limit before the parser is ever consulted. The bound has to be at the read.

**Test-double change, and why it is correct:** `FakeSerial.readline(self)` currently takes no size argument (`tests/test_sources.py:91`). Real `pyserial` inherits `readline(size=-1)` from `io.IOBase`, so the double is the thing that is wrong — it models an API narrower than the one production uses. Widen the double; do not narrow the production call. `FakeSocket.makefile` returns an `io.StringIO`, which already supports `readline(size)`, so the gpsd path needs no double change.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_sources.py`:

```python
class TestTransportLineBounds:
    """A stream that never sends a newline must not grow the read unbounded."""

    def test_gpsd_read_is_bounded(self):
        from atri_sangam.runner.sources import MAX_LINE_BYTES, GpsdSource

        # One '$' followed by a very long run with no newline anywhere.
        sock = FakeSocket("$" + "A" * (MAX_LINE_BYTES * 10))
        src = GpsdSource(connect=lambda: sock)
        lines = list(src.lines())
        assert lines, "the bounded read still yields what it managed to read"
        assert all(len(line) <= MAX_LINE_BYTES for line in lines)

    def test_serial_read_is_bounded(self):
        from atri_sangam.runner.sources import MAX_LINE_BYTES, SerialSource

        handle = FakeSerial([b"$" + b"A" * (MAX_LINE_BYTES * 10)])
        src = SerialSource("/dev/null", open_serial=lambda: handle)
        lines = list(src.lines())
        assert all(len(line) <= MAX_LINE_BYTES for line in lines)
        src.close()

    def test_serial_still_yields_normal_sentences(self):
        from atri_sangam.runner.sources import SerialSource

        handle = FakeSerial([
            b"$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX\r\n",
        ])
        src = SerialSource("/dev/null", open_serial=lambda: handle)
        assert list(src.lines()) == [
            "$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX"
        ]
        src.close()
```

and widen the existing double at `tests/test_sources.py:91`:

```python
    def readline(self, size: int = -1) -> bytes:
        """Pop a canned line, honouring a byte cap like io.IOBase.readline."""
        if not self._chunks:
            return b""
        chunk = self._chunks[0]
        if size is not None and 0 <= size < len(chunk):
            self._chunks[0] = chunk[size:]      # leave the remainder for the next read
            return chunk[:size]
        return self._chunks.pop(0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_sources.py -q`
Expected: FAIL — `ImportError: cannot import name 'MAX_LINE_BYTES'`

- [ ] **Step 3: Add the constant**

In `src/atri_sangam/runner/sources.py`, after the imports:

```python
# Read cap per line. Comfortably above the NMEA 0183 maximum of 82 so a
# conforming sentence is never truncated, while still bounding what a stream
# that never sends a newline can make us buffer. An over-long line is truncated
# here and then refused by validate_sentence, which enforces the real limit.
MAX_LINE_BYTES = 128
```

- [ ] **Step 4: Bound the gpsd read**

In `GpsdSource.lines()`, replace the iteration:

```python
    def lines(self) -> Iterator[str]:
        self._sock = self._connect()
        self._sock.sendall(self._WATCH)
        self._fp = self._sock.makefile("r", encoding="ascii", errors="replace")
        # Bounded read: a stream that never sends a newline cannot make us
        # buffer without limit before the parser is ever consulted.
        for raw in iter(lambda: self._fp.readline(MAX_LINE_BYTES), ""):
            line = raw.strip()
            if line.startswith("$"):  # NMEA sentence; skip gpsd JSON control objects
                yield line
```

- [ ] **Step 5: Bound the serial read**

In `SerialSource.lines()`:

```python
    def lines(self) -> Iterator[str]:
        self._handle = self._open_handle()
        # Bounded read, same reasoning as GpsdSource: pyserial inherits
        # readline(size) from io.IOBase.
        for raw in iter(lambda: self._handle.readline(MAX_LINE_BYTES), b""):
            line = raw.decode("ascii", "replace").strip()
            if line.startswith("$"):
                yield line
```

- [ ] **Step 6: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_sources.py -q`
Expected: all pass, including the pre-existing gpsd and serial tests.

Then the full suite: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass.

- [ ] **Step 7: Smoke-test the daemon against the simulator**

```bash
cd /tmp && rm -f bounds.db*
PYTHONPATH=<repo>/src timeout 20 python3 -c \
  "import sys; from atri_sangam.runner.cli import main; sys.exit(main())" \
  --source sim --scenario clean --sim-duration 60 \
  --lat 51.5 --lon -0.001 --db bounds.db > bounds.log 2>&1
# exit=124 expected: run_forever() blocks until the timeout kills it.
grep -ci "dropping bad NMEA line" bounds.log
python3 -c "
import sqlite3
c = sqlite3.connect('file:/tmp/bounds.db?mode=ro', uri=True)
print('samples:', c.execute('SELECT count(*) FROM samples').fetchone()[0])
print('alarms :', c.execute('SELECT count(*) FROM alarms').fetchone()[0])
"
```

Expected: **zero** "dropping bad NMEA line" warnings and a non-zero sample count. A conforming simulator must pass every new check untouched; any dropped line here means a bound is too tight or the simulator emits non-conforming sentences, and both are worth knowing before this ships.

- [ ] **Step 8: Commit**

```bash
git add src/atri_sangam/runner/sources.py tests/test_sources.py
git commit -m "fix(sources): bound the per-line read in gpsd and serial transports

validate_sentence only sees a line after the transport has assembled it,
so capping the parser alone leaves the buffering unbounded: both sources
read until a newline arrives, and a stream that never sends one grows
without limit before the parser is consulted.

Both now read at most MAX_LINE_BYTES (128, comfortably above the NMEA
0183 maximum of 82 so a conforming sentence is never truncated). An
over-long line is truncated here and then refused by validate_sentence.

Widens FakeSerial.readline to accept a size argument: real pyserial
inherits readline(size) from io.IOBase, so the double was modelling a
narrower API than production uses."
```

---

### Task 4: Spec and changelog

**Files:**
- Modify: `openspec/specs/nmea-ingestion/spec.md`
- Modify: `CHANGELOG.md`

**Interfaces:**
- Consumes: everything above. Produces: nothing.

- [ ] **Step 1: Add the requirement**

Append to `openspec/specs/nmea-ingestion/spec.md`:

```markdown
### Requirement: Untrusted input is bounded and range-checked

The parser SHALL treat its input as untrusted. A sentence longer than the NMEA
0183 maximum of 82 characters SHALL be rejected with `NmeaParseError` **before**
the checksum is computed, so the scan is proportional to a fixed maximum rather
than to whatever a transport supplies. Latitude and longitude SHALL be rejected
when the degrees exceed the range implied by the hemisphere letter — 90 for
`N`/`S`, 180 for `E`/`W` — so an impossible fix cannot reach the distance
calculation. Transports reading from a socket or serial port SHALL bound each
read, because a stream that never emits a line terminator would otherwise be
buffered without limit before the parser is consulted.

#### Scenario: An impossible latitude is refused

- **GIVEN** a checksum-valid RMC sentence whose latitude field is `9130.0000,N`
- **WHEN** it is parsed
- **THEN** `NmeaParseError` is raised

#### Scenario: A valid high latitude is accepted

- **GIVEN** a checksum-valid RMC sentence whose latitude field is `8930.0000,N`
- **WHEN** it is parsed
- **THEN** the latitude is 89.5 degrees

#### Scenario: The hemisphere fixes the limit

- **GIVEN** a coordinate of 179.5 degrees
- **WHEN** it carries an `E` hemisphere, then an `N` hemisphere
- **THEN** the first is accepted and the second raises `NmeaParseError`

#### Scenario: An over-long sentence is refused before scanning

- **GIVEN** a sentence longer than 82 characters
- **WHEN** it is validated
- **THEN** `NmeaParseError` is raised

#### Scenario: A stream with no terminator is bounded

- **GIVEN** a transport whose stream contains no line terminator
- **WHEN** lines are read from it
- **THEN** each yielded line is no longer than the transport's read cap
```

- [ ] **Step 2: Update the changelog**

In `CHANGELOG.md`, under `## [Unreleased]`, add to the existing `### Fixed` section:

```markdown
- **The NMEA parser's untrusted input is now bounded and range-checked.**
  `_parse_latlon` rejects degrees outside the range implied by the hemisphere
  letter — a checksum-valid `9130.0000,N` previously parsed to 91.5° latitude
  and flowed into the distance calculation as a numerically valid, meaningless
  value. `validate_sentence` refuses anything longer than the NMEA 0183 maximum
  of 82 characters before computing the checksum, and the gpsd and serial
  transports bound each read, so a stream that never sends a line terminator
  cannot be buffered without limit.
```

and add a `### Changed` section if one does not already exist under `[Unreleased]`:

```markdown
### Changed

- Sentences longer than the NMEA 0183 maximum of 82 characters are now
  rejected. A non-conforming receiver that emits longer sentences will have
  them dropped and logged rather than parsed.
```

- [ ] **Step 3: Run the full suite one last time**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass.

- [ ] **Step 4: Commit and push**

```bash
git add openspec/specs/nmea-ingestion/spec.md CHANGELOG.md
git commit -m "docs: spec and changelog for bounded NMEA input

Adds the nmea-ingestion requirement with scenarios the tests mirror,
covering the degree range, the pre-checksum length refusal, and the
transport read bound.

Records the behaviour change explicitly: sentences longer than the NMEA
0183 maximum are now dropped rather than parsed."

git push -u origin fix/nmea-input-bounds
```

**Do NOT merge.** Open a PR and hand it over.

---

## Not in this plan

- Fuzz or property tests on the NMEA parser — the critique's priority action 5,
  and worth doing now that a real transport feeds it, but a separate cycle.
- `ingest()` store-transactionality (priority action 4) and the ruff/mypy gate
  (priority action 3).
- Rate limiting or authentication on the gpsd connection. The bound here is
  against a malformed or hostile *stream*; trusting the endpoint at
  `127.0.0.1:2947` is a deployment decision, unchanged.
