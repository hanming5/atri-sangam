"""Runner and dashboard select the persistence backend via --store/--dsn."""

from __future__ import annotations

import pytest

from atri_sangam.exceptions import ConfigError
from atri_sangam.storage.store import SqliteStore

_HAS_PSYCOPG = False
try:  # the timescale fail-fast tests only assert when the driver is absent
    import psycopg  # noqa: F401

    _HAS_PSYCOPG = True
except ImportError:
    pass


class TestRunnerStoreSelection:
    def _args(self, extra):
        from atri_sangam.runner.cli import build_args

        return build_args(
            ["--source", "sim", "--scenario", "clean", "--sim-duration", "3",
             "--lat", "51.5", "--lon", "0.0", *extra]
        )

    def test_sqlite_default_builds_and_runs(self):
        from atri_sangam.runner.cli import build_monitor

        mon, store = build_monitor(self._args(["--db", ":memory:"]))
        assert isinstance(store, SqliteStore)
        mon.start()
        assert mon.source_exhausted.wait(timeout=5.0)
        mon.stop()
        store.close()

    @pytest.mark.skipif(_HAS_PSYCOPG, reason="psycopg installed; fail-fast not exercised")
    def test_timescale_without_driver_fails_fast(self):
        from atri_sangam.runner.cli import build_monitor

        with pytest.raises(ConfigError):
            build_monitor(self._args(["--store", "timescale", "--dsn", "postgres://x"]))


class TestDashboardStoreSelection:
    @pytest.mark.skipif(_HAS_PSYCOPG, reason="psycopg installed; fail-fast not exercised")
    def test_timescale_without_driver_fails_fast(self):
        from atri_sangam.dashboard.app import build_serve

        with pytest.raises(ConfigError):
            build_serve(["--store", "timescale", "--dsn", "postgres://x"])
