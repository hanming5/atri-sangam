"""Two-stream proof-of-concept: simulated GPS vs an independent NTP channel.

No hardware. One stream is the NMEA simulator (optionally under attack); the
other is an injected, honest NTP reference on the same timeline. Both feed the
:class:`~atri_sangam.discrepancy.engine.DiscrepancyEngine`, and the point lands:
a spoofed GPS time diverges on ``gps_time_offset`` while the independent
``ntp_time_offset`` stays flat — the second stream catches what the first can't
vouch for.

Run: ``atri-sangam-compare --scenario time_walk``.
"""

from __future__ import annotations

import argparse
import random
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from .collectors.gps import GpsSampleFactory
from .config import MonitorConfig, SiteConfig
from .discrepancy.engine import DiscrepancyEngine
from .models import CH_GPS_TIME, CH_NTP_TIME, CH_ROUGHTIME_TIME, Sample
from .simulators.nmea_sim import Clean, NmeaSimulator, TimeWalk
from .storage.store import SqliteStore

_SITE = SiteConfig(
    name="compare-demo", latitude_deg=51.4779, longitude_deg=-0.0015, altitude_m=46.0
)
_START = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)

# Demo-tuned scenarios: the walk is steep enough that the spoof crosses the
# alarm band within the demo window, so the divergence is unmistakable.
_SCENARIOS: dict[str, Callable[[], object]] = {
    "clean": lambda: Clean(),
    "time_walk": lambda: TimeWalk(rate_s_per_s=0.01, begin_at_s=30.0),
}


@dataclass(frozen=True, slots=True)
class CompareRow:
    """One epoch of the two-stream comparison.

    Attributes:
        t: Seconds since the run start.
        gps_time_offset: Latest ``gps_time_offset`` value (or ``None``).
        ntp_time_offset: Latest ``ntp_time_offset`` value (or ``None``).
        roughtime_time_offset: Latest ``roughtime_time_offset`` value (or ``None``).
        gps_status: ``gps_time_offset`` channel status (``ok``/``alarm``/``stale``).
        ntp_status: ``ntp_time_offset`` channel status.
    """

    t: float
    gps_time_offset: float | None
    ntp_time_offset: float | None
    roughtime_time_offset: float | None
    gps_status: str
    ntp_status: str


def _honest_ntp(rng: random.Random) -> Callable[[float], float]:
    """An honest NTP reference: offset ~0, independent of the GPS spoof."""
    return lambda _now: rng.gauss(0.0, 0.001)


def run_comparison(
    scenario: str,
    duration_s: float = 180.0,
    *,
    ntp_offset_fn: Callable[[float], float] | None = None,
    roughtime_offset_fn: Callable[[float], float] | None = None,
    ntp_poll_s: float = 10.0,
    seed: int = 0,
    store: SqliteStore | None = None,
) -> tuple[DiscrepancyEngine, list[CompareRow]]:
    """Replay simulated GPS plus independent NTP and Roughtime streams through the engine.

    Args:
        scenario: ``"clean"`` or ``"time_walk"``.
        duration_s: Simulated span.
        ntp_offset_fn: ``(now) -> offset_s`` for the NTP stream; defaults to an
            honest, seeded reference near zero.
        roughtime_offset_fn: ``(now) -> offset_s`` for the Roughtime stream; defaults to an
            honest, seeded reference near zero.
        ntp_poll_s: Simulated seconds between NTP samples.
        seed: RNG seed (simulator + NTP noise).
        store: Optional store; when given, samples/alarms are persisted.

    Returns:
        The engine and a per-epoch :class:`CompareRow` time-series.

    Raises:
        ValueError: Unknown scenario name.
    """
    if scenario not in _SCENARIOS:
        raise ValueError(
            f"unknown scenario {scenario!r}; choose from {sorted(_SCENARIOS)}"
        )
    rng = random.Random(seed)
    ntp_offset_fn = ntp_offset_fn or _honest_ntp(rng)
    # A genuinely independent RNG so the third stream is not statistically
    # correlated with NTP — the demo's whole point is *independent* streams.
    roughtime_offset_fn = roughtime_offset_fn or _honest_ntp(random.Random(seed + 1))

    engine = DiscrepancyEngine(MonitorConfig(site=_SITE), store=store)
    gps = GpsSampleFactory(_SITE)
    sim = NmeaSimulator(_SITE, _START, seed=seed)

    rows: list[CompareRow] = []
    start_ts = _START.timestamp()
    next_ntp = 0.0
    for frame in sim.frames(duration_s, _SCENARIOS[scenario]()):
        t = frame.true_unix_time - start_ts
        # GPS stream: local clock is the true time; the RMC carries the
        # (possibly spoofed) GPS time, so gps_time_offset = the spoof.
        if frame.rmc is not None:
            for sample in gps.samples_from_rmc(frame.rmc, frame.true_unix_time):
                engine.ingest(sample)
        # NTP stream: honest and independent, on its own cadence.
        if t >= next_ntp:
            engine.ingest(
                Sample(CH_NTP_TIME, frame.true_unix_time, ntp_offset_fn(frame.true_unix_time))
            )
            engine.ingest(
                Sample(
                    CH_ROUGHTIME_TIME,
                    frame.true_unix_time,
                    roughtime_offset_fn(frame.true_unix_time),
                )
            )
            next_ntp += ntp_poll_s
        engine.check_staleness(frame.true_unix_time)

        status = engine.status()
        rows.append(
            CompareRow(
                t=t,
                gps_time_offset=_last(status, CH_GPS_TIME),
                ntp_time_offset=_last(status, CH_NTP_TIME),
                roughtime_time_offset=_last(status, CH_ROUGHTIME_TIME),
                gps_status=_stat(status, CH_GPS_TIME),
                ntp_status=_stat(status, CH_NTP_TIME),
            )
        )
    return engine, rows


