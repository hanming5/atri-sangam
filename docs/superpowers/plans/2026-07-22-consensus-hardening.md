# Consensus Hardening Implementation Plan

> **Historical record.** This plan's text, including its Byzantine-bound
> claims and scenario text, predates the whole-branch review that found the
> strict-minority guarantee to be false (see `.superpowers/sdd/progress.md`
> and the corrected requirement in `openspec/specs/ntp-consensus/spec.md`).
> It is kept as-written for the execution history; `openspec/` is
> authoritative for current behavior, not this file.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the two false-consensus attacks — skew by claimed precision, and manufactured quorum by bridging — on both the NTP and Roughtime consensus channels.

**Architecture:** A new shared `agree()` in `collectors/consensus.py` replaces the `agreed.midpoint` line both collectors use today. It separates the two questions that line conflated: `marzullo()` still finds the region, but the region now only *selects survivors*, and the offset is the **median of the survivors' own offsets**. A final **corroboration** gate requires that median to lie inside at least `quorum` survivors' intervals. Each collector additionally drops sources whose interval half-width exceeds a per-channel bound.

**Tech Stack:** Python 3.10+, standard library only (`statistics.median`, `math.isfinite`), pytest.

## Global Constraints

- **Core stays stdlib-only.** `pyproject.toml` has `dependencies = []`. Do not add a runtime dependency.
- **CI does not install the `[roughtime]` extra.** Any test touching Roughtime *verification* must inject a verifier or call `pytest.importorskip("cryptography")` **at the point of use**. Never a module-level `importorskip` — that silently deleted an entire CLI test module in v0.1.7.
- **Ruff:** `line-length = 100`, `select = ["E", "F", "D101", "D102", "D103", "D104"]`. Public classes/methods/functions need docstrings; `tests/**` is exempt.
- **Never log a Postgres DSN** — it may embed credentials.
- Run the suite offline with `PYTHONPATH=src python3 -m pytest`.
- **Baseline: 398 passed, 8 skipped.** Every task must leave the suite green.
- If `git checkout` restores a source file but tests still fail, clear stale bytecode: `find src tests -name __pycache__ -type d -exec rm -rf {} +`. This produced a convincing false failure during the PR #33 work.

---

### Task 1: The shared agreement rule

**Files:**
- Modify: `src/atri_sangam/collectors/consensus.py`
- Test: `tests/test_consensus_core.py`

**Interfaces:**
- Consumes: existing `Interval` and `marzullo()` in the same module (unchanged).
- Produces:
  - `Source(offset: float, half: float, label: str)`, frozen dataclass, with an `interval` property returning `Interval`.
  - `Agreement(offset: float, region: Interval, survivors: tuple[str, ...])`, frozen dataclass.
  - `agree(sources: Sequence[Source], quorum: int, max_half_s: float) -> Agreement | None`.
  - Tasks 2 and 3 import all three from `.consensus`.

**Note — one deliberate deviation from the design doc.** The spec's `Agreement` carries a `too_wide` field. It is dropped here: both collectors need the server label *and* the bound to write a useful warning, and both already log their sibling drops (negative delay, `max_radius_s`) inline in the poll loop. Logging width drops in the same place is consistent with house style and makes `too_wide` dead weight. `agree()` still enforces the bound itself, so a future caller that forgets cannot bypass it.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_consensus_core.py`:

```python
class TestAgree:
    def _src(self, offset, half, label="s"):
        return Source(offset=offset, half=half, label=label)

    def test_offset_is_the_median_not_the_region_midpoint(self):
        # THE SKEW ATTACK. Two honest servers report 0.0 over a wide 0.2s
        # half-width; a liar answers fast (0.001s) claiming 0.19. The old
        # rule returned the tightest region's midpoint -- the liar's 0.19.
        # The median of the survivors' own offsets is 0.0.
        sources = [
            self._src(0.0, 0.2, "honest-a"),
            self._src(0.0, 0.2, "honest-b"),
            self._src(0.19, 0.001, "liar"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result is not None
        assert result.offset == pytest.approx(0.0, abs=1e-9)

    def test_claimed_precision_does_not_buy_extra_weight(self):
        # The liar is still a survivor -- it overlaps the region -- but
        # being narrow earns it one vote, not a decisive one.
        sources = [
            self._src(0.0, 0.2, "honest-a"),
            self._src(0.0, 0.2, "honest-b"),
            self._src(0.19, 0.001, "liar"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert "liar" in result.survivors
        assert result.offset == pytest.approx(0.0, abs=1e-9)

    def test_a_source_wider_than_the_bound_is_dropped(self):
        # A 5.0s half-width exceeds the 1.0s bound, so it never reaches
        # marzullo and cannot bridge anything.
        sources = [
            self._src(0.0, 0.01, "honest-a"),
            self._src(0.0, 0.01, "honest-b"),
            self._src(0.0, 5.0, "too-wide"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result is not None
        assert "too-wide" not in result.survivors

    def test_uncorroborated_median_is_rejected(self):
        # THE BRIDGING ATTACK. Two honest servers 0.3s apart overlap
        # nowhere. A staller (half 0.5, inside the 1.0 bound) overlaps
        # both, manufacturing a quorum. The median it produces, 0.075,
        # lies inside NEITHER honest interval -- only its own. One backer
        # is below quorum, so the round correctly fails.
        sources = [
            self._src(0.0, 0.01, "honest-a"),
            self._src(0.3, 0.01, "honest-b"),
            self._src(0.15, 0.5, "staller"),
        ]
        assert agree(sources, quorum=2, max_half_s=1.0) is None

    def test_uncorroborated_median_is_rejected_at_a_narrow_gap(self):
        # Corroboration is gap-independent: a 0.06s bridge fails too. A
        # width bound alone could never do this, because the bound must
        # stay above real network delay.
        sources = [
            self._src(0.0, 0.005, "honest-a"),
            self._src(0.06, 0.005, "honest-b"),
            self._src(0.03, 0.5, "staller"),
        ]
        assert agree(sources, quorum=2, max_half_s=1.0) is None

    def test_honest_round_passes_every_gate(self):
        sources = [
            self._src(5.0, 0.05, "a"),
            self._src(5.02, 0.05, "b"),
            self._src(4.98, 0.05, "c"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result is not None
        assert result.offset == pytest.approx(5.0, abs=1e-9)
        assert set(result.survivors) == {"a", "b", "c"}

    def test_far_falseticker_is_excluded_from_survivors(self):
        sources = [
            self._src(5.0, 0.05, "a"),
            self._src(5.02, 0.05, "b"),
            self._src(60.0, 0.05, "liar"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert "liar" not in result.survivors

    def test_no_quorum_returns_none(self):
        sources = [self._src(0.0, 0.01, "a"), self._src(50.0, 0.01, "b")]
        assert agree(sources, quorum=2, max_half_s=1.0) is None

    def test_negative_and_nan_half_widths_are_dropped(self):
        # Callers already filter these, but agree() must be total: NaN
        # comparisons are always False, so an ungated NaN would reach
        # marzullo and corrupt the sweep.
        sources = [
            self._src(0.0, 0.01, "a"),
            self._src(0.0, 0.01, "b"),
            self._src(0.0, -1.0, "negative"),
            self._src(0.0, float("nan"), "nan"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert set(result.survivors) == {"a", "b"}


class TestAgreeDocumentedResiduals:
    """Pins what this design does NOT close, so it cannot drift silently.

    See "What this closes, and what it does not" in
    docs/superpowers/specs/2026-07-22-consensus-hardening-design.md.
    """

    def test_half_the_survivors_lying_moves_the_median(self):
        # The Byzantine bound, not a defect. Two honest at 0.0 and two
        # liars at 0.2 claiming a 0.1 half-width: the median they
        # manufacture is 0.1, and every source's interval contains it,
        # so corroboration passes and the answer is wrong by 0.1.
        sources = [
            Source(0.0, 0.2, "honest-a"),
            Source(0.0, 0.2, "honest-b"),
            Source(0.2, 0.1, "liar-a"),
            Source(0.2, 0.1, "liar-b"),
        ]
        result = agree(sources, quorum=3, max_half_s=1.0)
        assert result is not None
        assert result.offset == pytest.approx(0.1, abs=1e-9)

    def test_liars_too_precise_to_back_their_own_median_are_rejected(self):
        # Corroboration is sharper than a plain majority count. To move
        # the median to L/2 the liars must claim a half-width of at least
        # L/2 -- otherwise their own interval does not contain the value
        # they manufactured, and they cannot vouch for it. Same coalition
        # as above at half 0.05 instead of 0.1: rejected outright.
        sources = [
            Source(0.0, 0.2, "honest-a"),
            Source(0.0, 0.2, "honest-b"),
            Source(0.19, 0.05, "liar-a"),
            Source(0.19, 0.05, "liar-b"),
        ]
        assert agree(sources, quorum=3, max_half_s=1.0) is None

    def test_a_lying_half_cannot_escape_the_honest_interval(self):
        # The bound on that residual, swept empirically: the achievable
        # skew is min(honest half-width, max_half_s). A coalition can
        # never drag the answer outside the honest servers' OWN stated
        # uncertainty. Here honest half is 0.05, so 0.05 is the ceiling
        # no matter how the liars are placed.
        worst = 0.0
        for tenths in range(1, 41):
            for hundredths in range(1, 101):
                result = agree(
                    [
                        Source(0.0, 0.05, "honest-a"),
                        Source(0.0, 0.05, "honest-b"),
                        Source(tenths / 10.0, hundredths / 100.0, "liar-a"),
                        Source(tenths / 10.0, hundredths / 100.0, "liar-b"),
                    ],
                    quorum=3,
                    max_half_s=1.0,
                )
                if result is not None:
                    worst = max(worst, abs(result.offset))
        assert worst == pytest.approx(0.05, abs=1e-9)

    def test_a_strict_minority_cannot_move_the_median(self):
        # The guarantee that DOES hold, proven in the same shape so the
        # residual above reads as a boundary rather than a hole.
        sources = [
            Source(0.0, 0.2, "honest-a"),
            Source(0.0, 0.2, "honest-b"),
            Source(0.0, 0.2, "honest-c"),
            Source(0.19, 0.05, "liar"),
        ]
        result = agree(sources, quorum=3, max_half_s=1.0)
        assert result.offset == pytest.approx(0.0, abs=1e-9)
```

