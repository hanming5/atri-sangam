"""SQLite-backed time-series store for samples and alarms.

SQLite is deliberate for the first release: zero external services fits the
degraded-environment mission, and the schema is simple enough to migrate to
TimescaleDB/Postgres later behind the same interface.

Spec: ``openspec/specs/persistence/spec.md``.
"""

from __future__ import annotations

import sqlite3
from types import TracebackType

from ..exceptions import StorageError
from ..models import Alarm, Sample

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
