# Survivor Eviction Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove the attacker's influence over which sources are counted in the consensus, closing the survivor-eviction residual documented in PR #34.

**Architecture:** `agree()` drops its Marzullo intersection and survivor-selection steps entirely. The median runs over every source that passed the width gate, so no selection step remains to manipulate; corroboration is unchanged and still rejects a bridging server. `marzullo()` stays exported and tested but no longer decides the consensus.

**Tech Stack:** Python 3.10+, standard library only (`statistics.median`, `math.isfinite`), pytest.

## Global Constraints

- **Core stays stdlib-only.** `pyproject.toml` has `dependencies = []`. Add no runtime dependency.
- **CI does not install the `[roughtime]` extra.** Never a module-level `pytest.importorskip` — one silently deleted an entire test module in v0.1.7. `tests/test_roughtime_consensus.py` runs without `cryptography` because its `FakeClient` returns pre-built `RoughtimeResult` objects.
- **ruff:** `line-length = 100`, `select = ["E", "F", "D101", "D102", "D103", "D104"]`. Public classes/functions in `src/` need docstrings; `tests/**` is exempt from `D` but **not** from `F` — an unused import in a test file fails lint.
- `marzullo()` and `Interval` must stay exported from `consensus.py` and re-exported from `ntp_consensus.py`. Both have been public import paths since v0.1.0. All existing `marzullo()` tests must pass unchanged.
- **Roughtime handler ordering is load-bearing:** `RoughtimeTransportError` must stay caught **before** the `RoughtimeError` base, or a network outage is counted as a cryptographic attack.
- **Baseline: 433 passed, 8 skipped.** Run offline with `PYTHONPATH=src python3 -m pytest`.
- If results look impossible, clear stale bytecode: `find src tests -name __pycache__ -type d -exec rm -rf {} +`. This produced a convincing false failure earlier in this project.

---

### Task 1: `agree()` drops survivor selection

**Files:**
- Modify: `src/atri_sangam/collectors/consensus.py`
- Test: `tests/test_consensus_core.py`

**Interfaces:**
- Consumes: `Interval`, `Source`, `marzullo` (unchanged) in the same module.
- Produces:
  - `Agreement(offset: float, backers: tuple[str, ...], counted: tuple[str, ...])` — `region` and `survivors` are **removed**.
  - `agree(sources, quorum, max_half_s) -> Agreement | None` — same signature, new body.
  - Task 2 relies on `agreement.offset` and `agreement.backers`.

**Every value below was computed against the new rule. Do not adjust an assertion to make a test pass — if a number does not reproduce, stop and report the actual value.**

- [ ] **Step 1: Update the affected existing tests**

Seven tests reference `result.survivors`. Five are field renames; two change behaviour. In `tests/test_consensus_core.py`:

`test_claimed_precision_does_not_buy_extra_weight` — the liar is counted but does not vouch:
```python
        assert "liar" in result.counted
        assert "liar" not in result.backers
        assert result.offset == pytest.approx(0.0, abs=1e-9)
```

`test_a_source_wider_than_the_bound_is_dropped`:
```python
        assert "too-wide" not in result.counted
```

`test_honest_round_passes_every_gate`:
```python
        assert set(result.backers) == {"a", "b", "c"}
```

`test_negative_and_nan_half_widths_are_dropped`:
```python
        assert set(result.counted) == {"a", "b"}
```

`test_a_nan_offset_is_dropped`:
```python
        assert set(result.counted) == {"a", "b"}
```

`test_far_falseticker_is_excluded_from_survivors` — **behaviour change.** Rename it and update the value. The falseticker is now counted in the median, but its influence is capped inside the honest span:
```python
    def test_a_far_falseticker_cannot_pull_the_offset_outside_the_honest_span(self):
        # The liar at 60 is counted, so the median moves from 5.01 to 5.02 --
        # but 5.02 is a value an honest server actually reported. A strict
        # minority can move the offset only WITHIN the honest range, however
        # extreme the lie. It does not vouch for the result.
        sources = [
            self._src(5.0, 0.05, "a"),
            self._src(5.02, 0.05, "b"),
            self._src(60.0, 0.05, "liar"),
        ]
        result = agree(sources, quorum=2, max_half_s=1.0)
        assert result.offset == pytest.approx(5.02, abs=1e-9)
        assert "liar" not in result.backers
        assert "liar" in result.counted
```