Update the imports at the top of the file:

```python
import pytest

from atri_sangam.collectors.consensus import Interval, Source, agree, marzullo
```

Do not import `Agreement` — nothing here references the type, and ruff's `F`
rules apply to `tests/**` (only the `D` docstring rules are exempted), so an
unused import fails lint.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_consensus_core.py -q`
Expected: collection error — `ImportError: cannot import name 'Agreement' from 'atri_sangam.collectors.consensus'`

- [ ] **Step 3: Implement**

In `src/atri_sangam/collectors/consensus.py`, add to the imports:

```python
from statistics import median
```

Append after `marzullo()`:

```python
@dataclass(frozen=True, slots=True)
class Source:
    """One server's contribution to a consensus round.

    Attributes:
        offset: The clock offset this server reports, in seconds.
        half: Half-width of its confidence interval, in seconds. Derived
            from measured round-trip time (NTP) or a signed radius plus
            round-trip time (Roughtime) — in both cases a quantity the
            server influences, which is why it is bounded and why it is
            never allowed to weight the result.
        label: Server identity, for logging and diagnostics.
    """

    offset: float
    half: float
    label: str

    @property
    def interval(self) -> Interval:
        """The Marzullo interval this source claims."""
        return Interval(self.offset - self.half, self.offset + self.half)


@dataclass(frozen=True, slots=True)
class Agreement:
    """A successful consensus round.

    Attributes:
        offset: The agreed offset — the median of the survivors' offsets.
        region: The intersection that selected the survivors. Retained for
            diagnostics; it is deliberately *not* the answer.
        survivors: Labels of the sources that reached the region.
    """

    offset: float
    region: Interval
    survivors: tuple[str, ...]


def agree(
    sources: Sequence[Source], quorum: int, max_half_s: float
) -> Agreement | None:
    """Agree an offset from disagreeing sources, or ``None`` if they cannot.

    Three rejecting gates with a combine step between the second and third:

    1. **Width bound** — drop any source whose half-width is not in
       ``[0, max_half_s]``. Limits how far one server can reach, and keeps
       a ``nan`` from corrupting the sweep.
    2. **Intersection** — :func:`marzullo` over the survivors' intervals.
    3. **Median** (combine, never rejects) — the offset is the median of the
       survivors' *own* offsets. A narrow interval decides *whether* a source
       survives, never *how much* it counts, so claimed precision buys an
       attacker nothing.
    4. **Corroboration** — the median must lie inside at least ``quorum``
       survivors' intervals, endpoints included. A server that bridges two
       honest servers overlaps both, but the value it manufactures lands
       inside neither of theirs, so it cannot pass this gate.

    Args:
        sources: One entry per responding server.
        quorum: How many must agree for the round to stand.
        max_half_s: Upper bound on a source's interval half-width.

    Returns:
        The :class:`Agreement`, or ``None`` when no gate is satisfied. Never
        raises — "no consensus" is a return value, and callers map it onto
        their own exception type.
    """
    kept = [s for s in sources if 0.0 <= s.half <= max_half_s]
    region = marzullo([s.interval for s in kept], quorum)
    if region is None:
        return None

    survivors = [
        s for s in kept if s.interval.lo <= region.hi and s.interval.hi >= region.lo
    ]
    offset = median([s.offset for s in survivors])

    backers = sum(1 for s in survivors if s.interval.lo <= offset <= s.interval.hi)
    if backers < quorum:
        return None

    return Agreement(
        offset=offset,
        region=region,
        survivors=tuple(s.label for s in survivors),
    )
```

Update `__all__` at the top of the module:

```python
__all__ = ["Agreement", "Interval", "Source", "agree", "marzullo"]
```

(If the module has no `__all__`, add one with exactly this content.)

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_consensus_core.py -q`
Expected: PASS, 14 tests.

