# Comparable Systems — the PNT Integrity Landscape

*Competitive and ecosystem analysis for Atri Sangam. Compiled July 2026;
this space moves quickly, so treat product claims as of that date.*

Atri Sangam is a fixed-site, open-source GPS/PNT integrity monitor: it
cross-checks GPS against independent references (NTP, local-clock holdover,
celestial prediction) and raises alarms with full provenance. The systems
below solve neighboring versions of that problem. They organize into six
layers, from inside the receiver outward.

## 1. Receiver-embedded integrity

Detection built into the GNSS receiver itself.

- **RAIM / ARAIM** — the aviation-standard approach: consistency-check
  redundant satellites against each other inside the receiver. Decades old,
  now multi-constellation (ARAIM).
- **Septentrio AIM+** — anti-jamming/anti-spoofing built into Septentrio
  receivers by default: signal authentication, plausibility and
  multi-frequency/multi-constellation consistency checks, with tiered
  protection levels.
- **u-blox and NovAtel/Hexagon** — spoofing/jamming indicator flags,
  interference toolkits, and anti-jam antennas (GAJT) at the receiver edge.

**Structural limitation of this layer:** the receiver is judging the very
signals that may be lying to it. Atri Sangam's premise — adjudicating
against references *outside* the GNSS system — is the complement, not a
substitute. These receiver flags are excellent future *input channels* for
the engine (e.g., C/N0 uniformity, AGC).

## 2. GNSS "firewalls" — inline protection appliances

The closest commercial relatives to Atri Sangam's mission.

- **Microchip BlueSky GNSS Firewall** — the flagship. A programmable
  anomaly detector for suspicious time/position inconsistencies sits at its
  core; it validates GNSS subframes against data-validation rules and
  installs as an overlay between existing antennas and downstream systems.
  SkyWire adds cross-site time verification between dispersed clocks;
  atomic-clock options ride out 30+ days of GNSS denial. Managed via
  TimePictra; marketed against IEEE P1952 resilience Level 5. Threat-rule
  updates come via subscription.
- **Safran (ex-Orolia) BroadShield** — interference/spoofing detection
  embedded in resilient time servers (SecureSync/VersaSync families),
  paired with holdover oscillators.
- **VIAVI (Jackson Labs)** — resilient timing modules and simulators for
  the same buyer.

**Pattern:** proprietary hardware appliances sold to critical-infrastructure
operators — anomaly detection + holdover + management dashboard. Atri
Sangam is architecturally the same idea as open, auditable software.

## 3. Distributed monitoring networks

Fleets of probes feeding centralized analysis.

- **GPSPATRON (GP-Probe + GP-Cloud)** — the purest example: three-channel
  probes stream raw GNSS measurements to a cloud that runs real-time
  anomaly detection/classification (sub-3-second spoofing detection claimed
  across GPS/GLONASS/Galileo/BeiDou). Distributed probes plus TDOA
  geolocate interference sources; the in-line DIN-rail probe auto-isolates
  the downstream receiver with an RF switch when spoofing is detected.
  GP-Cloud also ingests third-party receivers via NMEA/RTCM/SBF.
- **Academic low-cost probes** — Stanford/CU-Boulder monitors built from a
  u-blox F9 + Raspberry Pi watching AGC, C/N0, and spectral power, and
  flagging discrepancies between per-constellation position solutions.
  Recognizably Atri Sangam's Tier-0 philosophy.
- **STRIKE3 (EU, 2016–2019)** — standardized international interference
  monitoring network and threat database; the institutional ancestor of
  this layer.
- **Spaceborne RFI monitoring** — research prototypes hosting jamming/
  spoofing detection payloads on LEO nanosatellites; commercial RF-mapping
  constellations (e.g., HawkEye 360) in the same spirit.

## 4. Crowdsourced observability

- **GPSJam.org** — maps jamming worldwide from integrity fields in ADS-B
  aircraft transponder data. Free and public; even vendors cite it to
  illustrate regional disruption (noting aircraft at altitude *understate*
  ground conditions).
- **Flightradar24 GPS jamming map** — similar live view.

**Limitation:** observational and regional — it tells you an area is being
jammed, not that *your* site's timing is compromised. Complementary
context feed, not a competitor.

## 5. Alternative PNT sources (what you fail over to)

Adjacent rather than competing: independent references a monitor can
consume as channels.

- **Satelles STL** — time/location from LEO satellites; NIST found it
  highly consistent with UTC, including deep indoors.
- **NextNav TerraPoiNT** — terrestrial metro-transmitter network;
  demonstrated sub-50 ns timing in GPS-denied urban settings for DHS.
- **Locata** — terrestrial positioning; arguably the top performer in the
  EU JRC evaluation.
- **eLoran** — repeatedly revived as national backup; US DoD is developing
  a deployable eLoran system, with strong interest in East Asia, the
  Baltic, and the Eastern Mediterranean.
- **White Rabbit / PTP** — fiber-based sub-ns time distribution;
  signals-of-opportunity research (Starlink/Iridium) rounds out the field.

**Key institutional finding:** the US DOT Volpe demonstration tested eleven
technologies and found only three ready to deliver both timing and
position (Satelles, NextNav, PhasorLab); both US and EU reports concluded
no single technology replaces GNSS and recommended a **layered portfolio of
independent sources** — which is institutional language for a sangam.

## 6. Open-source and time-infrastructure neighbors

Where Atri Sangam's actual competitive gap lives — and it is sparse.

