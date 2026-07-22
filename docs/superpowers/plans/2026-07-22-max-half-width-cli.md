# `max_half_width_s` CLI Flags Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let an operator set each consensus channel's interval-width bound from the command line, so a legitimately slow path can no longer silence a channel with no remedy short of editing the source.

**Architecture:** Two flags, `--ntp-max-half-width-s` and `--roughtime-max-half-width-s`, each `default=None` so the built-in default stays in exactly one place — the collector's `DEFAULT_MAX_HALF_WIDTH_S`. Each is threaded through its existing builder to the collector. No new validation: both collectors already raise `ConfigError` for a non-finite or non-positive bound.

**Tech Stack:** Python 3.10+, standard library only, argparse, pytest.

## Global Constraints

- **Core stays stdlib-only.** `pyproject.toml` has `dependencies = []`. Add no runtime dependency.
- **CI does not install the `[roughtime]` extra.** Never a module-level `pytest.importorskip` — one silently removed an entire CLI test module in v0.1.7. `tests/test_roughtime_cli.py` runs in CI because it injects `_STUB_VERIFY`; keep doing that.
- **ruff:** `line-length = 100`, `select = ["E", "F", "D101", "D102", "D103", "D104"]`. Public functions in `src/` need docstrings; `tests/**` is exempt from `D` but **not** from `F` — an unused import fails lint.
- **Do not change either default.** NTP stays `1.0`, Roughtime stays `2.0`.
- **Do not add argparse-level validation.** The collectors own that rule; stating it twice lets the two drift.
- **Baseline: 441 passed, 8 skipped** (10 skipped without the `[dashboard]` extra). Run with **bare** `python3 -m pytest` — this repo sets `addopts = "-q"`, so passing `-q` again gives `-qq` and suppresses the summary line. Offline: `PYTHONPATH=src python3 -m pytest`.
- If results look impossible, clear stale bytecode: `find src tests -name __pycache__ -type d -exec rm -rf {} +`.
- When undoing a mutation, restore from a `cp` snapshot — **never `git checkout --`**, which reverts every uncommitted change under that path.

---

### Task 1: Both flags, both builders, both test suites

**Files:**
- Modify: `src/atri_sangam/runner/cli.py`
- Test: `tests/test_runner.py`, `tests/test_roughtime_cli.py`

**Interfaces:**
- Consumes: `MultiNtpCollector(clients, *, min_agreement=None, max_half_width_s=DEFAULT_MAX_HALF_WIDTH_S, time_func=time.time)` and `MultiRoughtimeCollector(clients, *, min_agreement=None, max_radius_s=..., max_half_width_s=DEFAULT_MAX_HALF_WIDTH_S, time_func=time.time)`. Both already exist and are unchanged by this task.
- Produces: `_build_ntp_collector(servers, min_agreement, max_half_width_s=None)` and `_build_roughtime_collector(servers, pubkeys, default_port, min_agreement, verify=None, max_half_width_s=None)`. Task 2 documents the flags these expose.

Both channels are done in one task deliberately: NTP/Roughtime asymmetry — one channel getting a test or a doc the other lacks — has been a recurring defect in this project, four times across the consensus work. A reviewer seeing both at once can check they match.

