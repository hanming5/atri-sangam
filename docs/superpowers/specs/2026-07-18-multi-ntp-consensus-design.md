# Multi-NTP Consensus Channel — Design

**Status:** Approved (brainstorming complete, all decisions settled). Pending: `writing-plans` → TDD implementation. Not yet implemented.
**Date:** 2026-07-18
**Prereq:** SNTP anti-spoof fix already merged (`be19c81`). Existing `SntpClient` / `NtpCollector` in `collectors/ntp.py`; channels are plain strings in `models.py`.

## Goal

Turn the single-server NTP channel into a **Byzantine-tolerant consensus channel**: poll several NTP servers on diverse network paths, agree a robust offset that a minority of lying or malfunctioning servers cannot skew, and expose the *inter-server disagreement* as a second integrity signal. This escapes the GPS failure domain (network time is independent of GPS) and, via quorum, resists a single spoofed/compromised NTP source. Closes the "run several against different servers" advice that currently has no code behind it.

## Decisions (settled)

1. **Consensus algorithm — Marzullo / interval intersection (NTP-style selection).** Each responding server yields a confidence interval `[offset − delay/2, offset + delay/2]` (delay = round-trip time, already computed; `delay/2` ≈ one-way uncertainty). A sweep over interval endpoints finds the largest set of mutually-overlapping intervals; if that set is smaller than the quorum, the round fails. Otherwise the consensus offset is the **midpoint of the intersection** of the agreeing set. This is what ntpd/chrony do — it rejects "falsetickers" even when they sit adjacent to the true cluster, and it uses `delay` as a confidence weight for free.

2. **Disagreement is its own channel.** Emit two samples per successful round:
   - `ntp_time_offset` (reuse `CH_NTP_TIME`) = the **consensus offset** vs local clock. Drops straight into the existing engine/store/dashboard wiring — single-server users unaffected; you swap `NtpCollector` → `MultiNtpCollector` at construction time and nothing downstream changes.
   - `ntp_consensus_spread` (new `CH_NTP_SPREAD`) = **`max |offset_i − consensus|` over all responding servers**, in seconds. Normally ~milliseconds; a falseticker (or a slow coordinated spoof of a subset) makes it spike — the step/cusum detectors catch it *before* it can flip the majority. Native-unit residual, consistent with the `Sample` model.

3. **Sequential polling (v1).** Query each `SntpClient` one at a time. Worst-case latency is N × timeout, acceptable for small N and keeps the collector trivial + tests fully deterministic. Concurrency is a later optimization, out of scope for v1.

4. **Quorum default = strict majority** `⌊N/2⌋ + 1`, configurable. Must be `≥ 2` and `≤ N` (fail-loud in config). With N = 2 the default is 2 (both must agree — you cannot tell which of two lies), which is the correct conservative behavior.

## Architecture

New file `src/atri_sangam/collectors/ntp_consensus.py`. `SntpClient` and `NtpCollector` are **unchanged**.

- **`marzullo(intervals, quorum) -> Interval | None`** — pure function. Input: list of `(lo, hi)`. Output: the tightest interval agreed by `≥ quorum` sources, else `None`. Zero I/O → exhaustively unit-testable. Ties in overlap count resolve to the **tightest** interval.
- **`ConsensusConfig`** — frozen dataclass, fail-loud `__post_init__`: `min_agreement: int` (default computed as strict majority when built from a client list; validated `2 ≤ min_agreement ≤ n`).
- **`MultiNtpCollector`** — composes `clients: list[SntpClient]`. `collect()`:
  1. Query each client sequentially; catch per-server `CollectorTimeout` / `NtpQueryError`, log, drop that server from this round's pool.
  2. Build intervals from the responders, run `marzullo(..., min_agreement)`.
  3. If no quorum interval → raise `NtpConsensusError`. **No fabricated sample** — staleness covers the gap.
  4. Else compute `consensus = midpoint(interval)` and `spread = max|offset_i − consensus|` over all responders. Return **both** samples (`ntp_time_offset`, `ntp_consensus_spread`) atomically — a round yields both or raises.
  - Mirrors `NtpCollector` shape: injectable `time_func`, `channel`-style constants.

**Interfaces already verified in-code:**
- `SntpClient.query() -> NtpResult(offset_s, delay_s, server)` (`collectors/ntp.py`).
- `NtpCollector.collect() -> Sample` (`collectors/ntp.py:174`) — the shape `MultiNtpCollector` mirrors.
- Channels are plain strings, extensible without touching the package (`models.py:16`).

## Data flow

```
[SntpClient × N] → NtpResult(offset, delay) each
      → intervals [offset − delay/2, offset + delay/2]
      → marzullo(intervals, quorum)
          ├─ no quorum → raise NtpConsensusError (staleness covers it)
          └─ interval  → consensus = midpoint
                         spread    = max|offsetᵢ − consensus|
      → Sample(ntp_time_offset,      t, consensus)  → engine (existing wiring)
      → Sample(ntp_consensus_spread, t, spread)     → engine (new channel)
```

## Error handling (No-fabricated-data preserved)

- Per-server `CollectorTimeout` / `NtpQueryError` are caught, logged, and the server is dropped from the round. One dead server never wedges the rest.
- Quorum not met (too few responders, or responders fail to intersect) → raise **`NtpConsensusError`** (new typed exception in `exceptions.py`). Propagates like every other collector failure; the engine's staleness detector — not a placeholder sample — handles the outage.
- Both samples are emitted together or the round raises; never one without the other.

## Testing (TDD, specs-as-contracts)

- New `openspec/specs/ntp-consensus/spec.md` — requirements + GIVEN/WHEN/THEN scenarios mirroring the existing `ntp-time/spec.md` style.
- New `tests/test_ntp_consensus.py`:
  - **`marzullo()` unit table:** unanimous agreement; one falseticker rejected; sub-quorum → `None`; tie → tightest interval; exact-boundary overlaps.
  - **`MultiNtpCollector`** with fake clients (reuse existing fake-socket fixtures):
    - all servers agree → consensus ≈ true offset, spread ≈ 0, both samples emitted.
    - one liar within N > quorum → correct consensus, liar excluded, `spread` spikes, both samples still emitted.
    - sub-quorum responders → `NtpConsensusError`, **no sample produced**.
    - per-server failure is logged and dropped, round still succeeds if quorum holds.
  - All offline, deterministic — injectable clients + clock.

## Files to add / change

- **Add:** `collectors/ntp_consensus.py`, `openspec/specs/ntp-consensus/spec.md`, `tests/test_ntp_consensus.py`.
- **Modify:** `models.py` (+ `CH_NTP_SPREAD = "ntp_consensus_spread"`), `exceptions.py` (+ `NtpConsensusError`), `README.md` (consensus usage note + wiring `MultiNtpCollector`).

## Out of scope (v1)

- Concurrent polling (documented as a later optimization).
- Roughtime / cellular NITZ channels (separate future channels; this design is NTP-only).
- Auto-discovery / dynamic server lists — the client list is constructed by the operator.

## Related

- Landscape / motivation: the multi-NTP consensus is the highest-value no-hardware integrity channel identified in the hardware reference (Tier 2 "genuinely independent references").