`test_an_excluded_source_cannot_corroborate` — **delete it.** Its premise ("corroboration counts survivors, not everyone who responded") describes a distinction this design removes: there are no survivors. Under the new rule its fixture returns `+0.045` with backers `a, c, d`, which is correct — three of the four intervals do contain the median, so the round legitimately succeeds where the old rule rejected it. Replace it with a test of the corroboration semantics that *do* exist:

```python
    def test_corroboration_counts_only_sources_that_contain_the_offset(self):
        # Corroboration is what still rejects a bridging server: it is
        # counted in the median, but its own interval must contain the
        # result for it to vouch. Here two sources are far apart and the
        # third bridges them; the median lands inside only the bridger.
        sources = [
            self._src(0.0, 0.01, "honest-a"),
            self._src(0.3, 0.01, "honest-b"),
            self._src(0.15, 0.5, "staller"),
        ]
        assert agree(sources, quorum=2, max_half_s=1.0) is None
```

- [ ] **Step 2: Invert the residual test and add the new guarantees**

In `TestAgreeDocumentedResiduals`, `test_a_liar_can_evict_a_precise_honest_server` asserts the attack succeeds at `+0.475`. This fix closes it, so **replace that test entirely** with the two below. Keep `test_identical_honest_precision_admits_no_skew` exactly as it is — it must still pass.

```python
    def test_a_liar_can_no_longer_evict_a_precise_honest_server(self):
        # WAS a documented residual: the liar made its overlap with the wide
        # honest server tighter than the precise honest server's, evicting
        # that server from the survivor set, and the consensus was +0.475.
        # There is no survivor set now -- the median runs over everyone past
        # the width gate -- so both honest servers are counted and the liar
        # gets exactly one vote.
        result = agree(
            [
                Source(0.0, 0.05, "honest-precise"),
                Source(0.0, 0.50, "honest-wide"),
                Source(0.95, 0.50, "liar"),
            ],
            quorum=2,
            max_half_s=1.0,
        )
        assert result is not None
        assert result.offset == pytest.approx(0.0, abs=1e-9)
        assert "honest-precise" in result.counted
        assert set(result.backers) == {"honest-precise", "honest-wide"}

    def test_two_liars_cannot_build_a_higher_count_region(self):
        # The second, worse form: the liars' left edge at 0.012 sits inside
        # H2's interval and outside H0's, building a region of overlap 4
        # against the honest region's 3 -- no tie to break, so widening the
        # survivor set could never have fixed it. Consensus was +0.506.
        result = agree(
            [
                Source(0.0, 0.01, "H0"),
                Source(0.0, 1.00, "H1"),
                Source(0.0, 0.02, "H2"),
                Source(1.0125, 1.00, "L0"),
                Source(1.0125, 1.00, "L1"),
            ],
            quorum=3,
            max_half_s=1.0,
        )
        assert result is not None
        assert result.offset == pytest.approx(0.0, abs=1e-9)

    def test_a_minority_cannot_move_the_offset_outside_the_honest_range(self):
        # The guarantee, swept: with liars a strict minority, the agreed
        # offset always lies within the range the honest servers themselves
        # reported. Deterministic seed so a failure is reproducible.
        import random

        rng = random.Random(11)
        checked = 0
        for _ in range(4000):
            n = rng.choice([3, 4, 5, 6, 7])
            quorum = n // 2 + 1
            liars = rng.randint(1, (n - 1) // 2)
            honest = [rng.uniform(-0.4, 0.4) for _ in range(n - liars)]
            sources = [
                Source(o, rng.choice([0.01, 0.05, 0.3, 0.9]), f"H{i}")
                for i, o in enumerate(honest)
            ]
            sources += [
                Source(rng.uniform(-1.5, 1.5), rng.choice([0.01, 0.05, 0.3, 0.9]), f"L{j}")
                for j in range(liars)
            ]
            result = agree(sources, quorum, 1.0)
            if result is None:
                continue
            checked += 1
            assert min(honest) - 1e-12 <= result.offset <= max(honest) + 1e-12
        assert checked > 500  # the sweep must actually exercise the rule
```