**Every value below was measured against the real code. Do not adjust an assertion to make a test pass — if a number does not reproduce, stop and report the actual value.**

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_runner.py`. Check whether `FakeClient` is already imported there; if not, import it from the NTP consensus tests as shown — `tests/` is on the path when pytest runs from the repo root.

```python
class TestNtpMaxHalfWidthFlag:
    """The CLI can raise or lower the interval-width bound.

    Without this, a site whose round-trip delays exceed the built-in 1.0s
    bound loses the whole channel: every server dropped, a consensus error
    every round, and no remedy short of editing the source.
    """

    def _fakes(self):
        # The third server's 3.0s delay gives a 1.5s half-width, past the
        # 1.0s default but inside a raised 2.0s bound. Its offset differs
        # from the others on purpose: with identical offsets the consensus
        # would be 5.0 whether it was counted or dropped, and the test would
        # observe nothing.
        from test_ntp_consensus import FakeClient

        return [
            FakeClient(5.0, delay=0.02, server="fast-a"),
            FakeClient(5.0, delay=0.02, server="fast-b"),
            FakeClient(5.5, delay=3.0, server="slow"),
        ]

    def test_omitting_the_flag_leaves_the_collector_default(self):
        from atri_sangam.collectors.ntp_consensus import DEFAULT_MAX_HALF_WIDTH_S
        from atri_sangam.runner.cli import _build_ntp_collector

        collector = _build_ntp_collector(["a.example", "b.example"], None)
        assert collector._max_half_width_s == DEFAULT_MAX_HALF_WIDTH_S

    def test_the_flag_changes_which_servers_are_counted(self):
        # The assertion that matters. Checking the attribute alone would pass
        # against a collector that stores the value and ignores it.
        from atri_sangam.runner.cli import _build_ntp_collector

        at_default = _build_ntp_collector(["a.example", "b.example", "c.example"], None)
        at_default._clients = self._fakes()
        at_default._time = lambda: 1000.0
        _, spread = at_default.collect()
        assert spread.value == pytest.approx(0.0, abs=1e-9)  # slow server dropped

        raised = _build_ntp_collector(
            ["a.example", "b.example", "c.example"], None, max_half_width_s=2.0
        )
        raised._clients = self._fakes()
        raised._time = lambda: 1000.0
        _, spread = raised.collect()
        assert spread.value == pytest.approx(0.5, abs=1e-9)  # slow server counted

    @pytest.mark.parametrize("bad", [0.0, -1.0, float("inf"), float("nan")])
    def test_an_invalid_bound_fails_at_startup(self, bad):
        from atri_sangam.runner.cli import _build_ntp_collector

        with pytest.raises(ConfigError):
            _build_ntp_collector(["a.example", "b.example"], None, max_half_width_s=bad)

    def test_a_single_server_ignores_the_flag(self):
        # One server builds the single-server collector, which performs no
        # intersection and has no width bound. Same as --ntp-min-agreement.
        from atri_sangam.collectors.ntp import NtpCollector
        from atri_sangam.runner.cli import _build_ntp_collector

        collector = _build_ntp_collector(["only.example"], None, max_half_width_s=9.0)
        assert isinstance(collector, NtpCollector)
```

`tests/test_runner.py` needs `pytest` and `ConfigError` in scope — check what it already imports before adding either, since an unused or duplicate import fails ruff's `F` rules.

Append to `tests/test_roughtime_cli.py`, using its existing `_build` helper and `_STUB_VERIFY`:

```python
class TestMaxHalfWidthFlag:
    def test_omitting_the_flag_leaves_the_collector_default(self):
        from atri_sangam.collectors.roughtime_consensus import DEFAULT_MAX_HALF_WIDTH_S

        collector = _build(["a.example", "b.example"], [KEY_A, KEY_B])
        assert collector._max_half_width_s == DEFAULT_MAX_HALF_WIDTH_S

    def test_the_flag_reaches_the_collector(self):
        collector = _build(
            ["a.example", "b.example"], [KEY_A, KEY_B], max_half_width_s=5.0
        )
        assert isinstance(collector, MultiRoughtimeCollector)
        assert collector._max_half_width_s == 5.0

    @pytest.mark.parametrize("bad", [0.0, -1.0, float("inf"), float("nan")])
    def test_an_invalid_bound_fails_at_startup(self, bad):
        with pytest.raises(ConfigError):
            _build(["a.example", "b.example"], [KEY_A, KEY_B], max_half_width_s=bad)

    def test_a_single_server_ignores_the_flag(self):
        collector = _build(["only.example"], [KEY_A], max_half_width_s=9.0)
        assert isinstance(collector, RoughtimeCollector)

    def test_the_flag_changes_which_servers_are_counted(self):
        # The assertion that matters, matching the NTP twin. Checking the
        # attribute alone would pass against a collector that stores the
        # value and ignores it.
        #
        # The third server's 3.0s signed radius gives a ~3.001s half-width,
        # past the 2.0s default but inside a raised 4.0s bound. Its offset
        # differs on purpose: with identical offsets the consensus would be
        # 5.0 whether it was counted or dropped, and the test would observe
        # nothing.
        from test_roughtime_consensus import FakeClient

        def fakes():
            return [
                FakeClient(offset_s=5.0, radius_s=0.01, rtt_s=0.002, server="fast-a"),
                FakeClient(offset_s=5.0, radius_s=0.01, rtt_s=0.002, server="fast-b"),
                FakeClient(offset_s=5.5, radius_s=3.0, rtt_s=0.002, server="wide"),
            ]

        at_default = _build(["a.example", "b.example", "c.example"], [KEY_A, KEY_B, KEY_A])
        at_default._clients = fakes()
        at_default._time = lambda: 1000.0
        _, spread, fails = at_default.collect()
        assert spread.value == pytest.approx(0.0, abs=1e-9)  # wide server dropped
        assert fails.value == 0.0  # and NOT counted as a verification failure

        raised = _build(
            ["a.example", "b.example", "c.example"],
            [KEY_A, KEY_B, KEY_A],
            max_half_width_s=4.0,
        )
        raised._clients = fakes()
        raised._time = lambda: 1000.0
        _, spread, fails = raised.collect()
        assert spread.value == pytest.approx(0.5, abs=1e-9)  # wide server counted
        assert fails.value == 0.0
