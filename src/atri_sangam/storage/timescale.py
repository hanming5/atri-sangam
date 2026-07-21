"""TimescaleDB (Postgres) store — a scalable backend behind the Store protocol.

Mirrors :class:`~atri_sangam.storage.store.SqliteStore` semantics (same
``Sample``/``Alarm`` round-trip, timestamp-ordered reads, ``since`` filter) on
TimescaleDB hypertables. The psycopg 3 driver (the ``[timescale]`` extra) is
resolved lazily, and the connection is injectable, so all store logic is
offline-testable with no database server.

Spec: ``openspec/specs/persistence/spec.md``.
"""

from __future__ import annotations

from types import TracebackType

from ..exceptions import ConfigError, StorageError
from ..models import (
    Alarm,
    ChannelStatus,
    ChannelStatusRecord,
    ChannelThresholds,
    Sample,
)

# Wrap driver failures as StorageError, never a bare psycopg exception. Resolved
# to psycopg.Error when the extra is installed; a broad fallback otherwise so
# the module imports without psycopg (it is optional).
try:  # pragma: no cover - import-time branch
    import psycopg as _psycopg

    _DriverError: type[BaseException] = _psycopg.Error
except ImportError:  # pragma: no cover
    _DriverError = Exception

# Hypertable time dimension is TIMESTAMPTZ (TimescaleDB rejects a float column
# as a dimension). Sample/Alarm carry unix-second floats, so writes convert with
# to_timestamp(%s) and reads with extract(epoch from ts) to preserve the float
# round-trip. One-week chunks.
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS samples ("
    " channel TEXT NOT NULL, ts TIMESTAMPTZ NOT NULL, value DOUBLE PRECISION NOT NULL)",
    "SELECT create_hypertable('samples', 'ts', chunk_time_interval => INTERVAL '7 days',"
    " if_not_exists => TRUE)",
    "CREATE INDEX IF NOT EXISTS idx_samples_channel_ts ON samples (channel, ts)",
    "CREATE TABLE IF NOT EXISTS alarms ("
    " channel TEXT NOT NULL, ts TIMESTAMPTZ NOT NULL, detector TEXT NOT NULL,"
    " value DOUBLE PRECISION NOT NULL, threshold DOUBLE PRECISION NOT NULL,"
    " message TEXT NOT NULL)",
    "SELECT create_hypertable('alarms', 'ts', chunk_time_interval => INTERVAL '7 days',"
    " if_not_exists => TRUE)",
    "CREATE INDEX IF NOT EXISTS idx_alarms_ts ON alarms (ts)",
    # Keyed state, one row per channel — nothing to partition on, so these are
    # plain tables, not hypertables. They carry epoch seconds as DOUBLE
    # PRECISION so the round-trip is identical to SQLite's.
    "CREATE TABLE IF NOT EXISTS channel_status ("
    " channel TEXT PRIMARY KEY, status TEXT NOT NULL, last_value DOUBLE PRECISION,"
    " last_ts DOUBLE PRECISION, sample_count INTEGER NOT NULL,"
    " alarm_count INTEGER NOT NULL, updated_ts DOUBLE PRECISION NOT NULL)",
    "CREATE TABLE IF NOT EXISTS channel_thresholds ("
    " channel TEXT PRIMARY KEY, step_threshold DOUBLE PRECISION NOT NULL,"
    " step_target DOUBLE PRECISION NOT NULL, cusum_k DOUBLE PRECISION NOT NULL,"
    " cusum_h DOUBLE PRECISION NOT NULL, cusum_target DOUBLE PRECISION NOT NULL,"
    " max_sample_age_s DOUBLE PRECISION NOT NULL)",
)


def _default_connect(dsn: str):
    """Open a psycopg connection, failing fast if the [timescale] extra is absent."""
    try:
        import psycopg
    except ImportError as exc:
        raise ConfigError(
            "TimescaleDB store needs the [timescale] extra — install with"
            " `pip install atri-sangam[timescale]`"
        ) from exc
    # autocommit: single-statement writes need no explicit transaction, and the
    # dashboard's long-lived read connection must not sit idle-in-transaction.
    return psycopg.connect(dsn, autocommit=True)


