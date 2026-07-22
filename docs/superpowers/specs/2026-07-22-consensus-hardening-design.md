# Closing the consensus false-consensus attack — design

**Date:** 2026-07-22
**Status:** approved

## Problem

Both consensus channels agree an offset by Marzullo interval intersection and
then return `agreed.midpoint` — the centre of the intersection region. That is
the wrong quantity, and it leaves two distinct attacks open. PR #33 documented
them on the NTP side and pinned them with tests; this design closes them, on
both channels.

**Attack 1 — skew by claimed precision.** `marzullo()` breaks ties by picking
the *tightest* region of maximum overlap (`consensus.py:62`). Interval width is
a precision claim, and in both protocols that claim comes from the server:
NTP's half-width is `delay_s / 2`, derived from the client's *measured*
round-trip time, which anyone able to pace a server's replies controls;
Roughtime's is `radius_s + rtt / 2`, whose radius the server signs. So a server
that answers quickly while claiming an offset inside the honest servers' wider
intervals produces the tightest region and its own centre becomes the answer.
Two honest servers reporting `0.0` over a `0.4 s` delay, plus a liar at `0.19`
over a `0.002 s` delay, yield a consensus of `0.19`. No key or signature is
needed on the NTP side. **Replying quickly is indistinguishable from being
accurate.**

**Attack 2 — manufactured quorum by bridging.** A server that stalls its reply
widens its own interval until it overlaps two honest servers that genuinely
disagree. The correct outcome for that round is a loud `NtpConsensusError`;
instead a confident offset is emitted. Honest servers at `0.0` and `0.3` over
`0.02 s` delays overlap nowhere; add a staller and a sample appears.

The root cause is shared: **the intersection region answers "who is telling a
consistent story?", but its midpoint is dominated by the narrowest contributor
and is a poor answer to "what is the offset?"** RFC 5905 separates these — the
intersection selects survivors, and a distinct combine step computes the offset
from the survivors' own values. Both of this project's channels collapsed the
two steps into one.

## Goal

Close both attacks on both channels, with no new tuning parameters beyond a
single width bound per channel, and with the residual honestly bounded and
written into the spec.

## Non-goals

- RFC 5905's full clustering algorithm (iterative jitter-based pruning plus a
  root-distance-weighted combine). Several hundred lines, and its inverse-
  distance weighting reintroduces the same "claim precision to win" incentive
  this design exists to remove — damped, not removed.
- Flooring interval half-widths. Considered and rejected: a liar sitting
  exactly at the floor still beats any honest server whose delay exceeds twice
  the floor, so it mitigates without closing, and the floor value is a guess.
- Surfacing the new bounds as CLI flags. Kwarg-only for now, matching
  `max_radius_s`. Easy to expose later if an operator on a satellite link
  needs it.
- Cross-checking the two channels against each other. They stay independent;
  the discrepancy engine compares them downstream.

## Design

### 1. Shared agreement rule (`collectors/consensus.py`)

`marzullo()` is unchanged — pure interval arithmetic, still exported, still
finds the region. What changes is that the region now *selects survivors*
instead of *supplying the answer*.

```python
@dataclass(frozen=True, slots=True)
class Source:
    offset: float   # what this server reports
    half: float     # its derived or claimed uncertainty half-width
    label: str      # server name, for logging


@dataclass(frozen=True, slots=True)
class Agreement:
    offset: float                # median of survivor offsets
    region: Interval             # the intersection that selected them
    survivors: tuple[str, ...]
    too_wide: tuple[str, ...]    # dropped by the width bound


def agree(
    sources: Sequence[Source], quorum: int, max_half_s: float
) -> Agreement | None:
    ...
```

Three rejecting gates with a combine step between the second and third, in
order:

1. **Width bound** *(gate)*. Drop any source with `half > max_half_s`; record
   it in `too_wide`. Limits how far one server can *reach*.
2. **Intersection** *(gate)*. Run `marzullo()` over the kept sources'
   intervals. `None` if fewer than `quorum` overlap anywhere. Survivors are the
   kept sources whose interval intersects the returned region.
3. **Median** *(combine, never rejects)*. `offset = median(s.offset for s in
   survivors)`. Deliberately ignores claimed precision: width decides *whether*
   you survive, never *how much* you count.
