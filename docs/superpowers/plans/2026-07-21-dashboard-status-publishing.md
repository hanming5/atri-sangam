# Dashboard Status & Threshold Publishing — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the daemon publish per-channel status and detector thresholds to the store, so the dashboard displays only values the monitor actually produced instead of inventing substitutes.

**Architecture:** Two new state tables behind the existing `Store` protocol, written by the runner and read by the dashboard. A small `StatusPublisher` holds the "only write on change" logic in one testable place. The dashboard stops constructing a `MonitorConfig` entirely and reads thresholds from the store.

**Tech Stack:** Python 3.10+, standard library only in the core (`dependencies = []`), SQLite + optional TimescaleDB, pytest.

**Spec:** `docs/superpowers/specs/2026-07-21-dashboard-status-publishing-design.md`

## Global Constraints

- **The core stays standard-library only.** `pyproject.toml` has `dependencies = []`. Nothing in this plan may add a core dependency; Dash/Plotly stay behind the `[dashboard]` extra and are imported inside functions.
- **Both backends implement the whole protocol.** `SqliteStore` and `TimescaleStore` both satisfy `Store`; a backend implementing half the interface is a defect, and `tests/test_store_protocol.py` asserts protocol conformance by `isinstance`.
- **Typed failures only.** Every storage failure raises `StorageError` (or a subclass) — never a bare `sqlite3` or driver exception. See `exceptions.py`.
- **Fail loudly at construction.** Frozen, slotted dataclasses with `__post_init__` validation, matching `config.py:43-113` and `models.py`.
- **Spec-first.** `openspec/specs/persistence/spec.md` gains a requirement in Task 7; scenarios there must be mirrored by real tests.
- **Do NOT merge to `main`.** Push the branch and open a PR.

## Corrections to the spec — read before starting

The spec was written before these three facts were verified in code. **The plan is correct; where they differ, follow the plan**, and Task 7 amends the spec.

1. **`staleness_limit_s` does not exist.** The real field is `DetectorConfig.max_sample_age_s` (`config.py:28`). All records and columns below use `max_sample_age_s`.
2. **`step_target` and `cusum_target` must be persisted.** `StepConfig` alarms on `abs(value - target) > threshold` and `target` is **not** always 0 — `CN0_DETECTOR` uses `StepConfig(threshold=3.0, target=6.0)` (`config.py:106`). Persisting the threshold alone would have the dashboard draw the C/N₀ band around 0 instead of around 6 dB-Hz — precisely the displayed-vs-enforced divergence this work exists to eliminate.
3. **`TimescaleStore(read_only=True)` has no client-side write guard.** It only skips schema creation (`timescale.py:86-88`); write rejection is enforced by Postgres permissions. Do **not** write a test asserting `TimescaleStore` raises on write when read-only — it will fail. SQLite's read-only guard is real (`mode=ro` URI) and is tested.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/atri_sangam/models.py` | **Modify.** Add `ChannelStatusRecord` and `ChannelThresholds` beside `Sample`/`Alarm`. |
| `src/atri_sangam/exceptions.py` | **Modify.** Add `StoreSchemaError(StorageError)`. |
| `src/atri_sangam/storage/base.py` | **Modify.** Four new methods on the `Store` protocol. |
| `src/atri_sangam/storage/store.py` | **Modify.** Two tables in `_SCHEMA`; four method implementations. |
| `src/atri_sangam/storage/timescale.py` | **Modify.** Same two tables and four methods for Postgres. |
| `src/atri_sangam/runner/publisher.py` | **Create.** `StatusPublisher` — all publish-on-change logic, no I/O of its own beyond the store. |
| `src/atri_sangam/runner/monitor.py` | **Modify.** Accept an optional publisher; drive it from the staleness sweep. |
| `src/atri_sangam/runner/cli.py` | **Modify.** Build the publisher, publish configured thresholds at startup. |
| `src/atri_sangam/dashboard/app.py` | **Modify.** Read status/thresholds; add `--window-s`; delete the fabricated `SiteConfig`. |
| `openspec/specs/persistence/spec.md` | **Modify.** New requirement + scenarios. |

---

### Task 1: Records, exception, and protocol

**Files:**
- Modify: `src/atri_sangam/models.py`
- Modify: `src/atri_sangam/exceptions.py`
- Modify: `src/atri_sangam/storage/base.py`
- Test: `tests/test_status_records.py` (create)

**Interfaces:**
- Consumes: `ChannelStatus` enum (`models.py:32-37`), `StorageError` (`exceptions.py:107`).
- Produces: `ChannelStatusRecord`, `ChannelThresholds`, `StoreSchemaError`, and four `Store` protocol methods — `set_channel_status(record)`, `channel_statuses()`, `set_channel_thresholds(record)`, `channel_thresholds()`. Every later task depends on these exact names.

- [ ] **Step 1: Write the failing test**

Create `tests/test_status_records.py`:

```python
"""Records the daemon publishes for viewers: channel status and thresholds."""

from __future__ import annotations

import pytest

from atri_sangam.exceptions import StorageError, StoreSchemaError
from atri_sangam.models import ChannelStatus, ChannelStatusRecord, ChannelThresholds


def test_status_record_round_trips_its_fields():
    rec = ChannelStatusRecord(
        channel="gps_time_offset",
        status=ChannelStatus.ALARM,
        last_value=0.42,
        last_timestamp=1000.0,
        sample_count=7,
        alarm_count=2,
        updated_timestamp=1001.0,
    )
    assert rec.channel == "gps_time_offset"
    assert rec.status is ChannelStatus.ALARM
    assert rec.alarm_count == 2


def test_status_record_rejects_negative_counts():
    with pytest.raises(ValueError):
        ChannelStatusRecord(
            channel="c", status=ChannelStatus.OK, last_value=None,
            last_timestamp=None, sample_count=-1, alarm_count=0,
            updated_timestamp=1.0,
        )


def test_thresholds_carry_the_step_target():
    # C/N0 uses target=6.0, so a band drawn around 0 would be wrong by 6 dB-Hz.
    t = ChannelThresholds(
        channel="gps_cn0_spread", step_threshold=3.0, step_target=6.0,
        cusum_k=0.5, cusum_h=5.0, cusum_target=6.0, max_sample_age_s=30.0,
    )
    assert t.step_target == 6.0
    assert t.max_sample_age_s == 30.0


def test_thresholds_reject_non_positive_step_threshold():
    with pytest.raises(ValueError):
        ChannelThresholds(
            channel="c", step_threshold=0.0, step_target=0.0, cusum_k=0.5,
            cusum_h=5.0, cusum_target=0.0, max_sample_age_s=10.0,
        )


def test_store_schema_error_is_a_storage_error():
    assert issubclass(StoreSchemaError, StorageError)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_status_records.py -v`
