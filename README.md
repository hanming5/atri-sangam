# Atri Sangam

*The assembly that notices when the sky goes dark.*

**Fixed-site GPS/PNT integrity monitoring.** Atri Sangam cross-checks what
your GPS receiver reports against independent references — NTP, local-clock
holdover, and celestial prediction — and raises explainable alarms when the
numbers stop agreeing: jamming, spoofing, or plain outage.

## The name

> यं वै सूर्यं स्वर्भानुस्तमसाविध्यदासुरः ।
> अत्रयस्तमन्वविन्दन्नह्यन्ये अशक्नुवन् ॥
>
> *The sun, whom the Asura Svarbhānu had enveloped with darkness,*
> *the Atris recovered; no others were able.*
>
> — Rig Veda 5.40.9

**Atri** (अत्रि) is the Vedic sage whose clan the Rig Veda credits with
recovering the Sun during the eclipse of Svarbhanu — the ones who understood
what was happening when the sky's most trusted reference suddenly went dark,
and knew it would return. The hymn is among the oldest surviving records of
a solar eclipse anywhere; it *observes* one, and makes no attempt to predict
it. Note that 5.40.9 says **अत्रयः**, *atrayaḥ* — plural. Not one sage but
the Atris, together. The preceding verse credits the recovery to a *fourth*
invocation, तुरीयेण ब्रह्मणा, after three had not resolved it.

**Sangam** (சங்கம்) is confluence and assembly: rivers meeting, and the
classical Tamil academies where independent voices reached consensus by
collective judgment.

The two halves say the same thing. This system is a sangam of independent
channels — GPS, NTP, Roughtime, local-clock holdover, celestial prediction —
deliberating over what the sky and the clocks are really saying, on the
principle the verse already states: no single reference recovers the truth
alone.

Atri Sangam does not replace GPS precision (GPS is nanoseconds; radio time
is milliseconds; celestial observation is seconds). Its mission is
**detecting and surviving GPS anomalies** at a fixed installation whose
antenna position has been surveyed once and is thereafter treated as truth.

## How it works

```
[GPS receiver: NMEA RMC/GGA] ──► gps_time_offset ────┐   residual streams
                             └──► gps_position_error ─┤
[SNTP client (RFC 4330)] ───────► ntp_time_offset ────┤
[Local clock holdover model] ───► holdover_residual ──┼──► DiscrepancyEngine
[Solar predictor + sensor*] ────► solar_elev_residual ┘      │        │
                                                   step + CUSUM    staleness
             * optional hardware                        │        │
                                                        ▼        ▼
                                          [SQLite store] ◄── [Alarms w/ provenance]
                                                        │
                                                        ▼
                                          [Dash dashboard: health pills,
                                           residual strips, event log]
```

The full channel set, including the opt-in independent-time references
(NTP consensus, WWVB radio, cryptographic Roughtime) the daemon can wire in:

```mermaid
flowchart LR
    GPS[GPS receiver<br/>NMEA RMC/GGA/GSV] --> gto[gps_time_offset]
    GPS --> gpe[gps_position_error]
    GPS --> cn0["&lt;constellation&gt;_cn0_spread<br/>(gps, glonass, …)"]
    HOLD[Local clock<br/>holdover model] --> hr[holdover_residual]
    SOLAR[Solar predictor<br/>+ sensor*] --> ser[solar_elevation_residual]

    NTP["NTP client(s)<br/>1 = single · ≥2 = consensus*"] --> nto[ntp_time_offset]
    NTP -.->|≥2 servers| ncs[ntp_consensus_spread]
    WWVB[WWVB edge capture*] --> wto[wwvb_time_offset]
    RT["Roughtime client(s)*<br/>Ed25519-verified<br/>1 = single · ≥2 = consensus*"] --> rto[roughtime_time_offset]
    RT -.->|≥2 servers| rcs[roughtime_consensus_spread]
    RT -.->|≥2 servers| rvf[roughtime_verify_failures]

    gto & gpe & cn0 & hr & ser & nto & ncs & wto & rto & rcs & rvf --> ENG{{DiscrepancyEngine}}
    ENG --> STEP[step]
    ENG --> CUSUM[cusum]
    ENG --> STALE[staleness]
    STEP & CUSUM & STALE --> ALARM[Alarms w/ provenance]
    ENG --> DB[(SQLite store<br/>WAL)]
    ALARM --> DB
    DB -->|read-only| DASH[atri-sangam-dashboard<br/>health pills · residual strips · event log]

    linkStyle default stroke-width:1px
```

`*` = opt-in: NTP consensus needs `--ntp-server` twice or more, WWVB needs
`--wwvb-edge-source`, Roughtime needs `--roughtime-server` + `--roughtime-pubkey`
(twice or more of each, paired by position, enables Roughtime consensus too),
and the solar sensor is optional hardware. Omit them all for an air-gapped site.

