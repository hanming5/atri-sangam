# `--roughtime-max-radius-s` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> ⚠️ **SUPERSEDED (post-merge review, 2026-07-22):** The Goal and Architecture
> lines below both carry the same false premise the rest of this plan's
> Step 5 was corrected for: that `max_half_width_s > max_radius_s` is a
> "useless" or "dead" configuration. It is not — `half = radius_s + rtt / 2`,
> so the width bound also covers the round-trip term the radius bound never
> sees, and raising the width bound alone rescues a merely slow server. Only
> a server whose *signed radius* exceeds `max_radius_s` is beyond the width
> bound's reach. The startup WARNING the Architecture line describes was
> implemented and then removed (see Step 5 below) because its condition was
> inverted: at the shipped defaults `max_radius_s` is the redundant bound,
> not the width bound. Kept below as the record of what was planned.

**Goal:** Make the Roughtime signed-radius bound reachable from the CLI, and make the one useless configuration — a width bound above the radius bound — announce itself instead of failing silently.

**Architecture:** One flag on the pattern PR #37 established: `default=None`, forwarded by the builder only when not `None`, so `DEFAULT_MAX_RADIUS_S` remains the single statement of the default. Plus a startup WARNING in `MultiRoughtimeCollector.__init__`, which is the only place both bounds are visible regardless of caller.

**Tech Stack:** Python 3.10+, standard library only, argparse, pytest.

## Global Constraints

- **Core stays stdlib-only.** `pyproject.toml` has `dependencies = []`. Add no runtime dependency.
- **CI does not install the `[roughtime]` extra.** A test gated on `pytest.importorskip("cryptography")` passes on a dev machine and **silently does not run in CI** — that exact gap let a completely no-op flag pass CI during PR #37. Use the `monkeypatch` of `default_verify` shown in Task 1 instead.
- **Verify anything about that extra with a `find_spec` blocker, and confirm it raises first.** A `find_module` version is a **no-op on Python 3.12** and `cryptography` **is** installed on this machine, so a blocker that does not block makes the whole check vacuous:
```python
import sys
from importlib.abc import MetaPathFinder
class _Block(MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "cryptography" or name.startswith("cryptography."):
            raise ModuleNotFoundError(f"No module named {name!r}")
        return None
sys.meta_path.insert(0, _Block())
```
Write it to `/tmp/block_crypto.py`; run with `PYTHONPATH=src:/tmp python3 -m pytest -p block_crypto`.
- **ruff:** `line-length = 100`, `select = ["E", "F", "D101", "D102", "D103", "D104"]`. Public functions in `src/` need docstrings; `tests/**` is exempt from `D` but **not** from `F` — an unused or duplicate import fails lint.
- **Do not change either default** — `DEFAULT_MAX_RADIUS_S = 10.0`, `DEFAULT_MAX_HALF_WIDTH_S = 2.0` — and **do not repeat either number** as an argparse `default=`.
- **Do not add argparse-level validation.** `MultiRoughtimeCollector` has raised `ConfigError` for a non-finite or non-positive radius since v0.1.7.
- **Do not couple the two bounds.** Raising `max_half_width_s` must never implicitly raise `max_radius_s`.
- **Run with bare `python3 -m pytest`** — this repo sets `addopts = "-q"`, so passing `-q` again gives `-qq` and **suppresses the summary line**. Offline: `PYTHONPATH=src python3 -m pytest`. Baseline **461 passed, 10 skipped** (458 passed, 13 skipped under the blocker).
- When undoing a mutation, restore from a `cp` snapshot — **never `git checkout --`**, which reverts every uncommitted change under that path.
- If results look impossible: `find src tests -name __pycache__ -type d -exec rm -rf {} +`

---

### Task 1: The flag and the dead-combination warning

**Files:**
- Modify: `src/atri_sangam/runner/cli.py`
- Modify: `src/atri_sangam/collectors/roughtime_consensus.py`
- Test: `tests/test_runner.py`, `tests/test_roughtime_cli.py`, `tests/test_roughtime_consensus.py`

