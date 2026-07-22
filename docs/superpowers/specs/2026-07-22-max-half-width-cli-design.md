# Exposing `max_half_width_s` on the CLI — design

**Date:** 2026-07-22
**Status:** approved

## Problem

`max_half_width_s` bounds a server's consensus interval half-width — NTP's
`delay_s / 2` at a default of 1.0 s, Roughtime's `radius_s + rtt / 2` at 2.0 s.
Servers past the bound are dropped with a WARNING and counted nowhere.

It is constructor-only. `runner/cli.py` never passes it, so an operator whose
NTP servers sit behind a round-trip path over 2 s — VSAT, congested cellular,
a satellite backhaul — loses the **entire channel**: every server dropped,
`NtpConsensusError` every round, WARNING lines and nothing else, and no remedy
short of editing the source.

The whole-branch review of PR #35 rated this Important and it was disclosed in
the CHANGELOG rather than fixed, on the grounds that exposing it is a CLI
surface change with its own validation and tests. This is that change.

## Goal

Let an operator raise or lower either bound from the command line, without
inventing policy the library does not have, and without letting the default
drift between the CLI and the collectors.

## Non-goals

- **A single shared flag.** The two bound different quantities with different
  natural scales: NTP's half-width is derived entirely from measured
  round-trip time; Roughtime's is a server-signed radius plus transit, and its
  2.0 s default is sized for the customary 1 s signed `RADI`. One number forced
  onto both would be wrong for at least one of them.
- **A safety ceiling or an override flag.** That invents a policy the
  collectors do not have, adds a second flag, and puts two hurdles in front of
  an operator whose channel is already dark. Rejected in favour of a plain knob
  with honest help text.
- **A startup WARNING when the value exceeds the default.** Considered; it
  duplicates what the help text already says, and the operator raising the
  bound is doing so deliberately.
- Changing either default. `1.0` and `2.0` stay as they are.

## Design

### 1. Two flags, mirroring `--*-min-agreement`

```
--ntp-max-half-width-s        SECONDS   default None
--roughtime-max-half-width-s  SECONDS   default None
```

`default=None` so the built-in default lives in exactly one place — each
collector's `DEFAULT_MAX_HALF_WIDTH_S`. This is precisely how
`--ntp-min-agreement` already behaves, and it means the CLI cannot drift from
the library when a default changes.

### 2. Threading

`_build_ntp_collector(servers, min_agreement, max_half_width_s=None)` and
`_build_roughtime_collector(..., max_half_width_s=None)` each gain one
parameter, forwarded to the collector only when not `None`.

Below two servers the single-server collector is built — `NtpCollector` or
`RoughtimeCollector` — and the flag is silently irrelevant. That matches
`--ntp-min-agreement`'s existing behaviour and is correct: the single-server
path performs no interval intersection and has no width bound to configure.

### 3. No new validation

Both collectors already raise `ConfigError` for a non-finite or non-positive
bound. Adding an argparse-level check would state the same rule in a second
place, where the two can drift. A bad value fails at startup carrying the
collector's own message.

Measured, not assumed: `ConfigError` propagates **uncaught** out of `main()`
today, so the operator sees a traceback rather than a clean message —
`UNCAUGHT ConfigError: min_agreement must be in [2, 2], got 9`. That is
pre-existing and identical for `--ntp-min-agreement` and every other
`ConfigError` path in the runner. These flags inherit it and do not make it
worse. Wrapping `main()` to print `ConfigError` cleanly and exit non-zero is a
genuine improvement, but it changes the failure surface of every existing flag
and belongs in its own change — filed, not bundled.

### 4. Help text states the cost

The flag is a plain knob, but `--help` says what raising it does:

> Upper bound on a server's interval half-width (`delay_s / 2`). Default 1.0.
> Servers past it are dropped with a WARNING and counted nowhere. Raising this
> widens how far one server can reach when bridging two honest servers that
> disagree. Raise it only if a legitimately slow path is silencing the channel.

The Roughtime text is the same shape with `radius_s + rtt / 2` and 2.0.

This is the honest trade: the operator raising the bound is doing so because
their channel is dark, and refusing to help them is worse than the risk — but
they should know what they are widening.

## Error handling

Unchanged. `ConfigError` from either collector propagates through the builder
to the runner's existing startup failure path. The builders' `Raises:`
docstrings gain the new cause.

## Testing

- Each flag reaches its collector's `_max_half_width_s`.
- Omitting the flag leaves the collector's own default intact — this is what
  catches a CLI that hardcodes a duplicate default.
- A non-finite or non-positive value raises `ConfigError` at build time, for
  both channels.
- **A value large enough to admit a previously-dropped server changes the
  round's outcome.** The flag must be observably wired, not merely accepted.
  A test that only asserts the attribute was set would pass against a
  collector that ignores it.
- Both channels get the same tests. NTP/Roughtime asymmetry — one channel
  having a test the other lacks — has been a recurring defect in this project,
  four times across the consensus work.

`cryptography` is not installed in CI, so the Roughtime CLI tests must keep
injecting a verifier rather than reaching `default_verify()`, and must never
use a module-level `importorskip` — one silently removed an entire CLI test
module in v0.1.7.

## Docs

- `README.md` — the Roughtime consensus example already shows
  `--roughtime-min-agreement`; the new flags belong beside it.
- `openspec/specs/runner/spec.md` — documents both `--*-min-agreement` flags
  and their `ConfigError` behaviour; the new flags and their validation join
  them.
- `CHANGELOG.md` — an Added entry noting this closes the gap the previous
  consensus entry disclosed: the bounds were unreachable, and a legitimately
  slow path could silence a channel with no configuration escape.