class TimescaleStore:
    """Persist and query samples/alarms on TimescaleDB hypertables.

    Args:
        dsn: Postgres connection string.
        connect: Optional zero-arg factory returning a DB-API connection
            (injected in tests); defaults to opening ``dsn`` with psycopg.
        read_only: When true, skip schema creation (Postgres serves concurrent
            reads natively — no lock dance needed).

    Raises:
        ConfigError: The ``[timescale]`` extra is missing (default connect).
        StorageError: The connection or schema initialisation fails.
    """

    def __init__(self, dsn: str, *, connect=None, read_only: bool = False) -> None:
        factory = connect if connect is not None else (lambda: _default_connect(dsn))
        try:
            self._conn = factory()
        except ConfigError:
            raise  # missing [timescale] extra — fail fast, don't mask as StorageError
        except _DriverError as exc:
            raise StorageError(f"could not connect to TimescaleDB: {exc}") from exc
        if not read_only:
            self._init_schema()

    @classmethod
    def open_readonly(cls, dsn: str, *, connect=None) -> "TimescaleStore":
        """Open without creating the schema (for viewers like the dashboard)."""
        return cls(dsn, connect=connect, read_only=True)

    def _init_schema(self) -> None:
        try:
            with self._conn.cursor() as cur:
                for statement in _SCHEMA:
                    cur.execute(statement)
            self._conn.commit()
        except _DriverError as exc:
            raise StorageError(f"could not initialise TimescaleDB schema: {exc}") from exc

    # -- context manager ------------------------------------------------
    def __enter__(self) -> "TimescaleStore":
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
        except _DriverError:  # pragma: no cover - close failures are non-fatal
            pass

    # -- writes ----------------------------------------------------------
    def add_sample(self, sample: Sample) -> None:
        """Insert one sample into the samples hypertable.

        See :class:`~atri_sangam.storage.base.Store` for the full contract.
        """
        self._write(
            "INSERT INTO samples (channel, ts, value) VALUES (%s, to_timestamp(%s), %s)",
            (sample.channel, sample.timestamp, sample.value),
            sample,
        )

    def add_alarm(self, alarm: Alarm) -> None:
        """Insert one alarm into the alarms hypertable.

        See :class:`~atri_sangam.storage.base.Store` for the full contract.
        """
        self._write(
            "INSERT INTO alarms (channel, ts, detector, value, threshold, message)"
            " VALUES (%s, to_timestamp(%s), %s, %s, %s, %s)",
            (alarm.channel, alarm.timestamp, alarm.detector, alarm.value,
             alarm.threshold, alarm.message),
            alarm,
        )

    def set_channel_status(self, record: ChannelStatusRecord) -> None:
        """Upsert one channel's published status, keyed on channel.

        See :class:`~atri_sangam.storage.base.Store` for the full contract.
        """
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
        """Upsert one channel's applied detector settings, keyed on channel.

        See :class:`~atri_sangam.storage.base.Store` for the full contract.
        """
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

    def _write(self, sql: str, params: tuple, obj) -> None:
        try:
            with self._conn.cursor() as cur:
                cur.execute(sql, params)
            self._conn.commit()
        except _DriverError as exc:
            raise StorageError(f"failed to write {obj!r}: {exc}") from exc

    # -- reads -----------------------------------------------------------
    def samples(self, channel: str, since: float | None = None) -> list[Sample]:
        """Fetch a channel's samples, oldest first.

        Timestamps round-trip through ``extract(epoch from ts)`` so values
        match the SQLite backend exactly.

        See :class:`~atri_sangam.storage.base.Store` for the full contract.
        """
        sql = "SELECT channel, extract(epoch from ts), value FROM samples WHERE channel = %s"
        params: tuple = (channel,)
        if since is not None:
            sql += " AND ts >= to_timestamp(%s)"
            params = (channel, since)
        sql += " ORDER BY ts"
        return [Sample(c, t, v) for c, t, v in self._read(sql, params, "samples")]

    def alarms(self, since: float | None = None) -> list[Alarm]:
        """Fetch alarms across every channel, oldest first.

        See :class:`~atri_sangam.storage.base.Store` for the full contract.
        """
        sql = (
            "SELECT channel, extract(epoch from ts), detector, value, threshold, message"
            " FROM alarms"
        )
        params: tuple = ()
        if since is not None:
            sql += " WHERE ts >= to_timestamp(%s)"
            params = (since,)
        sql += " ORDER BY ts"
        return [Alarm(*row) for row in self._read(sql, params, "alarms")]

    def channels(self) -> list[str]:
        """List the channels that have samples, name-ordered.

        See :class:`~atri_sangam.storage.base.Store` for the full contract.
        """
        rows = self._read(
            "SELECT DISTINCT channel FROM samples ORDER BY channel", (), "channels"
        )
        return [r[0] for r in rows]

    def channel_statuses(self) -> list[ChannelStatusRecord]:
        """Published health for every channel, name-ordered.

        See :class:`~atri_sangam.storage.base.Store` for the full contract.
        """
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
        """Applied detector settings for every published channel.

        See :class:`~atri_sangam.storage.base.Store` for the full contract.
        """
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

    def _read(self, sql: str, params: tuple, what: str) -> list[tuple]:
        try:
            with self._conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchall()
        except _DriverError as exc:
            raise StorageError(f"failed to read {what}: {exc}") from exc
