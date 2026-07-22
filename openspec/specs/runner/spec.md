# runner Specification

## Purpose

Run the library as a long-lived monitor: continuously ingest NMEA from an
injectable source, poll the opt-in independent time references (NTP — single or
consensus, WWVB radio, cryptographic Roughtime) and update holdover, sweep for
stale channels, feed everything into the `DiscrepancyEngine`, and persist to
SQLite — all thread-safe and testable offline against the simulator.

## Requirements

### Requirement: Injectable NMEA sources

The system SHALL define an `NmeaSource` protocol (`lines()`, `close()`) with a
stdlib `SimulatorSource` and `GpsdSource`, and an optional `SerialSource` that
lazy-imports `pyserial` (the `[serial]` extra) and raises `ConfigError` when it
is absent. The core SHALL NOT import any third-party module at load time.

#### Scenario: Serial source without pyserial fails loudly

- **GIVEN** `pyserial` is not installed and no serial handle is injected
- **WHEN** a `SerialSource` is read
- **THEN** `ConfigError` is raised

### Requirement: Single-lock thread safety

The system SHALL guard every engine and store access with one `threading.Lock`
and open the store with `check_same_thread=False`, so writes from any thread
are serialized and safe.

#### Scenario: Cross-thread store write succeeds

- **GIVEN** a `SqliteStore`
- **WHEN** a sample is written from a thread other than its creator
- **THEN** the write succeeds and is queryable

### Requirement: No fabricated data

The runner SHALL log and skip a failing source line or NTP poll rather than
synthesizing a sample; channel silence is left to staleness detection.

#### Scenario: Bad NMEA line is dropped

- **GIVEN** a malformed NMEA line
- **WHEN** the NMEA step processes it
- **THEN** no sample is ingested and no exception propagates

### Requirement: Holdover residual precedes model update

The runner SHALL compute the holdover residual against the model as it stands
*before* incorporating the new GPS time offset, so a jump surfaces before it
pollutes the drift fit.

#### Scenario: Time-walk spoof raises alarms end to end

- **GIVEN** a finite `SimulatorSource` running a growing time-walk spoof
- **WHEN** the `Monitor` drains it
- **THEN** alarms on `gps_time_offset` are persisted to the store

### Requirement: Opt-in NTP channel by server count

The runner SHALL enable the NTP channel only when one or more `--ntp-server`
hosts are supplied: zero servers leaves NTP disabled (air-gapped), exactly one
uses a single `NtpCollector`, and two or more use a `MultiNtpCollector`
(Byzantine consensus). `--ntp-max-half-width-s` sets the upper bound on a
server's interval half-width, `delay_s / 2` (default 1.0 s); servers past it
are dropped with a WARNING and counted on no channel. With two or more
servers, an out-of-range `--ntp-min-agreement`, and a `--ntp-max-half-width-s`
that is not a finite positive number, SHALL each raise `ConfigError`; with
fewer than two servers both flags are accepted but have no effect, since
`--ntp-min-agreement` and `--ntp-max-half-width-s` are only meaningful for a
`MultiNtpCollector`.

#### Scenario: Two or more servers select consensus

- **GIVEN** `--ntp-server` supplied twice or more
- **WHEN** the monitor is built
- **THEN** its NTP collector is a `MultiNtpCollector`

#### Scenario: No server leaves NTP off

- **GIVEN** no `--ntp-server` argument
- **WHEN** the monitor is built
- **THEN** no NTP collector is wired and the NTP thread does not start

#### Scenario: A raised width bound admits a slow server

- **GIVEN** three NTP servers, one of them on a 3.0 s round-trip delay
- **WHEN** the runner is started with `--ntp-max-half-width-s 2.0`
- **THEN** all three are counted in the consensus, where the 1.0 s default
  would have dropped the slow one with a WARNING

#### Scenario: An invalid width bound fails at startup

- **GIVEN** two NTP servers
- **WHEN** the runner is started with `--ntp-max-half-width-s 0`
- **THEN** `ConfigError` is raised before any polling begins

### Requirement: Opt-in WWVB radio-time channel

The runner SHALL enable the WWVB channel only when `--wwvb-edge-source PATH` is
supplied, wiring a `WwvbCollector` over an `EdgeRecordSource` that reads
`<timestamp> <0|1>` envelope-edge records from the path. A path that does not
exist SHALL raise `ConfigError` at startup; omitting the flag leaves the channel
disabled.

#### Scenario: Missing edge-source path fails loudly

- **GIVEN** `--wwvb-edge-source` pointing at a nonexistent path
- **WHEN** the monitor is built
- **THEN** `ConfigError` is raised

#### Scenario: No edge source leaves WWVB off

- **GIVEN** no `--wwvb-edge-source` argument
- **WHEN** the monitor is built
- **THEN** no WWVB collector is wired

### Requirement: Opt-in Roughtime channel by server count, paired by position