Expected: FAIL — `ImportError: cannot import name 'ChannelStatusRecord'`

- [ ] **Step 3: Add the exception**

In `src/atri_sangam/exceptions.py`, after `class StorageError(AtriSangamError):` and its body:

```python
class StoreSchemaError(StorageError):
    """The store's schema predates a feature the reader needs.

    Raised by viewers (the dashboard) opening a database written by an older
    daemon, so the operator gets an actionable message instead of a silently
    degraded display.
    """
```

- [ ] **Step 4: Add the records**

In `src/atri_sangam/models.py`, after the `Alarm` dataclass:

```python
@dataclass(frozen=True, slots=True)
class ChannelStatusRecord:
    """Published health of one channel, as the daemon last saw it.

    The engine computes this in memory; the daemon publishes it so a separate
    viewer process reads the monitor's own verdict rather than re-deriving one.

    Attributes:
        channel: Channel name.
        status: OK / ALARM / STALE.
        last_value: Value of the most recent sample, or None if none yet.
        last_timestamp: Timestamp of the most recent sample, or None.
        sample_count: Samples ingested on this channel.
        alarm_count: Alarms raised on this channel.
        updated_timestamp: When this record was published.

    Raises:
        ValueError: If either count is negative.
    """

    channel: str
    status: ChannelStatus
    last_value: float | None
    last_timestamp: float | None
    sample_count: int
    alarm_count: int
    updated_timestamp: float

    def __post_init__(self) -> None:
        if self.sample_count < 0:
            raise ValueError(f"sample_count must be >= 0, got {self.sample_count!r}")
        if self.alarm_count < 0:
            raise ValueError(f"alarm_count must be >= 0, got {self.alarm_count!r}")


@dataclass(frozen=True, slots=True)
class ChannelThresholds:
    """The detector settings the daemon actually applied to one channel.

    Published so a viewer draws the bands that are enforced rather than
    defaults it assumed. ``step_target`` is carried because the step rule is
    ``abs(value - target) > threshold`` and the target is not always zero.

    Raises:
        ValueError: If ``step_threshold``, ``cusum_h`` or ``max_sample_age_s``
            is non-positive, or ``cusum_k`` is negative.
    """

    channel: str
    step_threshold: float
    step_target: float
    cusum_k: float
    cusum_h: float
    cusum_target: float
    max_sample_age_s: float

    def __post_init__(self) -> None:
        if self.step_threshold <= 0:
            raise ValueError(f"step_threshold must be > 0, got {self.step_threshold!r}")
        if self.cusum_k < 0:
            raise ValueError(f"cusum_k must be >= 0, got {self.cusum_k!r}")
        if self.cusum_h <= 0:
            raise ValueError(f"cusum_h must be > 0, got {self.cusum_h!r}")
        if self.max_sample_age_s <= 0:
            raise ValueError(
                f"max_sample_age_s must be > 0, got {self.max_sample_age_s!r}"
            )
```

- [ ] **Step 5: Extend the protocol**

In `src/atri_sangam/storage/base.py`, change the import line to:

```python
from ..models import Alarm, ChannelStatusRecord, ChannelThresholds, Sample
```

and add these four signatures inside `class Store(Protocol):`, after `def channels(self) -> list[str]: ...`:

```python
    def set_channel_status(self, record: ChannelStatusRecord) -> None: ...

    def channel_statuses(self) -> list[ChannelStatusRecord]: ...

    def set_channel_thresholds(self, record: ChannelThresholds) -> None: ...

    def channel_thresholds(self) -> list[ChannelThresholds]: ...
```

- [ ] **Step 6: Run the new tests and the protocol test**

Run: `PYTHONPATH=src python3 -m pytest tests/test_status_records.py -v`
Expected: all 5 PASS.

Then run the whole suite: `PYTHONPATH=src python3 -m pytest -q`

Expected: **exactly three failures**, all the same root cause — `Store` is
`@runtime_checkable`, so widening the protocol makes `isinstance` check for the
four new methods, which neither backend implements yet:

- `tests/test_store_protocol.py::test_sqlite_store_satisfies_store_protocol`
- `tests/test_store_factory.py::test_sqlite_kind_builds_sqlite_store`
- `tests/test_timescale_store.py::test_timescale_store_satisfies_protocol`

Task 2 clears the first two, Task 3 the third. Any *other* failure is a real
problem — stop and investigate.

- [ ] **Step 7: Commit**

```bash
git add src/atri_sangam/models.py src/atri_sangam/exceptions.py \
        src/atri_sangam/storage/base.py tests/test_status_records.py
git commit -m "feat(models): add channel status and threshold records

Two frozen records the daemon publishes so a viewer reads the monitor's
own verdict and settings instead of re-deriving them.

ChannelThresholds carries step_target and cusum_target, not just the
thresholds: the step rule is abs(value - target) > threshold and the
target is not always zero (CN0_DETECTOR uses target=6.0), so a viewer
given only the threshold would draw the C/N0 band 6 dB-Hz off.

Adds StoreSchemaError so a viewer opening an older database fails with
an actionable message. Extends the Store protocol with the four
accessors; the backends follow."
```

---

### Task 2: SqliteStore implements the four methods

**Files:**
- Modify: `src/atri_sangam/storage/store.py:18-36` (schema) and the writes/reads sections
- Test: `tests/test_status_store.py` (create)

