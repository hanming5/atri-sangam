"""The shared persistence interface.

Both :class:`~atri_sangam.storage.store.SqliteStore` and
:class:`~atri_sangam.storage.timescale.TimescaleStore` satisfy this protocol, so
the engine, dashboard, and runner depend on the interface rather than a concrete
backend. ``open_readonly`` is a per-backend construction concern, not part of the
instance protocol; use :func:`atri_sangam.storage.factory.open_store` to build a
backend by name.
"""

from __future__ import annotations

from types import TracebackType
from typing import Protocol, runtime_checkable

from ..models import Alarm, ChannelStatusRecord, ChannelThresholds, Sample


@runtime_checkable
class Store(Protocol):
    """Persist and query samples and alarms."""

    def add_sample(self, sample: Sample) -> None:
        """Persist one sample.

        Raises:
            StorageError: On any write failure, including a closed or
                read-only store. A monitor that silently drops its evidence
                trail is worse than one that stops loudly.
        """
        ...

    def add_alarm(self, alarm: Alarm) -> None:
        """Persist one alarm, with its full provenance.

        Raises:
            StorageError: On any write failure.
        """
        ...

    def samples(self, channel: str, since: float | None = None) -> list[Sample]:
        """Fetch a channel's samples, oldest first.

        Args:
            channel: Channel name.
            since: Lower bound on timestamp, inclusive. ``None`` returns all.

        Returns:
            Samples in timestamp order; empty for an unknown channel.

        Raises:
            StorageError: On any read failure.
        """
        ...

    def alarms(self, since: float | None = None) -> list[Alarm]:
        """Fetch alarms across every channel, oldest first.

        Args:
            since: Lower bound on timestamp, inclusive. ``None`` returns all.

        Returns:
            Alarms in timestamp order.

        Raises:
            StorageError: On any read failure.
        """
        ...

    def channels(self) -> list[str]:
        """List the channels that have samples, name-ordered.

        Raises:
            StorageError: On any read failure.
        """
        ...

    def set_channel_status(self, record: ChannelStatusRecord) -> None:
        """Publish one channel's health, replacing any previous value.

        Keyed by channel: a write updates rather than appends, so the store
        holds the monitor's current verdict rather than a history of verdicts.

        Raises:
            StorageError: On any write failure, including a read-only store.
        """
        ...

    def channel_statuses(self) -> list[ChannelStatusRecord]:
        """Published health for every channel, name-ordered.

        Raises:
            StoreSchemaError: The database predates channel-state publishing.
            StorageError: On any other read failure.
        """
        ...

    def set_channel_thresholds(self, record: ChannelThresholds) -> None:
        """Publish the detector settings actually applied to one channel.

        Keyed by channel, like :meth:`set_channel_status`. Viewers draw bands
        from these rather than assuming defaults, so what is displayed is
        provably what is enforced.

        Raises:
            StorageError: On any write failure, including a read-only store.
        """
        ...

    def channel_thresholds(self) -> list[ChannelThresholds]:
        """Applied detector settings for every published channel.

        Raises:
            StoreSchemaError: The database predates threshold publishing.
            StorageError: On any other read failure.
        """
        ...

    def close(self) -> None:
        """Release the backend's resources. Idempotent."""
        ...

    def __enter__(self) -> "Store":
        """Enter a context manager; returns the store itself."""
        ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...