**Interfaces:**
- Consumes: `MultiRoughtimeCollector(clients, *, min_agreement=None, max_radius_s=DEFAULT_MAX_RADIUS_S, max_half_width_s=DEFAULT_MAX_HALF_WIDTH_S, time_func=time.time)` — already exists; you add only a warning to its `__init__`.
- Produces: `_build_roughtime_collector(servers, pubkeys, default_port, min_agreement, verify=None, max_half_width_s=None, max_radius_s=None)`. Task 2 documents the flag.

The flag and the warning ship together deliberately: the warning's message tells the operator to raise `max_radius_s`, so a reviewer needs both in view to judge whether that advice is actionable.

**Every value below was measured against the real collector. Do not adjust an assertion to make a test pass — if a number does not reproduce, STOP and report the actual value.**

- [ ] **Step 1: Write the failing tests**

Add to `TestRoughtimeCli` in `tests/test_runner.py`. Read its existing `test_the_max_half_width_flag_reaches_the_collector` first and mirror its structure — including the `monkeypatch` of `default_verify`, which is what makes it run without the `[roughtime]` extra:

```python
    def test_the_max_radius_flag_reaches_the_collector(self, monkeypatch):
        # Without this flag, a server whose SIGNED RADIUS exceeds the
        # default 10s bound cannot be rescued by raising
        # --roughtime-max-half-width-s alone -- that flag covers the
        # round-trip term, not the signed claim. Uses 7.0 -- distinct from
        # the width test's 4.0 -- so forwarding one into the other's slot
        # goes red.
        monkeypatch.setattr(
            "atri_sangam.collectors.roughtime_ed25519.default_verify",
            lambda: (lambda *_: True),
        )
        from atri_sangam.runner.cli import build_args, build_monitor

        mon, store = build_monitor(build_args(
            self.BASE + ["--roughtime-server", "a.example.org",
                         "--roughtime-pubkey", self.KEY,
                         "--roughtime-server", "b.example.org",
                         "--roughtime-pubkey", self.KEY,
                         "--roughtime-max-radius-s", "7.0"]
        ))
        assert mon._roughtime._max_radius_s == 7.0
        store.close()

    def test_omitting_the_max_radius_flag_leaves_the_default(self, monkeypatch):
        # Asserted against the constant, not a literal, so a hardcoded
        # argparse default cannot drift from the collector's.
        from atri_sangam.collectors.roughtime_consensus import DEFAULT_MAX_RADIUS_S

        monkeypatch.setattr(
            "atri_sangam.collectors.roughtime_ed25519.default_verify",
            lambda: (lambda *_: True),
        )
        from atri_sangam.runner.cli import build_args, build_monitor

        mon, store = build_monitor(build_args(
            self.BASE + ["--roughtime-server", "a.example.org",
                         "--roughtime-pubkey", self.KEY,
                         "--roughtime-server", "b.example.org",
                         "--roughtime-pubkey", self.KEY]
        ))
        assert mon._roughtime._max_radius_s == DEFAULT_MAX_RADIUS_S
        store.close()
```

Add to `tests/test_roughtime_cli.py`, extending its `_build` helper first:

```python
def _build(
    servers, keys, *, port=2002, min_agreement=None, verify=_STUB_VERIFY,
    max_half_width_s=None, max_radius_s=None,
):
    return _build_roughtime_collector(
        servers, keys, port, min_agreement, verify=verify,
        max_half_width_s=max_half_width_s, max_radius_s=max_radius_s,
    )
```

then:

```python
class TestMaxRadiusFlag:
    def test_the_flag_reaches_the_collector(self):
        collector = _build(
            ["a.example", "b.example"], [KEY_A, KEY_B], max_radius_s=7.0
        )
        assert isinstance(collector, MultiRoughtimeCollector)
        assert collector._max_radius_s == 7.0

    @pytest.mark.parametrize("bad", [0.0, -1.0, float("inf"), float("nan")])
    def test_an_invalid_radius_fails_at_startup(self, bad):
        with pytest.raises(ConfigError):
            _build(["a.example", "b.example"], [KEY_A, KEY_B], max_radius_s=bad)

    def test_a_single_server_ignores_the_flag(self):
        collector = _build(["only.example"], [KEY_A], max_radius_s=0.5)
        assert isinstance(collector, RoughtimeCollector)
```

Add to `tests/test_roughtime_consensus.py` — the outcome test and the warning. Use that file's existing `FakeClient`:

```python
class TestMaxRadiusBoundFromTheCli:
    def _fakes(self):
        # The third server signs a 12s radius: past the 10.0s default, and
        # past it BEFORE the width check ever runs. Its offset differs from
        # the others on purpose -- with identical offsets the consensus is
        # 0.0 whether it is counted or dropped, and the test observes nothing.
        return [
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="a"),
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="b"),
            FakeClient(offset_s=0.5, radius_s=12.0, rtt_s=0.002, server="wide"),
        ]

    def test_the_radius_bound_gates_before_the_width_bound(self):
        # THE POINT OF THE FLAG. At defaults the wide server is dropped.
        # Raising ONLY the width bound changes nothing: a server must clear
        # BOTH bounds, and this one's signed 12s radius still exceeds the
        # 10s radius bound. Both must be raised.
        at_defaults = MultiRoughtimeCollector(self._fakes(), time_func=lambda: 1000.0)
        _, spread, fails = at_defaults.collect()
        assert spread.value == pytest.approx(0.0, abs=1e-3)
        assert fails.value == 0.0

        width_only = MultiRoughtimeCollector(
            self._fakes(), max_half_width_s=20.0, time_func=lambda: 1000.0
        )
        _, spread, fails = width_only.collect()
        assert spread.value == pytest.approx(0.0, abs=1e-3)  # still dropped

        both = MultiRoughtimeCollector(
            self._fakes(), max_radius_s=15.0, max_half_width_s=20.0,
            time_func=lambda: 1000.0,
        )
        _, spread, fails = both.collect()
        assert spread.value == pytest.approx(0.5, abs=1e-3)  # now counted
        assert fails.value == 0.0  # and never a verification failure

    def test_a_width_bound_above_the_radius_bound_warns(self, caplog):
        # That combination is useless, not invalid: the radius check rejects
        # first, so the wider width bound can never take effect. Warn rather
        # than raise -- the library does not otherwise refuse useless config.
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="a"),
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="b"),
        ]
        with caplog.at_level(logging.WARNING):
            MultiRoughtimeCollector(
                clients, max_radius_s=10.0, max_half_width_s=20.0,
                time_func=lambda: 1000.0,
            )
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any("max_radius_s" in r.getMessage() for r in warnings)
        # ERROR is reserved for cryptographic verification failure here.
        assert not any(r.levelno >= logging.ERROR for r in caplog.records)

    def test_no_warning_when_the_bounds_are_consistent(self, caplog):
        clients = [
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="a"),
            FakeClient(offset_s=0.0, radius_s=0.01, rtt_s=0.002, server="b"),
        ]
        with caplog.at_level(logging.WARNING):
            MultiRoughtimeCollector(
                clients, max_radius_s=15.0, max_half_width_s=2.0,
                time_func=lambda: 1000.0,
            )
        assert caplog.records == []
```

Check what each test file already imports before adding `logging`, `pytest`, `ConfigError`, `RoughtimeCollector` or `MultiRoughtimeCollector` — a duplicate or unused import fails ruff's `F` rules.

- [ ] **Step 2: Run to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py tests/test_roughtime_cli.py tests/test_roughtime_consensus.py`
Expected: FAIL — `TypeError: _build_roughtime_collector() got an unexpected keyword argument 'max_radius_s'`, an `AttributeError` on `args.roughtime_max_radius_s`, and the two warning tests failing their `assert any(...)` / `assert caplog.records == []`.

Note `test_the_radius_bound_gates_before_the_width_bound` should **pass already** — it exercises the collector directly and the bounds already exist. If it fails, STOP and report: the design's central measurement does not hold.

- [ ] **Step 3: Add the flag**

In `src/atri_sangam/runner/cli.py`, immediately after the `--roughtime-max-half-width-s` block:

```python
    p.add_argument(
        "--roughtime-max-radius-s",
        type=float,
        default=None,
        metavar="SECONDS",
        help="upper bound on a server's SIGNED RADI uncertainty (default 10.0). "
        "Checked before the interval-width bound, so a server past it is dropped "
        "however high --roughtime-max-half-width-s is set. Dropped servers are "
        "logged at WARNING and are NOT counted as verification failures — a wide "
        "claim is not a forged signature. Only meaningful with >= 2 servers.",
    )
