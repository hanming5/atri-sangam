# Multi-server Roughtime Consensus Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Poll several Roughtime servers, agree a robust clock offset by majority vote, and expose inter-server disagreement and cryptographic verification failures as monitored, alarmable channels.

**Architecture:** The Marzullo interval-intersection algorithm already used by the multi-NTP channel moves into a shared module and is reused verbatim. A new `MultiRoughtimeCollector` builds each server's confidence interval from the server's *signed* RADI uncertainty plus half the measured round-trip time, then intersects them. Servers that fail cryptographic verification are excluded, logged at ERROR, and counted on a dedicated integrity channel — distinct from servers that were merely unreachable.

**Tech Stack:** Python 3.10+, standard library only. Ed25519 verification lives behind the existing optional `[roughtime]` extra (`cryptography`) and is not needed by any test in this plan.

## Global Constraints

- **Core stays standard-library only.** No new dependencies, no new optional extras. `import` of anything outside the stdlib must be lazy and behind an existing extra.
- **Never emit unverified time.** No fallback value, no default, no "best guess" substituted for missing or unverified data. A round that cannot be verified emits nothing on the offset channel and lets staleness detection cover the gap.
- **Fail fast on misconfiguration.** Every configuration error raises `ConfigError` at startup, never mid-run. A misconfigured trust anchor must never silently degrade into weaker verification.
- **All tests run offline.** No sockets, no network, no database, no `cryptography`. Clocks, sockets, and clients are injected. Any test genuinely needing Ed25519 must call `pytest.importorskip("cryptography")` — CI does not install the `[roughtime]` extra.
- **Backward compatibility.** Existing single-server command lines and the import path `from atri_sangam.collectors.ntp_consensus import Interval, marzullo` must keep working unchanged.
- **Test command:** `PYTHONPATH=src python3 -m pytest`
- **Baseline:** 244 tests passing on branch `feat/roughtime-consensus`.

## File Structure

**Created:**
- `src/atri_sangam/collectors/consensus.py` — protocol-agnostic Marzullo core: `Interval`, `marzullo()`. No I/O, no protocol knowledge.
- `src/atri_sangam/collectors/roughtime_consensus.py` — `MultiRoughtimeCollector`. Roughtime-specific interval construction and failure classification.
- `tests/test_roughtime_consensus.py` — consensus logic, failure classification, interval math, config validation.

**Modified:**
- `src/atri_sangam/collectors/ntp_consensus.py` — `Interval`/`marzullo` definitions replaced by a re-import.
- `src/atri_sangam/exceptions.py` — add `RoughtimeTransportError`, `RoughtimeConsensusError`.
- `src/atri_sangam/collectors/roughtime.py` — `RoughtimeResult` gains local timestamps; client stamps them and raises the transport error; single-server collector uses the exchange midpoint.
- `src/atri_sangam/models.py` — two new channel constants.
- `src/atri_sangam/config.py` — detector defaults for the new channels; staleness fix on the existing one.
- `src/atri_sangam/runner/cli.py` — repeatable server/pubkey flags, `HOST[:PORT]` parsing, count-based dispatch.
- `src/atri_sangam/runner/monitor.py` — ingest `list[Sample]` and evidence samples carried on a failed round.
- `openspec/specs/roughtime-time/spec.md`, `openspec/specs/runner/spec.md`, `README.md`, `CHANGELOG.md`.

---

### Task 1: Extract the shared consensus core

Marzullo's algorithm is pure interval arithmetic — it knows nothing about NTP. Roughtime needs the identical function, so it moves to its own module rather than being imported across sibling protocol modules or duplicated.

**Files:**
- Create: `src/atri_sangam/collectors/consensus.py`
- Modify: `src/atri_sangam/collectors/ntp_consensus.py:25-71` (delete the moved definitions, add the re-import)
- Test: `tests/test_consensus_core.py`

**Interfaces:**
- Consumes: nothing (first task).
- Produces: `atri_sangam.collectors.consensus.Interval` (frozen slots dataclass, fields `lo: float`, `hi: float`, property `midpoint -> float`) and `atri_sangam.collectors.consensus.marzullo(intervals: Sequence[Interval], quorum: int) -> Interval | None`. Both remain importable from `atri_sangam.collectors.ntp_consensus`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_consensus_core.py`:

```python
"""The Marzullo core is protocol-agnostic and reachable from both import paths."""

from __future__ import annotations

from atri_sangam.collectors.consensus import Interval, marzullo


class TestSharedCore:
    def test_intersects_a_majority(self):
        agreed = marzullo([Interval(-1, 1), Interval(0, 2), Interval(0, 2)], quorum=2)
        assert agreed == Interval(0, 1)

    def test_rejects_below_quorum(self):
        assert marzullo([Interval(0, 1), Interval(50, 51)], quorum=2) is None

    def test_ntp_consensus_reexports_the_same_objects(self):
        # The multi-NTP module and its tests import these names from their
        # original home; moving the code must not break that path.
        from atri_sangam.collectors import ntp_consensus

        assert ntp_consensus.Interval is Interval
        assert ntp_consensus.marzullo is marzullo
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_consensus_core.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.collectors.consensus'`

- [ ] **Step 3: Create the shared module**

Create `src/atri_sangam/collectors/consensus.py`. Move `Interval` and `marzullo` **verbatim** from `ntp_consensus.py:25-71` — no logic changes:

```python
"""Protocol-agnostic consensus primitives.

Marzullo's interval-intersection algorithm is pure interval arithmetic: it
agrees a robust value from disagreeing sources without knowing what produced
them. Both the multi-NTP and multi-Roughtime channels build intervals their own
way and then intersect them here.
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
        # Normalize in case an inverted interval (lo > hi) slipped through —
        # e.g. from a caller that built one off a negative round-trip delay.
        lo, hi = sorted((iv.lo, iv.hi))
        edges.append((lo, -1))  # interval start
        edges.append((hi, +1))  # interval end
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

    if best < quorum or not best_intervals:
        return None
    return min(best_intervals, key=lambda iv: iv.hi - iv.lo)
```

- [ ] **Step 4: Re-import in `ntp_consensus.py`**

In `src/atri_sangam/collectors/ntp_consensus.py`, delete the `Interval` class and `marzullo` function (lines 25-71) along with the now-unused `dataclass` and `Sequence`-only imports if they become unused (`Sequence` is still used by `MultiNtpCollector.__init__`; `dataclass` becomes unused — remove it).

Replace the import block so it reads:

```python
from __future__ import annotations

import logging
import time
from typing import Callable, Sequence

from ..exceptions import CollectorTimeout, ConfigError, NtpConsensusError, NtpQueryError
from ..models import CH_NTP_SPREAD, CH_NTP_TIME, Sample
# Re-exported: the Marzullo core moved to the shared module, but this has been
# its public import path since v0.1.0 — keep it working.
from .consensus import Interval, marzullo
from .ntp import SntpClient

__all__ = ["Interval", "marzullo", "MultiNtpCollector"]
```

- [ ] **Step 5: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: PASS — 247 tests (244 baseline + 3 new). `tests/test_ntp_consensus.py` must pass **unmodified**; if it fails, the re-export is wrong, not the test.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/collectors/consensus.py src/atri_sangam/collectors/ntp_consensus.py tests/test_consensus_core.py
git commit -m "refactor: extract Marzullo core into collectors/consensus.py