- [ ] **Step 3: Run to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_consensus_core.py -q`
Expected: FAIL. `AttributeError: 'Agreement' object has no attribute 'counted'` on the renamed assertions, and the two new residual tests fail on the old values (`0.475` and `0.506` instead of `0.0`).

- [ ] **Step 4: Implement**

In `src/atri_sangam/collectors/consensus.py`, replace the `Agreement` dataclass and the whole body of `agree()`:

```python
@dataclass(frozen=True, slots=True)
class Agreement:
    """A successful consensus round.

    Attributes:
        offset: The agreed offset — the median of every counted source's
            reported offset.
        backers: Labels of the sources whose own interval contains ``offset``.
            These are the servers that vouch for the answer; a bridging server
            cannot be among them, which is what makes corroboration work.
        counted: Labels of the sources that passed the width gate and entered
            the median. There is deliberately no narrower "survivor" set —
            selecting one by interval overlap let a lying server choose which
            honest servers were heard.
    """

    offset: float
    backers: tuple[str, ...]
    counted: tuple[str, ...]


def agree(
    sources: Sequence[Source], quorum: int, max_half_s: float
) -> Agreement | None:
    """Agree an offset from disagreeing sources, or ``None`` if they cannot.

    Three steps, two of which can reject:

    1. **Width bound** *(gate)* — drop any source whose offset is ``nan`` or
       whose half-width is not in ``[0, max_half_s]``. Limits how far one
       server can reach.
    2. **Median** *(combine, never rejects)* — the offset is the median of
       every kept source's own reported offset. The median is robust to a
       strict minority, so a lying server contributes exactly one value and
       cannot move the result outside the range the honest servers reported.
    3. **Corroboration** *(gate)* — the median must lie inside at least
       ``quorum`` kept sources' own intervals, endpoints included. A server
       that bridges two honest servers is counted, but the value it
       manufactures lands inside neither of theirs, so it cannot supply the
       backing the round needs.

    There is deliberately **no survivor-selection step**. Selecting a subset by
    interval overlap — which is what :func:`marzullo` computes — let a lying
    server shape which honest servers were heard: a tight claim near a wide
    honest server's edge evicted a precise honest server, and two liars could
    build a region of strictly greater overlap that did the same. Counting
    everyone past the width gate removes that lever entirely.

    Args:
        sources: One entry per responding server.
        quorum: How many must back the value for the round to stand.
        max_half_s: Upper bound on a source's interval half-width.

    Returns:
        The :class:`Agreement`, or ``None`` when a gate is not satisfied. Never
        raises — "no consensus" is a return value, and callers map it onto
        their own exception type.
    """
    kept = [s for s in sources if s.offset == s.offset and 0.0 <= s.half <= max_half_s]
    if len(kept) < quorum:
        return None

    offset = median([s.offset for s in kept])

    backers = [s for s in kept if s.interval.lo <= offset <= s.interval.hi]
    if len(backers) < quorum:
        return None

    return Agreement(
        offset=offset,
        backers=tuple(s.label for s in backers),
        counted=tuple(s.label for s in kept),
    )
```

Then add a note to `marzullo()`'s existing docstring, immediately after its summary line, without changing its behaviour:

```python
    .. note::
       This no longer decides the consensus offset — :func:`agree` does, and
       does not call this function. Interval intersection selects by overlap
       count, and overlap count is shapeable by any source that chooses its
       own width, which let a lying server evict a precise honest server from
       the counted set. Retained because it has been a public import path
       since v0.1.0, and because the intersection itself is still correct.
