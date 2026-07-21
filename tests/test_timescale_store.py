"""TimescaleStore logic, exercised offline with an injected fake psycopg
connection — no database server required.
"""

from __future__ import annotations

import pytest

from atri_sangam.exceptions import StorageError
from atri_sangam.models import (
    Alarm,
    ChannelStatus,
    ChannelStatusRecord,
    ChannelThresholds,
    Sample,
)
from atri_sangam.storage.base import Store
from atri_sangam.storage.timescale import TimescaleStore


class _FakeCursor:
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        if self._conn.raise_on_execute is not None:
            raise self._conn.raise_on_execute
        self._conn.executed.append((" ".join(sql.split()), params))

    def fetchall(self):
        return self._conn.fetch_rows


class _FakeConn:
    def __init__(self):
        self.executed: list[tuple] = []
        self.fetch_rows: list[tuple] = []
        self.commits = 0
        self.closed = False
        self.raise_on_execute: Exception | None = None

    def cursor(self):
        return _FakeCursor(self)

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed = True


def _store(conn=None, read_only=False):
    conn = conn or _FakeConn()
    store = TimescaleStore("postgres://x", connect=lambda: conn, read_only=read_only)
    return store, conn


def _sql_blob(conn) -> str:
    return " || ".join(sql for sql, _ in conn.executed)


def test_timescale_store_satisfies_protocol():
    store, _ = _store()
    assert isinstance(store, Store)


def test_init_creates_hypertables():
    _, conn = _store()
    blob = _sql_blob(conn)
    assert blob.count("create_hypertable") == 2
    assert "samples" in blob and "alarms" in blob


def test_time_dimension_is_timestamptz_not_float():
    # TimescaleDB rejects a DOUBLE PRECISION hypertable dimension; the time
    # column must be TIMESTAMPTZ. Guard against regressing to a float column.
    _, conn = _store()
    blob = _sql_blob(conn)
    assert "ts TIMESTAMPTZ" in blob
    assert "DOUBLE PRECISION NOT NULL, value" not in blob  # ts is not float


def test_open_readonly_creates_no_schema():
    conn = _FakeConn()
    TimescaleStore.open_readonly("postgres://x", connect=lambda: conn)
    assert conn.executed == []


def test_add_sample_inserts_and_commits():
    store, conn = _store()
    conn.executed.clear()
    store.add_sample(Sample("gps_time_offset", 1.0, 0.02))
    sql, params = conn.executed[-1]
    assert "INSERT INTO samples" in sql
    assert params == ("gps_time_offset", 1.0, 0.02)
    assert conn.commits >= 1


def test_add_alarm_inserts_six_fields():
    store, conn = _store()
    conn.executed.clear()
    store.add_alarm(Alarm("gps_time_offset", 2.0, "step", 0.9, 0.5, "jump"))
    sql, params = conn.executed[-1]
    assert "INSERT INTO alarms" in sql
    assert params == ("gps_time_offset", 2.0, "step", 0.9, 0.5, "jump")


def test_samples_selects_and_maps_rows():
    store, conn = _store()
    conn.fetch_rows = [("gps_time_offset", 1.0, 0.02), ("gps_time_offset", 2.0, 0.03)]
    out = store.samples("gps_time_offset")
    assert out == [
        Sample("gps_time_offset", 1.0, 0.02),
        Sample("gps_time_offset", 2.0, 0.03),
    ]
    sql, params = conn.executed[-1]
    assert "FROM samples" in sql and "channel = %s" in sql
    assert params == ("gps_time_offset",)


def test_samples_since_filter():
    store, conn = _store()
    conn.fetch_rows = []
    store.samples("gps_time_offset", since=5.0)
    sql, params = conn.executed[-1]
    assert "ts >= to_timestamp(%s)" in sql
    assert params == ("gps_time_offset", 5.0)


def test_alarms_maps_rows():
    store, conn = _store()
    conn.fetch_rows = [("gps_time_offset", 2.0, "step", 0.9, 0.5, "jump")]
    assert store.alarms() == [Alarm("gps_time_offset", 2.0, "step", 0.9, 0.5, "jump")]


def test_channels_maps_rows():
    store, conn = _store()
    conn.fetch_rows = [("gps_time_offset",), ("ntp_time_offset",)]
    assert store.channels() == ["gps_time_offset", "ntp_time_offset"]


def test_driver_error_becomes_storage_error():
    store, conn = _store()
    conn.raise_on_execute = RuntimeError("boom")
    with pytest.raises(StorageError):
        store.add_sample(Sample("gps_time_offset", 1.0, 0.02))


def test_timescale_writes_channel_status_with_upsert_sql():
    store, conn = _store()
    conn.executed.clear()
    store.set_channel_status(
        ChannelStatusRecord(
            channel="gps_time_offset", status=ChannelStatus.ALARM,
            last_value=0.4, last_timestamp=10.0, sample_count=2,
            alarm_count=1, updated_timestamp=11.0,
        )
    )
    sql, params = conn.executed[-1]
    assert "INSERT INTO channel_status" in sql
    assert "ON CONFLICT (channel) DO UPDATE" in sql
    assert params[0] == "gps_time_offset"
    assert params[1] == "alarm"  # the enum's value, not its repr


def test_timescale_writes_channel_thresholds_with_upsert_sql():
    store, conn = _store()
    conn.executed.clear()
    store.set_channel_thresholds(
        ChannelThresholds(
            channel="gps_cn0_spread", step_threshold=3.0, step_target=6.0,
            cusum_k=0.5, cusum_h=5.0, cusum_target=6.0, max_sample_age_s=30.0,
        )
    )
    sql, params = conn.executed[-1]
    assert "INSERT INTO channel_thresholds" in sql
    assert "ON CONFLICT (channel) DO UPDATE" in sql
    assert params == ("gps_cn0_spread", 3.0, 6.0, 0.5, 5.0, 6.0, 30.0)


def test_timescale_creates_state_tables_but_not_as_hypertables():
    # They are keyed state, one row per channel — nothing to partition on.
    _, conn = _store()
    blob = _sql_blob(conn)
    assert "CREATE TABLE IF NOT EXISTS channel_status" in blob
    assert "CREATE TABLE IF NOT EXISTS channel_thresholds" in blob
    assert "create_hypertable('channel_status'" not in blob
    assert "create_hypertable('channel_thresholds'" not in blob


def test_timescale_reads_channel_thresholds():
    store, conn = _store()
    conn.fetch_rows = [("gps_cn0_spread", 3.0, 6.0, 0.5, 5.0, 6.0, 30.0)]
    assert store.channel_thresholds() == [
        ChannelThresholds(
            channel="gps_cn0_spread", step_threshold=3.0, step_target=6.0,
            cusum_k=0.5, cusum_h=5.0, cusum_target=6.0, max_sample_age_s=30.0,
        )
    ]


def test_timescale_reads_channel_statuses():
    store, conn = _store()
    conn.fetch_rows = [("gps_time_offset", "stale", 0.4, 10.0, 2, 1, 11.0)]
    assert store.channel_statuses() == [
        ChannelStatusRecord(
            channel="gps_time_offset", status=ChannelStatus.STALE,
            last_value=0.4, last_timestamp=10.0, sample_count=2,
            alarm_count=1, updated_timestamp=11.0,
        )
    ]