Interval and marzullo() are pure interval arithmetic with no NTP knowledge,
and the Roughtime consensus channel needs them unchanged. ntp_consensus
re-exports both names so the established import path keeps working."
```

---

### Task 2: Separate transport failure from verification failure

`RoughtimeClient.query()` raises `RoughtimeError` for a socket `OSError` — the same exception it raises for a forged signature. Consensus must not conflate them: counting an unreachable host as a cryptographic attack would alarm during an ordinary outage.

**Files:**
- Modify: `src/atri_sangam/exceptions.py:49-51`
- Modify: `src/atri_sangam/collectors/roughtime.py:262-263`
- Test: `tests/test_roughtime.py` (append a class)

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces: `atri_sangam.exceptions.RoughtimeTransportError(RoughtimeError)`; and `atri_sangam.exceptions.RoughtimeConsensusError(CollectorError)` with signature `__init__(self, message: str, samples: tuple[Sample, ...] = ())` exposing attribute `.samples`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_roughtime.py`:

```python
class TestTransportErrorIsDistinct:
    def test_socket_failure_raises_transport_error(self):
        from atri_sangam.exceptions import RoughtimeError, RoughtimeTransportError

        class ExplodingSocket:
            def settimeout(self, _t): pass
            def sendto(self, _d, _a): raise OSError("network is unreachable")
            def recvfrom(self, _n): raise AssertionError("never reached")
            def close(self): pass

        client = RoughtimeClient(
            "rt.example", b"\x00" * 32, socket_factory=ExplodingSocket, verify=lambda *_: True
        )
        with pytest.raises(RoughtimeTransportError):
            client.query()
        # Subclassing keeps every existing `except RoughtimeError` caller working.
        assert issubclass(RoughtimeTransportError, RoughtimeError)


class TestConsensusErrorCarriesEvidence:
    def test_defaults_to_no_samples(self):
        from atri_sangam.exceptions import RoughtimeConsensusError

        assert RoughtimeConsensusError("nope").samples == ()

    def test_carries_samples_for_the_monitor(self):
        from atri_sangam.exceptions import RoughtimeConsensusError
        from atri_sangam.models import Sample

        evidence = (Sample("roughtime_verify_failures", 100.0, 2.0),)
        exc = RoughtimeConsensusError("nope", samples=evidence)
        assert exc.samples == evidence
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime.py -k "Transport or Evidence" -v`
Expected: FAIL — `ImportError: cannot import name 'RoughtimeTransportError'`

- [ ] **Step 3: Add the exceptions**

In `src/atri_sangam/exceptions.py`, add the `TYPE_CHECKING` import at the top of the module (after `from __future__ import annotations`):

```python
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import cycle guard, types only
    from .models import Sample
```

Then, immediately after the existing `RoughtimeError` class (line 49-50), add:

```python
class RoughtimeTransportError(RoughtimeError):
    """A Roughtime request could not be delivered or its reply not received.

    A socket-level failure — DNS, unreachable network, closed port. Distinct
    from its base class so consensus can tell an outage apart from a response
    that failed cryptographic verification: the first is noise, the second is
    evidence. Subclasses ``RoughtimeError`` so existing callers are unaffected.
    """


class RoughtimeConsensusError(CollectorError):
    """Too few Roughtime servers responded or agreed to form a consensus offset.

    Carries any integrity samples the failed round still produced — chiefly the
    verification-failure count — so the monitor can persist evidence of *why*
    the round failed instead of only logging it.
    """

    def __init__(self, message: str, samples: "tuple[Sample, ...]" = ()) -> None:
        super().__init__(message)
        self.samples = samples
```

- [ ] **Step 4: Raise the transport error from the client**

In `src/atri_sangam/collectors/roughtime.py`, add `RoughtimeTransportError` to the exceptions import on line 22:

```python
from ..exceptions import CollectorTimeout, RoughtimeError, RoughtimeTransportError
```

and change the `OSError` handler (lines 262-263) from `RoughtimeError` to:

```python
        except OSError as exc:
            raise RoughtimeTransportError(
                f"Roughtime query to {self._server} failed: {exc}"
            ) from exc
```

- [ ] **Step 5: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: PASS — 250 tests. No existing test changes: `RoughtimeTransportError` is a `RoughtimeError`.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/exceptions.py src/atri_sangam/collectors/roughtime.py tests/test_roughtime.py
git commit -m "fix(roughtime): distinguish transport failure from verification failure

A socket OSError was raised as RoughtimeError, identical to a forged
signature. Consensus counts verification failures as evidence of attack, so
conflating them would alarm on an ordinary network outage.

Adds RoughtimeTransportError (subclassing RoughtimeError, so existing callers
are unaffected) and RoughtimeConsensusError, which carries the samples a
failed round still produced."
```

---

### Task 3: Local exchange timestamps, and the single-server bias fix

An honest confidence interval needs the local clock on both sides of the round trip. Today the offset is computed against a clock read *after* the exchange, biasing every sample by roughly one network transit time.

**Files:**
- Modify: `src/atri_sangam/collectors/roughtime.py:106-117` (`RoughtimeResult`), `:239-269` (`query`), `:286-295` (`RoughtimeCollector.collect`)
- Test: `tests/test_roughtime.py` (append a class)

**Interfaces:**
- Consumes: `RoughtimeTransportError` from Task 2.
- Produces: `RoughtimeResult` with added fields `local_send_s: float | None = None` and `local_recv_s: float | None = None`. `RoughtimeClient.query()` returns a result with both populated.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_roughtime.py`:

```python
class TestExchangeTimestamps:
    def _client_returning(self, midpoint_us, clock_values):
        """A client whose verify step is stubbed and whose clock is scripted."""
        clock = iter(clock_values)

        class FakeSocket:
            def settimeout(self, _t): pass
            def sendto(self, _d, _a): pass
            def recvfrom(self, _n): return (b"canned", ("rt.example", 2002))
            def close(self): pass

        client = RoughtimeClient(
            "rt.example",
            b"\x00" * 32,
            socket_factory=FakeSocket,
            time_func=lambda: next(clock),
            verify=lambda *_: True,
        )
        return client

    def test_query_stamps_send_and_receive_times(self, monkeypatch):
        import atri_sangam.collectors.roughtime as rt

        monkeypatch.setattr(
            rt, "verify_response",
            lambda *_a, **_k: rt.RoughtimeResult(midpoint_unix_s=1000.0, radius_s=1.0),
        )
        client = self._client_returning(1000.0, [100.0, 100.4])
        result = client.query()

        assert result.local_send_s == 100.0
        assert result.local_recv_s == 100.4
        # verify_response stays pure — it never sees a clock.
        assert result.midpoint_unix_s == 1000.0

    def test_collector_offsets_against_the_exchange_midpoint(self, monkeypatch):
        import atri_sangam.collectors.roughtime as rt

        monkeypatch.setattr(
            rt, "verify_response",
            lambda *_a, **_k: rt.RoughtimeResult(midpoint_unix_s=1000.0, radius_s=1.0),
        )
        client = self._client_returning(1000.0, [100.0, 100.4])
        sample = rt.RoughtimeCollector(client).collect()

        # Midpoint of the exchange is 100.2, not the post-round-trip 100.4.
        assert sample.timestamp == pytest.approx(100.2)
        assert sample.value == pytest.approx(899.8)

    def test_collector_falls_back_when_timestamps_absent(self):
        import atri_sangam.collectors.roughtime as rt

        class StubClient:
            def query(self):
                return rt.RoughtimeResult(midpoint_unix_s=1000.0, radius_s=1.0)

        sample = rt.RoughtimeCollector(StubClient(), time_func=lambda: 100.0).collect()
        assert sample.timestamp == pytest.approx(100.0)
        assert sample.value == pytest.approx(900.0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime.py -k ExchangeTimestamps -v`
