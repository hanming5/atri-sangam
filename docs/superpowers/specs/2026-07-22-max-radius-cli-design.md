# Exposing `max_radius_s` on the CLI — design

**Date:** 2026-07-22
**Status:** approved, corrected in part

> **CORRECTION (post-merge review, 2026-07-22):** This document states, in five
> places below, that raising `--roughtime-max-half-width-s` alone "accomplishes
> nothing" or "does nothing" once above roughly the radius bound. That is false
> as a general claim. `half = radius_s + rtt / 2`, so the width bound also
> governs the round-trip term, which the radius bound never sees at all.
> Raising the width bound alone **does** take effect for a server that is
> merely slow — a modest signed radius on a high-latency path. It **cannot**
> rescue a server whose *signed radius* itself exceeds `max_radius_s`; only
> that narrower case is beyond the width bound's reach.
>
> The startup WARNING this document designed (see "The dead combination
> warns" below) was **implemented and then removed**: its condition was
> inverted. At the shipped defaults (`max_radius_s=10.0`, `max_half_width_s=2.0`)
> it is `max_radius_s` that is redundant — the tighter width bound subsumes
> it — not the width bound. When `max_half_width_s > max_radius_s`, **neither**
> bound is redundant: each rejects servers the other would admit. The warning
> as designed fired exactly backwards from the actual condition.
>
> **The measurement table below is also wrong in its "by which bound" column.**
> Verified by rerunning the collector directly against a server signing a 12 s
> radius at the shipped defaults: the WARNING emitted is
> `implausible radius 12.000000s exceeds sanity bound 10.0s` — the **radius**
> bound, not the width bound. The defaults row is corrected below.
>
> Sections superseded by this correction are marked in place rather than
> deleted, so the record shows what was designed and why it was wrong. See
> `README.md`, `CHANGELOG.md`, `openspec/specs/runner/spec.md`, and the
> `MultiRoughtimeCollector` docstring for the corrected claims actually
> shipped.

## Problem

`MultiRoughtimeCollector` applies two bounds, in this order:

1. `radius_s > max_radius_s` — the server's **signed** RADI uncertainty, default 10.0 s
2. `half > max_half_width_s` — the **derived** interval `radius_s + rtt / 2`, default 2.0 s

PR #37 exposed the second on the CLI. The first is still constructor-only.

> ⚠️ **SUPERSEDED — see correction block above.** The next sentence claimed
> that because the radius bound is checked first, raising only the width
> bound "accomplishes nothing above roughly 10 s." That overgeneralizes: it
> is true only for a server whose *signed radius* itself exceeds 10 s. A
> merely slow server — modest signed radius, high `rtt` — is rescued by the
> width bound alone, because `half = radius_s + rtt / 2` includes a term the
> radius bound never sees. Kept below as the record of what was measured and
> where the framing went wrong; the table's defaults row was also simply
> incorrect (corrected inline).

~~because it is checked **first**, raising only the width bound accomplishes
nothing above roughly 10 s.~~ Measured against the shipped code, with a server
signing a 12 s radius:

| configuration | outcome |
|---|---|
| defaults — width 2.0, radius 10.0 | dropped, by ~~width~~ **radius** *(corrected: verified by rerunning the collector — the emitted WARNING is `implausible radius 12.000000s exceeds sanity bound 10.0s`, i.e. the radius bound, since it is checked first and 12 s already exceeds it regardless of the width bound)* |
| width raised to 20.0, radius left at 10.0 | **still dropped**, by **radius** (unchanged from the row above — the radius bound was already the one rejecting it) |
| width 20.0 **and** radius 15.0 | counted |

So an operator who follows the `--roughtime-max-half-width-s` help text to
rescue a channel gets no effect and a WARNING naming a bound they did not
touch and cannot reach. That is the same "no remedy short of editing the
source" condition PR #37 existed to eliminate, surviving one layer down.

## Goal

> ⚠️ **SUPERSEDED — see correction block above.** "The one genuinely useless
> configuration" refers to `max_half_width_s > max_radius_s`, which the
> correction shows is not useless: it rescues a slow server and only fails
> to rescue a server whose signed radius exceeds the radius bound. There is
> no configuration of these two bounds that is unconditionally useless, so
> there is nothing that should "announce itself" as such. Kept for the
> record.

Make the second bound reachable, and make the one genuinely useless
configuration announce itself instead of failing silently.

## Non-goals

- **Coupling the two bounds.** Raising `max_half_width_s` must not implicitly
  raise `max_radius_s`. They bound different assertions — what the server
  *signed for* versus what the exchange *produced*, one cryptographic and one
  arithmetic — and an operator widening for a slow link should not silently
  loosen a signed-claim sanity check they never asked to touch.
- **Refusing to start on the dead combination.** ⚠️ *(premise superseded —
  see correction block above: a width bound above the radius bound is not
  generally useless, so "the dead combination" does not exist as described.
  The underlying conclusion — do not `ConfigError` on this combination — is
  still right, just for the ordinary reason that policing merely-unusual
  configuration is not this library's style, not because the combination is
  dead.)* A width bound above the radius bound is useless, not invalid.
  `ConfigError` there would be a policy the library does not otherwise take.
- **An NTP counterpart.** NTP has no signed radius; its interval is derived
  entirely from measured round-trip time. See below — this asymmetry is the
  truth, not an oversight.
- Changing either default. `10.0` and `2.0` stay.

## Design

### 1. One flag, the PR #37 pattern

```
--roughtime-max-radius-s  SECONDS   default None
```

`default=None`, threaded through `_build_roughtime_collector` and forwarded to
the collector only when not `None`, so `DEFAULT_MAX_RADIUS_S` remains the single
statement of the default. No argparse-level validation:
`MultiRoughtimeCollector` has raised `ConfigError` for a non-finite or
non-positive radius since v0.1.7, and stating the rule twice lets the two drift.

Help text names what the bound is *for*, since "radius" alone will not tell an
operator why they might change it:

> **M7 note:** the quote below is the text originally drafted here; it never
> shipped. `cli.py` ships corrected both-gates wording instead (see the
> correction block at the top of this document). Kept for the record, not as
> a description of the current help text:
>
> Upper bound on a server's **signed** RADI uncertainty (default 10.0). Checked
> before the interval-width bound, so a server past it is dropped however high
> `--roughtime-max-half-width-s` is set. Dropped servers are logged at WARNING
> and are NOT counted as verification failures — a wide claim is not a forged
> signature. Only meaningful with >= 2 servers.
>
> The shipped help text instead reads: "upper bound on a server's SIGNED RADI
> uncertainty (default 10.0). A server must pass both this bound and
> --roughtime-max-half-width-s, so raising the width bound alone cannot admit
> a server past this one — both must be raised. This bound is checked first,
> so it determines which WARNING is logged for a server that fails both.
> Dropped servers are logged at WARNING and are NOT counted as verification
> failures — a wide claim is not a forged signature. Only meaningful with >=
> 2 servers."

### 2. No NTP counterpart, deliberately

NTP's interval half-width is `delay_s / 2`, derived wholly from measured
round-trip time. There is no signed claim to bound, so there is nothing to
expose.

This is stated explicitly in the spec because NTP/Roughtime asymmetry has been
a real defect in this project **five times** across the consensus work — a test,
a docstring clause, a help-text sentence or a spec scenario present on one
channel and missing from the other. A reviewer trained by that history will
reasonably flag this one. It is the case where the asymmetry is correct, and
the record should say so rather than leave the next reader to re-derive it.

### 3. The dead combination warns, in the collector

> ⚠️ **SUPERSEDED — see correction block above.** This section was
> implemented (commit `d62d02b`) and then reverted (commit `eb65c05`). Its
> premise — that `max_half_width_s > max_radius_s` is a "dead" configuration
> — is false, and its condition was inverted relative to the actual
> redundancy: at the shipped defaults it is `max_radius_s` that is
> redundant, not the width bound, and when the width bound exceeds the
> radius bound neither is redundant. No startup WARNING for this
> combination ships. Kept below as the record of what was designed and
> tried.

`MultiRoughtimeCollector.__init__`, after its existing validation:

```python
if max_half_width_s > max_radius_s:
    logger.warning(
        "roughtime max_half_width_s %.1fs exceeds max_radius_s %.1fs, so the "
        "signed-radius check rejects first and the wider width bound cannot "
        "take effect; raise max_radius_s too",
        max_half_width_s, max_radius_s,
    )
```

In the collector rather than the builder, because that is the only place both
bounds are visible regardless of caller — a programmatic user hits the same
trap — and because the collector already owns its `ConfigError` validation and
its per-server drop warnings. A configuration warning is in keeping.

WARNING rather than `ConfigError`: the configuration is useless, not invalid,
and this collector reserves ERROR for cryptographic verification failure.

## Error handling

Unchanged. `ConfigError` from the collector propagates through the builder to
the runner's startup failure path — uncaught, as a traceback, which is
pre-existing for every flag and out of scope here.

Validation applies only with **two or more servers**: one server builds the
single-server `RoughtimeCollector`, which performs no intersection and has no
bounds. PR #37's review found the spec asserting otherwise; the wording added
here must carry the same qualifier.

## Testing

- The flag reaches the collector through `build_args` → `build_monitor`,
  **monkeypatching `default_verify`** rather than gating on
  `pytest.importorskip("cryptography")`. CI does not install the `[roughtime]`
  extra, and a gated test silently does not run there — that exact gap let a
  no-op flag pass CI during PR #37.
- Omitting the flag leaves `DEFAULT_MAX_RADIUS_S`, asserted against the
  constant rather than a literal, so a hardcoded CLI default cannot drift.
- A non-finite or non-positive value raises `ConfigError` with two servers.
- **The outcome test:** a server signing a 12 s radius is dropped at defaults
  and counted with `--roughtime-max-radius-s 15 --roughtime-max-half-width-s 20`.
  Asserting the attribute alone would pass against a collector that stores the
  value and ignores it.
- ⚠️ **SUPERSEDED — see correction block above and §3.** The bullet below
  describes tests for the reverted startup WARNING. Those tests were removed
  along with the warning in commit `eb65c05`; no warning-related tests ship.
  Kept for the record:
  ~~The warning fires when `max_half_width_s > max_radius_s` and is silent
  otherwise, asserted via `caplog` at WARNING, and asserted **not** to be
  logged at ERROR.~~

Every mutation is verified under a `sys.meta_path` blocker written with
`find_spec` — a `find_module` version is a no-op on Python 3.12, and
`cryptography` is installed on the development machine, so a blocker that does
not block turns the whole check vacuous.

## Docs

- `openspec/specs/runner/spec.md` — the flag, its `ConfigError` behaviour
  qualified to two-or-more servers, the check ordering, and one scenario.
- `README.md` — beside `--roughtime-max-half-width-s`, noting that raising one
  without the other has no effect above the radius bound. ⚠️ *(superseded —
  see correction block above: "no effect" holds only for a server whose
  signed radius itself exceeds the radius bound. The README as shipped is
  scoped accordingly; this planning note was not.)*
- `CHANGELOG.md` — that raising the width bound alone was previously a no-op
  above roughly 10 s, with no way to reach the bound that was rejecting.
  ⚠️ *(superseded — same scoping issue: true only for a server whose signed
  radius exceeded the radius bound, which is how the shipped CHANGELOG entry
  now reads.)*
