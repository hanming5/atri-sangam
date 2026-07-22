# Closing the survivor-eviction residual — design

**Date:** 2026-07-22
**Status:** approved

## Problem

PR #34 closed two false-consensus attacks and documented a third it did not
close. This design closes that one.

`agree()` selects survivors by Marzullo intersection — the sources whose
interval overlaps the region of maximum overlap — and takes the median of the
survivors' offsets. The median is robust to a strict minority. **The selection
is not.**

A lying server chooses its own interval, so it can shape which region wins.
Two forms, both measured against the shipped code:

**Tie-break eviction.** With honest servers of differing precision, a liar
placed near a wide honest server's edge makes `liar ∩ honest-wide` tighter than
`honest-tight ∩ honest-wide`. `marzullo()` prefers the tightest of the
max-count regions, so the precise honest server is evicted. Three servers at
stock defaults — `honest(0.0, delay 0.10)`, `honest(0.0, delay 1.00)`,
`liar(0.95, delay 1.00)` — yield `ntp_time_offset = 0.475` while both honest
servers reported `0.0`.

**Strictly-higher-count eviction.** Worse, and the reason a tie-break fix is
not enough. Two liars can build a region with *strictly greater* overlap that
excludes a precise honest server:

```
H0   offset +0.00  half 0.01   [-0.010, +0.010]   <- most precise honest
H1   offset +0.00  half 1.00   [-1.000, +1.000]
H2   offset +0.00  half 0.02   [-0.020, +0.020]
L0   offset +1.01  half 1.00   [+0.012, +2.013]
L1   offset +1.01  half 1.00   [+0.012, +2.013]

max-count region = [0.012, 0.020], count 4 -> survivors H1, H2, L0, L1
```

The liars place their left edge just inside `H2` and just outside `H0`. Count 4
beats the honest region's 3. There is no tie to break. Consensus `+0.506`.

The root cause is general: **any rule that selects by overlap count lets an
attacker manufacture the winning set.** Widening the survivor set to every
tied max-count region was prototyped and rejected — it fixes the first form and
leaves the second at `0.506`.

## Goal

Remove the attacker's influence over which sources are counted, without
reducing availability and without weakening what PR #34 achieved.

## Non-goals

- Iterating survivor selection to a fixed point. Prototyped: it rejects **11.7%
  of honest rounds** that succeed today, worse than the single-pass variant's
  10.8%. Requiring the candidate to sit inside a source's interval before that
  source may vote is too strict — honest intervals all contain the true offset,
  but the median of honest *reported* offsets need not fall inside the tightest
  of them.
- Running `marzullo()` as a cross-check and alarming when it disagrees with the
  new rule. Appealing — the disagreement is itself evidence of interval
  shaping — but it is a new channel with new thresholds and an unknown
  false-positive rate on honest WAN jitter. Its own piece of work.
- Removing `marzullo()`. It has been a public import path from
  `ntp_consensus` since v0.1.0.
- Exposing `max_half_width_s` on the CLI. Unchanged from PR #34, still
  deliberate, still disclosed in the CHANGELOG.

## Design

### 1. `agree()` drops survivor selection

```python
def agree(sources, quorum, max_half_s) -> Agreement | None:
    kept = [s for s in sources if s.offset == s.offset and 0.0 <= s.half <= max_half_s]
    if len(kept) < quorum:
        return None
    offset = median([s.offset for s in kept])
    backers = [s for s in kept if s.interval.lo <= offset <= s.interval.hi]
    if len(backers) < quorum:
        return None
    return Agreement(offset, tuple(b.label for b in backers), tuple(k.label for k in kept))
```

Three steps: the width gate, the median, corroboration. The width gate and
corroboration are exactly as shipped. What goes is the intersection and the
survivor set it produced.

The median now runs over **everyone who passed the width gate**, so there is no
selection step left for an attacker to shape. A liar still contributes one
value to the median — and one value is all it gets, which is the property the
median already guarantees.

Corroboration is unchanged and still load-bearing: it is what rejects a
bridging server, because the value such a server manufactures lands inside
neither honest interval.

### 2. `Agreement` carries who vouched

`region` has no referent once there is no intersection, and `survivors` no
longer names anything. Both are discarded by both collectors today — the
branch review flagged that, along with `Source.label` being write-only for
sources that were kept.

```python
@dataclass(frozen=True, slots=True)
class Agreement:
    offset: float
    backers: tuple[str, ...]   # servers whose own interval vouches for the offset
    counted: tuple[str, ...]   # servers that passed the width gate and entered the median
```

Both collectors log `backers` at DEBUG on a successful round. That answers the
question an operator actually asks when a value looks wrong — *which servers
stood behind this?* — and retires the write-only-label finding rather than
leaving it as permanent dead weight.

### 3. `marzullo()` stays, and says so