```

- [ ] **Step 4: Thread the builder and the call site**

Add `max_radius_s: float | None = None` as the last parameter of
`_build_roughtime_collector`, and extend its `kwargs` block — which already has
`min_agreement` and the conditional `max_half_width_s` — with:

```python
    if max_radius_s is not None:
        kwargs["max_radius_s"] = max_radius_s
```

Extend that function's `Raises:` docstring to name `max_radius_s` alongside the
existing causes.

In `build_monitor`, add to the existing `_build_roughtime_collector(...)` call,
by keyword like its sibling:

```python
        max_radius_s=args.roughtime_max_radius_s,
```

- [ ] **Step 5: Add the warning** — ⚠️ **SUPERSEDED, do not implement.**

> This step was implemented and then **reverted**. The warning was built on a
> false premise: the width bound also governs the round-trip term, which the
> radius bound never constrains, so `max_half_width_s > max_radius_s` is a
> coherent configuration rather than a dead one. A server signing a 9 s radius
> on a 20 s path has a 19 s half-width — inside a 10 s radius bound, outside a
> 10 s width bound. The condition was also inverted: at the shipped defaults it
> is `max_radius_s` that is provably redundant, not the width bound.
> Kept below as the record of what was tried. Skip it.

In `src/atri_sangam/collectors/roughtime_consensus.py`, in `__init__`,
immediately after the `max_half_width_s` `ConfigError` check and before the
`self._clients = list(clients)` assignments:

```python
        if max_half_width_s > max_radius_s:
            # Useless rather than invalid: collect() checks radius first, so a
            # server past max_radius_s is dropped before the wider width bound
            # is ever consulted. Warn instead of raising -- this library does
            # not otherwise refuse a configuration merely for being pointless.
            logger.warning(
                "roughtime max_half_width_s %.1fs exceeds max_radius_s %.1fs, so "
                "the signed-radius check rejects first and the wider width bound "
                "cannot take effect; raise max_radius_s too",
                max_half_width_s,
                max_radius_s,
            )
```

Add a line to the class docstring's `max_radius_s` entry noting that it is
checked before `max_half_width_s`, and that a `max_half_width_s` above it has
no effect.

- [ ] **Step 6: Run to verify**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: green. Was `461 passed, 10 skipped`; you are adding **11** tests —
2 in `test_runner.py`, 6 in `test_roughtime_cli.py` (its `bad` parametrize
counts as 4), and 3 in `test_roughtime_consensus.py`. Report the real number;
if it differs from 11, say so rather than assuming the plan is right — this
count was wrong in the previous plan.

Then under CI conditions, and confirm the blocker raises first:
```bash
PYTHONPATH=/tmp python3 -c "
import block_crypto, importlib
try:
    importlib.import_module('cryptography'); print('BLOCKER NO-OP -- do not trust results')
except ModuleNotFoundError as e: print('blocker works:', e)"
PYTHONPATH=src:/tmp python3 -m pytest -p block_crypto
```
Expected: green, and the two new `TestRoughtimeCli` tests **run** rather than
skip. Report both counts.

Then: `python3 -m ruff check src tests` → `All checks passed!`

- [ ] **Step 7: Mutation-test, under the blocker**

The blocker is the environment CI runs in; a mutation verified only on this
machine proves nothing about CI. For each: apply, run
`PYTHONPATH=src:/tmp python3 -m pytest -p block_crypto`, confirm RED, restore
from a `cp` snapshot.

1. **Drop the flag on the floor** — delete the `if max_radius_s is not None:`
   forwarding from `_build_roughtime_collector`. Expect
   `test_the_max_radius_flag_reaches_the_collector` RED.
2. **Delete the call-site argument** — remove
   `max_radius_s=args.roughtime_max_radius_s,` from `build_monitor`. Expect the
   same test RED. This is the mutation that was invisible to CI in PR #37; it
   must not be invisible now.
3. **Forward into the wrong slot** — set
   `kwargs["max_half_width_s"] = max_radius_s`. Expect a test RED.
4. **Invert the warning condition** — `if max_half_width_s < max_radius_s:`.
   Expect both warning tests RED.

**If a mutation survives, say so plainly — that is a finding, not a failure.**
Across this project's recent work, eleven mutations survived green suites and
every one was a real gap.

- [ ] **Step 8: Commit**

> ⚠️ **SUPERSEDED — commit message below does not match what shipped.** It
> was written before the warning was found to rest on a false premise and
> reverted (see Step 5). It also generalizes "accomplished nothing" beyond
> the case it actually measured (a server whose signed radius exceeds the
> radius bound) to the width flag as such — that overgeneralization is the
> same one corrected in `README.md`/`CHANGELOG.md` (see Task 2). Kept for
> the record; the commit that actually shipped this step is `d62d02b`,
> later followed by the revert in `eb65c05`.

```bash
git add src/atri_sangam/runner/cli.py src/atri_sangam/collectors/roughtime_consensus.py tests/test_runner.py tests/test_roughtime_cli.py tests/test_roughtime_consensus.py
git commit -m "feat(cli): expose max_radius_s and warn on the dead bound combination

