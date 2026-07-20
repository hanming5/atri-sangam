"""Deterministic GPS receiver simulator with injectable attack scenarios.

Serves three purposes at once:

1. **Mock data** for the test suite — every detector test runs against
   synthetic NMEA streams, no hardware required.
2. **Demo material** — ``atri-sangam-demo`` replays scenarios end to end.
3. **Red-team tool** — users can point the simulator at their own deployed
   thresholds to verify an attack of a given profile would be caught.

All randomness is seeded, so a given (scenario, seed) pair always produces
byte-identical sentence streams.

Spec: ``openspec/specs/simulation/spec.md``.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterator

from ..config import SiteConfig
from ..exceptions import SimulationError
from .. import geo  # noqa: F401  (kept for symmetry; conversions below are local)
from ..collectors.nmea import compute_checksum

_M_PER_DEG_LAT = 111_320.0


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Clean:
    """Healthy GPS: exact time, position noise only."""


@dataclass(frozen=True, slots=True)
class TimeWalk:
    """Slow-walk time spoof: GPS-reported time drifts from truth.

    Attributes:
        rate_s_per_s: Added seconds of offset per second of elapsed time.
        begin_at_s: Scenario time at which the walk starts.
    """

    rate_s_per_s: float
    begin_at_s: float = 0.0

    def __post_init__(self) -> None:
        if self.begin_at_s < 0:
            raise SimulationError(f"begin_at_s must be >= 0, got {self.begin_at_s!r}")


@dataclass(frozen=True, slots=True)
class PositionJump:
    """Position spoof: reported fix jumps by a fixed local offset.

    Attributes:
        east_m: Eastward displacement, meters.
        north_m: Northward displacement, meters.
        at_s: Scenario time at which the jump occurs.
    """

    east_m: float
    north_m: float
    at_s: float

    def __post_init__(self) -> None:
        if self.at_s < 0:
            raise SimulationError(f"at_s must be >= 0, got {self.at_s!r}")


@dataclass(frozen=True, slots=True)
class Dropout:
    """Jamming/outage: no sentences emitted during a window.

    Attributes:
        begin_at_s: Scenario time the outage starts.
        duration_s: Outage length, seconds.
    """

    begin_at_s: float
    duration_s: float

    def __post_init__(self) -> None:
        if self.begin_at_s < 0 or self.duration_s <= 0:
            raise SimulationError(
                f"invalid dropout window: begin={self.begin_at_s!r},"
                f" duration={self.duration_s!r}"
            )


@dataclass(frozen=True, slots=True)
class Cn0Uniform:
    """Carrier-power spoof: every satellite reported at ~equal C/N0.

    A GPS simulator/spoofer transmits all channels at the same power, so the
    per-SV C/N0 spread collapses toward zero — unlike genuine sky signals whose
    C/N0 falls off with elevation.

    Attributes:
        begin_at_s: Scenario time at which the flattening starts.
        cn0_dbhz: The uniform C/N0 every satellite is reported at.
        talkers: NMEA talker ids to flatten, e.g. ``{"GP"}`` for GPS only or
            ``{"GP", "GL"}``; ``None`` (default) flattens every emitted
            constellation. Note these are talker ids (``"GP"``/``"GL"``), not the
            channel slugs (``"gps"``/``"glonass"``) — a slug matches nothing.
    """

    begin_at_s: float = 0.0
    cn0_dbhz: float = 46.0
    talkers: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if self.begin_at_s < 0:
            raise SimulationError(f"begin_at_s must be >= 0, got {self.begin_at_s!r}")
        if self.talkers is not None and not isinstance(self.talkers, frozenset):
            # Accept any iterable of talker ids; normalise for hashability.
            object.__setattr__(self, "talkers", frozenset(self.talkers))


Scenario = Clean | TimeWalk | PositionJump | Dropout | Cn0Uniform

# Fixed simulated constellations per talker: (prn, elevation_deg, azimuth_deg).
# Elevations are spread so a healthy C/N0 profile has a realistic wide spread.
# GLONASS PRNs use the NMEA 65-96 range.
_CONSTELLATIONS = {
    "GP": (
        (14, 8, 90),
        (16, 20, 180),
        (18, 34, 270),
        (22, 47, 300),
        (25, 55, 45),
        (29, 63, 120),
        (31, 72, 210),
        (32, 81, 330),
    ),
    "GL": (
        (65, 12, 60),
        (66, 26, 150),
        (67, 39, 240),
        (68, 51, 300),
        (70, 58, 30),
        (71, 66, 100),
        (72, 74, 200),
        (74, 83, 320),
    ),
}
# Healthy C/N0 rises with elevation: low satellites are attenuated. Integer
# dB-Hz to match real GSV reporting; deterministic, so the healthy spread is a
# stable baseline the default detector is tuned against.
_CN0_BASE = 30.0
_CN0_SLOPE = 0.25


def _healthy_cn0(elevation_deg: int) -> int:
    return int(round(_CN0_BASE + _CN0_SLOPE * elevation_deg))


def _gsv_cycle(talker: str, cn0_for_elev) -> tuple[str, ...]:
    """Build a GSV cycle (up to 4 SVs per sentence) for one talker's constellation.

    ``cn0_for_elev`` maps an elevation to an integer C/N0.
    """
    sats = _CONSTELLATIONS[talker]
    total = len(sats)
    per_msg = 4
    msg_count = (total + per_msg - 1) // per_msg
    sentences: list[str] = []
    for m in range(msg_count):
        chunk = sats[m * per_msg : (m + 1) * per_msg]
        fields = [f"{talker}GSV,{msg_count},{m + 1},{total:02d}"]
        for prn, elev, azim in chunk:
            fields.append(f"{prn:02d},{elev:02d},{azim:03d},{cn0_for_elev(elev):02d}")
        sentences.append(_wrap(",".join(fields)))
    return tuple(sentences)


# ---------------------------------------------------------------------------
# Frames and simulator
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SimFrame:
    """One simulated receiver epoch.

    Attributes:
        true_unix_time: Ground-truth local clock at emission (Unix seconds).
        rmc: RMC sentence, or ``None`` during a dropout.
        gga: GGA sentence, or ``None`` during a dropout.
        gsv: GSV sentences for the epoch's satellites-in-view cycle; empty
            during a dropout.
    """

    true_unix_time: float
    rmc: str | None
    gga: str | None
    gsv: tuple[str, ...] = ()


def _fmt_lat(lat: float) -> tuple[str, str]:
    hemi = "S" if lat < 0 else "N"
    lat = abs(lat)
    deg = int(lat)
    minutes = (lat - deg) * 60.0
    return f"{deg:02d}{minutes:07.4f}", hemi


def _fmt_lon(lon: float) -> tuple[str, str]:
    hemi = "W" if lon < 0 else "E"
    lon = abs(lon)
    deg = int(lon)
    minutes = (lon - deg) * 60.0
    return f"{deg:03d}{minutes:07.4f}", hemi


def _wrap(payload: str) -> str:
    return f"${payload}*{compute_checksum(payload)}"


class NmeaSimulator:
    """Generate NMEA streams for a fixed site under a scenario.

    Args:
        site: Surveyed site the simulated receiver sits at.
        start_time: Aware UTC datetime of the first frame.
        seed: RNG seed; identical seeds yield identical streams.
        position_noise_m: 1-sigma per-axis Gaussian fix noise (default 2 m,
            typical for a consumer receiver with open sky).

    Raises:
        SimulationError: If ``start_time`` is naive.
    """

    def __init__(
        self,
        site: SiteConfig,
        start_time: datetime,
        *,
        seed: int = 0,
        position_noise_m: float = 2.0,
    ) -> None:
        if start_time.tzinfo is None:
            raise SimulationError("start_time must be timezone-aware")
        self._site = site
        self._start = start_time.astimezone(timezone.utc)
        self._seed = seed
        self._noise_m = position_noise_m

    def frames(
        self, duration_s: float, scenario: Scenario, rate_hz: float = 1.0
    ) -> Iterator[SimFrame]:
        """Yield one :class:`SimFrame` per epoch.

        Args:
            duration_s: Total simulated span, seconds.
            scenario: Attack (or :class:`Clean`) profile to apply.
            rate_hz: Frames per second of simulated time.

        Raises:
            SimulationError: Non-positive duration or rate.
        """
        if duration_s <= 0 or rate_hz <= 0:
            raise SimulationError(
                f"duration_s and rate_hz must be > 0, got {duration_s!r}, {rate_hz!r}"
            )
        rng = random.Random(self._seed)
        dt_step = 1.0 / rate_hz
        n = int(duration_s * rate_hz)
        lat_site, lon_site = self._site.latitude_deg, self._site.longitude_deg

        for i in range(n):
            elapsed = i * dt_step
            true_dt = self._start + timedelta(seconds=elapsed)
            true_unix = true_dt.timestamp()

            # Dropout: emit an empty frame (silence is the signal).
            if isinstance(scenario, Dropout) and (
                scenario.begin_at_s <= elapsed < scenario.begin_at_s + scenario.duration_s
            ):
                yield SimFrame(true_unix, None, None, ())
                continue

            # Time as reported by the (possibly spoofed) receiver.
            spoof_offset = 0.0
            if isinstance(scenario, TimeWalk) and elapsed >= scenario.begin_at_s:
                spoof_offset = scenario.rate_s_per_s * (elapsed - scenario.begin_at_s)
            reported_dt = true_dt + timedelta(seconds=spoof_offset)

            # Position: site + noise (+ jump if active).
            north = rng.gauss(0.0, self._noise_m)
            east = rng.gauss(0.0, self._noise_m)
            if isinstance(scenario, PositionJump) and elapsed >= scenario.at_s:
                north += scenario.north_m
                east += scenario.east_m
            lat = lat_site + north / _M_PER_DEG_LAT
            lon = lon_site + east / (
                _M_PER_DEG_LAT * max(0.01, math.cos(math.radians(lat_site)))
            )

            lat_s, lat_h = _fmt_lat(lat)
            lon_s, lon_h = _fmt_lon(lon)
            # Centisecond resolution: sub-second spoof offsets must survive
            # formatting, or slow-walk scenarios would be silently truncated.
            hhmmss = (
                reported_dt.strftime("%H%M%S")
                + f".{reported_dt.microsecond // 10_000:02d}"
            )
            ddmmyy = reported_dt.strftime("%d%m%y")

            rmc = _wrap(
                f"GPRMC,{hhmmss},A,{lat_s},{lat_h},{lon_s},{lon_h},"
                f"0.0,0.0,{ddmmyy},,,A"
            )
            gga = _wrap(
                f"GPGGA,{hhmmss},{lat_s},{lat_h},{lon_s},{lon_h},"
                f"1,08,1.0,{self._site.altitude_m:.1f},M,0.0,M,,"
            )
            spoof_active = (
                isinstance(scenario, Cn0Uniform) and elapsed >= scenario.begin_at_s
            )
            gsv: tuple[str, ...] = ()
            for talker in _CONSTELLATIONS:
                flatten = spoof_active and (
                    scenario.talkers is None or talker in scenario.talkers
                )
                if flatten:
                    uniform = int(round(scenario.cn0_dbhz))
                    gsv += _gsv_cycle(talker, lambda _elev, u=uniform: u)
                else:
                    gsv += _gsv_cycle(talker, _healthy_cn0)
            yield SimFrame(true_unix, rmc, gga, gsv)