Then the whole suite: `PYTHONPATH=src python3 -m pytest -q`
Expected: still `398 passed, 8 skipped` — nothing calls `agree()` yet.

- [ ] **Step 5: Prove the tests are sensitive**

Mutation A — revert to the old rule. In `agree()`, replace
`offset = median([s.offset for s in survivors])` with
`offset = region.midpoint`.
Run: `PYTHONPATH=src python3 -m pytest tests/test_consensus_core.py -q`
Expected: FAIL — `test_offset_is_the_median_not_the_region_midpoint` and
`test_claimed_precision_does_not_buy_extra_weight` go RED. Restore.

Mutation B — remove corroboration. Change `if backers < quorum:` to
`if False:`.
Run: same command.
Expected: FAIL — both `test_uncorroborated_median_is_rejected*` tests go RED. Restore.

After restoring both, confirm green and clear stale bytecode if anything
looks wrong: `find src tests -name __pycache__ -type d -exec rm -rf {} +`

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/collectors/consensus.py tests/test_consensus_core.py
git commit -m "feat(consensus): add agree() with median and corroboration

The region says who is consistent; its midpoint is a poor answer to what
the offset is, because it is dominated by the narrowest contributor.
agree() separates the two: marzullo selects survivors, the median of their
own offsets is the answer, and that answer must be corroborated by quorum
survivors' intervals.

Not yet wired into either collector.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 2: Wire MultiNtpCollector

**Files:**
- Modify: `src/atri_sangam/collectors/ntp_consensus.py`
- Test: `tests/test_ntp_consensus.py`, `tests/test_ntp_config.py`

**Interfaces:**
- Consumes: `Source`, `agree` from `.consensus` (Task 1).
- Produces: `MultiNtpCollector(..., max_half_width_s: float = DEFAULT_MAX_HALF_WIDTH_S)`; module constant `DEFAULT_MAX_HALF_WIDTH_S = 1.0`.

- [ ] **Step 1: Invert the residual tests and add the new ones**