```

Extend that file's `_build` helper to accept the new keyword:

```python
def _build(
    servers, keys, *, port=2002, min_agreement=None, verify=_STUB_VERIFY,
    max_half_width_s=None,
):
    return _build_roughtime_collector(
        servers, keys, port, min_agreement, verify=verify,
        max_half_width_s=max_half_width_s,
    )
```

**Both channels get the same four tests, deliberately.** NTP/Roughtime
asymmetry — one channel having a test the other lacks — has been a recurring
defect in this project, four times across the consensus work. An earlier draft
of this plan gave only NTP an outcome test on the assumption that the Roughtime
fixture would not support one; that assumption was wrong when checked, so the
symmetry stands.

Both outcome tests swap fakes into a builder-produced collector via `_clients`.
That reaches past the public surface, which is the point: it is a white-box
test of *wiring*, proving the flag's value travels from the builder into a
round's result rather than merely being stored.

- [ ] **Step 2: Run to verify they fail**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py tests/test_roughtime_cli.py`
Expected: FAIL — `TypeError: _build_ntp_collector() got an unexpected keyword argument 'max_half_width_s'` and the same for `_build_roughtime_collector`.

- [ ] **Step 3: Add the two flags**

In `src/atri_sangam/runner/cli.py`, immediately after the `--ntp-min-agreement` block:

```python
    p.add_argument(
        "--ntp-max-half-width-s",
        type=float,
        default=None,
        metavar="SECONDS",
        help="upper bound on a server's interval half-width, delay_s / 2 "
        "(default 1.0). Servers past it are dropped with a WARNING and counted "
        "nowhere. Raising this widens how far one server can reach when bridging "
        "two honest servers that disagree — raise it only if a legitimately slow "
        "path is silencing the channel. Only meaningful with >= 2 servers.",
    )
```

And immediately after the `--roughtime-min-agreement` block:

```python
    p.add_argument(
        "--roughtime-max-half-width-s",
        type=float,
        default=None,
        metavar="SECONDS",
        help="upper bound on a server's interval half-width, radius_s + rtt / 2 "
        "(default 2.0, sized for the customary 1s signed RADI). Servers past it "
        "are dropped with a WARNING and NOT counted as verification failures. "
        "Raising this widens how far one server can reach when bridging two "
        "honest servers that disagree. Only meaningful with >= 2 servers.",
    )
```

- [ ] **Step 4: Thread both builders**

Change `_build_ntp_collector`'s signature and its `MultiNtpCollector` call:

```python
def _build_ntp_collector(
    servers: list[str] | None,
    min_agreement: int | None,
    max_half_width_s: float | None = None,
):
```

and replace the final `return`:

```python
    kwargs = {"min_agreement": min_agreement}
    if max_half_width_s is not None:
        kwargs["max_half_width_s"] = max_half_width_s
    return MultiNtpCollector(clients, **kwargs)
```

Passing the bound only when it is not `None` is what keeps the default in the
collector rather than duplicating it here.

Add to that function's docstring, under `Raises:`:

```
            ConfigError: Propagated from ``MultiNtpCollector`` for an invalid
                quorum or an invalid ``max_half_width_s``.
```

Do the same for `_build_roughtime_collector` — add `max_half_width_s: float | None = None` as the last parameter, after `verify`, and replace its final `return`:

```python
    kwargs = {"min_agreement": min_agreement}
    if max_half_width_s is not None:
        kwargs["max_half_width_s"] = max_half_width_s
    return MultiRoughtimeCollector(clients, **kwargs)
```