The radius check runs before the width check, so raising
--roughtime-max-half-width-s above ~10s accomplished nothing: a server
signing a 12s radius was still dropped, with a WARNING naming a bound the
operator could not reach. That is the same 'no remedy short of editing the
source' condition the width flag existed to eliminate, one layer down.

Adds --roughtime-max-radius-s on the same pattern, and a startup WARNING
when max_half_width_s exceeds max_radius_s -- that combination is useless
rather than invalid, so it warns rather than raising. The two bounds stay
independent: one bounds what the server signed for, the other what the
exchange produced.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 2: Documentation

**Files:**
- Modify: `openspec/specs/runner/spec.md`
- Modify: `README.md`
- Modify: `CHANGELOG.md`

**Interfaces:**
- Consumes: the flag and warning from Task 1. No code changes.

**Do not change any file under `src/` or `tests/`.** The suite must stay at whatever Task 1 left it — if the count moves, you edited code by mistake; stop and report.

- [ ] **Step 1: Update the runner spec**

In `openspec/specs/runner/spec.md`, the Roughtime requirement already describes
`--roughtime-max-half-width-s`. Add after it:

```markdown
`--roughtime-max-radius-s` sets the upper bound on a server's **signed** RADI
uncertainty (default 10.0 s). A server must pass **both** bounds, so raising
`--roughtime-max-half-width-s` alone cannot admit a server whose signed radius
exceeds `max_radius_s` — both must be raised. The radius check runs first, so
it determines *which* WARNING an operator sees in the log. Servers dropped by either bound are logged at
WARNING and are NOT counted as verification failures. A
`--roughtime-max-radius-s` that is not a finite positive number SHALL raise
`ConfigError`, with two or more servers configured.

A `max_half_width_s` greater than `max_radius_s` is a coherent configuration,
not an error: the width bound also governs the round-trip term, which the
radius bound never constrains. A server signing a 9 s radius on a 20 s path
has a 19 s half-width — inside the radius bound, outside a 10 s width bound —
so raising the width bound above the radius bound does take effect.

There is no NTP counterpart. An NTP interval's half-width is `delay_s / 2`,
derived wholly from measured round-trip time; there is no signed claim to
bound. This asymmetry between the two channels is correct rather than an
omission.
```

Add one scenario to that requirement:

```markdown
#### Scenario: A server must clear both bounds

- **GIVEN** two honest Roughtime servers and one signing a 12 s radius
- **AND** `--roughtime-max-half-width-s 20` with the radius bound left at its
  10 s default
- **WHEN** a consensus round runs with quorum 2
- **THEN** the 12 s server is still dropped, because it must clear both bounds,
  and `roughtime_consensus_spread` is 0 s
- **AND** adding `--roughtime-max-radius-s 15` counts it, giving a spread of
  0.5 s
```

- [ ] **Step 2: Update the README**

> ⚠️ **CORRECTED (post-merge review, 2026-07-22):** the copy below as
> originally drafted read "raising `--roughtime-max-half-width-s` above 10 s
> does nothing on its own — a slow or unusually cautious server needs both
> raised," and it shipped that way, contradicting the README's own preceding
> paragraph (which correctly says to raise the width bound for a slow path).
> Raising the width bound alone **does** rescue a merely slow server; only a
> server whose *signed radius* exceeds `max_radius_s` needs both raised. The
> copy below is the corrected version actually shipped in `README.md`.