In `tests/test_ntp_consensus.py`, **replace the entire `TestUnboundedDelayResidual` class** (added in PR #33 to assert the attacks *work*) with:

```python
class TestFalseConsensusClosed:
    """The two attacks PR #33 documented, now closed.

    This class replaces TestUnboundedDelayResidual, which asserted the
    same scenarios produced a wrong answer. Those tests were written to
    turn RED when the weakness was fixed, and they did.
    """

    def test_a_fast_replying_server_no_longer_moves_the_consensus(self):
        # Was: consensus landed on the liar's 0.19. Now the median of the
        # survivors' own offsets ignores its claimed precision.
        honest = [FakeClient(0.0, delay=0.4), FakeClient(0.0, delay=0.4)]
        liar = FakeClient(0.19, delay=0.002)
        c = MultiNtpCollector([*honest, liar], time_func=lambda: 1000.0)
        consensus, spread = c.collect()
        assert consensus.value == pytest.approx(0.0, abs=1e-9)
        # The liar stays visible on the integrity channel even when outvoted.
        assert spread.value == pytest.approx(0.19, abs=1e-9)

    def test_a_stalled_reply_no_longer_manufactures_a_quorum(self):
        # Two honest servers 0.3s apart overlap nowhere; the correct
        # outcome is an error, with or without the staller present.
        honest = [FakeClient(0.0, delay=0.02), FakeClient(0.3, delay=0.02)]
        with pytest.raises(NtpConsensusError):
            MultiNtpCollector(list(honest)).collect()
        staller = FakeClient(0.15, delay=1.0)
        with pytest.raises(NtpConsensusError):
            MultiNtpCollector([*honest, staller]).collect()

    def test_a_narrow_bridge_is_also_rejected(self):
        # Corroboration is gap-independent, which a width bound alone
        # could never achieve.
        honest = [FakeClient(0.0, delay=0.01), FakeClient(0.06, delay=0.01)]
        staller = FakeClient(0.03, delay=1.0)
        with pytest.raises(NtpConsensusError):
            MultiNtpCollector([*honest, staller]).collect()

    def test_a_server_beyond_the_width_bound_is_dropped(self):
        # delay 4.0s -> half 2.0s, past the 1.0s default bound. The two
        # honest servers still form a quorum.
        clients = [
            FakeClient(5.0, delay=0.02),
            FakeClient(5.0, delay=0.02),
            FakeClient(5.0, delay=4.0),
        ]
        c = MultiNtpCollector(clients, time_func=lambda: 1000.0)
        consensus, _ = c.collect()
        assert consensus.value == pytest.approx(5.0, abs=1e-9)

    def test_max_half_width_must_be_finite_and_positive(self):
        for bad in (0.0, -1.0, float("inf"), float("nan")):
            with pytest.raises(ConfigError):
                MultiNtpCollector(
                    [FakeClient(5.0), FakeClient(5.0)], max_half_width_s=bad
                )
```

In `tests/test_ntp_config.py`, `TestResidualDetectionBand`'s docstring cites
the spec requirement being renamed in Task 4. Change its last line from

```
    requirement in openspec/specs/ntp-consensus/spec.md.
```

to

```
    "Agreement requires corroboration" requirement in
    openspec/specs/ntp-consensus/spec.md.
```

The assertions themselves are unchanged and must keep passing — this task
does not alter the spread channel or its detector.

- [ ] **Step 2: Run to verify the new tests fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_ntp_consensus.py -q`
Expected: FAIL. `test_a_fast_replying_server_no_longer_moves_the_consensus` returns `0.19`, the two bridging tests return a sample instead of raising, and `test_max_half_width_must_be_finite_and_positive` fails with `TypeError: __init__() got an unexpected keyword argument 'max_half_width_s'`.

- [ ] **Step 3: Implement**

In `src/atri_sangam/collectors/ntp_consensus.py`:

Replace the module docstring's first paragraph:

```python
"""Multi-server NTP consensus — a Byzantine-tolerant time channel.

Polls several NTP servers and agrees a robust clock offset via Marzullo's
interval-intersection algorithm, so a minority of lying or malfunctioning
servers cannot skew the result. The spread between servers is exposed as a
second integrity signal.
```

with:

```python
"""Multi-server NTP consensus — a fault-tolerant time channel.

Polls several NTP servers and agrees a robust clock offset via
:func:`~atri_sangam.collectors.consensus.agree`: Marzullo intersection
selects the servers telling a consistent story, and the offset is the
median of their own reported offsets, corroborated by a quorum of them.

An SNTP interval is ``offset ± delay/2``, and ``delay`` is *measured*
round-trip time — a quantity anyone able to pace a server's replies
controls. That is why the half-width is bounded, and why it is never
allowed to weight the result: a server that answers quickly must not
thereby out-vote one on a slow link. The spread between servers is exposed
as a second integrity signal.
```

Add to the imports:

```python
import math
```

and change the consensus import to:

```python
from .consensus import Interval, Source, agree, marzullo
```

Add a module constant below `logger`:

```python
# An SNTP interval's half-width is delay/2. Real paths are far under this:
# LAN under 10ms, WAN under 300ms, geostationary satellite around 700ms. A
# half-width past 1.0s means a 2s round trip -- pathological, or stalled on
# purpose to widen the interval until it bridges two honest servers.
DEFAULT_MAX_HALF_WIDTH_S = 1.0
```

Replace the class docstring's second paragraph:

```
    Polls each client, agrees a robust offset via :func:`marzullo`, and emits
    two samples: the consensus ``ntp_time_offset`` and the inter-server
    ``ntp_consensus_spread``. A minority of falsetickers cannot move the
    consensus; wide disagreement surfaces on the spread channel.
```

with:

```
    Polls each client, agrees a robust offset via :func:`agree`, and emits
    two samples: the consensus ``ntp_time_offset`` and the inter-server
    ``ntp_consensus_spread``. A strict minority of falsetickers cannot move
    the consensus; wide disagreement surfaces on the spread channel.
```

Add to the `Args:` block:

```
        max_half_width_s: Upper bound on a server's interval half-width,
            ``delay_s / 2``. Servers past it are dropped with a WARNING and
            counted nowhere — a slow link is not an attack.
```

and to `Raises:`:

```
            ``max_half_width_s`` not finite and positive.
```

Change `__init__` to accept and validate the bound:

```python
    def __init__(
        self,
        clients: Sequence[SntpClient],
        *,
        min_agreement: int | None = None,
        max_half_width_s: float = DEFAULT_MAX_HALF_WIDTH_S,
        time_func: Callable[[], float] = time.time,
    ) -> None:
        n = len(clients)
        if n < 2:
            raise ConfigError(f"consensus needs >= 2 servers, got {n}")
        quorum = n // 2 + 1 if min_agreement is None else min_agreement
        if not 2 <= quorum <= n:
            raise ConfigError(f"min_agreement must be in [2, {n}], got {quorum}")
        if not math.isfinite(max_half_width_s) or max_half_width_s <= 0:
            raise ConfigError(
                f"max_half_width_s must be a finite positive number, "
                f"got {max_half_width_s}"
            )
        self._clients = list(clients)
        self._min = quorum
        self._max_half_width_s = max_half_width_s
        self._time = time_func
```

Note the local `agree` was renamed to `quorum` — the name now belongs to the
imported function.

Replace the body of `collect()` from `offsets: list[float] = []` to the end
of the method with:

```python
        offsets: list[float] = []
        sources: list[Source] = []
        for client in self._clients:
            try:
                result = client.query()
            except (CollectorTimeout, NtpQueryError) as exc:
                logger.warning("NTP server dropped from consensus round: %s", exc)
                continue
            if result.delay_s < 0:
                logger.warning(
                    "NTP server dropped from consensus round: negative round-trip "
                    "delay %.6fs from %s",
                    result.delay_s,
                    result.server,
                )
                continue
            half = result.delay_s / 2.0
            if half > self._max_half_width_s:
                logger.warning(
                    "NTP server %s dropped from consensus round: interval "
                    "half-width %.6fs exceeds bound %.1fs (round-trip delay "
                    "%.6fs)",
                    result.server,
                    half,
                    self._max_half_width_s,
                    result.delay_s,
                )
                continue
            offsets.append(result.offset_s)
            sources.append(Source(result.offset_s, half, result.server))

        if len(sources) < self._min:
            raise NtpConsensusError(
                f"only {len(sources)} NTP servers responded, need {self._min} to agree"
            )
        agreement = agree(sources, self._min, self._max_half_width_s)
        if agreement is None:
            raise NtpConsensusError(
                f"{len(sources)} servers responded but fewer than {self._min} "
                f"agree on the time"
            )

        consensus = agreement.offset
        spread = max(abs(o - consensus) for o in offsets)
        now = self._time()
        return [
            Sample(self.channel, now, consensus),
            Sample(self.spread_channel, now, spread),
        ]
```

`Interval` and `marzullo` stay imported and in `__all__` — `ntp_consensus` has been their public import path since v0.1.0.

- [ ] **Step 4: Run to verify**

Run: `PYTHONPATH=src python3 -m pytest tests/test_ntp_consensus.py tests/test_ntp_config.py -q`
Expected: PASS.

Then: `PYTHONPATH=src python3 -m pytest -q`
Expected: green. The count changes from 398 — record the new number.

Then lint: `python3 -m ruff check src tests`
Expected: `All checks passed!`

- [ ] **Step 5: Prove sensitivity**

Change `agreement = agree(sources, self._min, self._max_half_width_s)` and the
following block back to the old rule:

```python
        agreed = marzullo([s.interval for s in sources], self._min)
        if agreed is None:
            raise NtpConsensusError("...")
        consensus = agreed.midpoint
```

Run: `PYTHONPATH=src python3 -m pytest tests/test_ntp_consensus.py -q`
Expected: FAIL — the fast-replying and both bridging tests go RED. Restore.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/collectors/ntp_consensus.py tests/test_ntp_consensus.py tests/test_ntp_config.py
git commit -m "fix(ntp-consensus): close the false-consensus attack

Bounds each interval's half-width at 1.0s and replaces the region midpoint
with agree(): median of the survivors' own offsets, corroborated by a
quorum of them.

A fast-replying server claiming an offset inside the honest servers' wider
intervals no longer wins by claimed precision, and a staller can no longer
bridge two honest servers that genuinely disagree -- at any gap width.

TestUnboundedDelayResidual asserted both attacks worked. It was written to
turn RED when they were fixed; it did, and is replaced by
TestFalseConsensusClosed.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 3: Wire MultiRoughtimeCollector

**Files:**
- Modify: `src/atri_sangam/collectors/roughtime_consensus.py`
- Test: `tests/test_roughtime_consensus.py`

**Interfaces:**
- Consumes: `Source`, `agree` from `.consensus` (Task 1).
- Produces: `MultiRoughtimeCollector(..., max_half_width_s: float = DEFAULT_MAX_HALF_WIDTH_S)`; module constant `DEFAULT_MAX_HALF_WIDTH_S = 2.0`. `max_radius_s` and `DEFAULT_MAX_RADIUS_S` are unchanged.

**The fake client already in the file** is `FakeClient(offset_s=..., radius_s=0.1, rtt_s=...)` at `tests/test_roughtime_consensus.py:24`. Reuse it; do not write a new one. Do not add a module-level `importorskip` — these tests must keep running in CI, which has no `cryptography`.

**Three existing tests will go RED and must be updated in this task**, exactly as Task 2 inverted the NTP residual tests:

| test | line | why it breaks |
|---|---|---|
| `test_permitted_radius_can_still_bridge_documents_residual` | 200 | asserts the bridge succeeds; it no longer does |
| `test_sub_threshold_bridge_produces_a_silent_false_consensus` | 241 | asserts a silent false consensus; now an error |
| `test_radius_at_the_boundary_is_accepted` | 185 | uses `radius_s=10.0`, whose derived half-width exceeds the new 2.0 s bound |

**Design consequence to confirm before starting** — see the note at the end of
this plan. With `max_half_width_s = 2.0` and `max_radius_s = 10.0`, any radius
over ~2.0 s is already rejected by the width bound, so `max_radius_s` cannot
fire at default settings. It only bites if an operator raises
`max_half_width_s` above it. `test_radius_at_the_boundary_is_accepted` exists
precisely to pin the `max_radius_s` boundary, which is why it breaks.

- [ ] **Step 1: Write the failing tests and update the three above**

Delete `test_permitted_radius_can_still_bridge_documents_residual` and
`test_sub_threshold_bridge_produces_a_silent_false_consensus` entirely — both
assert behavior this task removes — and replace them with the class below.

Change `test_radius_at_the_boundary_is_accepted` to pin the `max_radius_s`
boundary in a configuration where it can actually fire, by raising the width
bound out of the way:

```python
    def test_radius_at_the_boundary_is_accepted(self):
        # max_radius_s bounds the SIGNED claim; max_half_width_s bounds the
        # DERIVED interval. At default settings the width bound is tighter
        # and subsumes it, so raise the width bound to isolate the check
        # this test is about.
        clients = [
            FakeClient(offset_s=0.0, radius_s=10.0),
            FakeClient(offset_s=0.0, radius_s=10.0),
        ]
        c = MultiRoughtimeCollector(
            clients, max_half_width_s=20.0, time_func=lambda: 1000.0
        )
        consensus, _, fails = c.collect()
        assert consensus.value == pytest.approx(0.0, abs=1e-6)
        assert fails.value == 0.0
```

Then append:

```python
class TestFalseConsensusClosed:
    def test_a_narrow_radius_server_does_not_move_the_consensus(self):
        # The same skew attack as NTP, reached via a signed RADI of ~0
        # instead of a fast reply. max_radius_s bounds only the upper
        # side, so it never helped here; the median does.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.2, rtt_s=0.002),
            FakeClient(offset_s=0.0, radius_s=0.2, rtt_s=0.002),
            FakeClient(offset_s=0.19, radius_s=0.0, rtt_s=0.002),
        ]
        c = MultiRoughtimeCollector(clients, time_func=lambda: 1000.0)
        consensus, spread, fails = c.collect()
        assert consensus.value == pytest.approx(0.0, abs=1e-3)
        assert fails.value == 0.0

    def test_a_wide_server_cannot_bridge_two_disagreeing_servers(self):
        # Replaces test_permitted_radius_can_still_bridge_documents_residual.
        # The bridging server's radius is under BOTH bounds, so only
        # corroboration can reject it -- and does.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=0.3, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=0.15, radius_s=0.5, rtt_s=0.002),
        ]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(clients).collect()

    def test_a_narrow_bridge_is_rejected_too(self):
        # Replaces test_sub_threshold_bridge_produces_a_silent_false_consensus.
        # That test existed because the old rule failed SILENTLY below the
        # spread alarm threshold. There is now no false consensus to be
        # silent about.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.005, rtt_s=0.002),
            FakeClient(offset_s=0.06, radius_s=0.005, rtt_s=0.002),
            FakeClient(offset_s=0.03, radius_s=0.5, rtt_s=0.002),
        ]
        with pytest.raises(RoughtimeConsensusError):
            MultiRoughtimeCollector(clients).collect()

    def test_a_server_beyond_the_width_bound_is_dropped_not_counted(self):
        # Radius 3.0 is under max_radius_s (10.0) but its derived
        # half-width exceeds max_half_width_s (2.0). Dropped as
        # implausible, and NOT counted -- a wide interval is not a
        # cryptographic failure.
        #
        # The wide server reports a DIFFERENT offset (5.5) on purpose. If
        # all three agreed, the consensus would be 5.0 whether it was kept
        # or dropped, and the test would pass with the width bound removed
        # entirely -- which is exactly the blind spot a reviewer found in
        # the NTP twin of this test. The spread assertion is what makes
        # the exclusion observable: kept, it would be 0.5.
        clients = [
            FakeClient(offset_s=5.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=5.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=5.5, radius_s=3.0, rtt_s=0.002),
        ]
        c = MultiRoughtimeCollector(clients, time_func=lambda: 1000.0)
        consensus, spread, fails = c.collect()
        assert consensus.value == pytest.approx(5.0, abs=1e-3)
        assert spread.value == pytest.approx(0.0, abs=1e-3)
        assert fails.value == 0.0

    def test_a_negative_rtt_server_is_left_out_of_the_spread(self):
        # agree() would discard the inverted interval regardless, so the
        # collector's negative-rtt guard has exactly two observable
        # effects: the WARNING, and the server's absence from the spread
        # channel. A wild offset of 99.0 would blow the spread open if it
        # leaked in. Same gap the NTP review found on its twin guard.
        clients = [
            FakeClient(offset_s=5.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=5.0, radius_s=0.01, rtt_s=0.002),
            FakeClient(offset_s=99.0, radius_s=0.01, rtt_s=-1.0),
        ]
        c = MultiRoughtimeCollector(clients, time_func=lambda: 1000.0)
        consensus, spread, fails = c.collect()
        assert consensus.value == pytest.approx(5.0, abs=1e-3)
        assert spread.value == pytest.approx(0.0, abs=1e-3)
        assert fails.value == 0.0

    @pytest.mark.parametrize("bad", [0.0, -1.0, float("inf"), float("nan")])
    def test_max_half_width_must_be_finite_and_positive(self, bad):
        clients = [FakeClient(), FakeClient()]
        with pytest.raises(ConfigError):
            MultiRoughtimeCollector(clients, max_half_width_s=bad)