Expected: FAIL — `AttributeError: 'RoughtimeResult' object has no attribute 'local_send_s'`

- [ ] **Step 3: Add the fields**

In `src/atri_sangam/collectors/roughtime.py`, add `replace` to the dataclasses import on line 19:

```python
from dataclasses import dataclass, replace
```

and extend `RoughtimeResult` (line 106-117):

```python
@dataclass(frozen=True, slots=True)
class RoughtimeResult:
    """A verified Roughtime timestamp.

    Attributes:
        midpoint_unix_s: Server midpoint, Unix seconds.
        radius_s: Stated uncertainty radius, seconds.
        local_send_s: Local clock immediately before the request was sent.
        local_recv_s: Local clock immediately after the reply arrived.

    The two local stamps are populated by :class:`RoughtimeClient`, not by
    :func:`verify_response` — verification is a pure function of the response
    bytes and never reads a clock. They default to ``None`` so a result built
    from bytes alone stays valid.
    """

    midpoint_unix_s: float
    radius_s: float
    local_send_s: float | None = None
    local_recv_s: float | None = None
```

- [ ] **Step 4: Stamp them in `query()`**

In `RoughtimeClient.query()`, read the clock either side of the socket exchange and attach the values. The body from `nonce = self._nonce()` onward becomes:

```python
        nonce = self._nonce()
        request = build_request(nonce)
        sock = self._sock_factory()
        t0 = self._time()
        try:
            sock.settimeout(self._timeout)  # type: ignore[attr-defined]
            sock.sendto(request, (self._server, self._port))  # type: ignore[attr-defined]
            data, _addr = sock.recvfrom(4096)  # type: ignore[attr-defined]
            t1 = self._time()
        except socket.timeout as exc:
            raise CollectorTimeout(
                f"Roughtime server {self._server} timed out after {self._timeout}s"
            ) from exc
        except OSError as exc:
            raise RoughtimeTransportError(
                f"Roughtime query to {self._server} failed: {exc}"
            ) from exc
        finally:
            try:
                sock.close()  # type: ignore[attr-defined]
            except OSError:  # pragma: no cover
                pass
        result = verify_response(data, nonce, self._pub, self._verify)
        return replace(result, local_send_s=t0, local_recv_s=t1)
```

`t1` is read immediately after `recvfrom`, before the socket is closed and before verification runs, so it measures the network exchange and not the cost of Ed25519.

- [ ] **Step 5: Use the exchange midpoint in the collector**

Replace the body of `RoughtimeCollector.collect()` (lines 286-295):

```python
    def collect(self) -> Sample:
        """Query once and return the offset sample.

        The offset is taken against the *midpoint* of the exchange, not a clock
        read after it: the latter biases every sample by roughly one network
        transit time. Falls back to a single clock read when a result carries no
        local stamps (an injected client in tests).

        Raises:
            CollectorTimeout, RoughtimeError: Propagated so staleness (not fake
                data) covers the gap.
        """
        result = self._client.query()
        if result.local_send_s is not None and result.local_recv_s is not None:
            local = (result.local_send_s + result.local_recv_s) / 2.0
        else:
            local = self._time()
        return Sample(self.channel, local, result.midpoint_unix_s - local)
```

- [ ] **Step 6: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: PASS — 253 tests. If `tests/test_roughtime.py::TestRoughtimeCollector::test_collector_emits_offset_sample` fails on an exact offset, the injected client returns a result without local stamps and takes the fallback path — read the assertion before changing it, and do not weaken it.

- [ ] **Step 7: Commit**

```bash
git add src/atri_sangam/collectors/roughtime.py tests/test_roughtime.py
git commit -m "fix(roughtime): offset against the exchange midpoint, not the post-RTT clock

RoughtimeResult now carries the local clock either side of the round trip,
stamped by the client so verify_response stays a pure function of the
response bytes. The single-server collector uses their midpoint, removing a
systematic bias of about one network transit time. Consensus needs the same
values to size each server's confidence interval."
```

---

### Task 4: `MultiRoughtimeCollector` — consensus and spread

**Files:**
- Create: `src/atri_sangam/collectors/roughtime_consensus.py`
- Test: `tests/test_roughtime_consensus.py`

**Interfaces:**
- Consumes: `Interval`/`marzullo` (Task 1), `RoughtimeConsensusError` (Task 2), `RoughtimeResult.local_send_s`/`local_recv_s` (Task 3), `CH_ROUGHTIME_SPREAD`/`CH_ROUGHTIME_VERIFY_FAIL` (Task 6 — **define the two constants in `models.py` now**, as shown in Step 3, and Task 6 adds only their detectors).
- Produces: `MultiRoughtimeCollector(clients, *, min_agreement=None, time_func=time.time)` with `collect() -> list[Sample]` and class attributes `channel`, `spread_channel`, `verify_fail_channel`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_roughtime_consensus.py`:

```python
"""Multi-server Roughtime consensus — offline, no sockets and no Ed25519."""

from __future__ import annotations

import pytest

from atri_sangam.collectors.roughtime import RoughtimeResult
from atri_sangam.collectors.roughtime_consensus import MultiRoughtimeCollector
from atri_sangam.exceptions import ConfigError, RoughtimeConsensusError
from atri_sangam.models import (
    CH_ROUGHTIME_SPREAD,
    CH_ROUGHTIME_TIME,
    CH_ROUGHTIME_VERIFY_FAIL,
)


class FakeClient:
    """Returns a canned result, or raises a canned exception."""

    def __init__(self, *, offset_s=0.0, radius_s=0.1, rtt_s=0.02, at=1000.0, raises=None):
        self._raises = raises
        self._at = at
        self._offset = offset_s
        self._radius = radius_s
        self._rtt = rtt_s

    def query(self):
        if self._raises is not None:
            raise self._raises
        t0 = self._at
        t1 = self._at + self._rtt
        local_mid = (t0 + t1) / 2.0
        return RoughtimeResult(
            midpoint_unix_s=local_mid + self._offset,
            radius_s=self._radius,
            local_send_s=t0,
            local_recv_s=t1,
        )


def _by_channel(samples):
    return {s.channel: s for s in samples}


class TestConfigValidation:
    def test_single_client_rejected(self):
        with pytest.raises(ConfigError):
            MultiRoughtimeCollector([FakeClient()])

    def test_quorum_below_two_rejected(self):
        with pytest.raises(ConfigError):
            MultiRoughtimeCollector([FakeClient(), FakeClient()], min_agreement=1)

    def test_quorum_above_client_count_rejected(self):
        with pytest.raises(ConfigError):
            MultiRoughtimeCollector([FakeClient(), FakeClient()], min_agreement=3)