extending its `Raises:` docstring the same way.

- [ ] **Step 5: Wire the call sites**

In `build_monitor`, pass each flag through:

```python
    ntp_collector = _build_ntp_collector(
        args.ntp_server, args.ntp_min_agreement, args.ntp_max_half_width_s
    )
```

```python
    roughtime_collector = _build_roughtime_collector(
        args.roughtime_server,
        args.roughtime_pubkey,
        args.roughtime_port,
        args.roughtime_min_agreement,
        max_half_width_s=args.roughtime_max_half_width_s,
    )
```

Note the Roughtime call passes it by keyword, because `verify` sits between it
and the positional arguments.

- [ ] **Step 6: Run to verify they pass**

Run: `PYTHONPATH=src python3 -m pytest`
Expected: green. Was `441 passed, 8 skipped`; you are adding 11 tests
(6 parametrized cases across the two `test_an_invalid_bound_fails_at_startup`
tests count individually). Report the real number.

Then: `python3 -m ruff check src tests` → `All checks passed!`

- [ ] **Step 7: Mutation-test the wiring**

Apply each, run the two test files, confirm a test goes RED, restore from a
`cp` snapshot:

1. **Drop the NTP flag on the floor** — in `_build_ntp_collector`, delete the
   two `kwargs` lines so `max_half_width_s` is accepted and ignored:
   `return MultiNtpCollector(clients, min_agreement=min_agreement)`.
   Expect `test_the_flag_changes_which_servers_are_counted` RED.
2. **Same for Roughtime** — `return MultiRoughtimeCollector(clients, min_agreement=min_agreement)`.
   Expect both `test_the_flag_reaches_the_collector` and
   `test_the_flag_changes_which_servers_are_counted` RED.
3. **Hardcode a default in the CLI** — change the NTP flag's `default=None` to
   `default=1.0`. Expect nothing to go red; that is the point of the mutation —
   report it. It shows the tests cannot tell a passed-through default from an
   omitted one, which is why `test_omitting_the_flag_leaves_the_collector_default`
   asserts against the collector's constant rather than a literal.

**If a mutation you expect to be caught survives, say so plainly — that is a
finding, not a failure.** Across this project's consensus work, eleven
mutations survived green suites and every one was a real gap.

- [ ] **Step 8: Commit**

```bash
git add src/atri_sangam/runner/cli.py tests/test_runner.py tests/test_roughtime_cli.py
git commit -m "feat(cli): expose max_half_width_s on both consensus channels

The interval-width bounds were constructor-only, so a site whose round-trip
delays exceed them lost the whole channel: every server dropped, a consensus
error every round, and no remedy short of editing the source. A prior review
rated this Important and it was disclosed in the CHANGELOG rather than fixed.

Two flags rather than one, because the two bound different quantities with
different natural scales. Both default to None so the built-in default lives
only in each collector's DEFAULT_MAX_HALF_WIDTH_S and the CLI cannot drift
from the library.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 2: Documentation

**Files:**
- Modify: `openspec/specs/runner/spec.md`
- Modify: `README.md`
- Modify: `CHANGELOG.md`

**Interfaces:**
- Consumes: the flags added in Task 1. No code changes.

**Do not change any file under `src/` or `tests/`.** The suite must stay at whatever Task 1 left it — if the count moves, you edited code by mistake; stop and report.

- [ ] **Step 1: Update the runner spec**

In `openspec/specs/runner/spec.md`, the NTP requirement currently ends:

> An out-of-range `--ntp-min-agreement` SHALL raise `ConfigError`.

Replace that sentence with:

```markdown
`--ntp-max-half-width-s` sets the upper bound on a server's interval
half-width, `delay_s / 2` (default 1.0 s); servers past it are dropped with a
WARNING and counted on no channel. An out-of-range `--ntp-min-agreement`, and a
`--ntp-max-half-width-s` that is not a finite positive number, SHALL each raise
`ConfigError`.
```

In the Roughtime requirement, the sentence beginning "`--roughtime-min-agreement` sets the consensus quorum" is followed by one about `--roughtime-poll-s`. Insert between them:

```markdown
`--roughtime-max-half-width-s` sets the upper bound on a server's derived
interval half-width, `radius_s + rtt / 2` (default 2.0 s, sized for the
customary 1 s signed `RADI`); servers past it are dropped with a WARNING and
are NOT counted as verification failures.
```

And extend that requirement's `ConfigError` list — which already names a count
mismatch, an invalid key, an unparseable port, an out-of-range quorum and a
missing `[roughtime]` extra — with a `--roughtime-max-half-width-s` that is not
a finite positive number.

Add one scenario to each requirement:

```markdown
#### Scenario: A raised width bound admits a slow server

