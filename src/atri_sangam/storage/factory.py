"""Build a persistence backend by name, behind the :class:`Store` protocol.

Used by the runner and dashboard so both accept ``--store sqlite|timescale``
without importing either concrete backend directly.
"""

from __future__ import annotations

from ..exceptions import ConfigError
from .base import Store


def open_store(kind: str, target: str, *, read_only: bool = False) -> Store:
    """Open a store of ``kind`` at ``target``.

    Args:
        kind: ``"sqlite"`` (``target`` is a file path / ``":memory:"``) or
            ``"timescale"`` (``target`` is a Postgres DSN).
        target: Backend-specific location (path or DSN).
        read_only: Open a viewer that does not create/migrate the schema.

    Raises:
        ConfigError: Unknown ``kind`` (or a backend's own fail-fast, e.g. a
            missing optional extra).
    """
    if kind == "sqlite":
        from .store import SqliteStore

        return SqliteStore.open_readonly(target) if read_only else SqliteStore(target)
    if kind == "timescale":
        from .timescale import TimescaleStore

        return TimescaleStore.open_readonly(target) if read_only else TimescaleStore(target)
    raise ConfigError(f"unknown store kind {kind!r}; choose 'sqlite' or 'timescale'")
