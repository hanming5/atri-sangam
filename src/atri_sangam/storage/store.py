"""SQLite-backed time-series store for samples and alarms.

SQLite is deliberate for the first release: zero external services fits the
degraded-environment mission, and the schema is simple enough to migrate to
TimescaleDB/Postgres later behind the same interface.

Spec: ``openspec/specs/persistence/spec.md``.
"""

from __future__ import annotations

import sqlite3
from types import TracebackType

from ..exceptions import StorageError, StoreSchemaError
from ..models import (
    Alarm,
    ChannelStatus,
    ChannelStatusRecord,
    ChannelThresholds,
    Sample,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    id        INTEGER PRIMARY KEY,
    channel   TEXT NOT NULL,
    ts        REAL NOT NULL,
    value     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_samples_channel_ts ON samples (channel, ts);

CREATE TABLE IF NOT EXISTS alarms (
    id        INTEGER PRIMARY KEY,
    channel   TEXT NOT NULL,
    ts        REAL NOT NULL,
    detector  TEXT NOT NULL,
    value     REAL NOT NULL,
    threshold REAL NOT NULL,
    message   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alarms_ts ON alarms (ts);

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
"""


class SqliteStore:
    """Persist and query samples/alarms.

    Args:
        path: Database file path, or ``":memory:"`` for tests/demos.

    Raises:
        StorageError: If the database cannot be opened or initialised.
    """

    def __init__(self, path: str = ":memory:") -> None:
        try:
            self._conn = sqlite3.connect(path, check_same_thread=False)
            # WAL lets a reader (e.g. the dashboard) and the committing daemon
            # run concurrently without contending on a single write lock.
            # Harmless on ":memory:" (reported as "memory", not "wal").
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"could not open store at {path!r}: {exc}") from exc

    @classmethod
    def open_readonly(cls, path: str) -> "SqliteStore":
        """Open an existing on-disk store read-only (for viewers like the dashboard).

        Connects via the SQLite ``file:...?mode=ro`` URI: it never creates or
        migrates the schema, and refuses a nonexistent path (fail-fast) rather
        than silently creating an empty database as :meth:`__init__` would.
        Writes through the returned store raise :class:`StorageError`.

        Raises:
            StorageError: If ``path`` does not exist or cannot be opened read-only.
        """
        store = cls.__new__(cls)
        uri = f"file:{path}?mode=ro"
        try:
            store._conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        except sqlite3.Error as exc:
            raise StorageError(f"could not open store read-only at {path!r}: {exc}") from exc
        return store

    # -- context manager ------------------------------------------------
    def __enter__(self) -> "SqliteStore":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying connection (idempotent)."""
        try:
            self._conn.close()
        except sqlite3.Error:  # pragma: no cover - close failures are non-fatal
            pass

    # -- writes ----------------------------------------------------------
    def add_sample(self, sample: Sample) -> None:
        """Insert one sample.

        Raises:
            StorageError: On any write failure (including a closed store).
        """
        try:
            self._conn.execute(
                "INSERT INTO samples (channel, ts, value) VALUES (?, ?, ?)",
                (sample.channel, sample.timestamp, sample.value),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"failed to write sample {sample!r}: {exc}") from exc

    def add_alarm(self, alarm: Alarm) -> None:
        """Insert one alarm.

        Raises:
            StorageError: On any write failure.
        """
        try:
            self._conn.execute(
                "INSERT INTO alarms (channel, ts, detector, value, threshold, message)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    alarm.channel,
                    alarm.timestamp,
                    alarm.detector,
                    alarm.value,
                    alarm.threshold,
                    alarm.message,
                ),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"failed to write alarm {alarm!r}: {exc}") from exc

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

    # -- reads -----------------------------------------------------------
    def samples(self, channel: str, since: float | None = None) -> list[Sample]:
        """Fetch samples for a channel, oldest first.

        Args:
            channel: Channel name.
            since: Optional inclusive lower bound on timestamp.

        Raises:
            StorageError: On read failure.
        """
        try:
            if since is None:
                rows = self._conn.execute(
                    "SELECT channel, ts, value FROM samples"
                    " WHERE channel = ? ORDER BY ts",
                    (channel,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT channel, ts, value FROM samples"
                    " WHERE channel = ? AND ts >= ? ORDER BY ts",
                    (channel, since),
                ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"failed to read samples for {channel!r}: {exc}") from exc
        return [Sample(c, t, v) for c, t, v in rows]

    def alarms(self, since: float | None = None) -> list[Alarm]:
        """Fetch alarms across all channels, oldest first.

        Raises:
            StorageError: On read failure.
        """
        try:
            if since is None:
                rows = self._conn.execute(
                    "SELECT channel, ts, detector, value, threshold, message"
                    " FROM alarms ORDER BY ts"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT channel, ts, detector, value, threshold, message"
                    " FROM alarms WHERE ts >= ? ORDER BY ts",
                    (since,),
                ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"failed to read alarms: {exc}") from exc
        return [Alarm(*row) for row in rows]

    def channels(self) -> list[str]:
        """Distinct channel names present in the samples table.

        Raises:
            StorageError: On read failure.
        """
        try:
            rows = self._conn.execute(
                "SELECT DISTINCT channel FROM samples ORDER BY channel"
            ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"failed to list channels: {exc}") from exc
        return [r[0] for r in rows]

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