```

- [ ] **Step 2: Run to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime_consensus.py -q`
Expected: FAIL — skew test returns `0.19`, bridging test returns samples, and the config test raises `TypeError` on the unknown kwarg.

- [ ] **Step 3: Implement**

In `src/atri_sangam/collectors/roughtime_consensus.py`:

Change the consensus import to:

```python
from .consensus import Interval, Source, agree, marzullo
```

Add below the existing `DEFAULT_MAX_RADIUS_S`:

```python
# Bounds the DERIVED interval, radius_s + rtt/2, where max_radius_s bounds
# only the signed claim. Real servers customarily sign a 1s RADI, so a
# tighter bound would reject honest servers every round. This replaces
# "max_radius_s + timeout_s / 2" as the effective width bound, removing a
# coupling to a socket timeout configured in another module.
DEFAULT_MAX_HALF_WIDTH_S = 2.0
```

Update the module docstring paragraph that states the old bound:

```
Each server's Marzullo interval half-width is ``radius_s + rtt / 2.0``, so it
is bounded above by ``max_radius_s + timeout_s / 2`` -- where ``timeout_s`` is
```

Replace that whole paragraph (through the end of the sentence about the
coupling) with:

```
Each server's Marzullo interval half-width is ``radius_s + rtt / 2.0``, and is
bounded directly by ``max_half_width_s``. ``max_radius_s`` remains a check on
the *signed* claim, which is a different assertion: one is cryptographic, the
other is arithmetic on what arrived. Bounding the derived width here removes
the former dependence on :class:`~atri_sangam.collectors.roughtime.RoughtimeClient`'s
socket timeout, where raising a value in another module silently widened this
one.
```

Add the parameter to `__init__`, keeping `max_radius_s` exactly as it is:

```python
        max_half_width_s: float = DEFAULT_MAX_HALF_WIDTH_S,
```

