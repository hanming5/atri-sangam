"""Runner step methods — single-threaded, deterministic, injectable."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from atri_sangam.collectors.gps import GpsSampleFactory
from atri_sangam.collectors.holdover import HoldoverModel
from atri_sangam.config import MonitorConfig, SiteConfig
from atri_sangam.discrepancy.engine import DiscrepancyEngine
from atri_sangam.exceptions import CollectorTimeout
from atri_sangam.models import CH_GPS_TIME, CH_NTP_TIME, CH_HOLDOVER, Sample
from atri_sangam.runner.config import RunnerConfig
from atri_sangam.runner.monitor import Monitor
from atri_sangam.simulators.nmea_sim import Clean, NmeaSimulator

SITE = SiteConfig(name="t", latitude_deg=51.5, longitude_deg=0.0, altitude_m=10.0)
START = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)


def build(engine=None, *, ntp_collector=None, time_func=None):
    engine = engine or DiscrepancyEngine(MonitorConfig(site=SITE))
    mon = Monitor(
        engine=engine,
        source=None,  # step tests call _*_step directly; no source needed
        gps_factory=GpsSampleFactory(SITE),
        holdover=HoldoverModel(window=50),
        ntp_collector=ntp_collector,
        config=RunnerConfig(ntp_poll_s=0.01, staleness_check_s=0.01, join_timeout_s=1.0),
        time_func=time_func or (lambda: 1000.0),
    )
    return engine, mon


class TestRunnerConfig:
    def test_rejects_nonpositive_cadence(self):
        from atri_sangam.exceptions import ConfigError

        with pytest.raises(ConfigError):
            RunnerConfig(ntp_poll_s=0.0)
        with pytest.raises(ConfigError):
            RunnerConfig(staleness_check_s=-1.0)


class TestNmeaStep:
    def test_derives_holdover_residual_pre_update(self):
        engine, mon = build()
        sim = NmeaSimulator(SITE, START, seed=1)
        lines = [f.rmc for f in sim.frames(4.0, Clean()) if f.rmc]
        # Step 1: 1 holdover point → not ready → no residual.
        mon._nmea_step(lines[0], local_unix_time=START.timestamp())
        assert engine.status()[CH_GPS_TIME]["samples"] == 1
        assert CH_HOLDOVER not in engine.status()
        # Step 2: model reaches 2 points only AFTER this step; residual is
        # computed PRE-update, so the holdover channel is still absent here.
        mon._nmea_step(lines[1], local_unix_time=START.timestamp() + 1.0)
        assert CH_HOLDOVER not in engine.status()
        # Step 3: model was ready at entry (2 points) → residual ingested now.
        mon._nmea_step(lines[2], local_unix_time=START.timestamp() + 2.0)
        assert CH_HOLDOVER in engine.status()

    def test_bad_line_is_dropped_not_raised(self):
        engine, mon = build()
        mon._nmea_step("not a sentence", local_unix_time=1000.0)  # must not raise
        assert engine.status() == {}


class TestNtpStep:
    def test_single_sample_collector_ingested(self):
        engine, mon = build(
            ntp_collector=_StubCollector(Sample(CH_NTP_TIME, 1000.0, 0.02))
        )
        mon._ntp_step()
        assert engine.status()[CH_NTP_TIME]["samples"] == 1

    def test_list_collector_all_samples_ingested(self):
        engine, mon = build(
            ntp_collector=_StubCollector(
                [Sample(CH_NTP_TIME, 1000.0, 0.02), Sample("ntp_consensus_spread", 1000.0, 0.01)]
            )
        )
        mon._ntp_step()
        assert engine.status()[CH_NTP_TIME]["samples"] == 1
        assert engine.status()["ntp_consensus_spread"]["samples"] == 1

    def test_collector_failure_is_swallowed(self):
        engine, mon = build(ntp_collector=_FailingCollector(CollectorTimeout("down")))
        mon._ntp_step()  # must not raise
        assert engine.status() == {}


class TestStalenessStep:
    def test_flags_silent_channel(self):
        engine = DiscrepancyEngine(MonitorConfig(site=SITE))
        engine.ingest(Sample(CH_NTP_TIME, 0.0, 0.02))  # last sample at t=0
        _, mon = build(engine=engine)
        mon._staleness_step(now=10_000.0)  # far past max_sample_age
        assert engine.status()[CH_NTP_TIME]["status"] == "stale"


class _StubCollector:
    def __init__(self, result):
        self._result = result

    def collect(self):
        return self._result


class _FailingCollector:
    def __init__(self, exc):
        self._exc = exc

    def collect(self):
        raise self._exc