**Interfaces:**
- Consumes: `ChannelStatusRecord`, `ChannelThresholds`, `StoreSchemaError` from Task 1.
- Produces: a working `SqliteStore` for Tasks 4-6. Upsert keyed on `channel`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_status_store.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_status_store.py -v`
Expected: FAIL — `AttributeError: 'SqliteStore' object has no attribute 'set_channel_status'`

- [ ] **Step 3: Add the tables**

In `src/atri_sangam/storage/store.py`, append to the `_SCHEMA` string (before its closing `"""`):

```sql
CREATE TABLE IF NOT EXISTS channel_status (
    channel       TEXT PRIMARY KEY,
    status        TEXT NOT NULL,
    last_value    REAL,
    last_ts       REAL,
    sample_count  INTEGER NOT NULL,
    alarm_count   INTEGER NOT NULL,
    updated_ts    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS channel_thresholds (
    channel          TEXT PRIMARY KEY,
    step_threshold   REAL NOT NULL,
    step_target      REAL NOT NULL,
    cusum_k          REAL NOT NULL,
    cusum_h          REAL NOT NULL,
    cusum_target     REAL NOT NULL,
    max_sample_age_s REAL NOT NULL
);
```

and change the import line to:

```python
from ..exceptions import StorageError, StoreSchemaError
from ..models import Alarm, ChannelStatus, ChannelStatusRecord, ChannelThresholds, Sample
```

- [ ] **Step 4: Implement the four methods**

Add to `SqliteStore`, after `add_alarm`:

```python
    def set_channel_status(self, record: ChannelStatusRecord) -> None:
        """Upsert one channel's published status.

        Raises:
            StorageError: On any write failure (including a read-only store).
        """
        try:
            self._conn.execute(
                "INSERT INTO channel_status"
                " (channel, status, last_value, last_ts, sample_count,"
                "  alarm_count, updated_ts)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(channel) DO UPDATE SET"
                "  status=excluded.status, last_value=excluded.last_value,"
                "  last_ts=excluded.last_ts, sample_count=excluded.sample_count,"
                "  alarm_count=excluded.alarm_count, updated_ts=excluded.updated_ts",
                (
                    record.channel, record.status.value, record.last_value,
                    record.last_timestamp, record.sample_count,
                    record.alarm_count, record.updated_timestamp,
                ),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"failed to write status {record!r}: {exc}") from exc

    def set_channel_thresholds(self, record: ChannelThresholds) -> None:
        """Upsert one channel's applied detector settings.

        Raises:
            StorageError: On any write failure (including a read-only store).
        """
        try:
            self._conn.execute(
                "INSERT INTO channel_thresholds"
                " (channel, step_threshold, step_target, cusum_k, cusum_h,"
                "  cusum_target, max_sample_age_s)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(channel) DO UPDATE SET"
                "  step_threshold=excluded.step_threshold,"
                "  step_target=excluded.step_target, cusum_k=excluded.cusum_k,"
                "  cusum_h=excluded.cusum_h, cusum_target=excluded.cusum_target,"
                "  max_sample_age_s=excluded.max_sample_age_s",
                (
                    record.channel, record.step_threshold, record.step_target,
                    record.cusum_k, record.cusum_h, record.cusum_target,
                    record.max_sample_age_s,
                ),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"failed to write thresholds {record!r}: {exc}") from exc

    def channel_statuses(self) -> list[ChannelStatusRecord]:
        """Published status for every known channel, channel-name ordered.

        Raises:
            StoreSchemaError: The database predates status publishing.
            StorageError: On any other read failure.
        """
        rows = self._state_read(
            "SELECT channel, status, last_value, last_ts, sample_count,"
            " alarm_count, updated_ts FROM channel_status ORDER BY channel",
            "channel status",
        )
        return [
            ChannelStatusRecord(
                channel=r[0], status=ChannelStatus(r[1]), last_value=r[2],
                last_timestamp=r[3], sample_count=r[4], alarm_count=r[5],
                updated_timestamp=r[6],
            )
            for r in rows
        ]

    def channel_thresholds(self) -> list[ChannelThresholds]:
        """Applied detector settings for every published channel.

        Raises:
            StoreSchemaError: The database predates threshold publishing.
            StorageError: On any other read failure.
        """
        rows = self._state_read(
            "SELECT channel, step_threshold, step_target, cusum_k, cusum_h,"
            " cusum_target, max_sample_age_s FROM channel_thresholds"
            " ORDER BY channel",
            "channel thresholds",
        )
        return [
            ChannelThresholds(
                channel=r[0], step_threshold=r[1], step_target=r[2],
                cusum_k=r[3], cusum_h=r[4], cusum_target=r[5],
                max_sample_age_s=r[6],
            )
            for r in rows
        ]

    def _state_read(self, sql: str, what: str) -> list[tuple]:
        """Run a state-table read, translating a missing table into a typed error.

        A viewer opened read-only against a database written by an older daemon
        has no such table; that must say so rather than degrade silently.
        """
        try:
            return list(self._conn.execute(sql).fetchall())
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                raise StoreSchemaError(
                    f"database predates {what} publishing; restart the daemon"
                    " to migrate the schema"
                ) from exc
            raise StorageError(f"failed to read {what}: {exc}") from exc
        except sqlite3.Error as exc:
            raise StorageError(f"failed to read {what}: {exc}") from exc
```

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_status_store.py tests/test_store_protocol.py tests/test_store_readonly.py -v`
Expected: all PASS, including `test_sqlite_store_satisfies_store_protocol` which Task 1 left failing.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/storage/store.py tests/test_status_store.py
git commit -m "feat(storage): publish channel status and thresholds from SQLite

Two upsert-keyed state tables beside the samples/alarms time series,
with reads that translate a missing table into StoreSchemaError naming
the remedy — a viewer pointed at an older daemon's database says so
instead of falling back to a plausible-looking wrong display."
```

---

### Task 3: TimescaleStore implements the four methods

**Files:**
- Modify: `src/atri_sangam/storage/timescale.py:34-47` (schema) and writes/reads
- Test: `tests/test_timescale_store.py` (extend)

**Interfaces:**
- Consumes: the records from Task 1; the existing `_write` / `_read` helpers and the injectable `connect` factory used by `_store()` in `tests/test_timescale_store.py:52-54`.
- Produces: cross-backend parity, which the persistence spec requires.

**Note:** the two state tables are **not** hypertables — they are small keyed-state tables, one row per channel. Do not call `create_hypertable` on them.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_timescale_store.py`:

```python
def test_timescale_writes_channel_status_with_upsert_sql():
    store, conn = _store()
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


def test_timescale_creates_the_state_tables_but_not_as_hypertables():
    _store, conn = _store()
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
```

Add to that file's imports:

```python
from atri_sangam.models import ChannelStatus, ChannelStatusRecord, ChannelThresholds
```

These use the file's existing fixtures exactly as they are defined at
`tests/test_timescale_store.py:16-59`: `_store(conn=None, read_only=False)`
returns the **tuple** `(store, conn)`; the fake records executed statements as
`(normalised_sql, params)` on `conn.executed`; reads are fed by setting
`conn.fetch_rows`; and `_sql_blob(conn)` joins every statement executed so far.
Do not introduce a second fake.

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_timescale_store.py -v`
Expected: FAIL — `AttributeError: 'TimescaleStore' object has no attribute 'set_channel_status'`

- [ ] **Step 3: Add the tables to `_SCHEMA`**

In `src/atri_sangam/storage/timescale.py`, add these two entries to the `_SCHEMA` tuple:

```python
    "CREATE TABLE IF NOT EXISTS channel_status ("
    " channel TEXT PRIMARY KEY, status TEXT NOT NULL, last_value DOUBLE PRECISION,"
    " last_ts DOUBLE PRECISION, sample_count INTEGER NOT NULL,"
    " alarm_count INTEGER NOT NULL, updated_ts DOUBLE PRECISION NOT NULL)",
    "CREATE TABLE IF NOT EXISTS channel_thresholds ("
    " channel TEXT PRIMARY KEY, step_threshold DOUBLE PRECISION NOT NULL,"
    " step_target DOUBLE PRECISION NOT NULL, cusum_k DOUBLE PRECISION NOT NULL,"
    " cusum_h DOUBLE PRECISION NOT NULL, cusum_target DOUBLE PRECISION NOT NULL,"
    " max_sample_age_s DOUBLE PRECISION NOT NULL)",
```

These carry epoch seconds as `DOUBLE PRECISION` rather than `timestamptz`. The hypertables use `timestamptz` because Timescale partitions on it; these are keyed state rows with no partitioning, and plain floats keep the round-trip identical to SQLite's.

- [ ] **Step 4: Implement the four methods**

Add to `TimescaleStore`, after `add_alarm`:

```python
    def set_channel_status(self, record: ChannelStatusRecord) -> None:
        self._write(
            "INSERT INTO channel_status (channel, status, last_value, last_ts,"
            " sample_count, alarm_count, updated_ts)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (channel) DO UPDATE SET status=EXCLUDED.status,"
            " last_value=EXCLUDED.last_value, last_ts=EXCLUDED.last_ts,"
            " sample_count=EXCLUDED.sample_count,"
            " alarm_count=EXCLUDED.alarm_count, updated_ts=EXCLUDED.updated_ts",
            (record.channel, record.status.value, record.last_value,
             record.last_timestamp, record.sample_count, record.alarm_count,
             record.updated_timestamp),
            record,
        )

    def set_channel_thresholds(self, record: ChannelThresholds) -> None:
        self._write(
            "INSERT INTO channel_thresholds (channel, step_threshold, step_target,"
            " cusum_k, cusum_h, cusum_target, max_sample_age_s)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (channel) DO UPDATE SET"
            " step_threshold=EXCLUDED.step_threshold,"
            " step_target=EXCLUDED.step_target, cusum_k=EXCLUDED.cusum_k,"
            " cusum_h=EXCLUDED.cusum_h, cusum_target=EXCLUDED.cusum_target,"
            " max_sample_age_s=EXCLUDED.max_sample_age_s",
            (record.channel, record.step_threshold, record.step_target,
             record.cusum_k, record.cusum_h, record.cusum_target,
             record.max_sample_age_s),
            record,
        )

    def channel_statuses(self) -> list[ChannelStatusRecord]:
        rows = self._read(
            "SELECT channel, status, last_value, last_ts, sample_count,"
            " alarm_count, updated_ts FROM channel_status ORDER BY channel",
            (),
            "channel status",
        )
        return [
            ChannelStatusRecord(
                channel=r[0], status=ChannelStatus(r[1]), last_value=r[2],
                last_timestamp=r[3], sample_count=r[4], alarm_count=r[5],
                updated_timestamp=r[6],
            )
            for r in rows
        ]

    def channel_thresholds(self) -> list[ChannelThresholds]:
        rows = self._read(
            "SELECT channel, step_threshold, step_target, cusum_k, cusum_h,"
            " cusum_target, max_sample_age_s FROM channel_thresholds"
            " ORDER BY channel",
            (),
            "channel thresholds",
        )
        return [
            ChannelThresholds(
                channel=r[0], step_threshold=r[1], step_target=r[2],
                cusum_k=r[3], cusum_h=r[4], cusum_target=r[5],
                max_sample_age_s=r[6],
            )
            for r in rows
        ]
```

Update that file's model import to include `ChannelStatus, ChannelStatusRecord, ChannelThresholds`.

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_timescale_store.py -v`
Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add src/atri_sangam/storage/timescale.py tests/test_timescale_store.py
git commit -m "feat(storage): channel status and thresholds on TimescaleDB

Cross-backend parity for the two state tables. They are keyed state,
one row per channel, so they are plain tables and not hypertables, and
they carry epoch seconds as DOUBLE PRECISION so the round-trip matches
SQLite's exactly."
```

---

### Task 4: The StatusPublisher

**Files:**
- Create: `src/atri_sangam/runner/publisher.py`
- Test: `tests/test_publisher.py` (create)

**Interfaces:**
- Consumes: `Store` (Tasks 2-3), `MonitorConfig.detector_for()` (`config.py:212`), and the shape of `DiscrepancyEngine.status()` — `dict[channel, {"status": str, "last_value": float|None, "last_timestamp": float|None, "samples": int, "alarms": int}]` (`engine.py:142-167`). **Note the key names are `samples` and `alarms`, not `sample_count`/`alarm_count`.**
- Produces: `StatusPublisher(store, config, time_func=time.time)` with `publish_thresholds(channels)` and `publish(status_map)`. Task 5 wires it in.

- [ ] **Step 1: Write the failing test**

Create `tests/test_publisher.py`:

```python
"""The publisher writes channel state to the store, only when it changes."""

from __future__ import annotations

from atri_sangam.config import MonitorConfig, SiteConfig
from atri_sangam.models import ChannelStatus
from atri_sangam.runner.publisher import StatusPublisher
from atri_sangam.storage.store import SqliteStore

SITE = SiteConfig(name="test", latitude_deg=12.9, longitude_deg=79.9)


def _publisher(store, now=lambda: 100.0):
    return StatusPublisher(store, MonitorConfig(site=SITE), time_func=now)


def _status(channel, status, samples=1, alarms=0):
    return {
        channel: {
            "status": status, "last_value": 0.2, "last_timestamp": 50.0,
            "samples": samples, "alarms": alarms,
        }
    }


def test_publishes_thresholds_for_configured_channels():
    store = SqliteStore(":memory:")
    _publisher(store).publish_thresholds(["gps_time_offset"])
    rows = store.channel_thresholds()
    assert [r.channel for r in rows] == ["gps_time_offset"]
    assert rows[0].step_threshold == 0.5  # the configured default for this channel


def test_thresholds_carry_the_configured_target_not_zero():
    """C/N0's detector uses target=6.0; a viewer must get 6.0, not 0.0."""
    store = SqliteStore(":memory:")
    _publisher(store).publish_thresholds(["gps_cn0_spread"])
    row = store.channel_thresholds()[0]
    expected = MonitorConfig(site=SITE).detector_for("gps_cn0_spread")
    assert row.step_target == expected.step.target
    assert row.step_threshold == expected.step.threshold