Three detector layers, because attacks come in three flavors:

| Layer       | Catches                                | Mechanism                       |
| ----------- | -------------------------------------- | ------------------------------- |
| `step`      | Jumps — crude spoofing, glitches       | per-sample threshold            |
| `cusum`     | Slow walks — sophisticated spoofing    | two-sided tabular CUSUM         |
| `staleness` | Silence — jamming, outage, dead cable  | per-channel max sample age      |

Every alarm carries provenance — channel, detector, value, threshold — so an
operator sees an explainable event, not an opaque red light.

Beyond cross-referencing independent clocks, one family of channels reads the
GPS signal itself: **`<constellation>_cn0_spread`** (e.g. `gps_cn0_spread`,
`glonass_cn0_spread`) is the std-dev of per-satellite C/N₀ across a constellation
(from GSV sentences). Genuine sky signals fade with elevation, so a healthy sky
has a wide spread; a simulator/spoofer transmits every channel at equal power,
collapsing the spread toward zero — the collapse trips step + CUSUM. Each
constellation is judged independently, so a spoof that flattens one (GPS) alarms
while another (GLONASS) stays healthy.

## Quickstart

```bash
pip install -e .[dev]          # core is stdlib-only; dev adds pytest
pytest                          # full suite, all against simulated/mock data

atri-sangam-demo --scenario time_walk      # slow spoof → CUSUM alarms
atri-sangam-demo --scenario position_jump  # 100 m jump → step alarm
atri-sangam-demo --scenario dropout        # jamming → staleness alarms
atri-sangam-demo --scenario cn0_uniform    # uniform C/N₀ → gps_cn0_spread alarms
atri-sangam-demo --scenario clean          # healthy GPS → zero alarms

# Two-stream proof (no hardware): simulated GPS vs an independent NTP channel.
# Under a spoof, gps_time_offset diverges and alarms while ntp_time_offset holds
# flat — the second stream catches what GPS can't vouch for.
atri-sangam-compare --scenario time_walk   # GPS diverges, NTP holds → caught
atri-sangam-compare --scenario clean       # both streams clean

pip install -e .[dashboard]
python -m atri_sangam.dashboard.app --scenario time_walk   # demo over a simulation
```

## Running as a service

Turn the library into a long-running monitor with `atri-sangam-run`:

```bash
# Simulated source (no hardware) — smoke-test the daemon:
atri-sangam-run --source sim --scenario time_walk --lat 51.4779 --lon -0.0015
#   The simulated source runs in REAL TIME under the daemon, so --sim-duration 60
#   takes 60 seconds and a clean scenario raises no anomaly alarms — which is what
#   makes it a usable smoke test. Use `atri-sangam-demo` for a fast replay.

# Real receiver via gpsd (recommended, stdlib-only):
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> --db /var/lib/atri-sangam/db.sqlite

# Direct serial (needs the [serial] extra):
pip install -e .[serial]
atri-sangam-run --source serial --serial-port /dev/ttyUSB0 --lat <LAT> --lon <LON>

# Add the WWVB radio-time channel (opt-in). A tiny capture backend writes
# "<timestamp> <0|1>" edge records (1 = carrier reduced) to a FIFO; point the
# monitor at it:
mkfifo /run/wwvb.edges          # your GPIO/serial capture script appends records here
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> --wwvb-edge-source /run/wwvb.edges

# ...or read the module's envelope pin directly off a GPIO line (no bridge
# script). Needs the [gpio] extra (libgpiod v2); works on any SBC, not just Pi.
pip install -e .[gpio]
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> \
    --wwvb-gpio-chip /dev/gpiochip0 --wwvb-gpio-line 17   # add --wwvb-gpio-invert if needed

# Add an independent NTP time channel (opt-in). Two or more servers turn on
# Byzantine consensus: a minority of lying servers cannot pull the agreed
# offset outside the range the honest counted servers reported, and
# disagreement is flagged. --ntp-max-half-width-s bounds how wide a server's
# measured interval may be (default: 1.0 s).
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> \
    --ntp-server pool.ntp.org --ntp-server time.nist.gov --ntp-server time.cloudflare.com

# Add the Roughtime channel (opt-in): cryptographically-verified network time.
# Needs the server's long-term Ed25519 public key (base64) — no trust-all
# fallback. Requires the [roughtime] extra.
pip install -e .[roughtime]
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> \
    --roughtime-server roughtime.cloudflare.com \
    --roughtime-pubkey gD63hSj3ScS+wuOeGrubXlq35N1c5Lby/S+T7MNTjxo=

# Two or more Roughtime servers turn the channel into Byzantine consensus
# (majority vote + disagreement/verification-failure channels), the same idea
# as multi-NTP above. --roughtime-server and --roughtime-pubkey are both
# repeatable and pair by position; HOST:PORT overrides --roughtime-port for
# just that server; --roughtime-min-agreement sets the quorum (default: strict
# majority); --roughtime-max-half-width-s bounds how wide a server's derived
# interval may be (default: 2.0 s).
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> \
    --roughtime-server roughtime.cloudflare.com \
    --roughtime-pubkey gD63hSj3ScS+wuOeGrubXlq35N1c5Lby/S+T7MNTjxo= \
    --roughtime-server roughtime2.example.org:2003 \
    --roughtime-pubkey <second-server-base64-pubkey> \
    --roughtime-min-agreement 2
```

