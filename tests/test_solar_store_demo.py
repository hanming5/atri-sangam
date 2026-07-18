"""Solar predictor invariants, storage error paths, and demo smoke tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from atri_sangam.demo import run_scenario
from atri_sangam.exceptions import ConfigError, AtriSangamError, StorageError
from atri_sangam.models import Alarm, Sample
from atri_sangam.predictors.solar import elevation_residual_deg, solar_position
from atri_sangam.storage.store import SqliteStore


class TestSolarPosition:
    """Invariant-based checks chosen to catch sign/quadrant errors while
    tolerating the ~0.01 deg truncation of the low-precision series."""

    def test_equinox_declination_near_zero(self):
        # 2026 March equinox is ~14:46 UTC on Mar 20.
        pos = solar_position(
            datetime(2026, 3, 20, 14, 46, tzinfo=timezone.utc), 0.0, 0.0
        )
        assert abs(pos.declination_deg) < 0.5

    def test_equinox_noon_sun_near_zenith_at_origin(self):
        # Scan around solar noon at (0, 0); equation of time shifts it ~12:07.
        best = max(
            (
                solar_position(
                    datetime(2026, 3, 20, 11, 45, tzinfo=timezone.utc)
                    + timedelta(minutes=m),
                    0.0,
                    0.0,
                ).elevation_deg
                for m in range(0, 45)
            ),
        )
        assert best > 85.0

    def test_midnight_sun_below_horizon_at_origin(self):
        pos = solar_position(
            datetime(2026, 3, 20, 0, 7, tzinfo=timezone.utc), 0.0, 0.0
        )
        assert pos.elevation_deg < -80.0

    def test_afternoon_sun_is_west_in_northern_midlatitudes(self):
        pos = solar_position(
            datetime(2026, 7, 18, 16, 0, tzinfo=timezone.utc), 51.4779, -0.0015
        )
        assert 180.0 < pos.azimuth_deg < 360.0, "afternoon sun must be west of north-south line"
        assert pos.elevation_deg > 0

    def test_elevation_decreases_after_noon(self):
        site = (51.4779, -0.0015)
        e13 = solar_position(
            datetime(2026, 7, 18, 13, 0, tzinfo=timezone.utc), *site
        ).elevation_deg
        e17 = solar_position(
            datetime(2026, 7, 18, 17, 0, tzinfo=timezone.utc), *site
        ).elevation_deg
        assert e13 > e17

    def test_naive_datetime_rejected(self):
        with pytest.raises(ConfigError):
            solar_position(datetime(2026, 7, 18, 12, 0), 0.0, 0.0)

    def test_bad_latitude_rejected(self):
        with pytest.raises(ConfigError):
            solar_position(
                datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc), 95.0, 0.0
            )

    def test_residual_zero_for_perfect_observation(self):
        dt = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)
        predicted = solar_position(dt, 51.4779, -0.0015).elevation_deg
        assert elevation_residual_deg(predicted, dt, 51.4779, -0.0015) == pytest.approx(
            0.0, abs=1e-9
        )


class TestSqliteStore:
    def test_roundtrip(self):
        with SqliteStore(":memory:") as store:
            store.add_sample(Sample("ch", 1.0, 0.5))
            store.add_alarm(Alarm("ch", 1.0, "step", 0.5, 0.1, "msg"))
            assert store.samples("ch") == [Sample("ch", 1.0, 0.5)]
            assert store.alarms()[0].message == "msg"

    def test_since_filter(self):
        with SqliteStore(":memory:") as store:
            for t in (1.0, 2.0, 3.0):
                store.add_sample(Sample("ch", t, t))
            assert len(store.samples("ch", since=2.0)) == 2

    def test_write_after_close_raises_storage_error(self):
        store = SqliteStore(":memory:")
        store.close()
        with pytest.raises(StorageError):
            store.add_sample(Sample("ch", 1.0, 0.5))

    def test_unopenable_path_raises_storage_error(self, tmp_path):
        with pytest.raises(StorageError):
            SqliteStore(str(tmp_path / "no" / "such" / "dir" / "db.sqlite"))


class TestDemo:
    def test_clean_scenario_produces_no_alarms(self):
        assert run_scenario("clean", duration_s=60).alarms == []

    def test_each_attack_scenario_produces_alarms(self):
        for name in ("time_walk", "position_jump", "dropout"):
            engine = run_scenario(name, duration_s=180)
            assert engine.alarms, f"scenario {name} produced no alarms"

    def test_unknown_scenario_raises(self):
        with pytest.raises(AtriSangamError):
            run_scenario("nope")


class TestDashboardImportGuard:
    def test_create_app_builds_or_fails_cleanly(self, monitor_config):
        """With dash installed the app builds; without it we get a typed,
        actionable error — never a bare ImportError."""
        from atri_sangam.dashboard.app import create_app

        store = SqliteStore(":memory:")
        try:
            import dash  # noqa: F401
        except ImportError:
            with pytest.raises(AtriSangamError, match="pip install"):
                create_app(store, monitor_config)
        else:
            app = create_app(store, monitor_config)
            assert app is not None