def test_thresholds_are_published_once_per_channel():
    store = SqliteStore(":memory:")
    pub = _publisher(store)
    pub.publish_thresholds(["gps_time_offset"])
    pub.publish_thresholds(["gps_time_offset"])
    assert len(store.channel_thresholds()) == 1


def test_status_is_written_on_first_sight():
    store = SqliteStore(":memory:")
    _publisher(store).publish(_status("gps_time_offset", "ok"))
    rows = store.channel_statuses()
    assert len(rows) == 1
    assert rows[0].status is ChannelStatus.OK
    assert rows[0].sample_count == 1
    assert rows[0].updated_timestamp == 100.0


def test_status_is_not_rewritten_when_unchanged():
    store = SqliteStore(":memory:")
    pub = _publisher(store)
    pub.publish(_status("gps_time_offset", "ok", samples=1))
    pub.publish(_status("gps_time_offset", "ok", samples=9))
    # Unchanged status must not be republished, so the stale count survives.
    assert store.channel_statuses()[0].sample_count == 1


def test_status_is_rewritten_on_transition():
    store = SqliteStore(":memory:")
    pub = _publisher(store)
    pub.publish(_status("gps_time_offset", "ok"))
    pub.publish(_status("gps_time_offset", "alarm"))
    assert store.channel_statuses()[0].status is ChannelStatus.ALARM


