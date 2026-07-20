"""The Store protocol is the shared persistence interface both backends satisfy."""

from __future__ import annotations

from atri_sangam.storage.base import Store
from atri_sangam.storage.store import SqliteStore


def test_sqlite_store_satisfies_store_protocol():
    assert isinstance(SqliteStore(":memory:"), Store)


def test_plain_object_does_not_satisfy_store_protocol():
    assert not isinstance(object(), Store)
