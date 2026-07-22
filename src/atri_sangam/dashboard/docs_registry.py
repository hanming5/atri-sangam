"""What each channel means, where its number comes from, and how it is computed.

Every formula here was read out of the implementation, with the source location
recorded beside it, so a reader can check the page against the code rather than
trusting it. Thresholds are deliberately absent: the daemon publishes those and
viewers read them from the store, so duplicating them here would create a second
copy that can drift.

Plotly-free, like :mod:`~atri_sangam.dashboard.figures` and
:mod:`~atri_sangam.dashboard.palette`, so it is testable without the
``[dashboard]`` extra.

Spec: ``docs/superpowers/specs/2026-07-21-demo-page-layout-design.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

CN0_SUFFIX = "_cn0_spread"


@dataclass(frozen=True, slots=True)
class ChannelDoc:
    """Reader-facing documentation for one measurement channel.

    Attributes:
        variable: Channel name and its unit.
        source: Where the number physically comes from.
        description: What it means, and what makes it move.
        formula: How it is computed, as implemented.
    """

    variable: str
    source: str
    description: str
    formula: str


CHANNEL_DOCS: Mapping[str, ChannelDoc] = {
    "gps_time_offset": ChannelDoc(
        variable="gps_time_offset — seconds",
        source="The time field of each $GPRMC sentence, against the receiving "
               "host's own clock.",
        description="How far GPS-reported UTC sits from local time. A time "
                    "spoof drags this away while the independent references "
                    "stay put — which is the disagreement the monitor exists "
                    "to notice.",
        formula="gps_time_offset = gps_utc − local_unix_time   "
                "(collectors/gps.py:54)",
    ),
    "gps_position_error": ChannelDoc(
        variable="gps_position_error — metres",
        source="The latitude/longitude of each $GPRMC fix, against the site's "
               "surveyed antenna position.",
        description="Distance between where the receiver says it is and where "
                    "it actually is. The antenna does not move, so anything "
                    "but noise here is the fix being wrong.",
        formula="gps_position_error = haversine_m(fix, surveyed_site)   "
                "(collectors/gps.py:55, geo.py:10)",
    ),
    "ntp_time_offset": ChannelDoc(
        variable="ntp_time_offset — seconds",
        source="An SNTP exchange with one or more network time servers "
               "(RFC 4330). With two or more, a median consensus corroborated "
               "by a quorum.",
        description="Network time minus local time — a reference that does not "
                    "come from the sky. A GPS spoofer would also have to own "
                    "the network to move this.",
        formula="offset = ((t2 − t1) + (t3 − t4)) / 2   "
                "(collectors/ntp.py:153)",
    ),
    "ntp_consensus_spread": ChannelDoc(
        variable="ntp_consensus_spread — seconds",
        source="The offsets reported by every configured NTP server in one "
               "polling round.",
        description="How far apart the time servers are. Small means they "
                    "agree; large means at least one is lying or broken, and "
                    "the consensus itself is less trustworthy.",
        formula="spread = max(abs(offsetᵢ − consensus))   "
                "(collectors/ntp_consensus.py:111)",
    ),
    "roughtime_time_offset": ChannelDoc(
        variable="roughtime_time_offset — seconds",
        source="A Roughtime server's signed response, verified with Ed25519 "
               "and a Merkle inclusion proof for our nonce.",
        description="Cryptographically verified time minus local time. An "
                    "attacker cannot forge this without the server's private "
                    "key, which is what separates it from plain NTP.",
        formula="roughtime_time_offset = verified_midpoint − local_unix_time   "
                "(collectors/roughtime.py)",
    ),
    "roughtime_consensus_spread": ChannelDoc(
        variable="roughtime_consensus_spread — seconds",
        source="The midpoints reported by every configured Roughtime server "
               "in one round.",
        description="Disagreement among cryptographically verified clocks. "
                    "Each is individually authentic, so a wide spread means "
                    "one authentic server is wrong.",
        formula="spread = max(abs(midpointᵢ − consensus))   "
                "(collectors/consensus.py, shared Marzullo core)",
    ),
    "roughtime_verify_failures": ChannelDoc(
        variable="roughtime_verify_failures — count",
        source="Responses in one round that failed signature or Merkle-proof "
               "verification.",
        description="A count, not a residual. Anything above zero means a "
                    "response claiming to be signed time was not — which is "
                    "an attack signature, not noise.",
        formula="count of responses failing Ed25519 or Merkle verification",
    ),
    "wwvb_time_offset": ChannelDoc(
        variable="wwvb_time_offset — seconds",
        source="The NIST WWVB 60 kHz time code, decoded from receiver "
               "envelope edges.",
        description="Terrestrial radio time minus local time. It needs no "
                    "network at all, so it survives exactly the conditions "
                    "that take NTP and Roughtime away.",
        formula="wwvb_time_offset = decoded_wwvb_utc − local_unix_time",
    ),
    "holdover_residual": ChannelDoc(
        variable="holdover_residual — seconds",
        source="The local oscillator's own drift model, fitted to recent GPS "
               "time offsets and then asked to predict the current one.",
        description="Observed minus predicted. The oscillator drifts "
                    "predictably; a manipulation that tracks nothing physical "
                    "shows up as the model and reality parting company.",
        formula="holdover_residual = observed_offset − predict(t)   "
                "(collectors/holdover.py:74)",
    ),
    "solar_elevation_residual": ChannelDoc(
        variable="solar_elevation_residual — degrees",
        source="A sun sensor, against the solar elevation predicted for the "
               "surveyed site and the current time.",
        description="Observed minus predicted sun angle. Roadmap: the "
                    "predictor exists and is tested, but no collector feeds "
                    "this channel in the daemon yet.",
        formula="solar_elevation_residual = observed_elevation − "
                "solar_position(site, t)",
    ),
    CN0_SUFFIX: ChannelDoc(
        variable="<constellation>_cn0_spread — dB-Hz",
        source="The per-satellite carrier-to-noise values in each $GPGSV "
               "cycle, one channel per constellation.",
        description="Spread of signal strength across the satellites in view. "
                    "A real sky fades with elevation, so healthy spread is "
                    "wide; a simulator transmitting every channel at equal "
                    "power collapses it toward zero.",
        formula="cn0_spread = pstdev(per-satellite C/N₀)   "
                "(collectors/cn0.py:106)",
    ),
}


# name, rule, source location — shared by every strip.
DETECTOR_DOCS: tuple[tuple[str, str, str], ...] = (
    ("step",
     "alarm when abs(x − target) > threshold",
     "discrepancy/step.py:31"),
    ("cusum",
     "S⁺ = max(0, S⁺ + (x − target − k)); S⁻ = max(0, S⁻ + (target − x − k)); "
     "alarm when max(S⁺, S⁻) > h, then reset",
     "discrepancy/cusum.py:55-58"),
    ("staleness",
     "alarm when now − last_sample.timestamp > max_sample_age_s",
     "discrepancy/engine.py:126"),
)


# term, expansion, what it means here
TERMS: tuple[tuple[str, str, str], ...] = (
    ("GNSS", "Global Navigation Satellite System",
     "The family of constellations — GPS, GLONASS, Galileo, BeiDou. This "
     "monitor watches whichever ones the receiver reports."),
    ("PNT", "Positioning, Navigation and Timing",
     "What a GNSS receiver provides, and what this system checks for "
     "integrity. Most infrastructure depends on the T more than the PN."),
    ("NMEA 0183", "National Marine Electronics Association standard 0183",
     "The sentence format a receiver speaks. Each line is one record with a "
     "checksum, capped at 82 characters."),
    ("RMC / GGA / GSV",
     "Recommended Minimum / Global positioning fix / Satellites in View",
     "The three sentence types read here: fix and time, fix quality, and "
     "per-satellite signal strength."),
    ("C/N₀", "Carrier-to-Noise density ratio",
     "Per-satellite signal strength in dB-Hz. Its spread across satellites is "
     "a spoofing tell."),
    ("CUSUM", "Cumulative Sum control chart",
     "A detector that accumulates small deviations, so a drift too gradual to "
     "trip a threshold still gets caught."),
    ("SNTP / NTP", "(Simple) Network Time Protocol",
     "Time over the network, RFC 4330. Independent of the sky, but not of the "
     "network."),
    ("Roughtime", "—",
     "Cryptographically signed time: an Ed25519 signature over a response "
     "that includes a Merkle proof for the nonce we sent."),
    ("WWVB", "NIST radio station WWVB, 60 kHz",
     "A terrestrial time broadcast. Needs no network, so it survives outages "
     "that remove every other reference."),
    ("Holdover", "—",
     "The local oscillator's own drift model, used to predict what the clock "
     "should be doing without any external reference."),
    ("Marzullo", "Marzullo's algorithm",
     "Interval intersection: the region the largest number of sources agree "
     "on. Retained in code as a public export, but no longer decides the "
     "consensus offset — a lying server could shape which honest servers "
     "were heard by choosing its own interval. The offset is now the "
     "median of every source past a width bound, corroborated by a quorum."),
)


def doc_for(channel: str) -> ChannelDoc:
    """Documentation for a channel, resolving the C/N0 family by suffix.

    Mirrors :meth:`~atri_sangam.config.MonitorConfig.detector_for`: an exact
    entry wins, then any ``*_cn0_spread`` channel falls back to the shared C/N0
    entry, so a new constellation needs no new documentation.

    Raises:
        KeyError: The channel has no documentation. Raising beats rendering an
            empty panel, which would look like the channel had nothing to say.
    """
    exact = CHANNEL_DOCS.get(channel)
    if exact is not None:
        return exact
    if channel.endswith(CN0_SUFFIX):
        return CHANNEL_DOCS[CN0_SUFFIX]
    raise KeyError(f"no documentation for channel {channel!r}")