```

- [ ] **Step 5: Run to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest tests/test_consensus_core.py -q`
Expected: PASS.

Then the full suite: `PYTHONPATH=src python3 -m pytest`
Expected: green. Report the real count — it was `433 passed, 8 skipped`, and this task removes one test and adds three.

Then: `python3 -m ruff check src tests`
Expected: `All checks passed!`

- [ ] **Step 6: Mutation-test the property, not the tests**

Apply each, run `PYTHONPATH=src python3 -m pytest tests/test_consensus_core.py -q`, confirm a test goes RED, restore:

1. Delete the corroboration gate — change `if len(backers) < quorum:` to `if False:`.
2. Reintroduce a selection step — replace `offset = median([s.offset for s in kept])` with:
```python
    _region = marzullo([s.interval for s in kept], quorum)
    if _region is None:
        return None
    _sel = [s for s in kept if s.interval.lo <= _region.hi and s.interval.hi >= _region.lo]
    offset = median([s.offset for s in _sel])
```
   This is the old rule exactly. It must turn `test_a_liar_can_no_longer_evict_a_precise_honest_server` RED at `0.475` and `test_two_liars_cannot_build_a_higher_count_region` RED at `0.506` — the two values this fix exists to eliminate. If either stays green the residual tests are not pinning the fix.
3. Remove the width gate — change `0.0 <= s.half <= max_half_s` to `True`.
4. Weaken the quorum — change `if len(kept) < quorum:` to `if len(kept) < 2:`.

Report which test caught which. **If any mutation survives, say so plainly — that is a finding, not a failure.** Across the previous branch eleven mutations survived a green suite and every one was a real gap.

- [ ] **Step 7: Commit**

```bash
git add src/atri_sangam/collectors/consensus.py tests/test_consensus_core.py
git commit -m "fix(consensus): drop survivor selection from agree()

Selecting survivors by interval overlap let a lying server choose which
honest servers were heard. A tight claim near a wide honest server's edge
evicted a precise honest server (consensus +0.475), and two liars could
build a region of strictly greater overlap that did the same (+0.506) --
no tie to break, so widening the survivor set could not have fixed it.

The median now runs over every source past the width gate, so no selection
step remains to shape. Corroboration is unchanged and still rejects a
bridging server. marzullo() is retained and exported but no longer decides
the offset.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 2: Wire both collectors

**Files:**
- Modify: `src/atri_sangam/collectors/ntp_consensus.py`
- Modify: `src/atri_sangam/collectors/roughtime_consensus.py`
- Test: `tests/test_ntp_consensus.py`, `tests/test_roughtime_consensus.py`

**Interfaces:**
- Consumes: `Agreement(offset, backers, counted)` and `agree(sources, quorum, max_half_s)` from Task 1.
- Produces: no new public API. Both collectors log `agreement.backers` at DEBUG on a successful round.

Both collectors currently read only `agreement.offset`, so removing `region` and `survivors` breaks nothing. This task makes `backers` visible, which retires the write-only `Source.label` finding from the PR #34 review — the label had no reader for sources that were kept.

- [ ] **Step 1: Write the failing tests**

Add to `TestFalseConsensusClosed` in `tests/test_ntp_consensus.py`:

```python
    def test_a_successful_round_logs_which_servers_backed_it(self, caplog):
        # "Which servers stood behind this value" is the question an operator
        # asks when an offset looks wrong, and nothing answered it before.
        clients = [
            FakeClient(5.0, delay=0.02, server="good-a"),
            FakeClient(5.0, delay=0.02, server="good-b"),
        ]
        with caplog.at_level(logging.DEBUG):
            MultiNtpCollector(clients, time_func=lambda: 1000.0).collect()
        assert any(
            "good-a" in r.getMessage() and "good-b" in r.getMessage()
            for r in caplog.records
            if r.levelno == logging.DEBUG
        )
