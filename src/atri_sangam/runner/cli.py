"""``atri-sangam-run`` — wire a source, engine, and collectors into a Monitor.

Kept thin: :func:`build_monitor` is pure wiring (unit-testable without running
threads), and :func:`main` only parses, builds, and blocks in ``run_forever``.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import logging
import os
from datetime import datetime, timezone

from ..collectors.cn0 import Cn0Collector
from ..collectors.gps import GpsSampleFactory
from ..collectors.holdover import HoldoverModel
from ..collectors.ntp import NtpCollector, SntpClient
from ..collectors.ntp_consensus import MultiNtpCollector
from ..collectors.roughtime import RoughtimeClient, RoughtimeCollector
from ..collectors.roughtime_consensus import MultiRoughtimeCollector
from ..collectors.wwvb import WwvbCollector
from ..collectors.wwvb_capture import EdgeRecordSource, WwvbCaptureReceiver
from ..config import MonitorConfig, SiteConfig
from ..discrepancy.engine import DiscrepancyEngine
from ..exceptions import ConfigError
from ..simulators.nmea_sim import (
    Clean,
    Cn0Uniform,
    Dropout,
    NmeaSimulator,
    PositionJump,
    TimeWalk,
)
from ..storage.base import Store
from ..storage.factory import open_store
from .config import RunnerConfig
from .publisher import StatusPublisher
from .monitor import Monitor
from .sources import GpsdSource, SerialSource, SimulatorSource

_SCENARIOS = {
    "clean": lambda: Clean(),
    "time_walk": lambda: TimeWalk(rate_s_per_s=0.001, begin_at_s=60.0),
    "position_jump": lambda: PositionJump(east_m=100.0, north_m=0.0, at_s=60.0),
    "dropout": lambda: Dropout(begin_at_s=60.0, duration_s=30.0),
    "cn0_uniform": lambda: Cn0Uniform(begin_at_s=60.0),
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
    p.add_argument("--db", default="atri-sangam.db", help="SQLite path (--store sqlite)")
    p.add_argument(
        "--store", choices=["sqlite", "timescale"], default="sqlite",
        help="persistence backend (default sqlite); timescale needs the [timescale] extra",
    )
    p.add_argument(
        "--dsn", default=None, metavar="URL",
        help="Postgres connection string for --store timescale",
    )
    p.add_argument("--name", default="site")
    p.add_argument("--lat", type=float, required=True)
    p.add_argument("--lon", type=float, required=True)
    p.add_argument("--alt-m", type=float, default=0.0)
    p.add_argument("--ntp-poll-s", type=float, default=64.0)
    p.add_argument("--staleness-check-s", type=float, default=1.0)
    p.add_argument(
        "--ntp-server",
        action="append",
        metavar="HOST",
        help="NTP server to poll; repeat it — two or more enables Byzantine "
        "consensus (majority vote + disagreement channel). Omit to run without NTP.",
    )
    p.add_argument(
        "--ntp-min-agreement",
        type=int,
        default=None,
        help="consensus quorum (default: strict majority; only meaningful with >= 2 servers)",
    )
    p.add_argument(
        "--ntp-max-half-width-s",
        type=float,
        default=None,
        metavar="SECONDS",
        help="upper bound on a server's interval half-width, delay_s / 2 "
        "(default 1.0). Servers past it are dropped with a WARNING and counted "
        "nowhere. Raising this widens how far one server can reach when bridging "
        "two honest servers that disagree — raise it only if a legitimately slow "
        "path is silencing the channel. Only meaningful with >= 2 servers.",
    )
    p.add_argument(
        "--wwvb-edge-source",
        default=None,
        metavar="PATH",
        help="file/FIFO/serial emitting '<ts> <0|1>' WWVB envelope-edge records "
        "(1 = carrier reduced). Omit to run without the WWVB channel.",
    )
    p.add_argument(
        "--wwvb-gpio-chip",
        default="/dev/gpiochip0",
        metavar="PATH",
        help="GPIO chip for the WWVB envelope pin (default /dev/gpiochip0). "
        "Used with --wwvb-gpio-line.",
    )
    p.add_argument(
        "--wwvb-gpio-line",
        type=int,
        default=None,
        metavar="N",
        help="GPIO line the WWVB module's envelope pin is wired to; enables the "
        "WWVB channel over GPIO directly (needs the [gpio] extra). Mutually "
        "exclusive with --wwvb-edge-source.",
    )
    p.add_argument(
        "--wwvb-gpio-invert",
        action="store_true",
        help="invert envelope polarity (for modules that drive the pin high when "
        "the carrier is reduced)",
    )
    p.add_argument(
        "--roughtime-server",
        action="append",
        default=None,
        metavar="HOST[:PORT]",
        help="Roughtime server; repeat it — two or more enables consensus "
        "(majority vote + disagreement and verification-failure channels). Each "
        "occurrence needs a matching --roughtime-pubkey in the same order. An "
        "explicit :PORT overrides --roughtime-port. Omit to run without Roughtime.",
    )
    p.add_argument(
        "--roughtime-pubkey",
        action="append",
        default=None,
        metavar="BASE64",
        help="the long-term Ed25519 public key (base64, 32 bytes) of the "
        "correspondingly-positioned --roughtime-server.",
    )
    p.add_argument(
        "--roughtime-port", type=int, default=2002,
        help="default Roughtime UDP port for servers given without :PORT (default 2002)",
    )
    p.add_argument(
        "--roughtime-min-agreement",
        type=int,
        default=None,
        metavar="N",
        help="consensus quorum (default: strict majority; only meaningful with >= 2 servers)",
    )
    p.add_argument(
        "--roughtime-max-half-width-s",
        type=float,
        default=None,
        metavar="SECONDS",
        help="upper bound on a server's interval half-width, radius_s + rtt / 2 "
        "(default 2.0, sized for the customary 1s signed RADI). Servers past it "
        "are dropped with a WARNING and NOT counted as verification failures. "
        "Raising this widens how far one server can reach when bridging two "
        "honest servers that disagree — raise it only if a legitimately slow "
        "path is silencing the channel. Only meaningful with >= 2 servers.",
    )
    p.add_argument(
        "--roughtime-max-radius-s",
        type=float,
        default=None,
        metavar="SECONDS",
        help="upper bound on a server's SIGNED RADI uncertainty (default 10.0). "
        "A server must pass both this bound and --roughtime-max-half-width-s, so "
        "raising the width bound alone cannot admit a server past this one — "
        "both must be raised. This bound is checked first, so it determines "
        "which WARNING is logged for a server that fails both. Dropped servers "
        "are logged at WARNING and are NOT counted as verification failures — a "
        "wide claim is not a forged signature. Only meaningful with >= 2 servers.",
    )
    p.add_argument(
        "--roughtime-poll-s", type=float, default=300.0,
        help="seconds between Roughtime polls (default 300; keep it gentle)",
    )
    return p.parse_args(argv)


def _build_ntp_collector(
    servers: list[str] | None,
    min_agreement: int | None,
    max_half_width_s: float | None = None,
):
    """Pick the NTP collector by server count: 0 -> off, 1 -> single, >=2 -> consensus.

    Returns ``None`` (NTP disabled), an :class:`NtpCollector`, or a
    :class:`MultiNtpCollector`. The runner's NTP step handles both the single
    ``Sample`` and the ``list[Sample]`` return shapes.

    Raises:
        ConfigError: Propagated from ``MultiNtpCollector`` for an invalid
            quorum or an invalid ``max_half_width_s``.
    """
    servers = servers or []
    if not servers:
        return None
    clients = [SntpClient(host) for host in servers]
    if len(clients) == 1:
        return NtpCollector(clients[0])
    kwargs = {"min_agreement": min_agreement}
    if max_half_width_s is not None:
        kwargs["max_half_width_s"] = max_half_width_s
    return MultiNtpCollector(clients, **kwargs)


def _split_host_port(entry: str, default_port: int) -> tuple[str, int]:
    """Split ``HOST[:PORT]``, falling back to ``default_port``.

    Hostnames and IPv4 literals only — a bare IPv6 literal has colons of its own
    and would mis-split. Roughtime servers are published as hostnames, and the
    NTP flags have the same limitation.

    Raises:
        ConfigError: The port is present but not an integer.
    """
    host, sep, port_text = entry.rpartition(":")
    if not sep:
        return entry, default_port
    try:
        return host, int(port_text)
    except ValueError as exc:
        raise ConfigError(
            f"--roughtime-server {entry!r}: port {port_text!r} is not a number"
        ) from exc


def _roughtime_key(server: str, pubkey_b64: str) -> bytes:
    """Decode and validate one server's long-term Ed25519 key.

    Raises:
        ConfigError: Not base64, or not 32 bytes. The message names the server,
            so an operator with several keys knows which one is wrong.
    """
    try:
        key = base64.b64decode(pubkey_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ConfigError(
            f"--roughtime-pubkey for {server}: not valid base64: {exc}"
        ) from exc
    if len(key) != 32:
        raise ConfigError(
            f"--roughtime-pubkey for {server}: must decode to 32 bytes, got {len(key)}"
        )
    return key


def _build_roughtime_collector(
    servers: list[str] | None,
    pubkeys: list[str] | None,
    default_port: int,
    min_agreement: int | None,
    verify=None,
    max_half_width_s: float | None = None,
    max_radius_s: float | None = None,
):
    """Pick the Roughtime collector by server count: 0 -> off, 1 -> single, >=2 -> consensus.

    Servers and keys pair by position: the Nth ``--roughtime-server`` uses the
    Nth ``--roughtime-pubkey``. Fails fast at startup — never mid-run — on a
    count mismatch, an invalid key, an unparseable port, or a missing
    [roughtime] extra, so a misconfigured trust anchor cannot silently disable
    verification.

    Args:
        verify: The Ed25519 verifier callable to use. If ``None`` (the
            production default), it is resolved via ``default_verify()``,
            which imports ``cryptography`` and raises ``ConfigError`` itself
            if the ``[roughtime]`` extra is missing. Tests can pass a stub
            verifier to exercise this function without ``cryptography``
            installed. Resolution (when ``verify`` is ``None``) still happens
            before any client is constructed, preserving today's fail-fast
            behavior — a bad/missing extra cannot be masked by a per-server
            error.

    Raises:
        ConfigError: Mismatched server/key counts; a non-base64 or non-32-byte
            key; an unparseable port; an invalid quorum, ``max_half_width_s``,
            or ``max_radius_s``; or (when ``verify`` is not supplied) the
            [roughtime] extra (Ed25519 verifier) is unavailable.
    """
    servers = servers or []
    pubkeys = pubkeys or []
    if not servers:
        return None
    if len(servers) != len(pubkeys):
        raise ConfigError(
            f"--roughtime-server given {len(servers)} time(s) but "
            f"--roughtime-pubkey given {len(pubkeys)} time(s); each server "
            f"needs its own key, in the same order"
        )
    if verify is None:
        # Resolve the Ed25519 verifier now so a missing [roughtime] extra fails at
        # startup, not on the first poll. default_verify() raises ConfigError itself.
        from ..collectors.roughtime_ed25519 import default_verify

        verify = default_verify()
    clients = []
    for entry, pubkey_b64 in zip(servers, pubkeys):
        host, port = _split_host_port(entry, default_port)
        key = _roughtime_key(host, pubkey_b64)
        clients.append(RoughtimeClient(host, key, port=port, verify=verify))

    if len(clients) == 1:
        return RoughtimeCollector(clients[0])
    kwargs = {"min_agreement": min_agreement}
    if max_half_width_s is not None:
        kwargs["max_half_width_s"] = max_half_width_s
    if max_radius_s is not None:
        kwargs["max_radius_s"] = max_radius_s
    return MultiRoughtimeCollector(clients, **kwargs)


def _build_wwvb_collector(args: argparse.Namespace):
    """Build the WWVB collector from the edge-source or GPIO backend, or ``None``.

    The two backends are mutually exclusive. GPIO fails fast at build (missing
    ``[gpio]`` extra or an unavailable chip/line) via :class:`GpioEdgeSource`.

    Raises:
        ConfigError: Both backends selected, a missing edge-source path, or a
            GPIO resolution failure.
    """
    if args.wwvb_gpio_line is not None and args.wwvb_edge_source is not None:
        raise ConfigError(
            "--wwvb-gpio-line and --wwvb-edge-source are mutually exclusive"
        )
    if args.wwvb_gpio_line is not None:
        from ..collectors.wwvb_gpio import GpioEdgeSource

        source = GpioEdgeSource(
            args.wwvb_gpio_chip, args.wwvb_gpio_line, invert=args.wwvb_gpio_invert
        )
        return WwvbCollector(WwvbCaptureReceiver(source))
    if args.wwvb_edge_source is not None:
        path = args.wwvb_edge_source
        if not os.path.exists(path):
            raise ConfigError(f"--wwvb-edge-source path does not exist: {path!r}")
        opener = lambda: open(path, "r", encoding="ascii", errors="replace")  # noqa: E731
        return WwvbCollector(WwvbCaptureReceiver(EdgeRecordSource(opener=opener)))
    return None


def _open_store_for(args: argparse.Namespace) -> Store:
    """Open the persistence backend selected by ``--store`` (fail-fast).

    Raises:
        ConfigError: ``--store timescale`` without ``--dsn``, an unknown backend,
            or a backend's own fail-fast (e.g. a missing optional extra).
    """
    if args.store == "timescale":
        if not args.dsn:
            raise ConfigError("--store timescale requires --dsn")
        return open_store("timescale", args.dsn)
    return open_store("sqlite", args.db)


def build_monitor(args: argparse.Namespace) -> tuple[Monitor, Store]:
    """Construct a ready-to-run Monitor and its store from parsed args.

    Raises:
        ConfigError: Unknown scenario, or invalid site/cadence configuration.
    """
    site = SiteConfig(
        name=args.name, latitude_deg=args.lat, longitude_deg=args.lon, altitude_m=args.alt_m
    )
    store = _open_store_for(args)
    monitor_config = MonitorConfig(site=site)
    engine = DiscrepancyEngine(monitor_config, store=store)
    publisher = StatusPublisher(store, monitor_config)
    # Configured channels get their bands before their first sample arrives;
    # lazily-registered ones are picked up on first appearance by publish().
    publisher.publish_thresholds(monitor_config.detectors.keys())

    if args.source == "sim":
        if args.scenario not in _SCENARIOS:
            raise ConfigError(
                f"unknown scenario {args.scenario!r}; choose one of {sorted(_SCENARIOS)}"
            )
        sim = NmeaSimulator(site, datetime.now(timezone.utc), seed=0)
        # Paced: the daemon stamps samples with the wall clock, so an unpaced
        # replay would make GPS time race ahead of local time and alarm on a
        # clean scenario. `atri-sangam-demo` is the fast, unpaced path.
        source = SimulatorSource(
            sim,
            duration_s=args.sim_duration,
            scenario=_SCENARIOS[args.scenario](),
            paced=True,
        )
    elif args.source == "gpsd":
        source = GpsdSource(host=args.gpsd_host, port=args.gpsd_port)
    else:  # serial
        source = SerialSource(args.serial_port, baudrate=args.serial_baud)

    ntp_collector = _build_ntp_collector(
        args.ntp_server, args.ntp_min_agreement, args.ntp_max_half_width_s
    )
    wwvb_collector = _build_wwvb_collector(args)
    roughtime_collector = _build_roughtime_collector(
        args.roughtime_server,
        args.roughtime_pubkey,
        args.roughtime_port,
        args.roughtime_min_agreement,
        max_half_width_s=args.roughtime_max_half_width_s,
        max_radius_s=args.roughtime_max_radius_s,
    )
    config = RunnerConfig(
        ntp_poll_s=args.ntp_poll_s,
        staleness_check_s=args.staleness_check_s,
        roughtime_poll_s=args.roughtime_poll_s,
    )
    monitor = Monitor(
        engine=engine,
        source=source,
        gps_factory=GpsSampleFactory(site),
        holdover=HoldoverModel(),
        ntp_collector=ntp_collector,
        wwvb_collector=wwvb_collector,
        roughtime_collector=roughtime_collector,
        cn0_collector=Cn0Collector(),
        publisher=publisher,
        config=config,
    )
    return monitor, store


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``atri-sangam-run``."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_args(argv)
    monitor, store = build_monitor(args)
    # Never log the DSN: it may embed credentials (postgresql://user:pass@host).
    target = "<redacted>" if args.store == "timescale" else args.db
    logging.getLogger(__name__).info(
        "monitor starting (source=%s, store=%s, target=%s)", args.source, args.store, target
    )
    try:
        monitor.run_forever()
    finally:
        store.close()
    return 0
