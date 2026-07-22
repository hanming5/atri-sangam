# Exposing `max_radius_s` on the CLI — design

**Date:** 2026-07-22
**Status:** approved

## Problem

`MultiRoughtimeCollector` applies two bounds, in this order:

1. `radius_s > max_radius_s` — the server's **signed** RADI uncertainty, default 10.0 s
2. `half > max_half_width_s` — the **derived** interval `radius_s + rtt / 2`, default 2.0 s

PR #37 exposed the second on the CLI. The first is still constructor-only, and
because it is checked **first**, raising only the width bound accomplishes
nothing above roughly 10 s. Measured against the shipped code, with a server
signing a 12 s radius:

| configuration | outcome |
|---|---|
| defaults — width 2.0, radius 10.0 | dropped, by **width** |
| width raised to 20.0, radius left at 10.0 | **still dropped**, now by **radius** |
| width 20.0 **and** radius 15.0 | counted |

So an operator who follows the `--roughtime-max-half-width-s` help text to
rescue a channel gets no effect and a WARNING naming a bound they did not
touch and cannot reach. That is the same "no remedy short of editing the
source" condition PR #37 existed to eliminate, surviving one layer down.

## Goal

Make the second bound reachable, and make the one genuinely useless
configuration announce itself instead of failing silently.

## Non-goals

- **Coupling the two bounds.** Raising `max_half_width_s` must not implicitly
  raise `max_radius_s`. They bound different assertions — what the server
  *signed for* versus what the exchange *produced*, one cryptographic and one
  arithmetic — and an operator widening for a slow link should not silently
  loosen a signed-claim sanity check they never asked to touch.
- **Refusing to start on the dead combination.** A width bound above the radius
  bound is useless, not invalid. `ConfigError` there would be a policy the
  library does not otherwise take.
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

> Upper bound on a server's **signed** RADI uncertainty (default 10.0). Checked
> before the interval-width bound, so a server past it is dropped however high
> `--roughtime-max-half-width-s` is set. Dropped servers are logged at WARNING
> and are NOT counted as verification failures — a wide claim is not a forged
> signature. Only meaningful with >= 2 servers.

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
- The warning fires when `max_half_width_s > max_radius_s` and is silent
  otherwise, asserted via `caplog` at WARNING, and asserted **not** to be
  logged at ERROR.

Every mutation is verified under a `sys.meta_path` blocker written with
`find_spec` — a `find_module` version is a no-op on Python 3.12, and
`cryptography` is installed on the development machine, so a blocker that does
not block turns the whole check vacuous.

## Docs

- `openspec/specs/runner/spec.md` — the flag, its `ConfigError` behaviour
  qualified to two-or-more servers, the check ordering, and one scenario.
- `README.md` — beside `--roughtime-max-half-width-s`, noting that raising one
  without the other has no effect above the radius bound.
- `CHANGELOG.md` — that raising the width bound alone was previously a no-op
  above roughly 10 s, with no way to reach the bound that was rejecting.