`README.md` describes `--roughtime-max-half-width-s` near the Roughtime
example. Extend that passage:

```markdown
`--roughtime-max-radius-s` (default 10.0) bounds the server's *signed* RADI
uncertainty. A server must clear **both** bounds, so raising
`--roughtime-max-half-width-s` alone cannot rescue a server whose **signed
radius** exceeds 10 s — that one needs both raised. A merely *slow* server
needs only the width bound: it also covers `rtt / 2`, which this bound never
sees.
```

Verify with `grep -n "max-radius-s" README.md` that it appears.

- [ ] **Step 3: Add the CHANGELOG entry**

> ⚠️ **CORRECTED (post-merge review, 2026-07-22):** the clause below,
> "raising `--roughtime-max-half-width-s` above roughly 10 s accomplished
> nothing," generalizes past what was measured — only a server whose signed
> radius exceeds 10 s is unreachable by the width bound alone. Corrected in
> the copy below, matching what shipped in `CHANGELOG.md`.

Under `## [Unreleased]` → `### Added`, beside the `max-half-width-s` entry:

```markdown
- **`--roughtime-max-radius-s`.** The Roughtime channel bounds a server twice:
  its **signed** RADI uncertainty (10.0 s) and the **derived** interval
  `radius_s + rtt / 2` (2.0 s). Only the second was reachable from the command
  line, and a server must clear **both** — so raising
  `--roughtime-max-half-width-s` accomplished nothing for a server whose
  signed radius exceeded 10 s: a server signing a 12 s radius was still
  dropped, with a WARNING naming a bound the operator had no way to change.
  Both are now reachable, and they stay
  independent: raising one never implicitly raises the other, because one
  bounds what a server *signed for* and the other what the exchange *produced*. There is no NTP counterpart because NTP has no signed
  radius.
```

- [ ] **Step 4: Verify and commit**

Run: `PYTHONPATH=src python3 -m pytest` and `python3 -m ruff check src tests`
Expected: unchanged from Task 1, and `All checks passed!`

```bash
grep -rn "max-radius-s" README.md openspec/ CHANGELOG.md
```
The flag must appear in all three. Report what you find.

> ⚠️ **CORRECTED (post-merge review, 2026-07-22):** the pre-written message
> below carries the same overgeneralization as the README/CHANGELOG copy
> above. The commit that actually shipped, `783de36`, uses corrected wording
> instead:
>
> ```
> docs: document --roughtime-max-radius-s and the both-bounds requirement
>
> Records that a server must clear both the signed-radius bound and the
> derived-width bound to be counted, that the radius check running first
> only decides which WARNING is logged, and that a width bound raised
> above the radius bound still takes effect for the round-trip term the
> radius bound never sees. The absent NTP counterpart is deliberate --
> NTP has no signed radius to bound.
>
> Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>
> ```

```bash
git add openspec/ README.md CHANGELOG.md
git commit -m "docs: document --roughtime-max-radius-s and the bound ordering

Records that the radius check runs first, so raising the width bound alone
has no effect above it, and that the absent NTP counterpart is correct --
NTP has no signed radius to bound.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

## Final verification

- [ ] `PYTHONPATH=src python3 -m pytest` — green, count recorded.
- [ ] `PYTHONPATH=src:/tmp python3 -m pytest -p block_crypto` — green, with the blocker confirmed to raise first and both new `TestRoughtimeCli` tests running rather than skipping.
- [ ] `python3 -m ruff check src tests` — `All checks passed!`
- [ ] `PYTHONPATH=src python3 -c "from atri_sangam.runner.cli import build_args; build_args(['--help'])" 2>&1 | grep -A4 max-radius` — the flag renders with its help text.
- [ ] Push, then verify **each** CI check's `conclusion == SUCCESS`:

```bash
gh api repos/wegofwd2020-hub/atri-sangam/commits/$(git rev-parse HEAD)/check-runs \
  --jq '.check_runs[] | "\(.name): \(.status) / \(.conclusion)"'
```

Never a `--watch` exit code. Checks: `test (3.10)`, `test (3.12)`, `dashboard-extra`, `lint`.
