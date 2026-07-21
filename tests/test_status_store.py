"""Channel status and thresholds round-trip through the SQLite store."""

from __future__ import annotations

import pytest

from atri_sangam.exceptions import StorageError, StoreSchemaError
from atri_sangam.models import ChannelStatus, ChannelStatusRecord, ChannelThresholds
from atri_sangam.storage.store import SqliteStore


def _status(channel="gps_time_offset", status=ChannelStatus.OK, updated=1.0):
    return ChannelStatusRecord(
        channel=channel, status=status, last_value=0.1, last_timestamp=1.0,
        sample_count=3, alarm_count=0, updated_timestamp=updated,
    )


def _thresholds(channel="gps_time_offset"):
    return ChannelThresholds(
        channel=channel, step_threshold=0.5, step_target=0.0, cusum_k=0.05,
        cusum_h=0.5, cusum_target=0.0, max_sample_age_s=10.0,
    )


def test_status_round_trip():
    store = SqliteStore(":memory:")
    store.set_channel_status(_status())
    assert store.channel_statuses() == [_status()]


def test_status_upserts_rather_than_duplicating():
    store = SqliteStore(":memory:")
    store.set_channel_status(_status(status=ChannelStatus.OK, updated=1.0))
    store.set_channel_status(_status(status=ChannelStatus.ALARM, updated=2.0))
    rows = store.channel_statuses()
    assert len(rows) == 1
    assert rows[0].status is ChannelStatus.ALARM
    assert rows[0].updated_timestamp == 2.0


def test_thresholds_round_trip_including_target():
    store = SqliteStore(":memory:")
    t = ChannelThresholds(
        channel="gps_cn0_spread", step_threshold=3.0, step_target=6.0,
        cusum_k=0.5, cusum_h=5.0, cusum_target=6.0, max_sample_age_s=30.0,
    )
    store.set_channel_thresholds(t)
    assert store.channel_thresholds() == [t]


def test_thresholds_upsert():
    store = SqliteStore(":memory:")
    store.set_channel_thresholds(_thresholds())
    store.set_channel_thresholds(_thresholds())
    assert len(store.channel_thresholds()) == 1


def test_readonly_store_refuses_status_writes(tmp_path):
    path = str(tmp_path / "s.db")
    SqliteStore(path).close()
    reader = SqliteStore.open_readonly(path)
    with pytest.raises(StorageError):
        reader.set_channel_status(_status())
    with pytest.raises(StorageError):
        reader.set_channel_thresholds(_thresholds())


def test_reading_status_from_a_pre_change_database_fails_loudly(tmp_path):
    """A viewer opening an older daemon's database gets an actionable error."""
    import sqlite3

    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE samples (id INTEGER PRIMARY KEY, channel TEXT, ts REAL, value REAL)"
    )
    conn.commit()
    conn.close()

    reader = SqliteStore.open_readonly(path)
    with pytest.raises(StoreSchemaError, match="restart the daemon"):
        reader.channel_statuses()
    with pytest.raises(StoreSchemaError, match="restart the daemon"):
        reader.channel_thresholds()