class TestConsensus:
    def test_agreeing_servers_produce_consensus_and_spread(self):
        clients = [FakeClient(offset_s=0.10), FakeClient(offset_s=0.12), FakeClient(offset_s=0.11)]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()
        )

        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.11, abs=0.02)
        assert samples[CH_ROUGHTIME_TIME].timestamp == 500.0
        # Spread is the widest deviation of any server from the consensus.
        assert samples[CH_ROUGHTIME_SPREAD].value == pytest.approx(0.01, abs=0.005)
        assert samples[CH_ROUGHTIME_VERIFY_FAIL].value == 0.0

    def test_falseticker_is_outvoted(self):
        # Two honest servers near +0.10; one liar 5 seconds out. The liar's
        # interval cannot overlap the majority, so it cannot move the consensus.
        clients = [
            FakeClient(offset_s=0.10),
            FakeClient(offset_s=0.10),
            FakeClient(offset_s=5.00),
        ]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()
        )

        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.10, abs=0.02)
        # But the disagreement is loudly visible on the spread channel.
        assert samples[CH_ROUGHTIME_SPREAD].value == pytest.approx(4.90, abs=0.02)

    def test_no_overlapping_region_raises(self):
        clients = [FakeClient(offset_s=0.0), FakeClient(offset_s=50.0), FakeClient(offset_s=99.0)]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()


class TestIntervalConstruction:
    def test_interval_spans_radius_plus_half_rtt(self):
        # radius 1.0, rtt 0.4 -> half-width 1.2. Two servers 2.3 apart still
        # overlap (2 * 1.2 = 2.4); widen the gap and they must not.
        near = [FakeClient(offset_s=0.0, radius_s=1.0, rtt_s=0.4),
                FakeClient(offset_s=2.3, radius_s=1.0, rtt_s=0.4)]
        assert MultiRoughtimeCollector(near, time_func=lambda: 500.0).collect()

        far = [FakeClient(offset_s=0.0, radius_s=1.0, rtt_s=0.4),
               FakeClient(offset_s=2.5, radius_s=1.0, rtt_s=0.4)]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(far, time_func=lambda: 500.0).collect()

    def test_negative_rtt_drops_the_server(self):
        # A local clock that stepped backwards mid-exchange yields a nonsense
        # interval; drop it rather than feed a negative width to Marzullo.
        bad = FakeClient(offset_s=0.0, rtt_s=-0.5)
        clients = [bad, FakeClient(offset_s=0.0), FakeClient(offset_s=0.0)]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, min_agreement=2, time_func=lambda: 500.0).collect()
        )
        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.0, abs=0.02)

        only_bad = [bad, FakeClient(offset_s=0.0, rtt_s=-0.5)]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(only_bad, time_func=lambda: 500.0).collect()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime_consensus.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.collectors.roughtime_consensus'`

- [ ] **Step 3: Add the channel constants**

In `src/atri_sangam/models.py`, after `CH_NTP_SPREAD` (line 26):

```python
CH_ROUGHTIME_SPREAD = "roughtime_consensus_spread"  # seconds: max deviation of any server from Roughtime consensus
CH_ROUGHTIME_VERIFY_FAIL = "roughtime_verify_failures"  # count: servers failing crypto verification this round
```

- [ ] **Step 4: Write the collector**

Create `src/atri_sangam/collectors/roughtime_consensus.py`:

```python
"""Multi-server Roughtime consensus — a Byzantine-tolerant *verified* time channel.

A single Roughtime server's response is signed, so it cannot be forged in
flight — but a compromised or simply wrong server still lies unchallenged, and
one unreachable server takes the channel down. Polling several servers and
agreeing by majority removes that single point of trust.

Roughtime gives consensus a better input than NTP does: each response carries
``RADI``, an uncertainty the server *signs for*, rather than an interval
inferred from round-trip time alone.

Spec: ``openspec/specs/roughtime-time/spec.md``.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Sequence

from ..exceptions import (
    CollectorTimeout,
    ConfigError,
    RoughtimeConsensusError,
    RoughtimeError,
    RoughtimeTransportError,
)
from ..models import (
    CH_ROUGHTIME_SPREAD,
    CH_ROUGHTIME_TIME,
    CH_ROUGHTIME_VERIFY_FAIL,
    Sample,
)
from .consensus import Interval, marzullo
from .roughtime import RoughtimeClient

logger = logging.getLogger(__name__)


class MultiRoughtimeCollector:
    """Consensus adapter over several :class:`RoughtimeClient` instances.

    Polls each client, agrees a robust offset via :func:`marzullo`, and emits
    the consensus offset, the inter-server spread, and a count of servers that
    failed cryptographic verification this round.

    Args:
        clients: Two or more configured Roughtime clients, each with its own
            long-term Ed25519 key.
        min_agreement: How many servers must agree for a valid round. Defaults
            to a strict majority ``len(clients) // 2 + 1``.
        time_func: Local clock used to timestamp the emitted samples.

    Raises:
        ConfigError: Fewer than two clients, or ``min_agreement`` outside
            ``[2, len(clients)]``.
    """

    channel = CH_ROUGHTIME_TIME
    spread_channel = CH_ROUGHTIME_SPREAD
    verify_fail_channel = CH_ROUGHTIME_VERIFY_FAIL

    def __init__(
        self,
        clients: Sequence[RoughtimeClient],
        *,
        min_agreement: int | None = None,
        time_func: Callable[[], float] = time.time,
    ) -> None:
        n = len(clients)
        if n < 2:
            raise ConfigError(f"consensus needs >= 2 Roughtime servers, got {n}")
        agree = n // 2 + 1 if min_agreement is None else min_agreement
        if not 2 <= agree <= n:
            raise ConfigError(f"min_agreement must be in [2, {n}], got {agree}")
        self._clients = list(clients)
        self._min = agree
        self._time = time_func

    def collect(self) -> list[Sample]:
        """Poll all servers and emit consensus, spread, and failure-count samples.

        Returns:
            ``[Sample(roughtime_time_offset, ...),
               Sample(roughtime_consensus_spread, ...),
               Sample(roughtime_verify_failures, ...)]``.

        Raises:
            RoughtimeConsensusError: Too few servers verified, or fewer than
                ``min_agreement`` agree. No offset is produced — the engine's
                staleness detection covers the gap. The exception still carries
                the verification-failure sample, which is exactly the evidence
                that matters when a round fails.
        """
        offsets: list[float] = []
        intervals: list[Interval] = []
        verify_failures = 0

        for client in self._clients:
            try:
                result = client.query()
            except (CollectorTimeout, RoughtimeTransportError) as exc:
                # Unreachable is noise, not evidence. Caught before the
                # RoughtimeError base below, so an outage never reaches the
                # verification counter.
                logger.warning("Roughtime server dropped from consensus round: %s", exc)
                continue
            except RoughtimeError as exc:
                # A response that fails verification means something between us
                # and that key is wrong: a compromised server, a stale trust
                # anchor, or an active attacker. Never log this as routine.
                verify_failures += 1
                logger.error("Roughtime server FAILED VERIFICATION, dropped: %s", exc)
                continue

            t0, t1 = result.local_send_s, result.local_recv_s
            if t0 is None or t1 is None:  # pragma: no cover - client always stamps
                logger.warning("Roughtime result missing local timestamps, dropped")
                continue
            rtt = t1 - t0
            if rtt < 0:
                logger.warning(
                    "Roughtime server dropped from consensus round: negative "
                    "round-trip time %.6fs (local clock stepped mid-exchange)",
                    rtt,
                )
                continue

            # RADI is the uncertainty the server signed for; it knows nothing
            # about time spent in flight. Adding rtt/2 makes a slow path widen
            # its interval rather than falsely disagree with a fast one.
            centre = result.midpoint_unix_s - (t0 + t1) / 2.0
            half = result.radius_s + rtt / 2.0
            offsets.append(centre)
            intervals.append(Interval(centre - half, centre + half))

        now = self._time()
        fail_sample = Sample(self.verify_fail_channel, now, float(verify_failures))

        if len(intervals) < self._min:
            raise RoughtimeConsensusError(
                f"only {len(intervals)} Roughtime servers verified, need "
                f"{self._min} to agree ({verify_failures} failed verification)",
                samples=(fail_sample,),
            )
        agreed = marzullo(intervals, self._min)
        if agreed is None:
            raise RoughtimeConsensusError(
                f"{len(intervals)} Roughtime servers verified but fewer than "
                f"{self._min} agree on the time",
                samples=(fail_sample,),
            )

        consensus = agreed.midpoint
        spread = max(abs(o - consensus) for o in offsets)
        return [
            Sample(self.channel, now, consensus),
            Sample(self.spread_channel, now, spread),
            fail_sample,
        ]
```

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime_consensus.py -v`
Expected: PASS — 8 tests.

- [ ] **Step 6: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: PASS — 261 tests.

- [ ] **Step 7: Commit**

```bash
git add src/atri_sangam/collectors/roughtime_consensus.py src/atri_sangam/models.py tests/test_roughtime_consensus.py
git commit -m "feat(roughtime): multi-server consensus via Marzullo intersection

