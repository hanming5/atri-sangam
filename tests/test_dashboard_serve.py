"""Live-dashboard wiring: ``build_serve`` opens the daemon's db read-only and
assembles what the Dash app needs, without importing Dash.

It deliberately builds no ``MonitorConfig``: thresholds are read from the store,
so the bands drawn are the bands the daemon enforced.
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

    store, refresh_ms, window_s, port, title = build_serve(
        ["--db", path, "--name", "shackleton", "--port", "9001"]
    )
    try:
        assert title == "shackleton"
        assert port == 9001
        assert refresh_ms == 2000  # default
        assert window_s == 900.0  # default
        assert store.channels() == ["ntp_time_offset"]
    finally:
        store.close()


def test_build_serve_accepts_a_window(tmp_path):
    path = str(tmp_path / "live.db")
    _seed_db(path)

    store, _refresh, window_s, _port, _title = build_serve(
        ["--db", path, "--window-s", "300"]
    )
    try:
        assert window_s == 300.0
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


def test_build_demo_publishes_state_so_the_demo_renders():
    """The demo has no daemon; without published state there are no pills."""
    from atri_sangam.dashboard.app import build_demo

    store, title, port = build_demo(["--scenario", "time_walk"])
    try:
        statuses = store.channel_statuses()
        assert statuses, "demo must publish channel status or it renders nothing"
        assert any(s.status.value == "alarm" for s in statuses), (
            "the time_walk scenario must leave at least one channel alarmed"
        )
        bands = {t.channel: t for t in store.channel_thresholds()}
        assert bands, "demo must publish thresholds or no bands are drawn"
        assert title
        assert port == 8050
    finally:
        store.close()
