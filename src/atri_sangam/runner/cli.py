"""``atri-sangam-run`` — wire a source, engine, and collectors into a Monitor.

Kept thin: :func:`build_monitor` is pure wiring (unit-testable without running
threads), and :func:`main` only parses, builds, and blocks in ``run_forever``.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

import argparse
import logging
from datetime import datetime, timezone

from ..collectors.gps import GpsSampleFactory
from ..collectors.holdover import HoldoverModel
from ..config import MonitorConfig, SiteConfig
from ..discrepancy.engine import DiscrepancyEngine
from ..exceptions import ConfigError
from ..simulators.nmea_sim import Clean, Dropout, NmeaSimulator, PositionJump, TimeWalk
from ..storage.store import SqliteStore
from .config import RunnerConfig
from .monitor import Monitor
from .sources import GpsdSource, SerialSource, SimulatorSource

_SCENARIOS = {
    "clean": lambda: Clean(),
    "time_walk": lambda: TimeWalk(rate_s_per_s=0.001, begin_at_s=60.0),
    "position_jump": lambda: PositionJump(east_m=100.0, north_m=0.0, at_s=60.0),
    "dropout": lambda: Dropout(begin_at_s=60.0, duration_s=30.0),
}


def build_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    p = argparse.ArgumentParser(prog="atri-sangam-run", description="Fixed-site GPS/PNT monitor.")
    p.add_argument("--source", choices=["sim", "gpsd", "serial"], default="sim")
    p.add_argument("--scenario", default="clean", help="sim scenario name")
    p.add_argument("--sim-duration", type=float, default=3600.0)
    p.add_argument("--gpsd-host", default="127.0.0.1")
    p.add_argument("--gpsd-port", type=int, default=2947)
    p.add_argument("--serial-port", default="/dev/ttyUSB0")
    p.add_argument("--serial-baud", type=int, default=9600)
    p.add_argument("--db", default="atri-sangam.db")
    p.add_argument("--name", default="site")
    p.add_argument("--lat", type=float, required=True)
    p.add_argument("--lon", type=float, required=True)
    p.add_argument("--alt-m", type=float, default=0.0)
    p.add_argument("--ntp-poll-s", type=float, default=64.0)
    p.add_argument("--staleness-check-s", type=float, default=1.0)
    return p.parse_args(argv)


def build_monitor(args: argparse.Namespace) -> tuple[Monitor, SqliteStore]:
    """Construct a ready-to-run Monitor and its store from parsed args.

    Raises:
        ConfigError: Unknown scenario, or invalid site/cadence configuration.
    """
    site = SiteConfig(
        name=args.name, latitude_deg=args.lat, longitude_deg=args.lon, altitude_m=args.alt_m
    )
    store = SqliteStore(args.db)
    engine = DiscrepancyEngine(MonitorConfig(site=site), store=store)

    if args.source == "sim":
        if args.scenario not in _SCENARIOS:
            raise ConfigError(
                f"unknown scenario {args.scenario!r}; choose one of {sorted(_SCENARIOS)}"
            )
        sim = NmeaSimulator(site, datetime.now(timezone.utc), seed=0)
        source = SimulatorSource(sim, duration_s=args.sim_duration, scenario=_SCENARIOS[args.scenario]())
    elif args.source == "gpsd":
        source = GpsdSource(host=args.gpsd_host, port=args.gpsd_port)
    else:  # serial
        source = SerialSource(args.serial_port, baudrate=args.serial_baud)

    config = RunnerConfig(ntp_poll_s=args.ntp_poll_s, staleness_check_s=args.staleness_check_s)
    monitor = Monitor(
        engine=engine,
        source=source,
        gps_factory=GpsSampleFactory(site),
        holdover=HoldoverModel(),
        config=config,
    )
    return monitor, store


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``atri-sangam-run``."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_args(argv)
    monitor, store = build_monitor(args)
    logging.getLogger(__name__).info("monitor starting (source=%s, db=%s)", args.source, args.db)
    try:
        monitor.run_forever()
    finally:
        store.close()
    return 0
