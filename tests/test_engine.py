"""End-to-end tests: simulator -> GPS collector -> engine -> alarms/store.

These are the acceptance tests for the project's core promise: clean GPS
produces no alarms; each attack class is caught by the intended detector.
"""

from __future__ import annotations

from atri_sangam.collectors.gps import GpsSampleFactory
from atri_sangam.discrepancy.engine import DiscrepancyEngine
from atri_sangam.models import CH_GPS_POSITION, CH_GPS_TIME
from atri_sangam.simulators.nmea_sim import Clean, Dropout, PositionJump, TimeWalk
from atri_sangam.storage.store import SqliteStore


def run(simulator, site, monitor_config, scenario, duration=180.0, store=None):
    engine = DiscrepancyEngine(monitor_config, store=store)
    factory = GpsSampleFactory(site)
    for frame in simulator.frames(duration, scenario):
        if frame.rmc is not None:
            for sample in factory.samples_from_rmc(frame.rmc, frame.true_unix_time):
                engine.ingest(sample)
        engine.check_staleness(frame.true_unix_time)
    return engine


class TestCleanScenario:
    def test_no_alarms_on_healthy_gps(self, simulator, site, monitor_config):
        engine = run(simulator, site, monitor_config, Clean())
        assert engine.alarms == [], (
            "false alarms on clean data: " + "; ".join(a.message for a in engine.alarms)
        )
        status = engine.status()
        assert status[CH_GPS_TIME]["status"] == "ok"
        assert status[CH_GPS_POSITION]["status"] == "ok"
        assert status[CH_GPS_TIME]["samples"] == 180


class TestTimeWalk:
    def test_slow_walk_caught_by_cusum_not_step(
        self, simulator, site, monitor_config
    ):
        """0.002 s/s never exceeds the 0.5 s step threshold within 180 s
        (reaches ~0.34 s) — only CUSUM should catch it."""
        engine = run(
            simulator, site, monitor_config,
            TimeWalk(rate_s_per_s=0.002, begin_at_s=10),
        )
        time_alarms = [a for a in engine.alarms if a.channel == CH_GPS_TIME]
        assert time_alarms, "slow time walk was not detected"
        assert all(a.detector == "cusum" for a in time_alarms)
        first = time_alarms[0]
        assert first.value > first.threshold
        assert "slow-walk" in first.message

    def test_fast_jump_caught_by_step(self, simulator, site, monitor_config):
        engine = run(
            simulator, site, monitor_config,
            TimeWalk(rate_s_per_s=1.0, begin_at_s=10), duration=30,
        )
        detectors = {a.detector for a in engine.alarms if a.channel == CH_GPS_TIME}
        assert "step" in detectors


class TestPositionJump:
    def test_jump_caught_by_step_detector(self, simulator, site, monitor_config):
        engine = run(
            simulator, site, monitor_config,
            PositionJump(east_m=80, north_m=60, at_s=60), duration=120,
        )
        pos_alarms = [a for a in engine.alarms if a.channel == CH_GPS_POSITION]
        assert pos_alarms, "100 m position jump was not detected"
        assert pos_alarms[0].detector == "step"
        # Alarm must not fire before the jump.
        assert pos_alarms[0].timestamp >= simulator._start.timestamp() + 60


class TestDropout:
    def test_outage_raises_staleness_alarm_once(
        self, simulator, site, monitor_config
    ):
        engine = run(
            simulator, site, monitor_config,
            Dropout(begin_at_s=30, duration_s=45), duration=120,
        )
        stale = [a for a in engine.alarms if a.detector == "staleness"]
        # Both GPS channels go silent; each alarms exactly once per outage.
        channels = sorted(a.channel for a in stale)
        assert channels == [CH_GPS_POSITION, CH_GPS_TIME]
        for a in stale:
            assert a.value > a.threshold
            assert "outage or jamming" in a.message


class TestPersistence:
    def test_samples_and_alarms_persisted(self, simulator, site, monitor_config):
        with SqliteStore(":memory:") as store:
            engine = run(
                simulator, site, monitor_config,
                PositionJump(east_m=80, north_m=60, at_s=10), duration=30,
                store=store,
            )
            assert len(store.samples(CH_GPS_TIME)) == 30
            assert len(store.samples(CH_GPS_POSITION)) == 30
            stored = store.alarms()
            assert len(stored) == len(engine.alarms)
            assert stored[0].detector == engine.alarms[0].detector
            assert sorted(store.channels()) == [CH_GPS_POSITION, CH_GPS_TIME]
