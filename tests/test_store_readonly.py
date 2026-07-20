"""Read-only viewer access + WAL concurrency for SqliteStore.

The dashboard opens the daemon's live db read-only; the daemon's on-disk store
runs in WAL so a reader and the committing writer do not contend on a lock.
"""

from __future__ import annotations

import pytest

from atri_sangam.exceptions import StorageError
from atri_sangam.models import Sample
from atri_sangam.storage.store import SqliteStore


def test_open_readonly_reads_rows_written_by_writer(tmp_path):
    path = str(tmp_path / "live.db")
    writer = SqliteStore(path)
    writer.add_sample(Sample("ntp_time_offset", 1.0, 0.02))
    writer.add_sample(Sample("ntp_time_offset", 2.0, 0.03))

    reader = SqliteStore.open_readonly(path)
    try:
        assert reader.channels() == ["ntp_time_offset"]
        assert [s.value for s in reader.samples("ntp_time_offset")] == [0.02, 0.03]
    finally:
        reader.close()
        writer.close()


def test_open_readonly_missing_path_fails_fast(tmp_path):
    missing = str(tmp_path / "does-not-exist.db")
    with pytest.raises(StorageError):
        SqliteStore.open_readonly(missing)


def test_open_readonly_refuses_writes(tmp_path):
    path = str(tmp_path / "live.db")
    SqliteStore(path).close()

    reader = SqliteStore.open_readonly(path)
    try:
        with pytest.raises(StorageError):
            reader.add_sample(Sample("ntp_time_offset", 1.0, 0.02))
    finally:
        reader.close()


def test_on_disk_store_uses_wal(tmp_path):
    path = str(tmp_path / "live.db")
    store = SqliteStore(path)
    try:
        mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode.lower() == "wal"
    finally:
        store.close()