Both channels bound how wide a server's interval may be — the *measured*
round-trip interval for NTP (`--ntp-max-half-width-s`, default 1.0) and the
*derived* interval, containing the server's signed `RADI`, for Roughtime
(`--roughtime-max-half-width-s`, default 2.0). Servers past the bound are
dropped with a WARNING and counted nowhere, which is what stops one server
widening its interval until it bridges
two honest servers that disagree. Raise it only if a legitimately slow path —
a satellite or congested cellular backhaul — is silencing the channel, and
know that raising it widens that reach proportionally.

`--roughtime-max-radius-s` (default 10.0) bounds the server's *signed* RADI
uncertainty. A server must clear **both** bounds, so raising
`--roughtime-max-half-width-s` alone cannot rescue a server whose **signed
radius** exceeds 10 s — that one needs both raised. A merely *slow* server
needs only the width bound: it also covers `rtt / 2`, which this bound never
sees.

The monitor runs one thread per source/collector behind a single lock, derives
holdover from the GPS time offset, and persists samples + alarms to a pluggable
store. **NTP is opt-in:** pass `--ntp-server HOST` (repeat it) to enable the
network time channel — omit it entirely for an air-gapped site. A sample systemd
unit is at `src/atri_sangam/runner/deploy/atri-sangam.service`.

**Persistence backend.** SQLite is the default (`--db`), stdlib-only and ideal
for an air-gapped site. For a larger or multi-node deployment, persist to
TimescaleDB instead (samples/alarms as hypertables) — needs the `[timescale]`
extra:

```bash
pip install -e .[timescale]
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> \
    --store timescale --dsn "postgresql://user:pass@host:5432/atri"
# point the dashboard at the same database:
atri-sangam-dashboard --store timescale --dsn "postgresql://user:pass@host:5432/atri"
```

**Roughtime (cryptographically-verified network time)** is available as a third
stream in the `atri-sangam-compare` demo, verifying Ed25519 signatures and Merkle
proofs — immunity to network MITM. Requires the `[roughtime]` extra:
```bash
pip install -e .[roughtime]
atri-sangam-compare --scenario time_walk   # GPS diverges, NTP + Roughtime hold
```
The daemon exposes it live via `--roughtime-server` + `--roughtime-pubkey`
(repeatable — two or more of each enables Byzantine consensus, same as NTP).

### Watching live data

Point the dashboard at the daemon's database to watch the real, live streams
(not a simulation). It opens the file **read-only**, so it never disturbs the
writer; the daemon runs its store in WAL so reader and writer never contend.

```bash
pip install -e .[dashboard]
atri-sangam-run --source gpsd --lat <LAT> --lon <LON> --db live.db &   # writes
atri-sangam-dashboard --db live.db --name <SITE>                       # views
#   -> http://localhost:8050  (--port / --refresh-ms / --window-s to taste)
```

The dashboard shows the daemon's **own** verdict and settings, not its own
re-derivation. The headline is a single number — how long since GPS last agreed
with the assembly of independent references — above a plot of GPS against the
**consensus band** those references span. A healthy site draws a hairline; a
spoof fans it open, or pushes GPS outside it. With no independent reference
configured the plot says so rather than drawing GPS alone.

Below, one strip per channel on a shared time axis and a shared crosshair,
grouped so no plot carries two units. Each carries the threshold band the daemon
actually enforced, centred on that channel's target, which is not always zero
(C/N₀ spread targets 6 dB-Hz). A channel that has gone silent has its gap
shaded, and alarm markers are shaped by the detector that fired, so the three
layers never rely on colour. `--window-s` bounds how much history is read and
plotted, 900 s by default.

A channel's pill returns to green once it has been quiet for `alarm_clear_s` —
`alarm` means *alarmed recently*, not *alarmed ever*, so the display tracks the
site's current state rather than accumulating history. The event log and the
cumulative alarm count keep that history.

### The public demo