```

Add the same to `TestFalseConsensusClosed` in `tests/test_roughtime_consensus.py`, using that file's fixture:

```python
    def test_a_successful_round_logs_which_servers_backed_it(self, caplog):
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.01, server="rt-a"),
            FakeClient(offset_s=0.0, radius_s=0.01, server="rt-b"),
        ]
        with caplog.at_level(logging.DEBUG):
            MultiRoughtimeCollector(clients, time_func=lambda: 1000.0).collect()
        assert any(
            "rt-a" in r.getMessage() and "rt-b" in r.getMessage()
            for r in caplog.records
            if r.levelno == logging.DEBUG
        )
```

Check whether `import logging` is already present in each file before adding it — a duplicate or unused import fails ruff's `F` rules.

- [ ] **Step 2: Run to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_ntp_consensus.py tests/test_roughtime_consensus.py -q`
Expected: FAIL — both new tests fail their `assert any(...)`, because nothing is logged at DEBUG.

- [ ] **Step 3: Implement**

In `src/atri_sangam/collectors/ntp_consensus.py`, immediately after the `if agreement is None:` block and before `consensus = agreement.offset`, add:

```python
        logger.debug(
            "NTP consensus %.6fs backed by %s of %s",
            agreement.offset,
            ", ".join(agreement.backers),
            ", ".join(agreement.counted),
        )
```

In `src/atri_sangam/collectors/roughtime_consensus.py`, in the same position relative to its own `if agreement is None:` block:

```python
        logger.debug(
            "Roughtime consensus %.6fs backed by %s of %s",
            agreement.offset,
            ", ".join(agreement.backers),
            ", ".join(agreement.counted),
        )
```

Both collectors' no-agreement messages currently read "fewer than N agree on the time". That wording is still accurate — corroboration is what failed — so leave both messages unchanged.

- [ ] **Step 4: Run to verify**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: green, two more tests than after Task 1.

Then: `python3 -m ruff check src tests`
Expected: `All checks passed!`

Then confirm the Roughtime tests still run without `cryptography` — they must RUN, not skip:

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

- [ ] **Step 5: Prove sensitivity**

Delete the `logger.debug(...)` call from `ntp_consensus.py`, run
`PYTHONPATH=src python3 -m pytest tests/test_ntp_consensus.py -q`, confirm the new test goes RED, restore. Repeat for the Roughtime one. Report both results.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/collectors/ntp_consensus.py src/atri_sangam/collectors/roughtime_consensus.py tests/test_ntp_consensus.py tests/test_roughtime_consensus.py
git commit -m "feat(consensus): log which servers backed each round

Agreement.backers answers the question an operator asks when a value looks
wrong, and nothing reported it before -- a prior review found Source.label
was write-only for every source that was kept.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 3: Specs and documentation

**Files:**
- Modify: `openspec/specs/ntp-consensus/spec.md`
- Modify: `openspec/specs/roughtime-time/spec.md`
- Modify: `README.md`
- Modify: `CHANGELOG.md`

**Interfaces:**
- Consumes: the behaviour established in Tasks 1 and 2. No code changes.

**Do not change any file under `src/` or `tests/`.** The suite must stay at whatever Task 2 left it.

- [ ] **Step 1: Replace the NTP guarantee requirement**

In `openspec/specs/ntp-consensus/spec.md`, replace the entire
`### Requirement: Survivorship, not a strict-minority bound, decides the skew`
block — heading, prose and all scenarios — with:

```markdown
### Requirement: A minority cannot move the offset outside the honest range

The system SHALL agree an offset in three steps: drop any server whose offset
is not a number or whose interval half-width `delay_s / 2` falls outside
`[0, max_half_width_s]`; take the **median of every remaining server's own
reported offset**; and require that value to lie inside at least the quorum of
those servers' intervals, endpoints included. If the last check fails the round
SHALL produce no sample.

There is deliberately **no survivor-selection step**. Selecting a subset by
interval overlap allowed a lying server to choose which honest servers were
heard, because a server chooses its own interval and overlap count follows from
it. Counting every server past the width bound removes that lever, and the
median gives each server exactly one vote regardless of the precision it
claims.

The resulting guarantee: a **strict minority** of lying servers among the **counted** servers — those that passed the interval-width bound — can move the agreed offset only **within the range of values the honest counted servers reported**. If the width bound drops an honest server, the remaining honest servers may no longer be a majority of those counted, and the guarantee weakens accordingly.
Within that set it cannot be pushed outside the honest range however extreme
the lie.

#### Scenario: A liar cannot evict a precise server when precision differs

- **GIVEN** one honest server at 0 s on a 0.10 s delay and one at 0 s on a
  1.00 s delay
- **AND** one lying server at 0.95 s on a 1.00 s delay
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset is 0 s

#### Scenario: Two liars cannot build a higher-overlap region

- **GIVEN** three honest servers at 0 s with half-widths 0.01 s, 1.00 s and
  0.02 s
- **AND** two lying servers at 1.0125 s with 1.00 s half-widths
- **WHEN** a consensus round runs with quorum 3
- **THEN** the consensus offset is 0 s

#### Scenario: A falseticker's influence stops at the honest range

- **GIVEN** two honest servers reporting 5.00 s and 5.02 s
- **AND** one server reporting 60 s
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset is 5.02 s — a value an honest server reported —
  and the 60 s server does not back the result
```

- [ ] **Step 2: Rewrite the NTP Marzullo requirement and Purpose**

`### Requirement: Marzullo consensus offset` describes an intersection the code
no longer performs. Replace that entire requirement — heading, body and its
`#### Scenario: A falseticker is excluded` — with:

```markdown
### Requirement: No responder subset is selected by interval overlap

The system SHALL NOT select a subset of responding servers by interval
intersection. Every server that passes the width bound is counted in the
median, and a server's claimed precision therefore has no bearing on whether
it is heard.

`marzullo()` remains exported from `collectors/consensus.py` and re-exported
from `collectors/ntp_consensus.py`, where it has been a public import path
since v0.1.0, but it no longer participates in agreeing an offset. Interval
intersection selects by overlap count, and overlap count follows from widths
the servers choose for themselves.

#### Scenario: A falseticker is excluded from backing the result

- **GIVEN** three servers reporting offsets near 5 s and one reporting 60 s
- **WHEN** a consensus round runs with quorum 3
- **THEN** the consensus offset is ~5 s and the 60 s server is not among the
  servers backing it
```

Then replace the **Purpose** paragraph with:

```markdown
Turn several independent NTP servers into a time channel whose agreed
`ntp_time_offset` a minority of lying servers cannot pull outside the range
the honest *counted* servers reported, and expose inter-server disagreement
as `ntp_consensus_spread`. Every responder that passes the interval-width
bound is counted equally, so claimed precision buys nothing, and the agreed
value must be corroborated by a quorum of servers whose own intervals contain
it.
```

- [ ] **Step 3: Make the same three changes to the Roughtime spec**

`openspec/specs/roughtime-time/spec.md` carries the same claims. Make the
equivalent edits, with Roughtime's half-width being `radius_s + rtt / 2` and
its bound 2.0 s:

1. Replace its strict-minority requirement with the Step 1 requirement,
   substituting `roughtime_time_offset` and the Roughtime half-width, and using
   these scenarios in place of the NTP ones:

```markdown
#### Scenario: A near-zero radius cannot evict a precise server

- **GIVEN** two honest servers at 0 s signing 0.05 s and 0.5 s radii
- **AND** one lying server at 0.95 s signing a 0.5 s radius
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset is 0 s and `roughtime_verify_failures` is 0

#### Scenario: A falseticker's influence stops at the honest range

- **GIVEN** two honest servers reporting 5.00 s and 5.02 s
- **AND** one server reporting 60 s
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset is 5.02 s and the 60 s server does not back it
```