4. **Corroboration** *(gate)*. The median must lie inside at least `quorum`
   survivors' own intervals, endpoints included (`s.offset - s.half <= offset
   <= s.offset + s.half`), matching `marzullo()`'s treatment of touching
   intervals as overlapping. Otherwise `None`.

`agree()` returns `None` for "no consensus" and never raises. Each collector
maps `None` onto its own existing exception, so `NtpConsensusError` and
`RoughtimeConsensusError` semantics are unchanged.

### 2. Why corroboration is the piece that closes attack 2

A width bound alone cannot close bridging. It blocks gaps wider than
`2 * max_half_s`, but the bound must stay above real network delay or honest
servers get dropped, and honest disagreement can be narrower than that. With
`max_half_s = 1.0`, a staller at half `0.5` still bridges a `0.3 s` gap and
produces `+0.075`. Measured, not assumed.

Corroboration closes it at any gap width, because a bridging liar overlaps both
honest servers but the midpoint it manufactures lands inside *neither of their*
intervals — only its own. Backers drop below quorum and the round correctly
fails.

It needs no threshold to tune: each server's already-declared uncertainty *is*
its vote. Overlapping somewhere is weak evidence; vouching for the actual
answer is strong evidence.

The three parts are layered, not redundant — width bound limits reach, median
denies claimed precision, corroboration demands positive support. Attack 1 dies
at the median; attack 2 dies at corroboration.

### 3. Per-collector wiring

| | `Source.half` | `max_half_width_s` | existing checks kept |
|---|---|---|---|
| NTP | `delay_s / 2` | **1.0** (delay ≤ 2.0 s) | negative-delay drop |
| Roughtime | `radius_s + rtt / 2` | **2.0** | `max_radius_s`; transport-vs-verify split |

NTP's `1.0 s` half-width leaves generous headroom over any real path — LAN
under 10 ms, WAN under 300 ms, geostationary satellite around 700 ms — so only
pathological or deliberately stalled servers are dropped.

Roughtime's `2.0 s` accommodates the customary signed `RADI` of 1 s plus
round-trip time. A tighter bound would reject honest servers on every round.

`max_radius_s` stays, but stops being the effective width bound. It is a check
on the *signed claim* — a cryptographically distinct assertion — while
`max_half_width_s` bounds the derived interval. This retires the fragile
`max_radius_s + timeout_s / 2` arithmetic that `roughtime_consensus.py`'s
module docstring already warns about, where raising a socket timeout configured
in another module silently widened the consensus bound.

Both bounds validate as finite and positive, raising `ConfigError` otherwise.
This is the lesson from the v0.1.7 re-review, where `max_radius_s <= 0`
admitted `inf` and `radius_s > inf` silently disabled the check.

`ntp_consensus_spread` and `roughtime_consensus_spread` are unchanged: still
the maximum absolute deviation of **any responder** from the consensus, so a
liar stays visible on the integrity channel even when correctly outvoted.

Servers dropped by the width bound are logged at WARNING and **not counted** on
any channel, matching the `max_radius_s` precedent — a slow link is not an
attack, and `roughtime_verify_failures` must keep meaning "cryptographic
failure" exactly.

### 4. Behavior change

`ntp_time_offset` and `roughtime_time_offset` values shift, from the region
midpoint to the median of survivors. For honest deployments the difference is
small but real, and it is a user-visible change for every existing multi-server
installation. It goes in the CHANGELOG.

Corroboration also converts some borderline-honest rounds into a consensus
error rather than a sample. That is availability traded for integrity, and it
is correct under the existing "No fabricated consensus" requirement — channel
silence is already handled by staleness detection — but it is a real change in
when the channel produces output.

## What this closes, and what it does not

Closed:

- **Attack 1, skew, among fixed survivors.** Once the survivor set is fixed,
  claimed precision cannot move the median further than the survivors' own
  offsets allow — it decides only whether a source counts, not how much.
- **Attack 2, bridging.** Closed at any gap width by corroboration. Verified:
  `0.3 s` and `0.06 s` gaps both correctly produce no consensus.

Not closed, and written into `openspec/specs/ntp-consensus/spec.md` and
`openspec/specs/roughtime-time/spec.md` rather than left only here (a whole-
branch review, recorded in `.superpowers/sdd/progress.md`, caught this the
same way the `+0.095` figure below was caught — by re-deriving against the
real code rather than trusting an earlier draft):

- **A minority of lying servers — even one — can determine the agreed offset
  when the honest servers declare differing precision, by evicting a precise
  honest server from the survivor set.** `marzullo()` returns the *tightest*
  max-count region, and survivors are those overlapping it. A liar placed
  near a *wide* honest server's edge can make `liar ∩ honest-wide` tighter
  than `honest-precise ∩ honest-wide`, evicting `honest-precise` from the
  survivor set entirely — its offset then plays no part in the median. This
  is a strict minority, not "half the survivors": one liar among two honest
  servers with different declared precision suffices. Verified against the
  implementation: `honest-lan(0.0, half 0.05)`, `honest-wan(0.0, half 0.50)`,
  `liar(0.95, half 0.50)`, quorum 2 → offset `0.475`, survivors
  `(honest-wan, liar)`, `honest-lan` evicted.

  The earlier draft of this section claimed 2 honest + 2 liars at offset
  0.19 / half 0.05 yields `+0.095`; that round is in fact *rejected*, because
  it held both honest half-widths equal, which makes eviction impossible by
  construction and was never re-derived against the final rule. Sweeping
  with equal honest half-widths is exactly the case that cannot manufacture
  this attack — heterogeneous honest precision is what enables it, and this
  collector's own recommendation to run "servers on diverse paths" produces
  exactly that.

  What actually holds, swept exhaustively against the implementation:

  - The achievable skew is bounded by **`min(max_half_s, the LARGEST honest
    half-width among the responders)`** — a *maximum* over honest
    half-widths, not a minimum. Measured exact: honest halves `[0.05, 0.3]`
    → `0.300`; `[0.05, 0.7]` → `0.700`; `[0.2, 0.4]` → `0.400`;
    `[0.01, 1.0]` → `1.000` (capped by `max_half_s`).
  - **When every honest server declares the same half-width, the attack does
    not work at all** — worst skew swept to exactly `0.000` for
    `[0.05, 0.05]`, `[0.1, 0.1]`, `[0.5, 0.5]`. There is then no tighter
    overlap for a liar to manufacture, so a coalition of half the survivors
    (holding honest precision equal) is still correctly bounded to the
    honest servers' shared half-width, as this section originally described
    — that half of the analysis was sound; only the strict-minority claim
    above it was not.

  This is a real, measured residual, not a reassuring gloss, and it is
  pinned by tests.
- **Even survivor counts** make the median the mean of the middle two, which
  a same-precision coalition of half the survivors can still exploit within
  the shared-half-width bound above.
- The design assumes an honest strict majority *among survivors*. A liar
  chooses whether to be a survivor, so it can always join — and, per the
  residual above, can sometimes remove an honest one too.

## Error handling

`agree()` returns `Agreement | None` and never raises — "no consensus" is a
return value, not an exception. `ConfigError` for a non-finite or non-positive
`max_half_width_s` is raised by each collector at construction, so a
misconfiguration fails at startup rather than on the first poll. Collectors keep their
current exception types and their existing `samples=` attachment on the raise
sites, so the runner's `getattr(exc, "samples", ())` ingestion is unaffected.

The transport-versus-verification distinction in `MultiRoughtimeCollector`
stays exactly as it is, including handler ordering — `RoughtimeTransportError`
must continue to be caught before the `RoughtimeError` base, or a network
outage is again counted as a cryptographic attack.

## Testing

PR #33's `TestUnboundedDelayResidual` asserts that the attacks *work*. This
change must turn those tests RED — that is the mechanism they were built for,
firing as designed — and they are then inverted to assert the fix.

- `agree()` unit tests: each gate in isolation, and the interaction where a
  source passes the width bound but fails corroboration.
- Attack 1 closed on both channels; attack 2 closed at wide and narrow gaps.
- Honest rounds pass all three gates unchanged, including two servers on slow
  links and the unanimity boundary (`min_agreement == n`).
- The documented residuals pinned as tests, so they cannot silently drift:
  the 50%-liar case and the even-survivor case.
- `ConfigError` for non-finite and non-positive `max_half_width_s`, on both
  collectors.
- Every existing consensus test still passes: `5.0`, `5.01` and `5.0` all
  survive the change to median-of-survivors.
- Each new test mutation-tested — mutate the implementation, confirm RED,
  restore — rather than asserted to be sensitive.

`cryptography` is not installed in CI, so any test touching Roughtime
verification injects a verifier or uses `pytest.importorskip` at the point of
use. Never a module-level skip: that silently deleted an entire CLI test module
in v0.1.7 and was only caught by the final review.

## Spec updates

- `openspec/specs/ntp-consensus/spec.md` — replace the
  `Unbounded round-trip delay leaves a false-consensus attack open`
  requirement added in PR #33 with one describing the three gates, and state
  the Byzantine bound explicitly.
- `openspec/specs/roughtime-time/spec.md` — rewrite the
  `RADI bound mitigates, but does not close, a false-quorum attack`
  requirement: it is now closed by corroboration, and `max_radius_s` is
  documented as a check on the signed claim rather than the width bound.
- `README.md` — the consensus description if it states the old guarantee.
- `CHANGELOG.md` — the behavior change, under Fixed.