`marzullo()` and `Interval` remain exported from `consensus.py` and re-exported
from `ntp_consensus.py`. All seven `marzullo()` tests keep passing unchanged.
Its docstring gains a note that it no longer decides the consensus offset, that
`agree()` is the entry point, and why: interval intersection selects by overlap
count, and overlap count is attacker-shapable when sources choose their own
widths.

`Interval` is still used — corroboration is expressed in terms of it.

## What this guarantees

Measured against the implementation, not argued:

| scenario | shipped | proposed |
|---|---|---|
| eviction, 1 liar, honest halves `[0.01, 1.0]` | 1.000 | **0.000** |
| eviction, 1 liar, honest halves `[0.05, 0.5]` | 0.500 | **0.000** |
| eviction, 2 liars of 5 | 0.506 | **0.000** |
| eviction, 2 liars, honest `[0.01, 1.0, 0.02, 0.5]` | 0.750 | **0.000** |
| bridging, any gap width | closed | closed |
| honest rounds rejected that succeed today | — | **0 of 20,000** |

The guarantee becomes statable in one sentence:

> A strict minority of lying servers **among the counted sources** can move the
> agreed offset only within the range the honest counted sources reported.

Found during Task 1 review and corrected here: the qualifier is load-bearing.
The width bound decides who is counted, so if it drops an *honest* source the
remaining honest sources may no longer be a majority of those counted. Measured
counterexample — `H0(0.1703, 0.9)`, `H1(-0.3272, 1.5)`, `L0(1.9675, 1.0)` at
`quorum=2, max_half_s=1.0`: `H1` is dropped for width, `kept` is `{H0, L0}`,
and the offset is `+1.0689` — 0.90 s outside what the honest servers reported.
One liar of three responders. Not a regression; the shipped rule returns the
same value. But the guarantee is over the counted set, not the responders, and
must be stated that way.

A falseticker at 60 s, 6 s or 5.5 s all produce `5.020` against an honest span
of `[5.000, 5.020]` — capped by the honest values however extreme the lie. That
is the median's Byzantine property, now unmediated by a selection step an
attacker could bend.

It replaces a guarantee this project has stated wrongly twice with one that is
both stronger and cheaper to verify.

## Behaviour change

`ntp_time_offset` and `roughtime_time_offset` shift again — the second shift in
one unreleased cycle, and the CHANGELOG must say so plainly rather than
implying a single change.

On honest rounds the value is **identical**: 0 of 20,000 simulated rounds
differed, and none were rejected. It changes only when a falseticker is
present, and then only within the honest span — e.g. `5.010` becomes `5.020`
where the honest servers reported `5.000` and `5.020`.

`Agreement.region` and `Agreement.survivors` are removed. Neither is read
anywhere outside `consensus.py`, so no caller breaks.

## Error handling

`agree()` still returns `Agreement | None` and never raises. Both collectors
keep their exception types, their `samples=` attachment, and — on the Roughtime
side — the transport-versus-verification handler ordering, which must stay
intact or a network outage is again counted as a cryptographic attack.

The two failure paths remain distinguishable: too few sources past the width
gate, and too few backers. PR #34's message rewrite already distinguishes
"responded" from "passed the guards"; that wording carries over with `counted`
in place of the survivor count.

## Testing

- **The residual test inverts.** `test_a_liar_can_evict_a_precise_honest_server`
  currently asserts the attack succeeds at `+0.475`. This fix must turn it RED.
  That mechanism has fired twice on this branch and is the point of writing
  residual tests as assertions rather than comments.
- Both eviction forms pinned at `0.000`, including the two-liar
  strictly-higher-count case with its exact interval layout.
- The falseticker-within-honest-span property, asserted for liars at several
  distances to show the cap does not depend on how far the lie reaches.
- A liveness regression guard: a seeded sweep of honest rounds asserting none
  are rejected.
- Every existing consensus test passes unchanged, including all seven
  `marzullo()` tests and `test_identical_honest_precision_admits_no_skew`.
- Mutation testing targets the property, not the tests: delete the corroboration
  gate; take the median over `backers` instead of `kept`; drop the width gate.
  Each must turn a named test RED. Mutations that survive are reported as
  findings — across PR #34, eleven survived a green suite and every one was a
  real gap.

`cryptography` is not installed in CI, so Roughtime tests must keep running via
their pre-built `RoughtimeResult` fakes. Never a module-level `importorskip`.

## Spec updates

- `openspec/specs/ntp-consensus/spec.md` — replace `Requirement: Survivorship,
  not a strict-minority bound, decides the skew` with the corrected guarantee,
  and rewrite `Requirement: Marzullo consensus offset`, which no longer
  describes how the offset is chosen.
- `openspec/specs/roughtime-time/spec.md` — the same two changes.
- `README.md`, `CHANGELOG.md` — the guarantee and the second value shift.
- `mambakkam-net` work page — currently describes the eviction residual as open
  (PR #89). Separate repo; note it, do not edit it from here.
