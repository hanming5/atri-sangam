"""open_store selects a persistence backend by name behind the Store protocol."""

from __future__ import annotations

import pytest

from atri_sangam.exceptions import ConfigError
from atri_sangam.storage.base import Store
from atri_sangam.storage.factory import open_store
from atri_sangam.storage.store import SqliteStore


def test_sqlite_kind_builds_sqlite_store():
    store = open_store("sqlite", ":memory:")
    assert isinstance(store, SqliteStore)
    assert isinstance(store, Store)
    store.close()


def test_sqlite_read_only(tmp_path):
    path = str(tmp_path / "live.db")
    SqliteStore(path).close()  # create it
    store = open_store("sqlite", path, read_only=True)
    assert isinstance(store, SqliteStore)
    store.close()


def test_unknown_kind_raises_config_error():
    with pytest.raises(ConfigError):
        open_store("mongodb", "x")


def test_timescale_without_driver_fails_fast():
    try:
        import psycopg  # noqa: F401
    except ImportError:
        with pytest.raises(ConfigError):
            open_store("timescale", "postgres://x")
    else:
        pytest.skip("psycopg installed; fail-fast path not exercised")