def test_a_runtime_channel_gets_fallback_thresholds_on_first_appearance():
    """Channels the engine auto-registers must still get bands published."""
    store = SqliteStore(":memory:")
    _publisher(store).publish(_status("some_third_party_channel", "ok"))
    rows = store.channel_thresholds()
    expected = MonitorConfig(site=SITE).detector_for("some_third_party_channel")
    assert [r.channel for r in rows] == ["some_third_party_channel"]
    assert rows[0].step_threshold == expected.step.threshold
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_publisher.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'atri_sangam.runner.publisher'`

- [ ] **Step 3: Write the publisher**

Create `src/atri_sangam/runner/publisher.py`:

```python
"""Publish engine state to the store for viewers.

The engine computes per-channel health in memory; the dashboard is a separate
process reading the database. This is the one place that bridges them, so
there is exactly one implementation of "what the viewer is told" — the class
of divergence that produced a permanently-red channel in the first place.

Writes are change-gated: status is republished only when a channel's status
transitions, so write volume is bounded by transitions rather than sample rate.

Spec: ``docs/superpowers/specs/2026-07-21-dashboard-status-publishing-design.md``
"""

from __future__ import annotations

import time
from typing import Callable, Iterable, Mapping

from ..config import MonitorConfig
from ..models import ChannelStatus, ChannelStatusRecord, ChannelThresholds
from ..storage.base import Store