MultiRoughtimeCollector polls several servers and agrees a robust offset, so a
compromised server or a stale trust anchor can no longer move the verified
time channel on its own. Each interval is the server's signed RADI plus half
the measured round-trip time, so a slow path widens rather than disagrees.

Emits roughtime_consensus_spread alongside the offset, mirroring the multi-NTP
channel."
```

---

### Task 5: Verification-failure counting

Task 4 built the counter; this task proves it counts the right things. A network outage must never register as a cryptographic failure, and a failed round must still surrender its evidence.

**Files:**
- Test: `tests/test_roughtime_consensus.py` (append two classes)

**Interfaces:**
- Consumes: `MultiRoughtimeCollector` (Task 4), `RoughtimeTransportError`/`RoughtimeConsensusError` (Task 2).
- Produces: nothing new — a behavioral guard on Task 4.

- [ ] **Step 1: Write the tests**

Append to `tests/test_roughtime_consensus.py`:

```python
from atri_sangam.exceptions import CollectorTimeout, RoughtimeError, RoughtimeTransportError


class TestVerificationFailures:
    def test_failure_counted_while_majority_still_agrees(self):
        clients = [
            FakeClient(offset_s=0.10),
            FakeClient(offset_s=0.10),
            FakeClient(raises=RoughtimeError("response signature invalid")),
        ]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, min_agreement=2, time_func=lambda: 500.0).collect()
        )

        assert samples[CH_ROUGHTIME_VERIFY_FAIL].value == 1.0
        # One bad trust anchor must not take the channel down.
        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.10, abs=0.02)

    def test_failure_logged_at_error(self, caplog):
        import logging

        clients = [
            FakeClient(offset_s=0.10),
            FakeClient(offset_s=0.10),
            FakeClient(raises=RoughtimeError("nonce not present in the Merkle tree")),
        ]
        with caplog.at_level(logging.ERROR):
            MultiRoughtimeCollector(clients, min_agreement=2, time_func=lambda: 500.0).collect()

        assert any(r.levelno == logging.ERROR for r in caplog.records)

    def test_evidence_emitted_even_when_the_round_fails(self):
        # Every server forged: no consensus is possible, but the count of
        # verification failures is precisely what must be persisted.
        clients = [
            FakeClient(raises=RoughtimeError("response signature invalid")),
            FakeClient(raises=RoughtimeError("response signature invalid")),
        ]
        with pytest.raises(RoughtimeConsensusError) as exc_info:
            MultiRoughtimeCollector(clients, time_func=lambda: 500.0).collect()

        evidence = _by_channel(exc_info.value.samples)
        assert evidence[CH_ROUGHTIME_VERIFY_FAIL].value == 2.0
        assert evidence[CH_ROUGHTIME_VERIFY_FAIL].timestamp == 500.0


class TestTransportIsNotAVerificationFailure:
    @pytest.mark.parametrize(
        "exc",
        [
            RoughtimeTransportError("network is unreachable"),
            CollectorTimeout("timed out after 2.0s"),
        ],
    )
    def test_unreachable_server_leaves_the_counter_at_zero(self, exc):
        # RoughtimeTransportError subclasses RoughtimeError, so a handler
        # ordering slip here would alarm on every ordinary outage.
        clients = [FakeClient(offset_s=0.10), FakeClient(offset_s=0.10), FakeClient(raises=exc)]
        samples = _by_channel(
            MultiRoughtimeCollector(clients, min_agreement=2, time_func=lambda: 500.0).collect()
        )

        assert samples[CH_ROUGHTIME_VERIFY_FAIL].value == 0.0
        assert samples[CH_ROUGHTIME_TIME].value == pytest.approx(0.10, abs=0.02)
```

- [ ] **Step 2: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime_consensus.py -v`
Expected: PASS — 13 tests. These pass against Task 4's implementation; they are regression guards. If `test_unreachable_server_leaves_the_counter_at_zero` fails, the `except` clauses in `collect()` are ordered wrong — `RoughtimeTransportError` must be caught **before** `RoughtimeError`.

- [ ] **Step 3: Commit**

```bash
git add tests/test_roughtime_consensus.py
git commit -m "test(roughtime): guard the transport/verification failure split

RoughtimeTransportError subclasses RoughtimeError, so reordering the except
clauses in collect() would silently turn every network outage into a
cryptographic-failure alarm. Also pins that a fully-forged round still
surrenders its verification-failure evidence through the exception."
```

---

### Task 6: Detector defaults and the staleness fix

**Files:**
- Modify: `src/atri_sangam/config.py:150-156`
- Test: `tests/test_roughtime_config.py`

**Interfaces:**
- Consumes: `CH_ROUGHTIME_SPREAD`, `CH_ROUGHTIME_VERIFY_FAIL` (Task 4 Step 3).
- Produces: detector entries resolvable through `MonitorConfig.detector_for(channel)`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_roughtime_config.py`:

```python
"""Detector defaults for the Roughtime consensus channels."""

from __future__ import annotations

from atri_sangam.config import MonitorConfig, SiteConfig
from atri_sangam.models import (
    CH_ROUGHTIME_SPREAD,
    CH_ROUGHTIME_TIME,
    CH_ROUGHTIME_VERIFY_FAIL,
)

CONFIG = MonitorConfig(site=SiteConfig(name="site", lat_deg=0.0, lon_deg=0.0, alt_m=0.0))


class TestVerifyFailureDetector:
    def test_a_single_failure_alarms(self):
        det = CONFIG.detector_for(CH_ROUGHTIME_VERIFY_FAIL)
        # The channel is a count against a target of zero: one forged response
        # must trip the step detector on the very next sample.
        assert det.step.target == 0.0
        assert abs(1.0 - det.step.target) > det.step.threshold

    def test_zero_failures_does_not_alarm(self):
        det = CONFIG.detector_for(CH_ROUGHTIME_VERIFY_FAIL)
        assert abs(0.0 - det.step.target) <= det.step.threshold