and its validation, immediately after the `max_radius_s` check:

```python
        if not math.isfinite(max_half_width_s) or max_half_width_s <= 0:
            raise ConfigError(
                f"max_half_width_s must be a finite positive number, "
                f"got {max_half_width_s}"
            )
```

and the assignment beside `self._max_radius_s`:

```python
        self._max_half_width_s = max_half_width_s
```

Add to the `Args:` docstring block:

```
        max_half_width_s: Upper bound on the derived interval half-width,
            ``radius_s + rtt / 2``. Dropped servers are logged at WARNING and
            NOT counted as verification failures — a wide interval is not a
            cryptographic failure.
```

In `collect()`, change `intervals: list[Interval] = []` to:

```python
        sources: list[Source] = []
```

Replace the interval-construction block at the end of the loop:

```python
            centre = result.midpoint_unix_s - (t0 + t1) / 2.0
            half = result.radius_s + rtt / 2.0
            offsets.append(centre)
            intervals.append(Interval(centre - half, centre + half))
```

with:

```python
            centre = result.midpoint_unix_s - (t0 + t1) / 2.0
            half = result.radius_s + rtt / 2.0
            if half > self._max_half_width_s:
                logger.warning(
                    "Roughtime server %s dropped from consensus round: interval "
                    "half-width %.6fs exceeds bound %.1fs (radius %.6fs, rtt "
                    "%.6fs). Not a verification failure.",
                    client.server,
                    half,
                    self._max_half_width_s,
                    result.radius_s,
                    rtt,
                )
                continue
            offsets.append(centre)
            sources.append(Source(centre, half, client.server))
```

Replace the two `len(intervals)` references and the agreement block:

```python
        if len(sources) < self._min:
            raise RoughtimeConsensusError(
                f"only {len(sources)} Roughtime servers verified, need "
                f"{self._min} to agree ({verify_failures} failed verification)",
                samples=(fail_sample,),
            )
        agreement = agree(sources, self._min, self._max_half_width_s)
        if agreement is None:
            raise RoughtimeConsensusError(
                f"{len(sources)} Roughtime servers verified but fewer than "
                f"{self._min} agree on the time",
                samples=(fail_sample,),
            )

        consensus = agreement.offset
```

Leave the exception handler ordering untouched: `RoughtimeTransportError`
must stay caught **before** the `RoughtimeError` base, or a network outage is
again counted as a cryptographic attack.

- [ ] **Step 4: Run to verify**

Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime_consensus.py -q`
Expected: PASS.

Then: `PYTHONPATH=src python3 -m pytest -q` and `python3 -m ruff check src tests`
Expected: green, `All checks passed!`

Then confirm the tests still run without the crypto extra:

```bash
cat > /tmp/block_crypto.py <<'PY'
import sys
class _Block:
    def find_module(self, name, path=None):
        if name == "cryptography" or name.startswith("cryptography."):
            raise ModuleNotFoundError(f"No module named {name!r}")
        return None
sys.meta_path.insert(0, _Block())
PY
PYTHONPATH=src:/tmp python3 -m pytest tests/test_roughtime_consensus.py -q -p block_crypto
```

Expected: the new tests run (not skipped). If the whole module skips, a
module-level `importorskip` has crept in — remove it.

- [ ] **Step 5: Prove sensitivity**

Mutation A — restore the old rule. Replace the `agree(...)` block with
`agreed = marzullo([s.interval for s in sources], self._min)` and
`consensus = agreed.midpoint`.
Run: `PYTHONPATH=src python3 -m pytest tests/test_roughtime_consensus.py -q`
Expected: FAIL — the skew test and both bridging tests go RED. Restore.

Mutation B — remove the width bound. Change `if half > self._max_half_width_s:`
to `if False:`.
Run: same command.
Expected: FAIL — `test_a_server_beyond_the_width_bound_is_dropped_not_counted`
goes RED. Restore, then confirm green.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/collectors/roughtime_consensus.py tests/test_roughtime_consensus.py
git commit -m "fix(roughtime-consensus): close the false-consensus attack

The tightest-region skew lived in the shared consensus.py, so it was never
Roughtime-specific: a server signing a near-zero RADI won on claimed
precision exactly as a fast-replying NTP server did, and max_radius_s
bounds only the upper side.

Adopts agree() and bounds the derived half-width at 2.0s, which also
retires the max_radius_s + timeout_s/2 coupling to a socket timeout
configured in another module. max_radius_s stays as what it always was: a
check on the signed claim.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 4: Specs and documentation

**Files:**
- Modify: `openspec/specs/ntp-consensus/spec.md`
- Modify: `openspec/specs/roughtime-time/spec.md`
- Modify: `README.md`
- Modify: `CHANGELOG.md`

**Interfaces:**
- Consumes: the behavior established in Tasks 1–3. No code changes.

- [ ] **Step 1: Rewrite the NTP spec requirement**

In `openspec/specs/ntp-consensus/spec.md`, replace the entire
`### Requirement: Unbounded round-trip delay leaves a false-consensus attack open`
section — heading, prose, and all four scenarios — with:

