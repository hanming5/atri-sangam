# Multi-NTP Consensus Channel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a Byzantine-tolerant NTP consensus channel that polls several servers, agrees a robust offset via Marzullo's algorithm, and exposes inter-server disagreement as a second integrity signal.

**Architecture:** A pure `marzullo()` interval-intersection function (fully unit-testable, zero I/O) plus a `MultiNtpCollector` that composes existing `SntpClient` instances, polls them sequentially, and emits two `Sample`s — the consensus `ntp_time_offset` (reusing the existing channel so downstream is untouched) and a new `ntp_consensus_spread`. `SntpClient` and `NtpCollector` are not modified.

**Tech Stack:** Python stdlib only (dataclasses, logging). pytest for tests. No new dependencies.

## Global Constraints

- **Stdlib-only core** — no new third-party dependencies. (copied from spec Design commitments)
- **No fabricated data** — a failed round raises a typed exception; never emit a placeholder sample. Staleness detection covers the gap.
- **Everything injectable** — SNTP clients and the clock are constructor parameters, so all tests run offline and deterministic.
- **Frozen dataclasses** for value objects; **typed exceptions** deriving from `AtriSangamError`.
- **Specs are contracts** — `openspec/specs/ntp-consensus/spec.md` mirrors the acceptance tests one-for-one.
- **Channel constant name (verbatim):** `CH_NTP_SPREAD = "ntp_consensus_spread"`.
- **Exception name (verbatim):** `NtpConsensusError`, subclass of `CollectorError`.
- **Quorum default (verbatim):** strict majority `len(clients) // 2 + 1`, valid range `[2, len(clients)]`.
- **Test runner:** `PYTHONPATH=src python3 -m pytest` (the package is not installed in this environment).

---

### Task 1: Marzullo interval-intersection (pure function)

**Files:**
- Create: `src/atri_sangam/collectors/ntp_consensus.py`
- Test: `tests/test_ntp_consensus.py`

**Interfaces:**
- Consumes: nothing (pure, no imports from the package).
- Produces:
  - `Interval(lo: float, hi: float)` — frozen dataclass with `@property midpoint -> float`.
  - `marzullo(intervals: Sequence[Interval], quorum: int) -> Interval | None` — the tightest region overlapped by `>= quorum` intervals, else `None`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_ntp_consensus.py`:

```python
"""Multi-NTP consensus tests — pure Marzullo logic + offline collector."""

from __future__ import annotations

import pytest

from atri_sangam.collectors.ntp_consensus import Interval, marzullo


class TestMarzullo:
    def test_unanimous_returns_intersection(self):
        agreed = marzullo([Interval(-1, 1), Interval(0, 2)], quorum=2)
        assert agreed == Interval(0, 1)
        assert agreed.midpoint == pytest.approx(0.5)

    def test_rejects_falseticker(self):
        # Two honest servers agree near 0; one liar sits far away.
        ivs = [Interval(-1, 1), Interval(0, 2), Interval(50, 52)]
        assert marzullo(ivs, quorum=2) == Interval(0, 1)

    def test_no_quorum_returns_none(self):
        ivs = [Interval(-1, 1), Interval(50, 52), Interval(200, 202)]
        assert marzullo(ivs, quorum=2) is None

    def test_tie_prefers_tightest(self):
        # All three overlap on [0, 2]; that is the tightest max-overlap region.
        ivs = [Interval(0, 10), Interval(0, 2), Interval(0, 6)]
        assert marzullo(ivs, quorum=3) == Interval(0, 2)

    def test_touching_intervals_overlap_at_endpoint(self):
        assert marzullo([Interval(0, 5), Interval(5, 10)], quorum=2) == Interval(5, 5)

    def test_empty_returns_none(self):
        assert marzullo([], quorum=2) is None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_ntp_consensus.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.collectors.ntp_consensus'`

- [ ] **Step 3: Write the module with `Interval` and `marzullo`**

Create `src/atri_sangam/collectors/ntp_consensus.py`:

```python
"""Multi-server NTP consensus — a Byzantine-tolerant time channel.

Polls several NTP servers and agrees a robust clock offset via Marzullo's
interval-intersection algorithm, so a minority of lying or malfunctioning
servers cannot skew the result. The spread between servers is exposed as a
second integrity signal.

Spec: ``openspec/specs/ntp-consensus/spec.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True, slots=True)
class Interval:
    """A closed confidence interval ``[lo, hi]`` on the clock offset (seconds)."""

    lo: float
    hi: float

    @property
    def midpoint(self) -> float:
        return (self.lo + self.hi) / 2.0


def marzullo(intervals: Sequence[Interval], quorum: int) -> Interval | None:
    """Smallest interval agreed by at least ``quorum`` of ``intervals``.

    Implements Marzullo's algorithm: sweep the interval endpoints and find the
    region of maximum overlap. Returns that region as an :class:`Interval` (the
    tightest one, if several share the maximum overlap), or ``None`` if the
    maximum overlap is below ``quorum`` — i.e. too few sources agree.
    """
    edges: list[tuple[float, int]] = []
    for iv in intervals:
        edges.append((iv.lo, -1))  # interval start
        edges.append((iv.hi, +1))  # interval end
    # At equal positions, starts (-1) sort before ends (+1) so that touching
    # intervals count as overlapping at the shared endpoint.
    edges.sort(key=lambda e: (e[0], e[1]))

    best = 0
    count = 0
    best_intervals: list[Interval] = []
    for i, (pos, typ) in enumerate(edges):
        count -= typ
        if typ == -1:  # a segment begins here and ends at the next edge
            seg = Interval(pos, edges[i + 1][0])
            if count > best:
                best = count
                best_intervals = [seg]
            elif count == best:
                best_intervals.append(seg)

    if best < quorum:
        return None
    return min(best_intervals, key=lambda iv: iv.hi - iv.lo)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_ntp_consensus.py -v`
Expected: PASS — all six `TestMarzullo` tests green.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/collectors/ntp_consensus.py tests/test_ntp_consensus.py
git commit -m "feat(ntp): Marzullo interval-intersection for consensus"
```

---

### Task 2: MultiNtpCollector

**Files:**
- Modify: `src/atri_sangam/models.py` (add `CH_NTP_SPREAD` after `CH_SOLAR`, line ~23)
- Modify: `src/atri_sangam/exceptions.py` (add `NtpConsensusError` after `NtpQueryError`, line ~46)
- Modify: `src/atri_sangam/collectors/ntp_consensus.py` (append the collector)
- Test: `tests/test_ntp_consensus.py` (append a `TestMultiNtpCollector` class)

**Interfaces:**
- Consumes: `Interval`, `marzullo` (Task 1); `SntpClient`, `NtpResult` (`collectors/ntp.py`); `Sample`, `CH_NTP_TIME` (`models.py`); `CollectorTimeout`, `NtpQueryError`, `ConfigError` (`exceptions.py`).
- Produces:
  - `CH_NTP_SPREAD = "ntp_consensus_spread"` (str constant).
  - `NtpConsensusError(CollectorError)`.
  - `MultiNtpCollector(clients, *, min_agreement=None, time_func=time.time)` with class attrs `channel = CH_NTP_TIME`, `spread_channel = CH_NTP_SPREAD`, and `collect() -> list[Sample]` returning `[Sample(ntp_time_offset, t, consensus), Sample(ntp_consensus_spread, t, spread)]`.

> **Note (deliberate simplification of the design doc):** the design named a separate `ConsensusConfig` dataclass; this plan folds its single field + validation into the `MultiNtpCollector` constructor (fewer moving parts, same fail-loud behavior). No `ConsensusConfig` class is created.

- [ ] **Step 1: Add the spread channel constant**

In `src/atri_sangam/models.py`, immediately after the `CH_SOLAR = ...` line, add:

```python
CH_NTP_SPREAD = "ntp_consensus_spread"  # seconds: max deviation of any server from NTP consensus
```

- [ ] **Step 2: Add the typed exception**

In `src/atri_sangam/exceptions.py`, immediately after the `NtpQueryError` class, add:

```python
class NtpConsensusError(CollectorError):
    """Too few NTP servers responded or agreed to form a consensus offset."""
```

- [ ] **Step 3: Write the failing collector tests**

Append to `tests/test_ntp_consensus.py`:

```python
from atri_sangam.collectors.ntp import NtpResult
from atri_sangam.collectors.ntp_consensus import MultiNtpCollector
from atri_sangam.exceptions import ConfigError, CollectorTimeout, NtpConsensusError
from atri_sangam.models import CH_NTP_SPREAD, CH_NTP_TIME


