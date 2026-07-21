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

    def add_sample(self, sample: Sample) -> None: ...

    def add_alarm(self, alarm: Alarm) -> None: ...

    def samples(self, channel: str, since: float | None = None) -> list[Sample]: ...

    def alarms(self, since: float | None = None) -> list[Alarm]: ...

    def channels(self) -> list[str]: ...

    def set_channel_status(self, record: ChannelStatusRecord) -> None: ...

    def channel_statuses(self) -> list[ChannelStatusRecord]: ...

    def set_channel_thresholds(self, record: ChannelThresholds) -> None: ...

    def channel_thresholds(self) -> list[ChannelThresholds]: ...

    def close(self) -> None: ...

    def __enter__(self) -> "Store": ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...