- **chrony / ntpd** — contain the closest algorithmic ancestor: NTP's
  selection/clustering algorithms (descended from Marzullo's intersection
  algorithm) vote among time sources and discard "falsetickers." Time-only,
  buried in a daemon, no explainable alarms or provenance.
- **Lady Heather** — beloved open tool for monitoring GPS-disciplined
  oscillators; single-receiver visualization, not multi-channel integrity.
- **OCP Time Appliance Project (Meta)** — open Time Card hardware and Open
  Time Server designs for GNSS+atomic time serving; serving time, not
  adjudicating integrity.
- **GNSS-SDR** — open software-defined receiver for signal-level analysis;
  a potential deep-inspection channel, not a monitor.
- **gpsd** — transport and parsing, no integrity layer.

## Comparison matrix

Ratings: Strong / Adequate / Weak / Absent, honest as of July 2026.

| Capability | Atri Sangam | BlueSky Firewall | GPSPATRON | Septentrio AIM+ | chrony/ntpd | GPSJam |
|---|---|---|---|---|---|---|
| Cross-source integrity (non-GNSS refs) | Strong | Strong | Adequate | Weak | Adequate (time only) | Absent |
| Slow-walk (drift) detection | Strong (CUSUM) | Strong | Strong | Adequate | Adequate | Absent |
| Signal/RF-level detection | Absent | Strong | Strong | Strong | Absent | Absent |
| Explainable alarm provenance | Strong | Adequate | Adequate | Weak | Weak | n/a |
| Attack simulation / red-team tooling | Strong | Weak | Adequate (GP-Jammer) | Weak | Absent | Absent |
| Open source / auditable logic | Strong | Absent | Absent | Absent | Strong | Adequate |
| Hardware protection (RF switch, holdover HW) | Absent | Strong | Strong | Strong | Absent | Absent |
| Deployment cost | pip install | $$$$ | $$$ | $$ (in receiver) | Free | Free |

## Positioning

Using the standard template: *for operators of fixed GNSS-dependent
installations who need to know when GPS is lying, Atri Sangam is an
open-source integrity monitor that adjudicates GPS against independent
references with explainable, auditable detection logic. Unlike proprietary
GNSS firewalls, every threshold, detector, and decision can be inspected,
tested, and red-teamed by the user.*

- **Unclaimed position it occupies:** auditable, open integrity
  monitoring. For a *trust* product, inspectable detection logic is a real
  differentiator, and nobody ships an open, multi-channel, cross-source
  integrity monitor with attack simulation and provenance.
- **Crowded position to avoid:** "GPS backup." That fight belongs to
  Satelles/NextNav/eLoran; Atri Sangam consumes those, it doesn't compete
  with them.

## Opportunities

1. **Speak the industry's language while staying open:** publish detection
   performance against simulated attack profiles mapped to IEEE P1952
   resilience levels; eventually replay recorded JammerTest (Norway)
   profiles through the simulator.
2. **Consume, don't compete:** STL, eLoran, WWVB, and receiver integrity
   flags (C/N0 uniformity, AGC) are all future *channels*. Every new
   alternative-PNT source makes the sangam more valuable.
3. **The chrony gap:** generalize NTP-style source voting beyond time, with
   provenance — no open project does this.
4. **Community deployment network:** many cheap open probes feeding shared
   maps (the GPSJam ethos, at ground level).

## Threats

- A vendor (Microchip, GPSPATRON) open-sourcing a monitoring layer would
  compress the differentiation; their signal/RF-level detection is a moat
  Atri Sangam cannot cross without SDR hardware channels.
- Receiver-embedded integrity keeps improving; if receivers expose rich,
  trustworthy integrity telemetry, a pure software monitor must integrate
  it or look thin.
- Galileo OSNMA and future authenticated signals (GPS Chimera) reduce —
  but don't eliminate — the spoofing surface; jamming and outage detection
  remain untouched by authentication.

## Strategic implications

- **Differentiate on:** openness/auditability, explainable provenance,
  red-team simulation, channel extensibility, zero-dependency core.
- **Achieve parity on:** slow-walk detection quality (done: CUSUM),
  staleness/outage handling (done), dashboarding (starter done, keep
  investing).
- **Deprioritize:** RF/signal-level detection hardware, holdover hardware,
  and anything that turns the project into an appliance business.
- **Monitor:** IEEE P1952 adoption, JammerTest datasets, OSNMA rollout,
  receiver integrity telemetry APIs, and any open-sourcing moves by the
  appliance vendors.

## Sources

- Microchip BlueSky GNSS Firewall product pages and launch materials
  (microchip.com, chronos.uk, prnewswire.com)
- GPSPATRON product portfolio, white paper, and GP-Probe pages
  (gpspatron.com, cyntony.com)
- Septentrio AIM+ anti-spoofing overview (septentrio.com)
- GPS World "Innovation" column: low-cost GNSS interference monitoring
  (Stanford/CU-Boulder, gpsworld.com)
- US DOT Volpe complementary-PNT demonstration coverage; EU JRC DEFIS
  evaluation coverage (insidegnss.com, gpsworld.com)
- NIST STL/UTC consistency and NextNav DHS demonstration coverage
  (nextnav.com, gpsworld.com)
- NTIA "Inventory of PNT Solutions" (ntia.gov, 2025) on eLoran plans
- FAA GNSS Interference Resource Guide (faa.gov, 2026)
- LEO-hosted GNSS RFI monitoring prototype literature (PMC)
