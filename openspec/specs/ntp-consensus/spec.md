# ntp-consensus Specification

## Purpose

Turn several independent NTP servers into a time channel whose agreed
`ntp_time_offset` a minority of lying servers cannot pull outside the range
the honest *counted* servers reported, and expose inter-server disagreement
as `ntp_consensus_spread`. Every responder that passes the interval-width
bound is counted equally, so claimed precision buys nothing, and the agreed
value must be corroborated by a quorum of servers whose own intervals contain
it.

## Requirements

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

### Requirement: Disagreement channel

The system SHALL emit, alongside the consensus sample, an
`ntp_consensus_spread` sample equal to the maximum absolute deviation of any
responding server from the consensus, in seconds.

#### Scenario: Spread spikes on disagreement

- **GIVEN** the falseticker round above
- **WHEN** the consensus round runs
- **THEN** an `ntp_consensus_spread` sample of ~55 s is emitted

### Requirement: Quorum and configuration

The system SHALL require at least two servers and a quorum in the range
`[2, server_count]`, defaulting to a strict majority `count // 2 + 1`, and
SHALL raise `ConfigError` for out-of-range configuration.

#### Scenario: Fewer than two servers is rejected

- **GIVEN** a single SNTP client
- **WHEN** a `MultiNtpCollector` is constructed
- **THEN** `ConfigError` is raised

### Requirement: No fabricated consensus

The system SHALL raise `NtpConsensusError` when fewer than the quorum of
servers respond, or when the responders fail to agree, and SHALL NOT emit a
placeholder sample — channel silence is handled by staleness detection.

#### Scenario: No agreement produces no sample

- **GIVEN** three servers whose offsets do not overlap within their intervals
- **WHEN** a consensus round runs with quorum 2
- **THEN** `NtpConsensusError` is raised and no sample is produced

### Requirement: Agreement requires corroboration

The system SHALL agree an offset in three steps: drop any server whose
offset is not a number or whose interval half-width `delay_s / 2` is outside
`[0, max_half_width_s]` (default 1.0 s, configurable, `ConfigError` if not
finite and positive); take the **median of every remaining server's own
reported offset** as the agreed value; and require that value to lie inside
at least the quorum of those servers' intervals, endpoints included. If the
last check fails the round SHALL produce no sample.

A server's half-width is *measured* round-trip time, which anyone able to pace
its replies controls. It therefore decides only whether a server is counted,
never how much it counts: answering quickly must not out-vote a server on a
slow link. Corroboration additionally denies a server that bridges two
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

### Requirement: A minority cannot move the offset outside the honest range

Given the offset agreed by the three-step process in `Agreement requires
corroboration`, a **strict minority** of lying servers among the **counted**
servers — those that passed the interval-width bound — can move the agreed
offset only **within the range of values the honest counted servers
reported**, and cannot push it outside that range however extreme the lie.
If the width bound drops an honest server, the remaining honest servers may
no longer be a majority of those counted, and the guarantee weakens
accordingly.

There is deliberately **no survivor-selection step**. Selecting a subset by
interval overlap allowed a lying server to choose which honest servers were
heard, because a server chooses its own interval and overlap count follows
from it. Counting every server past the width bound removes that lever, and
the median gives each server exactly one vote regardless of the precision it
claims.

This guarantee is on **correctness**, not **availability**. A strict
minority cannot move the offset outside the honest range, but a single
lying server can still deny the round: dragging the median off the honest
servers' own intervals fails corroboration, and no sample is produced. That
failure is closed — never a wrong value — and is covered by staleness
detection like any other missing round.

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
