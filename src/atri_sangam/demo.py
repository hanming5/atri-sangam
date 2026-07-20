"""End-to-end demo: simulator -> collectors -> discrepancy engine -> report.

Run with ``atri-sangam-demo --scenario time_walk`` (or ``clean``,
``position_jump``, ``dropout``). No hardware, no network — everything comes
from the deterministic simulator, so this doubles as a smoke test of the
whole pipeline.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

from .collectors.gps import GpsSampleFactory
from .config import MonitorConfig, SiteConfig
from .discrepancy.engine import DiscrepancyEngine
from .exceptions import AtriSangamError
from .collectors.cn0 import Cn0Collector
from .simulators.nmea_sim import (
    Clean,
    Cn0Uniform,
    Dropout,
    NmeaSimulator,
    PositionJump,
    Scenario,
    TimeWalk,
)
from .storage.store import SqliteStore

# Reference site for demos: the Royal Observatory, Greenwich — thematically
# appropriate for a timekeeping project. Replace with your surveyed antenna.
DEMO_SITE = SiteConfig(
    name="Royal Observatory Greenwich (demo)",
    latitude_deg=51.4779,
    longitude_deg=-0.0015,
    altitude_m=46.0,
)

_SCENARIOS: dict[str, Scenario] = {
    "clean": Clean(),
    "time_walk": TimeWalk(rate_s_per_s=0.002, begin_at_s=10.0),
    "position_jump": PositionJump(east_m=80.0, north_m=60.0, at_s=60.0),
    "dropout": Dropout(begin_at_s=30.0, duration_s=45.0),
    "cn0_uniform": Cn0Uniform(begin_at_s=30.0),
}


def run_scenario(
    name: str, duration_s: float = 180.0, store: SqliteStore | None = None
) -> DiscrepancyEngine:
    """Replay one scenario through the full pipeline.

    Args:
        name: Key in ``clean | time_walk | position_jump | dropout``.
        duration_s: Simulated span.
        store: Optional store for persistence.

    Returns:
        The engine after ingestion (inspect ``.alarms`` / ``.status()``).

    Raises:
        AtriSangamError: Unknown scenario name, or any pipeline failure.
    """
    try:
        scenario = _SCENARIOS[name]
    except KeyError:
        raise AtriSangamError(
            f"unknown scenario {name!r}; choose from {sorted(_SCENARIOS)}"
        ) from None

    config = MonitorConfig(site=DEMO_SITE)
    engine = DiscrepancyEngine(config, store=store)
    factory = GpsSampleFactory(DEMO_SITE)
    cn0 = Cn0Collector()
    sim = NmeaSimulator(
        DEMO_SITE, datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc), seed=42
    )

    for frame in sim.frames(duration_s, scenario):
        if frame.rmc is not None:
            for sample in factory.samples_from_rmc(frame.rmc, frame.true_unix_time):
                engine.ingest(sample)
            for line in frame.gsv:
                for sample in cn0.feed(line, frame.true_unix_time):
                    engine.ingest(sample)
        engine.check_staleness(frame.true_unix_time)
    return engine


def main(argv: list[str] | None = None) -> int:
    """Console entry point."""
    parser = argparse.ArgumentParser(description="atri-sangam scenario demo")
    parser.add_argument(
        "--scenario", choices=sorted(_SCENARIOS), default="time_walk"
    )
    parser.add_argument("--duration", type=float, default=180.0)
    args = parser.parse_args(argv)

    try:
        engine = run_scenario(args.scenario, args.duration)
    except AtriSangamError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"scenario: {args.scenario}  ({args.duration:.0f}s simulated)\n")
    print("channel status:")
    for channel, info in sorted(engine.status().items()):
        print(
            f"  {channel:24s} {info['status']:6s}"
            f"  samples={info['samples']:<5d} alarms={info['alarms']}"
        )
    alarms = engine.alarms
    print(f"\nalarms ({len(alarms)}):")
    for alarm in alarms[:10]:
        print(f"  [{alarm.detector:9s}] t={alarm.timestamp:.0f}  {alarm.message}")
    if len(alarms) > 10:
        print(f"  ... and {len(alarms) - 10} more")
    if not alarms:
        print("  none — all channels within thresholds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