2. Replace its Marzullo requirement with the Step 2 text, changing the
   re-export sentence to name `collectors/roughtime_consensus.py`.
3. Update its **Purpose** paragraph the same way, keeping its existing sentences
   about cryptographic verification intact.

Leave every requirement about signature verification, `max_radius_s`, the
transport-versus-verification split and `roughtime_verify_failures` untouched.

- [ ] **Step 4: Update the README**

Search `README.md` for the strict-minority claim and replace each with the
guarantee from Step 1. Then verify nothing stale survives:

```bash
grep -rn "strict minority\|survivor\|out-voted" README.md openspec/ src/
```

Report every hit and justify any you keep.

- [ ] **Step 5: Add the CHANGELOG entry**

In `CHANGELOG.md`, under `## [Unreleased]` → `### Fixed`, add above the
existing consensus entry:

```markdown
- **Closed the survivor-eviction residual left open by the previous consensus
  fix.** That fix selected the servers to average by Marzullo interval
  intersection. A server chooses its own interval, so it could shape which
  servers were selected: a tight claim placed near a wide honest server's edge
  evicted a *precise* honest server from the set, and two servers could build a
  region of strictly greater overlap that did the same. Three servers at stock
  defaults produced an agreed offset of 0.475 s while both honest servers
  reported 0 s. There is now no selection step at all — the median is taken
  over every server that passes the interval-width bound, so nothing remains
  for a lying server to shape, and corroboration still rejects a server that
  bridges two honest servers which genuinely disagree. The guarantee is now:
  **a strict minority of lying servers among the counted servers can move the
  agreed offset only within the range the honest counted servers reported.** A
  server dropped by the interval-width bound is not counted, so dropping an
  honest server can weaken the guarantee. `marzullo()`
  is retained and still exported, but no longer decides the consensus.
  **This shifts `ntp_time_offset` and `roughtime_time_offset` a second time in
  this unreleased cycle.** On honest rounds the value is unchanged and no round
  that succeeds today is rejected. It changes only when a falseticker is
  present, and then only within the honest servers' own range — for example
  5.010 s becomes 5.020 s where the honest servers reported 5.000 s and
  5.020 s. Successful rounds now log which servers backed the result at DEBUG.
```

- [ ] **Step 6: Verify and commit**

Run: `PYTHONPATH=src python3 -m pytest` and `python3 -m ruff check src tests`
Expected: unchanged from Task 2, and `All checks passed!`. If the test count
moved, you edited code by mistake — stop and report.

```bash
git add openspec/ README.md CHANGELOG.md
git commit -m "docs: state the guarantee that survives selection removal

Both specs described a survivor set that no longer exists, and the
strict-minority guarantee they carried was false. The guarantee is now
bounded by what the honest servers reported, which is both stronger and
checkable.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

## Final verification

- [ ] `PYTHONPATH=src python3 -m pytest` — green, count recorded.
- [ ] `python3 -m ruff check src tests` — `All checks passed!`
- [ ] `grep -rn "survivor\|strict minority" src/ openspec/ README.md` — every hit justified.
- [ ] Roughtime tests run without `cryptography` (32+ tests, 0 skipped in that file).
- [ ] Push, then verify **each** CI check's `conclusion == SUCCESS`:

```bash
gh api repos/wegofwd2020-hub/atri-sangam/commits/$(git rev-parse HEAD)/check-runs \
  --jq '.check_runs[] | "\(.name): \(.status) / \(.conclusion)"'
```

Never a `--watch` exit code. Checks: `test (3.10)`, `test (3.12)`, `dashboard-extra`, `lint`.

- [ ] `mambakkam-net` PR #89 describes the eviction residual as open. Once this
  merges, that page needs a follow-up. Separate repo — flag it, do not edit it
  from here.