class TestStaleness:
    def test_limits_tolerate_the_default_poll_interval(self):
        # --roughtime-poll-s defaults to 300. A limit below that alarms on
        # every poll cycle forever, which is what the pre-fix 120s value did.
        default_poll_s = 300.0
        for channel in (CH_ROUGHTIME_TIME, CH_ROUGHTIME_SPREAD, CH_ROUGHTIME_VERIFY_FAIL):
            det = CONFIG.detector_for(channel)
            assert det.max_sample_age_s > default_poll_s, channel

    def test_spread_channel_has_an_explicit_detector(self):
        # Not the runtime fallback: the fallback's staleness limit is far too
        # tight for a 300s poll.
        from atri_sangam.config import FALLBACK_DETECTOR

        assert CONFIG.detector_for(CH_ROUGHTIME_SPREAD) is not FALLBACK_DETECTOR
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime_config.py -v`
Expected: FAIL — `test_limits_tolerate_the_default_poll_interval` fails on `CH_ROUGHTIME_TIME` (120.0 is not > 300.0); the others fail on missing entries.

If `SiteConfig`'s constructor signature differs from the one above, read `src/atri_sangam/config.py` and use the real one — do not change the assertions.

- [ ] **Step 3: Fix the staleness limit and add the detectors**

In `src/atri_sangam/config.py`, replace the `CH_ROUGHTIME_TIME` entry in `_default_detectors()` (lines 150-154) with these three entries:

```python
            models.CH_ROUGHTIME_TIME: DetectorConfig(
                step=StepConfig(threshold=0.25),         # ms-class network time
                cusum=CusumConfig(k=0.01, h=0.3),
                max_sample_age_s=900.0,                  # ~2 missed polls at the 300s default
            ),
            models.CH_ROUGHTIME_SPREAD: DetectorConfig(
                step=StepConfig(threshold=0.5),          # servers disagreeing by > 0.5s
                cusum=CusumConfig(k=0.05, h=0.5),
                max_sample_age_s=900.0,
            ),
            models.CH_ROUGHTIME_VERIFY_FAIL: DetectorConfig(
                # A count, not a residual: target 0 with a sub-1 threshold means
                # a single forged or unverifiable response alarms immediately.
                step=StepConfig(threshold=0.5, target=0.0),
                cusum=CusumConfig(k=0.5, h=1.0, target=0.0),
                max_sample_age_s=900.0,
            ),
```

The `max_sample_age_s` change on `CH_ROUGHTIME_TIME` is a bug fix: 120 s against the 300 s default poll interval made the staleness sweep fire, reset, and fire again on every cycle — a permanent false "outage or jamming" alarm.

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime_config.py -v`
Expected: PASS — 4 tests.

- [ ] **Step 5: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: PASS — 270 tests.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/config.py tests/test_roughtime_config.py
git commit -m "fix(config): raise Roughtime staleness limit above the poll interval

CH_ROUGHTIME_TIME allowed a 120s sample age while --roughtime-poll-s defaults
to 300s, so the staleness sweep fired, reset on the next poll, and fired
again — a false outage alarm every cycle. Raised to 900s, tolerating about two
missed polls.

Adds detectors for the two consensus channels. roughtime_verify_failures is a
count against target 0 with a 0.5 threshold, so a single unverifiable response
alarms immediately."
```

---

### Task 7: CLI wiring

**Files:**
- Modify: `src/atri_sangam/runner/cli.py:119-137` (flags), `:160-188` (`_build_roughtime_collector`)
- Test: `tests/test_roughtime_cli.py`

**Interfaces:**
- Consumes: `MultiRoughtimeCollector` (Task 4).
- Produces: `_build_roughtime_collector(servers: list[str] | None, pubkeys: list[str] | None, default_port: int, min_agreement: int | None)` returning `None`, a `RoughtimeCollector`, or a `MultiRoughtimeCollector`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_roughtime_cli.py`:

```python
"""Roughtime CLI wiring: repeated flags, index pairing, count-based dispatch."""

from __future__ import annotations

import base64

import pytest

from atri_sangam.collectors.roughtime import RoughtimeCollector
from atri_sangam.collectors.roughtime_consensus import MultiRoughtimeCollector
from atri_sangam.exceptions import ConfigError
from atri_sangam.runner.cli import _build_roughtime_collector

KEY_A = base64.b64encode(b"\x01" * 32).decode()
KEY_B = base64.b64encode(b"\x02" * 32).decode()


def _build(servers, keys, *, port=2002, min_agreement=None):
    return _build_roughtime_collector(servers, keys, port, min_agreement)


class TestDispatch:
    def test_no_servers_disables_the_channel(self):
        assert _build(None, None) is None
        assert _build([], []) is None

    def test_one_server_builds_the_single_collector(self):
        collector = _build(["rt.example"], [KEY_A])
        assert isinstance(collector, RoughtimeCollector)

    def test_two_servers_build_the_consensus_collector(self):
        collector = _build(["a.example", "b.example"], [KEY_A, KEY_B])
        assert isinstance(collector, MultiRoughtimeCollector)


class TestPairingAndValidation:
    def test_mismatched_counts_fail_fast_naming_both(self):
        with pytest.raises(ConfigError) as exc_info:
            _build(["a.example", "b.example"], [KEY_A])
        message = str(exc_info.value)
        assert "2" in message and "1" in message

    def test_missing_key_fails_fast(self):
        with pytest.raises(ConfigError):
            _build(["a.example"], None)

    def test_invalid_base64_key_names_the_server(self):
        with pytest.raises(ConfigError) as exc_info:
            _build(["a.example", "b.example"], [KEY_A, "not!base64!"])
        assert "b.example" in str(exc_info.value)

    def test_wrong_key_length_names_the_server(self):
        short = base64.b64encode(b"\x03" * 16).decode()
        with pytest.raises(ConfigError) as exc_info:
            _build(["a.example", "b.example"], [KEY_A, short])
        assert "b.example" in str(exc_info.value)
        assert "16" in str(exc_info.value)


class TestHostPortParsing:
    def test_explicit_port_overrides_the_default(self):
        collector = _build(["a.example:2003", "b.example"], [KEY_A, KEY_B], port=2002)
        ports = [c._port for c in collector._clients]
        hosts = [c._server for c in collector._clients]
        assert ports == [2003, 2002]
        assert hosts == ["a.example", "b.example"]

    def test_non_numeric_port_fails_fast(self):
        with pytest.raises(ConfigError):
            _build(["a.example:https", "b.example"], [KEY_A, KEY_B])


class TestArgParsing:
    def test_flags_repeat_and_pair_by_index(self):
        from atri_sangam.runner.cli import _parse_args

        args = _parse_args([
            "--lat", "0", "--lon", "0",
            "--roughtime-server", "a.example",
            "--roughtime-pubkey", KEY_A,
            "--roughtime-server", "b.example:2003",
            "--roughtime-pubkey", KEY_B,
            "--roughtime-min-agreement", "2",
        ])
        assert args.roughtime_server == ["a.example", "b.example:2003"]
        assert args.roughtime_pubkey == [KEY_A, KEY_B]
        assert args.roughtime_min_agreement == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime_cli.py -v`
Expected: FAIL — `TypeError: _build_roughtime_collector() takes 3 positional arguments but 4 were given`.

If the arg-parsing entry point is not named `_parse_args`, read `src/atri_sangam/runner/cli.py` and import the real name; do not change the assertions.

- [ ] **Step 3: Make the flags repeatable**

In `src/atri_sangam/runner/cli.py`, replace the four Roughtime flag definitions (lines 119-137):