```markdown
### Requirement: Agreement requires corroboration

The system SHALL agree an offset in four steps: drop any server whose interval
half-width `delay_s / 2` is outside `[0, max_half_width_s]` (default 1.0 s,
configurable, `ConfigError` if not finite and positive); intersect the
remainder by Marzullo to select survivors; take the **median of the survivors'
own reported offsets** as the agreed value; and require that value to lie
inside at least the quorum of survivors' intervals, endpoints included. If the
last check fails the round SHALL produce no sample.

A server's half-width is *measured* round-trip time, which anyone able to pace
its replies controls. It therefore decides only whether a server survives,
never how much it counts: answering quickly must not out-vote a server on a
slow link. Corroboration additionally denies a server that overlaps two
honest servers which genuinely disagree, because the value it manufactures
lies inside neither of theirs.

Servers dropped by the width bound SHALL be logged at WARNING and counted on
no channel — a slow link is not an attack.

#### Scenario: A fast-replying server does not move the consensus

- **GIVEN** two honest servers reporting 0 s over a 0.4 s round-trip delay
- **AND** one server reporting 0.19 s over a 0.002 s delay
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset is 0 s

#### Scenario: A bridging server produces no consensus

- **GIVEN** two honest servers 0.3 s apart over 0.02 s delays
- **AND** one server stalling its reply to a 1.0 s delay
- **WHEN** a consensus round runs with quorum 2
- **THEN** `NtpConsensusError` is raised and no sample is produced

#### Scenario: A narrow bridge is rejected too

- **GIVEN** two honest servers 0.06 s apart and one stalling server between them
- **WHEN** a consensus round runs with quorum 2
- **THEN** `NtpConsensusError` is raised

#### Scenario: A server past the width bound is dropped

- **GIVEN** two honest servers on 0.02 s delays and one on a 4.0 s delay
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus is agreed from the two honest servers and the third is
  logged at WARNING

### Requirement: The guarantee holds only for a strict minority

The system SHALL out-vote a **strict minority** of lying servers among the
survivors, and SHALL NOT be represented as tolerating half or more.

A coalition of half the survivors can move the agreed value, but only within
bounds. To drag the median to `L/2` the coalition must claim a half-width of
at least `L/2` — a liar claiming a tighter interval cannot vouch for the value
it manufactured and fails corroboration. The achievable skew is therefore
bounded by `min(honest half-width, max_half_width_s)`: **a coalition cannot
push the consensus outside the interval the honest servers themselves
declared.**

This is the Byzantine bound. It is stated here, with its limit measured rather
than asserted, because this specification has twice overstated the guarantee.

#### Scenario: A strict minority is out-voted

- **GIVEN** three honest servers at 0 s over a 0.4 s delay
- **AND** one lying server at 0.2 s claiming a 0.2 s delay
- **WHEN** a consensus round runs with quorum 3
- **THEN** the consensus offset is 0 s

#### Scenario: Half the servers lying moves the consensus

- **GIVEN** two honest servers at 0 s over a 0.4 s delay
- **AND** two lying servers at 0.2 s over a 0.2 s delay
- **WHEN** a consensus round runs with quorum 3
- **THEN** the consensus offset is 0.1 s, not 0 s

#### Scenario: A coalition too precise to corroborate is rejected

- **GIVEN** two honest servers at 0 s over a 0.4 s delay
- **AND** two lying servers at 0.19 s over a 0.1 s delay, whose own intervals
  do not contain the value their median would produce
- **WHEN** a consensus round runs with quorum 3
- **THEN** no consensus is produced

### Requirement: A server dropped by the width bound leaves no numeric trace

The system SHALL compute `ntp_consensus_spread` over the servers that passed
the negative-delay and width-bound guards, not over every responder. A server
dropped by either guard therefore does **not** appear on the spread channel:
its only trace is a WARNING log line, which the discrepancy engine never sees.

This is a deliberate trade and is recorded so it is not mistaken for an
oversight. A dropped server degenerates to a non-responder and forfeits its
vote, which is correct — but the width bound converts what would have been a
loud metric anomaly into a quiet log line. An operator can see
`ntp_consensus_spread` at zero while a server is seconds out and lying about
its uncertainty. Channel silence from too few responders is still caught by
staleness detection.

#### Scenario: A width-dropped server does not reach the spread channel

- **GIVEN** two honest servers at 5 s on 0.02 s delays
- **AND** one server at 5.5 s on a 4.0 s delay, past the width bound
- **WHEN** a consensus round runs with quorum 2
- **THEN** `ntp_consensus_spread` is 0 s, not 0.5 s
```

Also update the **Purpose** paragraph, replacing the text added in PR #33
about partial resistance, with:

```markdown
Turn several independent NTP servers into a time channel that out-votes a
strict minority of falsetickers: agree a robust `ntp_time_offset` and expose
inter-server disagreement as `ntp_consensus_spread`. A server's claimed
precision decides only whether it is heard, never how much it counts, and the
agreed value must be corroborated by a quorum of servers that vouch for it.
Half or more of the servers lying is outside the guarantee — see the strict
minority requirement below.
```

- [ ] **Step 2: Rewrite the Roughtime spec requirement**

In `openspec/specs/roughtime-time/spec.md`, replace the heading and prose of
`### Requirement: RADI bound mitigates, but does not close, a false-quorum attack`
(line 146) **and delete both of its scenarios**, which assert the attack
succeeds and are now false:

- `#### Scenario: A permitted radius still bridges two disagreeing honest servers past the alarm threshold` (line 161)
- `#### Scenario: A permitted radius bridges two disagreeing honest servers below the alarm threshold` (line 171)

Replace the whole block with:

```markdown
### Requirement: RADI bound and corroboration close the false-quorum attack

The system SHALL reject (drop, log at WARNING) any server whose signed RADI
radius exceeds `max_radius_s` (finite and positive, default 10.0 s), and
separately any server whose derived interval half-width `radius_s + rtt / 2`
exceeds `max_half_width_s` (finite and positive, default 2.0 s). Neither
rejection SHALL be counted on `roughtime_verify_failures` — a wide interval is
not a cryptographic failure.

`max_radius_s` bounds the *signed claim*; `max_half_width_s` bounds the
*derived interval*. The latter replaces `max_radius_s + timeout_s / 2` as the
effective bound, removing a dependence on a socket timeout configured in
another module.

A server signing a near-zero radius can no longer win on claimed precision:
the agreed offset is the median of the survivors' own offsets, so a narrow
interval decides only whether a server is heard. A server wide enough to
bridge two honest servers that genuinely disagree can no longer manufacture a
quorum: the value it produces lies inside neither honest interval, so it fails
corroboration.

As on the NTP channel, the guarantee covers a **strict minority** of lying
servers among the survivors, not half or more, with the same measured bound:
a coalition of half the survivors cannot push the consensus outside the
interval the honest servers themselves declared.

At default settings `max_half_width_s` (2.0 s) is tighter than `max_radius_s`
(10.0 s), and since the derived half-width is never less than the signed
radius, the width bound rejects everything the radius bound would. The radius
bound therefore only takes effect when an operator raises `max_half_width_s`
above it. It is retained rather than removed because the two check
cryptographically distinct assertions — one what the server *signed for*, the
other what the exchange *produced*.

#### Scenario: A near-zero radius does not move the consensus

- **GIVEN** two honest servers at 0 s signing a 0.2 s radius
- **AND** one server at 0.19 s signing a 0 s radius
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset is 0 s and `roughtime_verify_failures` is 0

#### Scenario: A wide server cannot bridge two disagreeing servers

- **GIVEN** two honest servers 0.3 s apart signing 0.01 s radii
- **AND** one server between them signing a 0.5 s radius
- **WHEN** a consensus round runs with quorum 2
- **THEN** `RoughtimeConsensusError` is raised and no offset is produced

#### Scenario: A server past the width bound is dropped, not counted

- **GIVEN** a server whose radius is under `max_radius_s` but whose derived
  half-width exceeds `max_half_width_s`
- **WHEN** a consensus round runs
- **THEN** it is dropped with a WARNING and `roughtime_verify_failures` is 0

#### Scenario: The radius bound still rejects when the width bound is relaxed

- **GIVEN** `max_half_width_s` raised to 20 s, so it cannot reject anything
- **AND** a server signing a radius above `max_radius_s`
- **WHEN** a consensus round runs
- **THEN** it is dropped with a WARNING and `roughtime_verify_failures` is 0

### Requirement: A dropped Roughtime server leaves no numeric trace

The system SHALL compute `roughtime_consensus_spread` over the servers that
passed the negative-RTT, radius and width guards, not over every server that
verified. A server dropped by any of those guards therefore does **not**
appear on the spread channel, and is not counted on
`roughtime_verify_failures` either — that channel means cryptographic failure
and nothing else. Its only trace is a WARNING log line.

This is the same deliberate trade as on the NTP channel, and it is more
reachable here: tightening the effective bound from `max_radius_s +
timeout_s / 2` (about 11 s) to `max_half_width_s` (2.0 s) means real servers
will land in this path. An operator can see `roughtime_verify_failures` at
zero and a tight spread while one server is half a second out and lying about
its uncertainty.

#### Scenario: A width-dropped server does not reach the spread channel

- **GIVEN** two honest servers at 5 s signing 0.01 s radii
- **AND** one server at 5.5 s signing a 3 s radius, past the width bound
- **WHEN** a consensus round runs with quorum 2
- **THEN** `roughtime_consensus_spread` is 0 s, not 0.5 s, and
  `roughtime_verify_failures` is 0
```