`atri-sangam-export-demo --out <dir>` renders the dashboard to standalone HTML —
one page per simulator scenario, sharing a single self-hosted `plotly.min.js`,
with no server. Hover, zoom and the shared crosshair all work from the static
files; only live polling is absent, which a finished replay never needed.

An `index.html` listing the replays is written alongside them. Pass
`--no-index` when the destination site renders its own landing page at that
path — mambakkam.net does, and an exported index would replace it.

`--json` writes `<scenario>.json` instead of HTML, for a site that draws the
replay itself: the series, the thresholds the daemon actually applied, each
channel's documentation and the detector rules, so the site states no number of
its own. Sample times are seconds before the end of the replay. This mode needs
no charting library and so runs without the `[dashboard]` extra.

The demo replay adds honest NTP and Roughtime references so the consensus band
has something to bound: a hairline on a clean run, fanning open under a spoof.
Every page states that it is a recorded replay of simulated data.

## Deploying at your own site

1. **Survey your antenna.** Average a day of fixes from a healthy receiver
   (or use a known benchmark). Put the result in a `SiteConfig`.
2. **Feed real NMEA.** `GpsSampleFactory.samples_from_rmc(sentence, time.time())`
   for each sentence from your serial port / gpsd — the factory is a pure
   transformer, so wiring it to any transport is a few lines.
3. **Add NTP.** `SntpClient("pool.ntp.org")` + `NtpCollector` gives you a
   single network time channel. For spoof resistance, wire several clients
   into a `MultiNtpCollector`: it agrees the offset as the median of every
   server that passes the interval-width bound, so a minority of lying
   servers cannot pull it outside the range the honest counted servers
   reported, and emits an `ntp_consensus_spread` integrity channel so
   disagreement is flagged even when a round still reaches quorum.
4. **Tune thresholds.** Defaults are sane for a consumer receiver with open
   sky; use the simulator to red-team your own settings:
   a `TimeWalk(rate_s_per_s=...)` you care about should alarm, `Clean()`
   should not.

## Attack scenario simulator

The simulator triples as mock test data, demo driver, and red-team tool.
Deterministic by seed — the same scenario always produces byte-identical
NMEA streams.

```python
from atri_sangam.simulators.nmea_sim import NmeaSimulator, TimeWalk

sim = NmeaSimulator(site, start_time, seed=42)
for frame in sim.frames(600, TimeWalk(rate_s_per_s=0.001, begin_at_s=60)):
    ...  # frame.rmc / frame.gga / frame.true_unix_time
```

## Design commitments

- **Stdlib-only core.** The monitor must run in exactly the degraded,
  possibly air-gapped environments it exists for. Dash/Plotly are an
  optional extra.
- **No fabricated data.** Failed collectors raise typed exceptions
  (`CollectorTimeout`, `NtpQueryError`, ...); silence is then caught by
  staleness detection. A monitor that invents readings is worse than none.
- **Everything injectable.** Sockets, clocks, and stores are constructor
  parameters, so the entire test suite is deterministic and offline.
- **Specs are contracts.** Behavior is specified in `openspec/specs/` and
  the acceptance tests mirror those scenarios one for one.

## Roadmap

- WWVB (60 kHz) receiver channel — auditable time-code **decoder + `wwvb_time_offset`
  channel implemented** (`collectors/wwvb.py`); **edge-record source + `--wwvb-edge-source`
  CLI wiring implemented**; native GPIO backend remains a thin user script
- Roughtime network time channel — cryptographically-verified time via Ed25519 **`roughtime_time_offset`
  channel + RFC-compliant codec implemented** (`collectors/roughtime*.py`); **third stream in `atri-sangam-compare` implemented**; daemon `--roughtime-server` CLI wiring **implemented**;
  **multi-server Byzantine consensus implemented** (`--roughtime-server` repeated, `roughtime_consensus_spread` + `roughtime_verify_failures`)
- Sun-sensor / camera channel wired to the included solar predictor
- Star-tracker channel for nighttime time+position recovery
- ~~gpsd/pyserial runner service and systemd unit~~ — implemented as `atri-sangam-run`
- C/N₀ uniformity analysis from GSV sentences (a spoofing tell)
- TimescaleDB store behind the same interface

## Landscape

How Atri Sangam relates to GNSS firewalls (Microchip BlueSky),
distributed monitors (GPSPATRON), receiver-embedded integrity (RAIM,
Septentrio AIM+), alternative PNT (Satelles STL, NextNav, eLoran), and
open-source neighbors (chrony, Lady Heather): see
[docs/comparable-systems.md](docs/comparable-systems.md).

## Changelog

Release history is in [CHANGELOG.md](CHANGELOG.md), which is the source of
truth for the current version — `pyproject.toml` carries the authoritative
number.

## License

MIT — see [LICENSE](LICENSE).