- **GIVEN** three NTP servers, one of them on a 3.0 s round-trip delay
- **WHEN** the runner is started with `--ntp-max-half-width-s 2.0`
- **THEN** all three are counted in the consensus, where the 1.0 s default
  would have dropped the slow one with a WARNING
```

```markdown
#### Scenario: An invalid width bound fails at startup

- **GIVEN** `--roughtime-max-half-width-s 0`
- **WHEN** the runner starts
- **THEN** `ConfigError` is raised before any polling begins
```

- [ ] **Step 2: Update the README**

The Roughtime example's comment block ends "`--roughtime-min-agreement` sets the quorum (default: strict majority)." Extend that comment and the multi-NTP one above it so both mention the new flag. Add a short note after the Roughtime example:

```markdown
Both channels bound how wide a server's claimed interval may be —
`--ntp-max-half-width-s` (default 1.0) and `--roughtime-max-half-width-s`
(default 2.0). Servers past the bound are dropped with a WARNING and counted
nowhere, which is what stops one server widening its interval until it bridges
two honest servers that disagree. Raise it only if a legitimately slow path —
a satellite or congested cellular backhaul — is silencing the channel, and
know that raising it widens that reach proportionally.
```

Verify with `grep -n "max-half-width" README.md` that both flags appear.

- [ ] **Step 3: Add the CHANGELOG entry**

Under `## [Unreleased]` → `### Added`:

```markdown
- **`--ntp-max-half-width-s` and `--roughtime-max-half-width-s`.** The
  interval-width bounds were constructor-only, so a site whose round-trip
  delays exceeded them lost the entire channel — every server dropped, a
  consensus error every round, WARNING lines and nothing else, and no remedy
  short of editing the source. The previous consensus entry disclosed this
  rather than fixing it; this fixes it. Both default to the collectors' own
  values (1.0 s for NTP's `delay_s / 2`, 2.0 s for Roughtime's
  `radius_s + rtt / 2`), so omitting them changes nothing. Raising a bound
  widens how far one server can reach when bridging two honest servers that
  disagree — the flags' `--help` says so. A value that is not finite and
  positive raises `ConfigError` at startup.
```

- [ ] **Step 4: Verify and commit**

Run: `PYTHONPATH=src python3 -m pytest` and `python3 -m ruff check src tests`
Expected: unchanged from Task 1, and `All checks passed!`

Confirm the flags are documented everywhere they should be:

```bash
grep -rn "max-half-width" README.md openspec/ CHANGELOG.md
```

Both flags must appear in all three files. Report what you find.

```bash
git add openspec/ README.md CHANGELOG.md
git commit -m "docs: document the max_half_width_s CLI flags

Closes the gap the previous consensus entry disclosed: the bounds existed
but were unreachable, so a legitimately slow path could silence a channel
with no configuration escape.

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

## Final verification

- [ ] `PYTHONPATH=src python3 -m pytest` — green, count recorded.
- [ ] `python3 -m ruff check src tests` — `All checks passed!`
- [ ] `PYTHONPATH=src python3 -m atri_sangam.runner.cli --help 2>&1 | grep -A3 max-half-width` — both flags render with their help text. (If that module path does not run directly, use `python3 -c "from atri_sangam.runner.cli import build_args; build_args(['--help'])"`.)
- [ ] Roughtime CLI tests run without `cryptography` — they must RUN, not skip:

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
PYTHONPATH=src:/tmp python3 -m pytest tests/test_roughtime_cli.py -p block_crypto
```

- [ ] Push, then verify **each** CI check's `conclusion == SUCCESS`:

```bash
gh api repos/wegofwd2020-hub/atri-sangam/commits/$(git rev-parse HEAD)/check-runs \
  --jq '.check_runs[] | "\(.name): \(.status) / \(.conclusion)"'
```

Never a `--watch` exit code. Checks: `test (3.10)`, `test (3.12)`, `dashboard-extra`, `lint`.