def _last(status: dict, channel: str) -> float | None:
    return status.get(channel, {}).get("last_value")  # type: ignore[return-value]


def _stat(status: dict, channel: str) -> str:
    return status.get(channel, {}).get("status", "-")  # type: ignore[return-value]


def _live_ntp(server: str = "pool.ntp.org") -> Callable[[float], float]:
    """A real NTP reference (network). Falls back to 0.0 on a failed query."""
    from .collectors.ntp import SntpClient
    from .exceptions import CollectorError

    client = SntpClient(server)

    def query(_now: float) -> float:
        try:
            return client.query().offset_s
        except CollectorError:
            return 0.0

    return query


def _print_report(scenario: str, rows: list[CompareRow], engine: DiscrepancyEngine) -> None:
    status = engine.status()
    gps_alarms = status.get(CH_GPS_TIME, {}).get("alarms", 0)
    ntp_alarms = status.get(CH_NTP_TIME, {}).get("alarms", 0)
    roughtime_alarms = status.get(CH_ROUGHTIME_TIME, {}).get("alarms", 0)
    first_gps_alarm = next(
        (a.timestamp for a in engine.alarms if a.channel == CH_GPS_TIME), None
    )
    start_ts = _START.timestamp()

    print(f"\nThree-stream comparison — scenario: {scenario}")
    print(
        "  stream A: simulated GPS   stream B: independent NTP (injected, honest)"
        "   stream C: Roughtime (injected, honest)\n"
    )
    print(
        f"  {'t(s)':>5}  {'gps_time_offset':>16}  {'ntp_time_offset':>16}"
        f"  {'roughtime_time_offset':>18}"
    )
    print(f"  {'-' * 5}  {'-' * 16}  {'-' * 16}  {'-' * 18}")
    step = max(1, len(rows) // 12)
    for row in rows[::step]:
        gps = "     -" if row.gps_time_offset is None else f"{row.gps_time_offset:+.3f}"
        ntp = "     -" if row.ntp_time_offset is None else f"{row.ntp_time_offset:+.3f}"
        roughtime = (
            "     -" if row.roughtime_time_offset is None
            else f"{row.roughtime_time_offset:+.3f}"
        )
        gflag = " ALARM" if row.gps_status == "alarm" else ""
        nflag = " ALARM" if row.ntp_status == "alarm" else ""
        print(f"  {row.t:5.0f}  {gps:>10}{gflag:<6}  {ntp:>10}{nflag:<6}  {roughtime:>12}")

    print(
        f"\n  GPS alarms: {gps_alarms}   NTP alarms: {ntp_alarms}"
        f"   Roughtime alarms: {roughtime_alarms}"
    )
    if gps_alarms and not ntp_alarms and not roughtime_alarms:
        when = "" if first_gps_alarm is None else f" (first at t={first_gps_alarm - start_ts:.0f}s)"
        print(
            f"  => the independent NTP and Roughtime channels caught the GPS spoof{when}: "
            "GPS diverged, NTP and Roughtime held.\n"
        )
    elif not gps_alarms and not ntp_alarms and not roughtime_alarms:
        print("  => all streams clean — no divergence, no false alarms.\n")
    else:
        print("  => see alarms above.\n")


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``atri-sangam-compare``."""
    parser = argparse.ArgumentParser(
        prog="atri-sangam-compare",
        description="Two-stream (simulated GPS vs independent NTP) integrity demo — no hardware.",
    )
    parser.add_argument("--scenario", choices=sorted(_SCENARIOS), default="time_walk")
    parser.add_argument("--duration", type=float, default=180.0)
    parser.add_argument(
        "--live",
        action="store_true",
        help="use a real NTP server (pool.ntp.org) instead of the injected honest reference",
    )
    args = parser.parse_args(argv)

    ntp_offset_fn = _live_ntp() if args.live else None
    engine, rows = run_comparison(
        args.scenario, args.duration, ntp_offset_fn=ntp_offset_fn
    )
    _print_report(args.scenario, rows, engine)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
