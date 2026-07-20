"""End-to-end: the simulator's GSV rides the NMEA source, the Monitor routes it
to the Cn0Collector, and a uniform-power spoof alarms on gps_cn0_spread.
"""

from __future__ import annotations

import itertools
import threading
from datetime import datetime, timezone

from atri_sangam.collectors.cn0 import Cn0Collector
from atri_sangam.collectors.gps import GpsSampleFactory
from atri_sangam.collectors.holdover import HoldoverModel
from atri_sangam.config import MonitorConfig, SiteConfig
from atri_sangam.discrepancy.engine import DiscrepancyEngine
from atri_sangam.models import CH_GPS_CN0_SPREAD
from atri_sangam.runner.cli import build_args, build_monitor
from atri_sangam.runner.config import RunnerConfig
from atri_sangam.runner.monitor import Monitor
from atri_sangam.runner.sources import SimulatorSource
from atri_sangam.simulators.nmea_sim import Clean, Cn0Uniform, NmeaSimulator
from atri_sangam.storage.store import SqliteStore

_SITE = SiteConfig(name="t", latitude_deg=51.5, longitude_deg=0.0, altitude_m=10.0)
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _epoch_clock(start_ts: float, step: float = 1.0):
    counter = itertools.count()
    lock = threading.Lock()

    def clock() -> float:
        with lock:
            return start_ts + step * next(counter)

    return clock


def _run_direct(scenario):
    """Drive a Monitor with a C/N0 collector wired, like the runner does."""
    store = SqliteStore(":memory:")
    engine = DiscrepancyEngine(MonitorConfig(site=_SITE), store=store)
    sim = NmeaSimulator(_SITE, _START, seed=7)
    source = SimulatorSource(sim, duration_s=30.0, scenario=scenario, rate_hz=1.0)
    mon = Monitor(
        engine=engine,
        source=source,
        gps_factory=GpsSampleFactory(_SITE),
        holdover=HoldoverModel(window=50),
        cn0_collector=Cn0Collector(),
        config=RunnerConfig(ntp_poll_s=999.0, staleness_check_s=999.0, join_timeout_s=2.0),
        time_func=_epoch_clock(_START.timestamp()),
    )
    mon.start()
    assert mon.source_exhausted.wait(timeout=5.0), "source did not drain"
    mon.stop()
    return store


def test_simulator_source_emits_gsv_and_rmc():
    sim = NmeaSimulator(_SITE, _START, seed=0)
    lines = list(SimulatorSource(sim, duration_s=3.0, scenario=Cn0Uniform(), rate_hz=1.0).lines())
    assert any("GSV" in ln for ln in lines), "source must emit GSV sentences"
    assert any("RMC" in ln for ln in lines), "source must still emit RMC sentences"


def test_cn0_uniform_run_raises_cn0_alarms():
    store = _run_direct(Cn0Uniform(begin_at_s=0.0))
    cn0_alarms = [a for a in store.alarms() if a.channel == CH_GPS_CN0_SPREAD]
    assert cn0_alarms, "a uniform-C/N0 spoof must alarm on gps_cn0_spread"
    store.close()


def test_cn0_uniform_all_alarms_every_constellation():
    store = _run_direct(Cn0Uniform(begin_at_s=0.0))
    alarmed = {a.channel for a in store.alarms()}
    assert "gps_cn0_spread" in alarmed
    assert "glonass_cn0_spread" in alarmed
    store.close()


def test_spoof_isolated_to_one_constellation():
    # Flattening only GPS: GPS alarms, GLONASS records samples but stays quiet.
    store = _run_direct(Cn0Uniform(begin_at_s=0.0, talkers={"GP"}))
    alarmed = {a.channel for a in store.alarms()}
    assert "gps_cn0_spread" in alarmed
    assert "glonass_cn0_spread" not in alarmed
    assert store.samples("glonass_cn0_spread"), "GLONASS still monitored"
    store.close()


def test_clean_run_has_cn0_samples_and_no_cn0_alarm():
    store = _run_direct(Clean())
    assert store.samples(CH_GPS_CN0_SPREAD), "clean run should record spread samples"
    cn0_alarms = [a for a in store.alarms() if a.channel == CH_GPS_CN0_SPREAD]
    assert cn0_alarms == [], "a healthy wide spread must not alarm"
    store.close()


def test_build_monitor_wires_cn0_collector():
    args = build_args([
        "--source", "sim", "--scenario", "clean", "--sim-duration", "4",
        "--lat", "51.5", "--lon", "0.0", "--db", ":memory:",
    ])
    mon, store = build_monitor(args)
    mon.start()
    assert mon.source_exhausted.wait(timeout=5.0)
    mon.stop()
    # Collector wired => spread samples recorded from the GSV stream.
    assert store.samples(CH_GPS_CN0_SPREAD), "runner must wire the C/N0 collector"
    store.close()