Also update the **Purpose** paragraph, which currently says a server signing a
large-but-permitted uncertainty "can still skew the result". Replace that
sentence with:

```markdown
A server's signed uncertainty decides only whether it is heard, never how much
it counts, and the agreed value must be corroborated by a quorum of servers
whose own intervals contain it.
```

- [ ] **Step 3: Update the README**

`README.md` has six hits. Each must gain the **strict minority** qualifier:

| line | current text |
|---|---|
| 170 | `# Byzantine consensus: a minority of lying servers is out-voted and flagged.` |
| 182 | `Two or more Roughtime servers turn the channel into Byzantine consensus` |
| 223 | `(repeatable — two or more of each enables Byzantine consensus, same as NTP).` |
| 278 | `into a `MultiNtpCollector`: it agrees a Byzantine-tolerant consensus` |
| 280 | `integrity channel so a minority of lying servers is both out-voted and` |
| 321 | `**multi-server Byzantine consensus implemented** (...)` |

Change every bare "a minority" to "a strict minority". For lines 278–280,
replace "Byzantine-tolerant consensus" with "a consensus that out-votes a
strict minority of lying servers". Lines 182, 223 and 321 may keep the phrase
"Byzantine consensus" as a name for the mechanism — it is the standard term —
provided the guarantee is not restated there without the qualifier.

Verify no unqualified claim survives:

```bash
grep -n "Byzantine\|cannot skew\|minority" README.md
```

Every "minority" must read "strict minority"; no line may say "cannot skew".

- [ ] **Step 4: Add the CHANGELOG entry**

In `CHANGELOG.md`, under `## [Unreleased]` → `### Fixed`, add above the
existing entries:

```markdown
- **Closed a false-consensus attack on both consensus channels.** Each channel
  agreed its offset from the midpoint of the Marzullo intersection region.
  That region is dominated by its narrowest contributor, and interval width is
  a self-reported precision claim — measured round-trip time for NTP, a signed
  `RADI` for Roughtime — so a server that answered quickly, or signed a
  near-zero radius, while claiming an offset inside the honest servers' wider
  intervals won outright and moved the consensus. Separately, a server that
  stalled its reply widened its own interval until it bridged two honest
  servers that genuinely disagreed, turning a correct `NtpConsensusError` into
  a confident answer. Both are now closed: the agreed offset is the **median
  of the surviving servers' own reported offsets**, so claimed precision
  decides only whether a server is heard and never how much it counts; and
  that offset must be **corroborated** by at least a quorum of survivors whose
  own intervals contain it, which a bridging server cannot satisfy. Interval
  half-widths are additionally bounded — 1.0 s for NTP (`max_half_width_s`),
  2.0 s for Roughtime — with servers past the bound logged at WARNING and
  counted on no channel. For Roughtime this replaces `max_radius_s +
  timeout_s / 2` as the effective width bound, removing a dependence on a
  socket timeout configured in another module; `max_radius_s` remains a check
  on the signed claim. **`ntp_time_offset` and `roughtime_time_offset` values
  shift slightly for existing multi-server deployments** — median rather than
  region midpoint — and corroboration turns some borderline rounds into a
  consensus error rather than a sample, which staleness detection then covers.
  The guarantee covers a strict minority of lying servers, not half or more;
  that boundary is now stated in both specs and pinned by tests.
```

Then remove the now-superseded PR #33 entry immediately below it — the one
beginning "**Corrected an overstated security guarantee in the NTP consensus
spec.**" — since that overstatement is no longer merely documented but fixed.
Keep the entry only if this ships as a separate release from PR #33.

- [ ] **Step 5: Verify and commit**

Run: `PYTHONPATH=src python3 -m pytest -q` and `python3 -m ruff check src tests`
Expected: green.

```bash
git add openspec/ README.md CHANGELOG.md
git commit -m "docs: state the closed consensus guarantee in both specs

Both specs described the attack as open. It is closed, and the specs now
describe the four-step rule -- width bound, intersection, median, and
corroboration -- along with the boundary the guarantee actually has: a
strict minority of lying survivors, not half or more.

That boundary is stated explicitly because this specification has twice
overstated the guarantee, and both times a reviewer rather than a test
caught it.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

## Final verification

- [ ] `PYTHONPATH=src python3 -m pytest -q` — green, count recorded.
- [ ] `python3 -m ruff check src tests` — `All checks passed!`
- [ ] `grep -rn "cannot skew\|Byzantine-tolerant" src/ openspec/ README.md` — no unqualified hit remains.
- [ ] Roughtime tests run without `cryptography`, using the `block_crypto` meta-path finder from Task 3 Step 4.
- [ ] Push, then verify **each** CI check's `conclusion == SUCCESS`:

```bash
gh api repos/wegofwd2020-hub/atri-sangam/commits/$(git rev-parse HEAD)/check-runs \
  --jq '.check_runs[] | "\(.name): \(.status) / \(.conclusion)"'
```

Never a `--watch` exit code. Checks: `test (3.10)`, `test (3.12)`, `dashboard-extra`, `lint`.

- [ ] `mambakkam-net/src/data/work/atri-sangam.md:84` tells the public "a Byzantine minority of servers is both out-voted and flagged." After this ships that is true for a strict minority. Flag it to the user — it is a separate repo and out of scope here.

---

## Open item for the user — `max_radius_s` is subsumed at default settings

Surfaced by the self-review of this plan, not during brainstorming, so it has
not been decided.

`max_radius_s` defaults to 10.0 s and bounds the **signed** RADI claim.
`max_half_width_s` defaults to 2.0 s and bounds `radius_s + rtt / 2`. Since
the second is tighter, **any radius over roughly 2.0 s is already rejected by
the width bound, so `max_radius_s` cannot fire at default settings.** It only
becomes reachable if an operator raises `max_half_width_s` above it.

That is not wrong — the two checks genuinely test different assertions, one
cryptographic and one arithmetic — but keeping a documented, configurable
bound that never fires is a trap for the next reader, and it is why
`test_radius_at_the_boundary_is_accepted` needs rewriting rather than merely
passing.

Three options, none blocking the code tasks:

1. **Keep both, document the subsumption** (what this plan assumes). One line
   in the Roughtime spec noting `max_radius_s` is only reachable when
   `max_half_width_s` exceeds it.
2. **Lower `DEFAULT_MAX_RADIUS_S` below 2.0 s** so it fires first on the
   signed claim, with the width bound catching rtt inflation on top. Changes
   an existing default that shipped in v0.1.7.
3. **Remove `max_radius_s`** as YAGNI now that the derived width is bounded.
   Smallest surface, but discards a check that is cryptographically distinct
   and was added deliberately in v0.1.7.

Recommend option 1 for this change, and raising 2 or 3 separately if the dead
default proves confusing.
