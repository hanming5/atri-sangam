# ntp-consensus Specification

## Purpose

Turn several independent NTP servers into a time channel that agrees a robust
`ntp_time_offset` and exposes inter-server disagreement as
`ntp_consensus_spread`. A server's claimed precision no longer decides how
much a surviving server counts, and the agreed value must be corroborated by
a quorum of servers that vouch for it — but claimed precision still decides
*which* servers survive, and a minority of lying servers can determine the
agreed offset when the honest servers declare differing precision. See the
requirement below for the measured bound.

## Requirements

### Requirement: Marzullo consensus offset

The system SHALL build a `[offset - delay/2, offset + delay/2]` interval per
responding server and intersect them by Marzullo to select the set of
servers that agree — the tightest region overlapped by at least the
configured quorum of servers — so that a falseticker whose interval misses
that region is excluded. Marzullo selects the survivors; it does not supply
the agreed value. The agreed offset is determined as described under
"Agreement requires corroboration" below.

#### Scenario: A falseticker is excluded

- **GIVEN** three servers reporting offsets near 5 s and one reporting 60 s
- **WHEN** a consensus round runs with quorum 3
- **THEN** the consensus offset is ~5 s and the 60 s server is excluded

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

### Requirement: Survivorship, not a strict-minority bound, decides the skew

The system does **not** guarantee that a strict minority of lying servers is
out-voted. Claimed precision no longer decides how much a surviving server
counts — but it still decides **which** servers survive, and only survivors
are counted. A liar claiming a tight interval near a wide honest server's
edge can make its own overlap with the tightest-count region tighter than
that honest server's, evicting the precise honest server from the survivor
set. The median is then taken over the remaining survivors, so the liar's
claimed value can dominate it, and corroboration still passes because the
remaining survivors' intervals do contain the result. A strict minority of
lying servers — even a single one — can determine the agreed offset this way,
provided the honest servers among the responders declare **differing**
precision.

The achievable skew is bounded by `min(max_half_width_s, the largest honest
half-width among the responders)` — a maximum over honest half-widths, not a
minimum — and is **zero when every honest server declares the same
half-width**, because there is then no tighter overlap for a liar to
manufacture. Heterogeneous honest precision is what enables the attack, and
running servers on diverse paths, which this collector's own docstring
recommends for redundancy, produces exactly that.

This is the Byzantine bound. It is stated here, with its limit measured rather
than asserted, because this specification has twice overstated the guarantee.

#### Scenario: A strict minority is out-voted

- **GIVEN** three honest servers at 0 s over a 0.4 s delay
- **AND** one lying server at 0.2 s claiming a 0.2 s delay
- **WHEN** a consensus round runs with quorum 3
- **THEN** the consensus offset is 0 s

#### Scenario: A liar evicts a precise honest server when honest precision differs

- **GIVEN** one honest server at 0 s on a 0.10 s delay and one at 0 s on a 1.00 s delay
- **AND** one lying server at 0.95 s on a 1.00 s delay
- **WHEN** a consensus round runs with quorum 2
- **THEN** the consensus offset is 0.475 s, because the precise honest server is
  excluded from the survivor set and the median is taken over the remaining two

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
