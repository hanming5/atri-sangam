"""Simulator tests: valid output, determinism, and scenario semantics."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from atri_sangam.collectors import nmea
from atri_sangam.exceptions import SimulationError
from atri_sangam.geo import haversine_m
from atri_sangam.simulators.nmea_sim import (
    Clean,
    Dropout,
    NmeaSimulator,
    PositionJump,
    TimeWalk,
)


class TestOutputValidity:
    def test_all_sentences_have_valid_checksums(self, simulator, site):
        for frame in simulator.frames(30, Clean()):
            nmea.validate_sentence(frame.rmc)
            nmea.validate_sentence(frame.gga)

    def test_clean_positions_near_site(self, simulator, site):
        for frame in simulator.frames(60, Clean()):
            rmc = nmea.parse_rmc(frame.rmc)
            err = haversine_m(
                rmc.latitude_deg, rmc.longitude_deg,
                site.latitude_deg, site.longitude_deg,
            )
            assert err < 15.0, "clean noise must stay under step threshold"

    def test_clean_time_matches_truth(self, simulator):
        for frame in simulator.frames(10, Clean()):
            rmc = nmea.parse_rmc(frame.rmc)
            assert rmc.time_utc.timestamp() == pytest.approx(
                frame.true_unix_time, abs=0.51  # sentences carry whole seconds
            )


class TestDeterminism:
    def test_same_seed_same_stream(self, site):
        start = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)
        a = [f.rmc for f in NmeaSimulator(site, start, seed=1).frames(20, Clean())]
        b = [f.rmc for f in NmeaSimulator(site, start, seed=1).frames(20, Clean())]
        c = [f.rmc for f in NmeaSimulator(site, start, seed=2).frames(20, Clean())]
        assert a == b
        assert a != c


class TestScenarios:
    def test_time_walk_offset_grows(self, simulator):
        frames = list(simulator.frames(100, TimeWalk(rate_s_per_s=0.1, begin_at_s=0)))
        last = nmea.parse_rmc(frames[-1].rmc)
        offset = last.time_utc.timestamp() - frames[-1].true_unix_time
        assert offset == pytest.approx(0.1 * 99, abs=0.51)

    def test_position_jump_applied_after_at_s(self, simulator, site):
        frames = list(simulator.frames(40, PositionJump(east_m=100, north_m=0, at_s=20)))
        before = nmea.parse_rmc(frames[5].rmc)
        after = nmea.parse_rmc(frames[35].rmc)
        err_before = haversine_m(
            before.latitude_deg, before.longitude_deg,
            site.latitude_deg, site.longitude_deg,
        )
        err_after = haversine_m(
            after.latitude_deg, after.longitude_deg,
            site.latitude_deg, site.longitude_deg,
        )
        assert err_before < 15.0
        assert err_after == pytest.approx(100.0, abs=15.0)

    def test_dropout_yields_empty_frames(self, simulator):
        frames = list(simulator.frames(30, Dropout(begin_at_s=10, duration_s=10)))
        assert all(f.rmc is None for f in frames[10:20])
        assert all(f.rmc is not None for f in frames[:10])
        assert all(f.rmc is not None for f in frames[20:])


class TestValidation:
    def test_naive_start_time_rejected(self, site):
        with pytest.raises(SimulationError):
            NmeaSimulator(site, datetime(2026, 7, 18, 12, 0))

    def test_bad_duration_rejected(self, simulator):
        with pytest.raises(SimulationError):
            list(simulator.frames(-5, Clean()))

    def test_bad_scenario_params_rejected(self):
        with pytest.raises(SimulationError):
            Dropout(begin_at_s=0, duration_s=0)
        with pytest.raises(SimulationError):
            PositionJump(east_m=1, north_m=1, at_s=-1)