class StatusPublisher:
    """Mirror engine status and applied thresholds into the store.

    Args:
        store: Destination store (the same one the engine writes to).
        config: Monitor configuration, used to resolve each channel's
            applied detector bundle via ``detector_for``.
        time_func: Clock for ``updated_timestamp`` (injectable for tests).
    """

    def __init__(
        self,
        store: Store,
        config: MonitorConfig,
        *,
        time_func: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._config = config
        self._time = time_func
        self._published_thresholds: set[str] = set()
        self._last_status: dict[str, str] = {}

    def publish_thresholds(self, channels: Iterable[str]) -> None:
        """Publish applied detector settings for any channel not yet published.

        Resolution goes through ``MonitorConfig.detector_for`` so the C/N0 and
        fallback rules are captured *as applied*, never re-derived by a reader.
        """
        for channel in channels:
            if channel in self._published_thresholds:
                continue
            detector = self._config.detector_for(channel)
            self._store.set_channel_thresholds(
                ChannelThresholds(
                    channel=channel,
                    step_threshold=detector.step.threshold,
                    step_target=detector.step.target,
                    cusum_k=detector.cusum.k,
                    cusum_h=detector.cusum.h,
                    cusum_target=detector.cusum.target,
                    max_sample_age_s=detector.max_sample_age_s,
                )
            )
            self._published_thresholds.add(channel)

    def publish(self, status_map: Mapping[str, Mapping[str, object]]) -> None:
        """Publish any channel whose status changed since the last call.

        Args:
            status_map: Output of ``DiscrepancyEngine.status()``.
        """
        self.publish_thresholds(status_map.keys())
        now = self._time()
        for channel, info in status_map.items():
            status = str(info["status"])
            if self._last_status.get(channel) == status:
                continue
            self._store.set_channel_status(
                ChannelStatusRecord(
                    channel=channel,
                    status=ChannelStatus(status),
                    last_value=info["last_value"],  # type: ignore[arg-type]
                    last_timestamp=info["last_timestamp"],  # type: ignore[arg-type]
                    sample_count=int(info["samples"]),  # type: ignore[call-overload]
                    alarm_count=int(info["alarms"]),  # type: ignore[call-overload]
                    updated_timestamp=now,
                )
            )
            self._last_status[channel] = status
```

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_publisher.py -v`
Expected: all 7 PASS.

- [ ] **Step 5: Commit**

```bash
git add src/atri_sangam/runner/publisher.py tests/test_publisher.py
git commit -m "feat(runner): add StatusPublisher

One place that bridges the engine's in-memory health model to the store
the dashboard reads, so there is exactly one implementation of what a
viewer is told.

Writes are change-gated: status is republished only on transition, so
write volume tracks transitions rather than sample rate. Thresholds are
published on a channel's first appearance as well as at startup, because
the engine registers channels lazily and auto-registers unknown names
against FALLBACK_DETECTOR — a startup-only write would leave exactly
those channels with no bands."
```

---

### Task 5: Wire the publisher into the daemon

**Files:**
- Modify: `src/atri_sangam/runner/monitor.py` (constructor, and `_staleness_step`)
- Modify: `src/atri_sangam/runner/cli.py:329` and the lines that build the Monitor
- Test: `tests/test_runner.py` (extend)

**Interfaces:**
- Consumes: `StatusPublisher` from Task 4.
- Produces: a daemon whose database carries live status and thresholds. Task 6 reads it.

**Where it hooks:** `Monitor._staleness_step(now)` (`monitor.py:157-160`) already runs on a cadence (`--staleness-check-s`, default 1.0) and already takes `self._lock`, which guards every engine and store touch. Publishing there gives one call site, correct locking, and bounded latency: a transition is visible to the dashboard within one staleness period. Publishing from every ingest path instead would mean four call sites and no latency benefit the dashboard's 2 s poll could observe.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_runner.py`:

```python
def test_staleness_step_publishes_status_to_the_store():
    from atri_sangam.runner.publisher import StatusPublisher
    from atri_sangam.storage.store import SqliteStore

    store = SqliteStore(":memory:")
    engine = DiscrepancyEngine(MonitorConfig(site=SITE), store=store)
    engine.ingest(Sample(channel=CH_GPS_TIME, timestamp=10.0, value=0.0))
    publisher = StatusPublisher(
        store, MonitorConfig(site=SITE), time_func=lambda: 11.0
    )
    monitor = Monitor(
        engine, None, GpsSampleFactory(SITE), HoldoverModel(),
        publisher=publisher, time_func=lambda: 11.0,
    )

    monitor._staleness_step(11.0)

    statuses = store.channel_statuses()
    assert [s.channel for s in statuses] == [CH_GPS_TIME]
    assert store.channel_thresholds()[0].channel == CH_GPS_TIME


def test_monitor_without_a_publisher_still_runs():
    """The publisher is optional so existing tests and demos are unaffected."""
    engine = DiscrepancyEngine(MonitorConfig(site=SITE))
    monitor = Monitor(engine, None, GpsSampleFactory(SITE), HoldoverModel())
    monitor._staleness_step(11.0)  # must not raise
```

Reuse whatever `SITE`, `Sample`, `CH_GPS_TIME`, `Monitor`, `DiscrepancyEngine`, `GpsSampleFactory` and `HoldoverModel` imports `tests/test_runner.py` already has; add only what is missing.

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py -v`
Expected: FAIL — `TypeError: Monitor.__init__() got an unexpected keyword argument 'publisher'`

- [ ] **Step 3: Accept the publisher in Monitor**

In `src/atri_sangam/runner/monitor.py`, add to the keyword-only arguments in `__init__` (after `cn0_collector=None`):

```python
        publisher=None,
```

add to the docstring's Args, after the `cn0_collector` entry:

```
        publisher: Optional :class:`~atri_sangam.runner.publisher.StatusPublisher`.
            When given, channel status and applied thresholds are published to
            the store on each staleness sweep. ``None`` disables publishing.
```

and store it in the body, after `self._cn0 = cn0_collector`:

```python
        self._publisher = publisher
```

- [ ] **Step 4: Publish from the staleness sweep**

Replace `_staleness_step` in `src/atri_sangam/runner/monitor.py`:

```python
    def _staleness_step(self, now: float) -> None:
        """Sweep for silent channels, then publish state for viewers.

        Publishing rides this sweep because it already runs on a cadence and
        already holds the lock that guards every engine and store touch. A
        transition therefore reaches the dashboard within one staleness period.
        """
        with self._lock:
            self._engine.check_staleness(now)
            if self._publisher is not None:
                self._publisher.publish(self._engine.status())
```

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH=src python3 -m pytest tests/test_runner.py -v`
Expected: all PASS.

- [ ] **Step 6: Build the publisher in the CLI**

In `src/atri_sangam/runner/cli.py`, add near the other local imports at the top of the module:

```python
from .publisher import StatusPublisher
```

Replace line 329:

```python
    engine = DiscrepancyEngine(MonitorConfig(site=site), store=store)
```

with:

```python
    monitor_config = MonitorConfig(site=site)
    engine = DiscrepancyEngine(monitor_config, store=store)
    publisher = StatusPublisher(store, monitor_config)
    # Configured channels get their bands before their first sample arrives;
    # lazily-registered ones are picked up on first appearance by publish().
    publisher.publish_thresholds(monitor_config.detectors.keys())
```

and pass `publisher=publisher` in the `Monitor(...)` construction alongside the other keyword arguments.

- [ ] **Step 7: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: all tests pass — 294 pre-existing plus the new ones.

- [ ] **Step 8: Smoke-test the real daemon end to end**

The publisher is unit-tested and the staleness hook is unit-tested, but nothing
asserts the CLI actually wires them together. Verify against a real database:

`cli.py` has **no** `if __name__ == "__main__"` guard (unlike `demo.py` and
`dashboard/app.py`), so `python3 -m atri_sangam.runner.cli` imports the module
and silently does nothing — it leaves no database and exits 0. Invoke `main()`
directly, or use the installed `atri-sangam-run` console script:

```bash
cd /tmp && rm -f smoke.db*
PYTHONPATH=<repo>/src timeout 30 python3 -c \
  "import sys; from atri_sangam.runner.cli import main; sys.exit(main())" \
  --source sim --scenario time_walk --sim-duration 120 \
  --staleness-check-s 1.0 --lat 12.9 --lon 79.9 --db smoke.db > run.log 2>&1
# exit=124 is expected: run_forever() blocks until the timeout kills it.
python3 -c "
import sqlite3
c = sqlite3.connect('file:/tmp/smoke.db?mode=ro', uri=True)
for r in c.execute('SELECT channel, step_threshold, step_target FROM channel_thresholds ORDER BY channel'): print(r)
for r in c.execute('SELECT channel, status, alarm_count FROM channel_status ORDER BY channel'): print(r)
"
```

Expected: `channel_thresholds` holds a row per channel with its own threshold and
target — **`gps_cn0_spread` must show target `6.0`, not `0.0`**. `channel_status`
holds a row only for channels that actually produced data (fewer rows than
thresholds — that is the change-gating working, not a bug), with at least one
`alarm` under `time_walk`. Reading via `mode=ro` while the daemon still holds the
file also exercises the WAL concurrency the dashboard depends on.

- [ ] **Step 9: Commit**

```bash
git add src/atri_sangam/runner/monitor.py src/atri_sangam/runner/cli.py tests/test_runner.py
git commit -m "feat(runner): publish channel state from the staleness sweep

The sweep already runs on a cadence and already holds the lock guarding
every engine and store touch, so publishing there gives one call site,
correct locking, and a transition visible to the dashboard within one
staleness period. The publisher is optional, so a Monitor built without
one behaves exactly as before.

The CLI publishes configured channels' thresholds at startup so bands
exist before the first sample arrives."
```

---

### Task 6: The dashboard reads instead of inventing

**Files:**
- Modify: `src/atri_sangam/dashboard/app.py` — `create_app`, `build_serve`, `serve_main`, `main`
- Test: `tests/test_dashboard_serve.py` (extend)

**Interfaces:**
- Consumes: `channel_statuses()`, `channel_thresholds()` (Tasks 2-3); `StatusPublisher` (Task 4) for the demo path.
- Produces: nothing downstream. Last code task.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_dashboard_serve.py`:

```python
def test_build_serve_returns_window_and_no_fabricated_config(tmp_path):
    from atri_sangam.dashboard.app import build_serve

    path = str(tmp_path / "live.db")
    SqliteStore(path).close()
    store, refresh_ms, window_s, port, title = build_serve(
        ["--db", path, "--name", "vellore", "--window-s", "300"]
    )
    assert window_s == 300.0
    assert title == "vellore"
    store.close()


def test_build_serve_defaults_window_to_900(tmp_path):
    from atri_sangam.dashboard.app import build_serve

    path = str(tmp_path / "live.db")
    SqliteStore(path).close()
    store, _refresh, window_s, _port, _title = build_serve(["--db", path])
    assert window_s == 900.0
    store.close()
```

Match the file's existing import style for `SqliteStore`.

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=src python3 -m pytest tests/test_dashboard_serve.py -v`
Expected: FAIL — `ValueError: too many values to unpack` (or `unrecognized arguments: --window-s`)

- [ ] **Step 3: Rewrite `build_serve`**

Replace `build_serve` in `src/atri_sangam/dashboard/app.py` with:

```python
def build_serve(argv: list[str] | None = None):
    """Parse live-dashboard args and open the daemon's store read-only.

    No ``MonitorConfig`` is constructed. Thresholds come from the store, so the
    bands drawn are the bands the daemon enforced.

    Returns:
        ``(store, refresh_ms, window_s, port, title)``.

    Raises:
        ConfigError: Missing target for the selected ``--store``.
        StorageError: The backend cannot be opened read-only.
    """
    import argparse

    from ..exceptions import ConfigError
    from ..storage.factory import open_store

    parser = argparse.ArgumentParser(
        prog="atri-sangam-dashboard",
        description="Live PNT-integrity dashboard over a running monitor's database.",
    )
    parser.add_argument("--db", default=None, help="SQLite path (--store sqlite)")
    parser.add_argument(
        "--store", choices=["sqlite", "timescale"], default="sqlite",
        help="persistence backend the daemon writes to (default sqlite)",
    )
    parser.add_argument("--dsn", default=None, help="Postgres DSN (--store timescale)")
    parser.add_argument("--name", default="site", help="site name shown in the title")
    parser.add_argument("--port", type=int, default=8050)
    parser.add_argument("--refresh-ms", type=int, default=2000, help="UI poll interval")
    parser.add_argument(
        "--window-s", type=float, default=900.0,
        help="seconds of history to read and plot (default 900)",
    )
    args = parser.parse_args(argv)

    if args.store == "timescale":
        if not args.dsn:
            raise ConfigError("--store timescale requires --dsn")
        store = open_store("timescale", args.dsn, read_only=True)
    else:
        if not args.db:
            raise ConfigError("--store sqlite requires --db")
        store = open_store("sqlite", args.db, read_only=True)
    return store, args.refresh_ms, args.window_s, args.port, args.name
```

- [ ] **Step 4: Rewrite `create_app` to read published state**

Replace `create_app` in `src/atri_sangam/dashboard/app.py` with:

```python
def create_app(store: Store, title: str, refresh_ms: int = 2000,
               window_s: float = 900.0):
    """Build the Dash application bound to a store.

    Args:
        store: Store the daemon is writing into.
        title: Site name for the page title and heading.
        refresh_ms: UI poll interval.
        window_s: Seconds of history to read and plot.

    Returns:
        A ``dash.Dash`` instance (call ``.run()`` to serve).

    Raises:
        AtriSangamError: If the dashboard extra is not installed.
    """
    try:
        import dash
        from dash import Input, Output, dcc, html
        import plotly.graph_objects as go
    except ImportError as exc:
        raise AtriSangamError(
            "dashboard dependencies missing — install with"
            " `pip install atri-sangam[dashboard]`"
        ) from exc

    app = dash.Dash(__name__, title=f"Atri Sangam — {title}")
    app.layout = html.Div(
        style={"fontFamily": "system-ui, sans-serif", "margin": "1.5rem"},
        children=[
            html.H2(f"PNT integrity — {title}"),
            html.Div(id="health-matrix", style={"display": "flex", "gap": "0.75rem"}),
            html.Div(id="residual-strips"),
            html.H3("Event log"),
            html.Div(id="event-log", style={"fontFamily": "monospace"}),
            dcc.Interval(id="tick", interval=refresh_ms),
        ],
    )

    @app.callback(
        Output("health-matrix", "children"),
        Output("residual-strips", "children"),
        Output("event-log", "children"),
        Input("tick", "n_intervals"),
    )
    def _refresh(_n):  # pragma: no cover - exercised in browser, not unit tests
        try:
            statuses = store.channel_statuses()
            bands = {t.channel: t for t in store.channel_thresholds()}
            since = time.time() - window_s
            alarms = store.alarms(since=since)
        except AtriSangamError as exc:
            err = html.Div(f"store error: {exc}", style={"color": "#c62828"})
            return [err], [], []

        pills = []
        strips = []
        for record in statuses:
            channel = record.channel
            status = record.status.value
            pills.append(
                html.Div(
                    f"{channel}: {status.upper()}",
                    style={
                        "background": _STATUS_COLORS[status],
                        "color": "white",
                        "padding": "0.4rem 0.8rem",
                        "borderRadius": "0.5rem",
                    },
                )
            )
            samples = store.samples(channel, since=since)
            fig = go.Figure()
            fig.add_scatter(
                x=[s.timestamp for s in samples],
                y=[s.value for s in samples],
                mode="lines",
                name=channel,
            )
            band = bands.get(channel)
            if band is not None:
                # The step rule is abs(value - target) > threshold, so the band
                # is centred on the target — not on zero.
                for bound in (
                    band.step_target + band.step_threshold,
                    band.step_target - band.step_threshold,
                ):
                    fig.add_hline(y=bound, line_dash="dot", line_color="#c62828")
            ch_alarms = [a for a in alarms if a.channel == channel]
            if ch_alarms:
                fig.add_scatter(
                    x=[a.timestamp for a in ch_alarms],
                    y=[a.value for a in ch_alarms],
                    mode="markers",
                    marker={"color": "#c62828", "size": 9, "symbol": "x"},
                    name="alarms",
                )
            fig.update_layout(
                title=channel, height=260,
                margin={"l": 40, "r": 10, "t": 40, "b": 30},
            )
            strips.append(dcc.Graph(figure=fig))

        log = [
            html.Div(
                f"[{a.detector:>9s}] {a.channel}  value={a.value:.4g}"
                f"  threshold={a.threshold:g}  — {a.message}"
            )
            for a in reversed(alarms[-25:])
        ]
        return pills, strips, log or [html.Div("no alarms")]

    return app
```

Update the module's imports — add `import time` and `from ..storage.base import Store`, and drop the now-unused `MonitorConfig`, `SiteConfig` and `SqliteStore` imports if nothing else in the file uses them.

- [ ] **Step 5: Update the two entry points**

Replace `serve_main` and `main` in `src/atri_sangam/dashboard/app.py`:

```python
def serve_main(argv: list[str] | None = None) -> int:
    """Entry point for ``atri-sangam-dashboard`` — serve live daemon data."""
    store, refresh_ms, window_s, port, title = build_serve(argv)
    app = create_app(store, title, refresh_ms=refresh_ms, window_s=window_s)
    app.run(debug=False, port=port)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Serve a dashboard over a freshly simulated scenario."""
    import argparse

    from ..config import MonitorConfig
    from ..demo import DEMO_SITE, run_scenario
    from ..runner.publisher import StatusPublisher
    from ..storage.store import SqliteStore

    parser = argparse.ArgumentParser(description="atri-sangam dashboard demo")
    parser.add_argument("--scenario", default="time_walk")
    parser.add_argument("--port", type=int, default=8050)
    args = parser.parse_args(argv)

    store = SqliteStore(":memory:")
    config = MonitorConfig(site=DEMO_SITE)
    engine = run_scenario(args.scenario, store=store)
    # The demo has no daemon, so publish the same state a daemon would.
    publisher = StatusPublisher(store, config)
    publisher.publish_thresholds(config.detectors.keys())
    publisher.publish(engine.status())
    app = create_app(store, DEMO_SITE.name, window_s=float("inf"))
    app.run(debug=False, port=args.port)
    return 0
```

`run_scenario` returns the `DiscrepancyEngine` after ingestion
(`demo.py:49-64`), so `engine.status()` above is available with no change to
`demo.py`. The demo has no daemon, so without these two publish calls it would
render no pills at all.

`window_s=float("inf")` makes `since` negative-infinite, so the demo plots the
whole replay — correct for a finished dataset.

- [ ] **Step 6: Run the full suite**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass.

- [ ] **Step 7: Look at it running**

```bash
PYTHONPATH=src python3 -m atri_sangam.dashboard.app --scenario time_walk
```

Open `http://localhost:8050`. Expected: status pills present; each strip's dotted band centred on that channel's target; alarm markers on the walked channel. Stop the server.

- [ ] **Step 8: Commit**

```bash
git add src/atri_sangam/dashboard/app.py tests/test_dashboard_serve.py
git commit -m "feat(dashboard): read published status and thresholds

Removes the three inventions. Status comes from channel_statuses(), so
a channel that alarmed and recovered goes green again and the STALE
state renders for the first time. Bands come from channel_thresholds()
and are centred on each channel's target, not on zero. Reads are
windowed via --window-s (default 900) instead of scanning the full
history every poll.

build_serve no longer constructs a MonitorConfig or a SiteConfig at all."
```

---

### Task 7: Spec, docs, and changelog

**Files:**
- Modify: `openspec/specs/persistence/spec.md`
- Modify: `README.md` (dashboard section)
- Modify: `CHANGELOG.md`
- Modify: `docs/superpowers/specs/2026-07-21-dashboard-status-publishing-design.md`

**Interfaces:**
- Consumes: everything above. Produces: nothing.

- [ ] **Step 1: Add the persistence requirement**

Append to `openspec/specs/persistence/spec.md`, after the read-only viewer requirement:

```markdown
### Requirement: Channel status and thresholds are published to viewers

The store SHALL persist, per channel, the monitor's own health verdict
(`ok` / `alarm` / `stale` with last value, last timestamp, and sample and alarm
counts) and the detector settings actually applied (step threshold and target,
CUSUM slack, decision threshold and target, and maximum sample age), each keyed
by channel so a write updates rather than appends. Every backend SHALL implement
these accessors. A viewer reading a database written before this requirement
SHALL receive `StoreSchemaError` naming the remedy, never a silent fallback.

#### Scenario: Status is updated, not appended

- **GIVEN** a store holding a published status for a channel
- **WHEN** a different status is published for that same channel
- **THEN** one row remains and it carries the new status

#### Scenario: Read-only store refuses published writes

- **GIVEN** a SQLite store opened with `open_readonly`
- **WHEN** a channel status write is attempted
- **THEN** `StorageError` is raised

#### Scenario: Older database fails loudly

- **GIVEN** a database written before channel-status publishing
- **WHEN** a viewer reads channel statuses
- **THEN** `StoreSchemaError` is raised naming the remedy
```

- [ ] **Step 2: Update the README dashboard section**

In `README.md`, where `atri-sangam-dashboard` is documented, add `--window-s` to the flags and add this sentence:

```markdown
The dashboard draws the thresholds the daemon actually applied — it reads them
from the database rather than assuming defaults — and shows each channel's
`ok`/`alarm`/`stale` state as the monitor itself computed it.
```

- [ ] **Step 3: Update the changelog**

Add a new unreleased section at the top of `CHANGELOG.md`:

```markdown
## [Unreleased]

### Added

- The daemon publishes per-channel status and applied detector thresholds to the
  store (`channel_status`, `channel_thresholds`), on both the SQLite and
  TimescaleDB backends.
- `atri-sangam-dashboard --window-s` bounds how much history is read and plotted
  (default 900 s).

### Fixed

- A channel that alarmed once and then recovered no longer displays as alarmed
  forever — the dashboard shows the monitor's own three-way status instead of
  re-deriving a binary one from the whole alarm history.
- The `stale` state is rendered; it was previously unreachable.
- Threshold bands are centred on each channel's configured target rather than on
  zero, so the C/N₀ band is no longer drawn 6 dB-Hz off once published.
- The dashboard no longer scans the full sample and alarm history on every poll.
```

- [ ] **Step 4: Reconcile the design doc**

In `docs/superpowers/specs/2026-07-21-dashboard-status-publishing-design.md`, add this to the end of the "Design" section:

```markdown
### Reconciliation with the implementation

Three corrections made during implementation planning, verified against the code:

- `staleness_limit_s` does not exist; the field is `DetectorConfig.max_sample_age_s`
  (`config.py:28`). Records and columns use that name.
- `ChannelThresholds` also carries `step_target` and `cusum_target`. The step rule
  is `abs(value - target) > threshold` and the target is not always zero —
  `CN0_DETECTOR` uses `target=6.0` (`config.py:106`) — so a viewer given only the
  threshold would draw the C/N₀ band 6 dB-Hz off.
- `TimescaleStore(read_only=True)` skips schema creation but has no client-side
  write guard (`timescale.py:86-88`); write rejection there is a Postgres
  permission concern. Only SQLite's read-only rejection is asserted in tests.
- §5's presentation bullet — per-detector alarm markers, per-strip captions of
  `k`/`h`/`max_sample_age_s`, and shading a STALE channel's trailing gap — is
  **not** implemented here. It duplicates
  `2026-07-21-dashboard-visual-design.md`, where it belongs; this design's job
  is to make the underlying values available and correct. This implementation
  does centre the step band on `step_target`, which is a correctness fix rather
  than presentation.
```

- [ ] **Step 5: Run the full suite one last time**

Run: `PYTHONPATH=src python3 -m pytest -q`
Expected: all pass.

- [ ] **Step 6: Commit and push**

```bash
git add openspec/specs/persistence/spec.md README.md CHANGELOG.md \
        docs/superpowers/specs/2026-07-21-dashboard-status-publishing-design.md
git commit -m "docs: specs and changelog for channel-state publishing

Adds the persistence requirement with scenarios the tests mirror, and
records the three corrections implementation forced on the design:
max_sample_age_s is the real field name, the step target must be
published alongside the threshold, and TimescaleDB's read-only mode has
no client-side write guard."

git push -u origin feat/dashboard-status-publishing
```

**Do NOT merge.** Open a PR and hand it over.

---

## Not in this plan

- The visual design (`2026-07-21-dashboard-visual-design.md`) — the consensus
  envelope, staleness shading, per-detector markers, dark mode. It depends on
  this work and is a separate cycle.
- The public demo on mambakkam.net. Hosting is unsolved: Dash is a server, and
  Mentible's static-export precedent does not transfer.
- A CLI flag for threshold overrides. This work makes overrides *visible*;
  making them *settable* from the command line is separate.