```python
    p.add_argument(
        "--roughtime-server",
        action="append",
        default=None,
        metavar="HOST[:PORT]",
        help="Roughtime server; repeat it — two or more enables consensus "
        "(majority vote + disagreement and verification-failure channels). Each "
        "occurrence needs a matching --roughtime-pubkey in the same order. An "
        "explicit :PORT overrides --roughtime-port. Omit to run without Roughtime.",
    )
    p.add_argument(
        "--roughtime-pubkey",
        action="append",
        default=None,
        metavar="BASE64",
        help="the long-term Ed25519 public key (base64, 32 bytes) of the "
        "correspondingly-positioned --roughtime-server.",
    )
    p.add_argument(
        "--roughtime-port", type=int, default=2002,
        help="default Roughtime UDP port for servers given without :PORT (default 2002)",
    )
    p.add_argument(
        "--roughtime-min-agreement",
        type=int,
        default=None,
        metavar="N",
        help="consensus quorum (default: strict majority; only meaningful with >= 2 servers)",
    )
    p.add_argument(
        "--roughtime-poll-s", type=float, default=300.0,
        help="seconds between Roughtime polls (default 300; keep it gentle)",
    )
```

- [ ] **Step 4: Rewrite the builder**

Replace `_build_roughtime_collector` (lines 160-188) with:

```python
def _split_host_port(entry: str, default_port: int) -> tuple[str, int]:
    """Split ``HOST[:PORT]``, falling back to ``default_port``.

    Hostnames and IPv4 literals only — a bare IPv6 literal has colons of its own
    and would mis-split. Roughtime servers are published as hostnames, and the
    NTP flags have the same limitation.

    Raises:
        ConfigError: The port is present but not an integer.
    """
    host, sep, port_text = entry.rpartition(":")
    if not sep:
        return entry, default_port
    try:
        return host, int(port_text)
    except ValueError as exc:
        raise ConfigError(
            f"--roughtime-server {entry!r}: port {port_text!r} is not a number"
        ) from exc


def _roughtime_key(server: str, pubkey_b64: str) -> bytes:
    """Decode and validate one server's long-term Ed25519 key.

    Raises:
        ConfigError: Not base64, or not 32 bytes. The message names the server,
            so an operator with several keys knows which one is wrong.
    """
    try:
        key = base64.b64decode(pubkey_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ConfigError(
            f"--roughtime-pubkey for {server}: not valid base64: {exc}"
        ) from exc
    if len(key) != 32:
        raise ConfigError(
            f"--roughtime-pubkey for {server}: must decode to 32 bytes, got {len(key)}"
        )
    return key


def _build_roughtime_collector(
    servers: list[str] | None,
    pubkeys: list[str] | None,
    default_port: int,
    min_agreement: int | None,
):
    """Pick the Roughtime collector by server count: 0 -> off, 1 -> single, >=2 -> consensus.

    Servers and keys pair by position: the Nth ``--roughtime-server`` uses the
    Nth ``--roughtime-pubkey``. Fails fast at startup — never mid-run — on a
    count mismatch, an invalid key, an unparseable port, or a missing
    [roughtime] extra, so a misconfigured trust anchor cannot silently disable
    verification.

    Raises:
        ConfigError: Mismatched server/key counts; a non-base64 or non-32-byte
            key; an unparseable port; an invalid quorum; or the [roughtime]
            extra (Ed25519 verifier) is unavailable.
    """
    servers = servers or []
    pubkeys = pubkeys or []
    if not servers:
        return None
    if len(servers) != len(pubkeys):
        raise ConfigError(
            f"--roughtime-server given {len(servers)} time(s) but "
            f"--roughtime-pubkey given {len(pubkeys)} time(s); each server "
            f"needs its own key, in the same order"
        )
    # Resolve the Ed25519 verifier now so a missing [roughtime] extra fails at
    # startup, not on the first poll. default_verify() raises ConfigError itself.
    from ..collectors.roughtime_ed25519 import default_verify

    verify = default_verify()
    clients = []
    for entry, pubkey_b64 in zip(servers, pubkeys):
        host, port = _split_host_port(entry, default_port)
        key = _roughtime_key(host, pubkey_b64)
        clients.append(RoughtimeClient(host, key, port=port, verify=verify))

    if len(clients) == 1:
        return RoughtimeCollector(clients[0])
    return MultiRoughtimeCollector(clients, min_agreement=min_agreement)
```

Add the consensus import alongside the existing Roughtime import near line 23:

```python
from ..collectors.roughtime_consensus import MultiRoughtimeCollector
```

- [ ] **Step 5: Update the call site**

At `src/atri_sangam/runner/cli.py:261-263`, change the call to pass the new arguments:

```python
    roughtime_collector = _build_roughtime_collector(
        args.roughtime_server,
        args.roughtime_pubkey,
        args.roughtime_port,
        args.roughtime_min_agreement,
    )
```

- [ ] **Step 6: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime_cli.py -v`
Expected: PASS — 10 tests.

Tests reaching `default_verify()` need `cryptography`. If they error with `ConfigError: ... [roughtime] extra`, add `pytest.importorskip("cryptography")` at the top of `tests/test_roughtime_cli.py` — CI does not install that extra, so this is expected there.

- [ ] **Step 7: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: PASS — 280 tests.

- [ ] **Step 8: Commit**

```bash
git add src/atri_sangam/runner/cli.py tests/test_roughtime_cli.py
git commit -m "feat(runner): repeatable --roughtime-server for consensus

Servers and keys pair by position, so an existing single-server command line
keeps working unchanged. HOST:PORT lets servers on non-standard ports coexist.
Dispatch mirrors --ntp-server: none disables the channel, one builds the
single-server collector, two or more build consensus.

Mismatched counts, bad keys, and unparseable ports all fail at startup naming
the offending server."
```

---

### Task 8: Monitor ingestion

The consensus collector returns a list and, on a failed round, carries evidence samples on its exception. The monitor currently handles neither for Roughtime.

**Files:**
- Modify: `src/atri_sangam/runner/monitor.py:131-141`
- Test: `tests/test_runner.py` (append a class)

**Interfaces:**
- Consumes: `RoughtimeConsensusError.samples` (Task 2), `MultiRoughtimeCollector.collect() -> list[Sample]` (Task 4).
- Produces: nothing new.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_runner.py`:

```python
class TestRoughtimeIngestion:
    def _monitor_with(self, collector):
        """A monitor wired to nothing but the given Roughtime collector."""
        from atri_sangam.config import MonitorConfig, SiteConfig
        from atri_sangam.discrepancy.engine import DiscrepancyEngine
        from atri_sangam.runner.monitor import Monitor
        from atri_sangam.storage.store import SqliteStore

        config = MonitorConfig(site=SiteConfig(name="s", lat_deg=0.0, lon_deg=0.0, alt_m=0.0))
        store = SqliteStore(":memory:")
        engine = DiscrepancyEngine(config, store=store)
        monitor = Monitor.__new__(Monitor)
        monitor._engine = engine
        monitor._roughtime = collector
        import threading
        monitor._lock = threading.Lock()
        return monitor, store

    def test_list_returning_collector_ingests_every_sample(self):
        from atri_sangam.models import (
            CH_ROUGHTIME_SPREAD, CH_ROUGHTIME_TIME, CH_ROUGHTIME_VERIFY_FAIL, Sample,
        )

        class ListCollector:
            def collect(self):
                return [
                    Sample(CH_ROUGHTIME_TIME, 100.0, 0.01),
                    Sample(CH_ROUGHTIME_SPREAD, 100.0, 0.002),
                    Sample(CH_ROUGHTIME_VERIFY_FAIL, 100.0, 0.0),
                ]

        monitor, store = self._monitor_with(ListCollector())
        monitor._roughtime_step()

        assert set(store.channels()) == {
            CH_ROUGHTIME_TIME, CH_ROUGHTIME_SPREAD, CH_ROUGHTIME_VERIFY_FAIL,
        }

    def test_failed_round_still_persists_its_evidence(self):
        from atri_sangam.exceptions import RoughtimeConsensusError
        from atri_sangam.models import CH_ROUGHTIME_VERIFY_FAIL, Sample

        class FailingCollector:
            def collect(self):
                raise RoughtimeConsensusError(
                    "all servers forged",
                    samples=(Sample(CH_ROUGHTIME_VERIFY_FAIL, 100.0, 3.0),),
                )

        monitor, store = self._monitor_with(FailingCollector())
        monitor._roughtime_step()  # must not raise

        assert store.channels() == [CH_ROUGHTIME_VERIFY_FAIL]
        assert store.samples(CH_ROUGHTIME_VERIFY_FAIL)[0].value == 3.0
```