The runner SHALL enable the cryptographically-verified Roughtime channel only
when one or more `--roughtime-server` entries are supplied: zero leaves the
channel disabled (air-gapped), exactly one uses a single `RoughtimeCollector`,
and two or more use a `MultiRoughtimeCollector` (Byzantine consensus).
`--roughtime-server` and `--roughtime-pubkey` are both repeatable and SHALL
pair by position — the Nth `--roughtime-server` uses the Nth
`--roughtime-pubkey` — there is no trust-all fallback. Each server entry
accepts `HOST[:PORT]`; an explicit `:PORT` overrides `--roughtime-port`
(default 2002) for that server only. `--roughtime-min-agreement` sets the
consensus quorum (default: strict majority; meaningful only with two or more
servers). `--roughtime-max-half-width-s` sets the upper bound on a server's
derived interval half-width, `radius_s + rtt / 2` (default 2.0 s, sized for
the customary 1 s signed `RADI`); servers past it are dropped with a WARNING
and are NOT counted as verification failures. A server's signed `radius_s` is
separately capped at `max_radius_s` (default 10.0 s, no CLI flag), and that
check runs before the half-width check; a server signing a radius past it is
dropped with a different WARNING regardless of `--roughtime-max-half-width-s`,
so raising the flag past roughly `max_radius_s + rtt / 2` buys nothing.
`--roughtime-poll-s` (default 300) tunes the poll interval.
Configuration errors SHALL fail fast at startup, never mid-run: a
`--roughtime-server`/`--roughtime-pubkey` count mismatch, a key that is not
valid base64 or does not decode to 32 bytes, an unparseable `:PORT` suffix,
and a missing `[roughtime]` extra (the Ed25519 verifier) SHALL each raise
`ConfigError` regardless of server count. With two or more servers, an
out-of-range `--roughtime-min-agreement`, and a `--roughtime-max-half-width-s`
that is not a finite positive number, SHALL each additionally raise
`ConfigError`; with fewer than two servers both flags are accepted but have
no effect, since `--roughtime-min-agreement` and `--roughtime-max-half-width-s`
are only meaningful for a `MultiRoughtimeCollector`.

#### Scenario: Two or more servers select consensus

- **GIVEN** `--roughtime-server` supplied twice or more, each with a
  correspondingly-positioned `--roughtime-pubkey`
- **WHEN** the monitor is built
- **THEN** its Roughtime collector is a `MultiRoughtimeCollector`

#### Scenario: One server selects the single collector

- **GIVEN** exactly one `--roughtime-server` / `--roughtime-pubkey` pair
- **WHEN** the monitor is built
- **THEN** its Roughtime collector is a `RoughtimeCollector`

#### Scenario: Mismatched server/key counts fail fast

- **GIVEN** `--roughtime-server` supplied twice but `--roughtime-pubkey`
  supplied once
- **WHEN** the monitor is built
- **THEN** `ConfigError` is raised

#### Scenario: Malformed public key fails fast

- **GIVEN** `--roughtime-server` with a `--roughtime-pubkey` that is not valid
  base64 or does not decode to 32 bytes
- **WHEN** the monitor is built
- **THEN** `ConfigError` is raised

#### Scenario: Unparseable port fails fast

- **GIVEN** a `--roughtime-server` entry whose `:PORT` suffix is not an
  integer
- **WHEN** the monitor is built
- **THEN** `ConfigError` is raised

#### Scenario: HOST:PORT overrides the default port

- **GIVEN** `--roughtime-server host.example:2003` and `--roughtime-port 2002`
- **WHEN** the monitor is built
- **THEN** the client built for that server queries port 2003, not 2002

#### Scenario: No server leaves Roughtime off

- **GIVEN** no `--roughtime-server` argument
- **WHEN** the monitor is built
- **THEN** no Roughtime collector is wired and the Roughtime thread does not start

#### Scenario: A raised width bound admits a slow server

- **GIVEN** three Roughtime servers, one of them signing a 3.0 s `RADI` whose
  derived half-width exceeds the 2.0 s default
- **WHEN** the runner is started with `--roughtime-max-half-width-s 4.0`
- **THEN** all three are counted in the consensus, where the 2.0 s default
  would have dropped the wide one with a WARNING

#### Scenario: An invalid width bound fails at startup

- **GIVEN** two Roughtime servers
- **WHEN** the runner starts with `--roughtime-max-half-width-s 0`
- **THEN** `ConfigError` is raised before any polling begins

### Requirement: The simulator source replays in real time for the daemon

When the daemon runs against the simulator source, the source SHALL emit frames
in real time — wall-clock elapsed tracking simulated elapsed — because the
daemon stamps samples with the wall clock and an unpaced replay would make
GPS-reported time race ahead of local time until every channel alarms. Pacing
SHALL apply to silent frames as well, so a simulated outage costs real time and
staleness fires for the reason the scenario exercises. Pacing SHALL be optional
and default to off, so offline tests and the demo path stay fast.

#### Scenario: A clean simulated run raises no anomaly alarms

- **GIVEN** the daemon running against the simulator source on the clean scenario
- **WHEN** the replay completes
- **THEN** no `step` or `cusum` alarms are raised

#### Scenario: A simulated outage costs real time

- **GIVEN** a paced simulator source whose scenario contains a dropout
- **WHEN** its frames are emitted
- **THEN** the silent frames are paced like any other frame

#### Scenario: Pacing is off by default

- **GIVEN** a simulator source constructed without pacing
- **WHEN** its frames are emitted
- **THEN** it never sleeps
