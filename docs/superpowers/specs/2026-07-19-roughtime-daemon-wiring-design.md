# Roughtime daemon wiring — design

**Status:** Approved (brainstorming)
**Target version:** 0.1.1
**Area:** Runner / `atri-sangam-run`

---

## Summary

Wire the existing Roughtime collector into the live monitor daemon
(`atri-sangam-run`) as an **opt-in** time channel, so a fixed site gets
cryptographically-verified network time (`roughtime_time_offset`) alongside GPS,
NTP, and WWVB — all feeding the same `DiscrepancyEngine`. Today Roughtime exists
only in the `atri-sangam-compare` demo; this closes the follow-up flagged in the
v0.1.0 release notes.

## Context

The daemon already has a clean, twice-repeated pattern for opt-in collectors
(NTP, WWVB):

1. **CLI** parses an opt-in flag and builds a collector, or `None` when the flag
   is absent.
2. **Monitor** accepts `<x>_collector=None`, and — only when it is set — spawns a
   dedicated poll-loop thread that calls `collect()` on an interval, ingests the
   returned `Sample`, and swallows transient collector errors with a
   `logger.warning` (staleness detection, not fabricated data, covers the gap).
3. **RunnerConfig** carries the poll interval with a positive-float validation.

`RoughtimeCollector` already matches the collector contract exactly
(`channel = CH_ROUGHTIME_TIME`, `collect() -> Sample`, raises
`CollectorTimeout` / `RoughtimeError` on failure). So this feature is almost
entirely wiring the third collector along the same path — no new engine or
detector logic.

## Key difference from NTP

An NTP server is usable from a hostname alone. A Roughtime server is **useless
without its long-term Ed25519 public key** — `RoughtimeClient(server,
public_key: bytes[32], *, port=2002, ...)` requires the 32-byte key, and the
client has **no trust-all fallback** by design. The CLI must therefore take the
key explicitly.

**Decision (approved): explicit flags, single server for 0.1.1.**
Trust anchors are supplied by the operator, never baked into the source (which
would go stale as server keys rotate) — consistent with the project's
"no fabricated data / no trust-all" stance.

## Design

### 1. CLI — `runner/cli.py`

New arguments:

| Flag | Type | Default | Notes |
|---|---|---|---|
| `--roughtime-server` | str | `None` | Hostname; **enables** the channel when set |
| `--roughtime-pubkey` | str | `None` | Base64 Ed25519 key; **required when** server is set |
| `--roughtime-port` | int | `2002` | UDP port |
| `--roughtime-poll-s` | float | `300.0` | Gentle cadence — Roughtime etiquette |

New builder `_build_roughtime_collector(server, pubkey_b64, port)`:

- `server is None` → return `None` (channel disabled).
- `server` set but `pubkey_b64` is `None` → raise `ConfigError`
  ("--roughtime-pubkey is required with --roughtime-server").
- Decode `pubkey_b64` as base64; on decode failure → `ConfigError`.
- Decoded key length ≠ 32 bytes → `ConfigError`.
- Return `RoughtimeCollector(RoughtimeClient(server, key, port=port))`.

The default Ed25519 verifier resolves lazily inside `RoughtimeClient.query()`
and raises `ConfigError` if the `[roughtime]` extra is absent. To **fail fast**
at startup rather than on the first poll, the builder resolves the verifier once
(`from .roughtime_ed25519 import default_verify; default_verify()`) and passes it
into the client, so a missing extra is caught before any thread is spawned.

### 2. Monitor — `runner/monitor.py`

Mirror the WWVB members exactly:

- Constructor param `roughtime_collector=None`; store as `self._roughtime`.
- `_roughtime_step()` — call `self._roughtime.collect()`, ingest the sample;
  catch `CollectorTimeout` / `RoughtimeError`, log a `warning`, return (staleness
  covers the gap).
- `_roughtime_loop()` — `while not self._stop`: step, then
  `self._stop.wait(self._config.roughtime_poll_s)`.
- In `start()`, append a `threading.Thread(target=self._roughtime_loop,
  name="roughtime", daemon=True)` **only when** `self._roughtime is not None`.

### 3. Config — `runner/config.py`

Add `roughtime_poll_s: float = 300.0`; include it in the existing
positive-float validation loop.

## Error handling

| Condition | Behavior | Where |
|---|---|---|
| No `--roughtime-server` | Channel off; no thread | CLI/Monitor |
| Server without pubkey | `ConfigError`, startup | CLI builder |
| Bad base64 / key ≠ 32 bytes | `ConfigError`, startup | CLI builder |
| `[roughtime]` extra absent | `ConfigError`, startup (fail fast) | CLI builder |
| Query timeout / verify failure (runtime) | `logger.warning`; staleness covers it | Monitor step |

No fabricated readings on any failure path — a failed poll goes silent and is
caught by staleness, exactly like NTP and WWVB.

## Testing

Mirror the existing WWVB/NTP runner tests, using an injected fake client
(no network):

- **Enabled** → the `roughtime` thread is spawned and a sample lands in the
  engine (fake collector returns a known `Sample`).
- **Disabled** (no flag) → no `roughtime` thread; no channel.
- **Server without pubkey** → `ConfigError`.
- **Bad pubkey** (not base64 / wrong length) → `ConfigError`.
- **Transient query error** → `_roughtime_step` logs a warning and does not
  crash the loop; no sample ingested.

CLI arg parsing is covered where the existing NTP/WWVB CLI tests live.

## Docs

- **README** "Running as a service": add the `--roughtime-server` +
  `--roughtime-pubkey` example; remove the "daemon `--roughtime-server` CLI
  wiring is a follow-up" caveat from the Roughtime line and the Roadmap.
- **CHANGELOG**: add a `0.1.1` section with this feature.

## Out of scope (defer)

- **Multiple Roughtime servers / consensus** (Marzullo across servers, like
  multi-NTP) — single server for 0.1.1; the config-file provisioning route is
  the natural extension when this is wanted.
- Named-server registry / bundled trust anchors.
- Any change to the engine, detectors, or store.

## Design commitments honored

- **Opt-in, stdlib-core.** Off unless the flag is passed; Ed25519 verification
  lives behind the `[roughtime]` extra, resolved at startup.
- **No fabricated data.** Failed polls raise typed exceptions; staleness covers
  the silence.
- **Everything injectable.** The client/collector are constructor params, so the
  daemon tests stay deterministic and offline via a fake client.
- **Explicit trust.** The server's public key is operator-supplied, never
  hardcoded.
