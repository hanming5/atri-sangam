"""Live-dashboard wiring: ``build_serve`` opens the daemon's db read-only and
assembles the store + config the Dash app needs, without importing Dash.
"""

from __future__ import annotations

import pytest

from atri_sangam.dashboard.app import build_serve
from atri_sangam.exceptions import StorageError
from atri_sangam.models import Sample
from atri_sangam.storage.store import SqliteStore


def _seed_db(path: str) -> None:
    store = SqliteStore(path)
    store.add_sample(Sample("ntp_time_offset", 1.0, 0.02))
    store.close()


def test_build_serve_reads_existing_db(tmp_path):
    path = str(tmp_path / "live.db")
    _seed_db(path)

    store, config, refresh_ms, port = build_serve(
        ["--db", path, "--name", "shackleton", "--port", "9001"]
    )
    try:
        assert config.site.name == "shackleton"
        assert port == 9001
        assert refresh_ms == 2000  # default
        assert store.channels() == ["ntp_time_offset"]
    finally:
        store.close()


def test_build_serve_requires_db(tmp_path):
    # sqlite is the default backend; without --db there is no target to open.
    from atri_sangam.exceptions import ConfigError

    with pytest.raises(ConfigError):
        build_serve(["--name", "site"])


def test_build_serve_missing_db_path_fails_fast(tmp_path):
    missing = str(tmp_path / "nope.db")
    with pytest.raises(StorageError):
        build_serve(["--db", missing])