If `Monitor.__new__` bypassing `__init__` proves brittle against the real constructor, build the monitor through its normal constructor with `roughtime_collector=` set and every other source left `None`; read the signature at `src/atri_sangam/runner/monitor.py:50-70` first.

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py -k RoughtimeIngestion -v`
Expected: FAIL — `test_list_returning_collector_ingests_every_sample` errors because `_roughtime_step` passes the list itself to `ingest`; `test_failed_round_still_persists_its_evidence` records nothing.

- [ ] **Step 3: Handle both shapes**

Replace `Monitor._roughtime_step` (lines 131-141):

```python
    def _roughtime_step(self) -> None:
        """Poll Roughtime once and ingest the verified-time sample(s).

        Handles both collector shapes: the single-server collector returns one
        ``Sample``, the consensus collector a list. A failed consensus round
        may still carry integrity samples on its exception — chiefly the count
        of servers that failed verification, which is exactly the evidence
        worth persisting when a round fails.
        """
        if self._roughtime is None:
            return
        try:
            result = self._roughtime.collect()
        except CollectorError as exc:  # timeout, verification, or consensus failure
            logger.warning("Roughtime poll failed: %s", exc)
            evidence = getattr(exc, "samples", ())
            if evidence:
                with self._lock:
                    for sample in evidence:
                        self._engine.ingest(sample)
            return
        samples = result if isinstance(result, list) else [result]
        with self._lock:
            for sample in samples:
                self._engine.ingest(sample)
```

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py -k RoughtimeIngestion -v`
Expected: PASS — 2 tests.

- [ ] **Step 5: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: PASS — 282 tests.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/runner/monitor.py tests/test_runner.py
git commit -m "feat(runner): ingest Roughtime consensus samples and failure evidence

The consensus collector returns a list where the single-server one returns a
sample, mirroring the NTP step. A failed consensus round still carries its
verification-failure count on the exception, so evidence of why the round
failed is persisted rather than only logged."
```

---

### Task 9: Specs and documentation

**Files:**
- Modify: `openspec/specs/roughtime-time/spec.md`, `openspec/specs/runner/spec.md`, `README.md`, `CHANGELOG.md`

**Interfaces:**
- Consumes: everything above.
- Produces: nothing executable.

- [ ] **Step 1: Read the current specs**

Read `openspec/specs/roughtime-time/spec.md` and `openspec/specs/ntp-consensus/spec.md` in full. The latter is the model to follow: multi-server consensus requirements already exist there in the house format, and the Roughtime additions should read as its sibling.

- [ ] **Step 2: Extend the Roughtime spec**

Add requirements to `openspec/specs/roughtime-time/spec.md`, in the existing format, covering:

- Two or more configured servers SHALL be polled each round and a consensus offset agreed by interval intersection, requiring at least the configured quorum (default strict majority).
- Each server's interval SHALL be its signed RADI plus half the measured round-trip time, centred on the exchange midpoint.
- A response failing cryptographic verification SHALL be excluded from the round, logged at ERROR, and counted on `roughtime_verify_failures`.
- A transport failure SHALL NOT be counted as a verification failure.
- A round that cannot reach quorum SHALL emit no offset sample and SHALL still emit its verification-failure count.
- The single-server configuration SHALL remain supported and unchanged.

Scenarios (one per requirement): honest agreement; a falseticker out-voted; a forged response counted while the majority still agrees; an unreachable server leaving the count at zero; a fully-forged round emitting only evidence.

- [ ] **Step 3: Extend the runner spec**

In `openspec/specs/runner/spec.md`, document that `--roughtime-server` and `--roughtime-pubkey` are repeatable and pair by position; that `HOST[:PORT]` overrides `--roughtime-port`; that `--roughtime-min-agreement` sets the quorum; and that the daemon SHALL fail at startup on mismatched counts, an invalid key, or an unparseable port.

- [ ] **Step 4: Update the README**

Add the two new channels to the channel table and the mermaid architecture diagram. Verify every channel name against the source before writing it:

Run: `PYTHONPATH=src python3 -c "from atri_sangam import models; print([v for k, v in vars(models).items() if k.startswith('CH_')])"`

Add a multi-server Roughtime example to the usage section, matching the CLI in Task 7.

- [ ] **Step 5: Update the CHANGELOG**

Add an `## [Unreleased]` section above `## [0.1.6]`:

```markdown
## [Unreleased]

### Added
- **Multi-server Roughtime consensus.** `--roughtime-server` and
  `--roughtime-pubkey` are now repeatable and pair by position, so the
  cryptographically-verified time channel no longer rests on a single server.
  Two or more servers agree a robust offset by Marzullo interval intersection
  (`--roughtime-min-agreement` sets the quorum, default strict majority), with
  each interval built from the server's *signed* RADI uncertainty plus half the
  measured round-trip time. `HOST[:PORT]` allows servers on non-standard ports.
  Two new integrity channels: `roughtime_consensus_spread` (inter-server
  disagreement) and `roughtime_verify_failures` (responses failing
  cryptographic verification, alarming on a single failure). Single-server
  deployments are unaffected.

### Fixed
- `roughtime_time_offset` allowed a maximum sample age of 120 s while
  `--roughtime-poll-s` defaults to 300 s, producing a false "outage or jamming"
  staleness alarm on every poll cycle. Raised to 900 s.
- A socket-level failure in the Roughtime client was raised as `RoughtimeError`,
  indistinguishable from a forged signature. Socket failures now raise
  `RoughtimeTransportError` (a subclass, so existing callers are unaffected), so
  a network outage is never counted as a verification failure.
- The single-server Roughtime offset was computed against a clock read *after*
  the round trip, biasing every sample by roughly one network transit time. It
  now uses the midpoint of the exchange.
```

- [ ] **Step 6: Verify and commit**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: PASS — 282 tests.

```bash
git add openspec/ README.md CHANGELOG.md
git commit -m "docs: specs and changelog for multi-server Roughtime consensus"
```

---

## Final verification

- [ ] **Full suite:** `PYTHONPATH=src python3 -m pytest` — 282 tests pass.
- [ ] **No network in tests:** `grep -rn "socket.socket\|urlopen\|requests\." tests/` returns only injected fakes.
- [ ] **Single-server path unchanged:** an existing command line with one `--roughtime-server` and one `--roughtime-pubkey` still builds a `RoughtimeCollector`.
- [ ] **Push and open a PR**, then verify **each** check's `conclusion == SUCCESS` via `gh api repos/:owner/:repo/commits/<sha>/check-runs` before merging. Never merge on a `gh run watch` exit code. Checks are `test (3.10)`, `test (3.12)`, `dashboard-extra`.