class FakeClient:
    """SntpClient double: returns a preset NtpResult, or raises a preset error."""

    def __init__(self, offset=None, delay=0.10, *, error=None, server="fake"):
        self._offset = offset
        self._delay = delay
        self._error = error
        self._server = server

    def query(self) -> NtpResult:
        if self._error is not None:
            raise self._error
        return NtpResult(offset_s=self._offset, delay_s=self._delay, server=self._server)


class TestMultiNtpCollector:
    def test_all_agree_emits_consensus_and_spread(self):
        # Three servers straddle 5.0 s; ±0.05 s intervals share [4.97, 5.03].
        clients = [FakeClient(5.0), FakeClient(5.02), FakeClient(4.98)]
        c = MultiNtpCollector(clients, time_func=lambda: 1000.0)
        consensus, spread = c.collect()
        assert [consensus.channel, spread.channel] == [CH_NTP_TIME, CH_NTP_SPREAD]
        assert consensus.value == pytest.approx(5.0, abs=1e-6)
        assert consensus.timestamp == 1000.0
        assert spread.value == pytest.approx(0.02, abs=1e-6)

    def test_falseticker_excluded_and_spread_spikes(self):
        clients = [FakeClient(5.0), FakeClient(5.02), FakeClient(4.98), FakeClient(60.0)]
        c = MultiNtpCollector(clients, time_func=lambda: 1000.0)
        consensus, spread = c.collect()
        assert consensus.value == pytest.approx(5.0, abs=0.05)  # liar didn't move it
        assert spread.value == pytest.approx(55.0, abs=0.1)     # liar shows on spread

    def test_no_quorum_raises_and_emits_nothing(self):
        clients = [FakeClient(1.0), FakeClient(50.0), FakeClient(100.0)]
        c = MultiNtpCollector(clients)  # quorum = 2, but none agree
        with pytest.raises(NtpConsensusError):
            c.collect()

    def test_too_few_responders_raises(self):
        clients = [
            FakeClient(5.0),
            FakeClient(error=CollectorTimeout("down")),
            FakeClient(error=CollectorTimeout("down")),
        ]
        c = MultiNtpCollector(clients)  # quorum = 2, only one responds
        with pytest.raises(NtpConsensusError):
            c.collect()

    def test_failed_server_dropped_round_still_succeeds(self):
        clients = [
            FakeClient(5.0),
            FakeClient(5.02),
            FakeClient(error=NtpQueryError("bad packet")),
        ]
        c = MultiNtpCollector(clients, time_func=lambda: 7.0)  # quorum = 2
        consensus, spread = c.collect()
        assert consensus.value == pytest.approx(5.01, abs=0.05)
        assert consensus.timestamp == 7.0

    def test_requires_two_servers(self):
        with pytest.raises(ConfigError):
            MultiNtpCollector([FakeClient(5.0)])

    def test_min_agreement_out_of_range(self):
        with pytest.raises(ConfigError):
            MultiNtpCollector([FakeClient(5.0), FakeClient(5.0)], min_agreement=3)
```

Add the import for `NtpQueryError` at the top of the test file (it is used in `test_failed_server_dropped_round_still_succeeds`): extend the existing exceptions import line to
`from atri_sangam.exceptions import ConfigError, CollectorTimeout, NtpConsensusError, NtpQueryError`.

- [ ] **Step 4: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_ntp_consensus.py::TestMultiNtpCollector -v`
Expected: FAIL — `ImportError: cannot import name 'MultiNtpCollector'`.

- [ ] **Step 5: Append the collector implementation**

Add to the top-of-file imports of `src/atri_sangam/collectors/ntp_consensus.py`:

```python
import logging
import time
from typing import Callable

from ..exceptions import CollectorTimeout, ConfigError, NtpConsensusError, NtpQueryError
from ..models import CH_NTP_SPREAD, CH_NTP_TIME, Sample
from .ntp import SntpClient

logger = logging.getLogger(__name__)
```

(Keep the existing `from dataclasses import dataclass` and `from typing import Sequence` — merge `Callable` into the `typing` import.)

Append to the end of the module:

```python
class MultiNtpCollector:
    """Consensus adapter over several :class:`SntpClient` instances.

    Polls each client, agrees a robust offset via :func:`marzullo`, and emits
    two samples: the consensus ``ntp_time_offset`` and the inter-server
    ``ntp_consensus_spread``. A minority of falsetickers cannot move the
    consensus; wide disagreement surfaces on the spread channel.

    Args:
        clients: Two or more configured SNTP clients on diverse paths.
        min_agreement: How many servers must agree for a valid round.
            Defaults to a strict majority ``len(clients) // 2 + 1``.
        time_func: Local clock used to timestamp the emitted samples.

    Raises:
        ConfigError: Fewer than two clients, or ``min_agreement`` outside
            ``[2, len(clients)]``.
    """

    channel = CH_NTP_TIME
    spread_channel = CH_NTP_SPREAD

    def __init__(
        self,
        clients: Sequence[SntpClient],
        *,
        min_agreement: int | None = None,
        time_func: Callable[[], float] = time.time,
    ) -> None:
        n = len(clients)
        if n < 2:
            raise ConfigError(f"consensus needs >= 2 servers, got {n}")
        agree = n // 2 + 1 if min_agreement is None else min_agreement
        if not 2 <= agree <= n:
            raise ConfigError(f"min_agreement must be in [2, {n}], got {agree}")
        self._clients = list(clients)
        self._min = agree
        self._time = time_func

    def collect(self) -> list[Sample]:
        """Poll all servers and emit consensus + spread samples.

        Returns:
            ``[Sample(ntp_time_offset, ...), Sample(ntp_consensus_spread, ...)]``.

        Raises:
            NtpConsensusError: Too few servers responded, or fewer than
                ``min_agreement`` agree. No sample is produced — the engine's
                staleness detection covers the gap.
        """
        offsets: list[float] = []
        intervals: list[Interval] = []
        for client in self._clients:
            try:
                result = client.query()
            except (CollectorTimeout, NtpQueryError) as exc:
                logger.warning("NTP server dropped from consensus round: %s", exc)
                continue
            offsets.append(result.offset_s)
            half = result.delay_s / 2.0
            intervals.append(Interval(result.offset_s - half, result.offset_s + half))

        if len(intervals) < self._min:
            raise NtpConsensusError(
                f"only {len(intervals)} NTP servers responded, need {self._min} to agree"
            )
        agreed = marzullo(intervals, self._min)
        if agreed is None:
            raise NtpConsensusError(
                f"{len(intervals)} servers responded but fewer than {self._min} "
                f"agree on the time"
            )

        consensus = agreed.midpoint
        spread = max(abs(o - consensus) for o in offsets)
        now = self._time()
        return [
            Sample(self.channel, now, consensus),
            Sample(self.spread_channel, now, spread),
        ]
```

- [ ] **Step 6: Run the full test file to verify it passes**

Run: `PYTHONPATH=src python3 -m pytest tests/test_ntp_consensus.py -v`
Expected: PASS — all `TestMarzullo` and `TestMultiNtpCollector` tests green.

- [ ] **Step 7: Run the whole suite to confirm no regressions**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: PASS — 71 prior tests + the new ones, 0 failures.

- [ ] **Step 8: Commit**

```bash
git add src/atri_sangam/models.py src/atri_sangam/exceptions.py \
        src/atri_sangam/collectors/ntp_consensus.py tests/test_ntp_consensus.py
git commit -m "feat(ntp): MultiNtpCollector consensus + spread channel"
```

---

### Task 3: Spec contract + README

**Files:**
- Create: `openspec/specs/ntp-consensus/spec.md`
- Modify: `README.md` (the "Add NTP" deploy step)

**Interfaces:**
- Consumes: the behavior implemented in Tasks 1–2.
- Produces: no code; documentation contract.

- [ ] **Step 1: Write the openspec contract**

Create `openspec/specs/ntp-consensus/spec.md`:

```markdown
# ntp-consensus Specification

## Purpose

Turn several independent NTP servers into a single Byzantine-tolerant time
channel: agree a robust `ntp_time_offset` that a minority of lying servers
cannot skew, and expose inter-server disagreement as `ntp_consensus_spread`.

## Requirements

### Requirement: Marzullo consensus offset

The system SHALL build a `[offset - delay/2, offset + delay/2]` interval per
responding server and select the offset as the midpoint of the tightest
region overlapped by at least the configured quorum of servers, so that a
minority of falsetickers cannot move the consensus.

#### Scenario: A falseticker is excluded

- **GIVEN** three servers reporting offsets near 5 s and one reporting 60 s
- **WHEN** a consensus round runs with quorum 3
- **THEN** the consensus offset is ~5 s and the 60 s server is excluded

### Requirement: Disagreement channel

The system SHALL emit, alongside the consensus sample, an
`ntp_consensus_spread` sample equal to the maximum absolute deviation of any
responding server from the consensus, in seconds.

#### Scenario: Spread spikes on disagreement

- **GIVEN** the falseticker round above
- **WHEN** the consensus round runs
- **THEN** an `ntp_consensus_spread` sample of ~55 s is emitted

### Requirement: Quorum and configuration

The system SHALL require at least two servers and a quorum in the range
`[2, server_count]`, defaulting to a strict majority `count // 2 + 1`, and
SHALL raise `ConfigError` for out-of-range configuration.

#### Scenario: Fewer than two servers is rejected

- **GIVEN** a single SNTP client
- **WHEN** a `MultiNtpCollector` is constructed
- **THEN** `ConfigError` is raised

### Requirement: No fabricated consensus

The system SHALL raise `NtpConsensusError` when fewer than the quorum of
servers respond, or when the responders fail to agree, and SHALL NOT emit a
placeholder sample — channel silence is handled by staleness detection.

#### Scenario: No agreement produces no sample

- **GIVEN** three servers whose offsets do not overlap within their intervals
- **WHEN** a consensus round runs with quorum 2
- **THEN** `NtpConsensusError` is raised and no sample is produced
```

- [ ] **Step 2: Update the README deploy step**

In `README.md`, replace the "Add NTP" list item:

Old:
```markdown
3. **Add NTP.** `SntpClient("pool.ntp.org")` + `NtpCollector` gives you a
   network time channel; run several against different servers.
```

New:
```markdown
3. **Add NTP.** `SntpClient("pool.ntp.org")` + `NtpCollector` gives you a
   single network time channel. For spoof resistance, wire several clients
   into a `MultiNtpCollector`: it agrees a Byzantine-tolerant consensus
   offset (Marzullo interval intersection) and emits an `ntp_consensus_spread`
   integrity channel so a minority of lying servers is both out-voted and
   flagged.
```

- [ ] **Step 3: Verify docs reference real symbols**

Run: `PYTHONPATH=src python3 -c "from atri_sangam.collectors.ntp_consensus import MultiNtpCollector, marzullo, Interval; from atri_sangam.models import CH_NTP_SPREAD; from atri_sangam.exceptions import NtpConsensusError; print('ok')"`
Expected: prints `ok` (every symbol named in the docs imports cleanly).

- [ ] **Step 4: Commit**

```bash
git add openspec/specs/ntp-consensus/spec.md README.md
git commit -m "docs(ntp): consensus spec contract + README usage"
```

---

## Self-Review

**1. Spec coverage** — every design decision maps to a task:
- Marzullo consensus (decision 1) → Task 1 (`marzullo`) + Task 2 (interval build + midpoint).
- Separate spread channel (decision 2) → Task 2 (`CH_NTP_SPREAD`, `spread = max|offset − consensus|`, two samples).
- Sequential polling (decision 3) → Task 2 `collect()` loop.
- Quorum = strict majority, validated (decision 4) → Task 2 constructor.
- No-fabricated-data → Task 2 raises `NtpConsensusError`, tested in `test_no_quorum_*` and `test_too_few_responders_*`.
- Specs-as-contracts → Task 3 openspec spec.
- Files add/change list → all covered (`ntp_consensus.py`, `models.py`, `exceptions.py`, `test_ntp_consensus.py`, `openspec/specs/ntp-consensus/spec.md`, `README.md`).

**2. Placeholder scan** — no TBD/TODO; every code step shows complete code; every test step shows real assertions; expected command outputs stated.

**3. Type consistency** — `Interval(lo, hi)` and `.midpoint`, `marzullo(intervals, quorum) -> Interval | None`, `MultiNtpCollector(clients, *, min_agreement, time_func).collect() -> list[Sample]`, `CH_NTP_SPREAD`, `NtpConsensusError(CollectorError)` are named identically across Tasks 1–3 and the tests. `collect()` returns a **list of two** `Sample`s (differs deliberately from `NtpCollector.collect()`'s single sample — noted in Task 2).

**Deviation from design doc:** `ConsensusConfig` is folded into the collector constructor (noted in Task 2). All other decisions implemented as specified.
