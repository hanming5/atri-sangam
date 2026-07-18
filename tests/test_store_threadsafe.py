"""SqliteStore must be usable across threads (the Monitor's single lock
serializes every write, so check_same_thread can be disabled safely)."""

from __future__ import annotations

import threading

from atri_sangam.models import Sample
from atri_sangam.storage.store import SqliteStore


def test_write_from_another_thread_succeeds():
    store = SqliteStore(":memory:")
    errors: list[Exception] = []

    def writer():
        try:
            store.add_sample(Sample("ntp_time_offset", 1.0, 0.01))
        except Exception as exc:  # noqa: BLE001 - capture cross-thread error
            errors.append(exc)

    t = threading.Thread(target=writer)
    t.start()
    t.join()

    assert errors == [], f"cross-thread write raised: {errors}"
    assert len(store.samples("ntp_time_offset")) == 1
    store.close()
