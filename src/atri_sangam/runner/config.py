"""Runner cadences — how often the periodic threads act.

Frozen and fail-loud: a zero or negative interval would busy-spin or never
run, which for a monitor is a silent failure. Catch it at startup.

Spec: ``openspec/specs/runner/spec.md``.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..exceptions import ConfigError


@dataclass(frozen=True, slots=True)
class RunnerConfig:
    """Periodic-thread cadences and shutdown timeout, in seconds.

    Attributes:
        ntp_poll_s: Interval between NTP consensus polls.
        staleness_check_s: Interval between staleness sweeps.
        join_timeout_s: Max time to wait for each thread to stop on shutdown.
        roughtime_poll_s: Interval between Roughtime polls.

    Raises:
        ConfigError: Any value is not strictly positive.
    """

    ntp_poll_s: float = 64.0
    staleness_check_s: float = 1.0
    join_timeout_s: float = 5.0
    roughtime_poll_s: float = 300.0

    def __post_init__(self) -> None:
        for name in ("ntp_poll_s", "staleness_check_s", "join_timeout_s", "roughtime_poll_s"):
            value = getattr(self, name)
            if value <= 0:
                raise ConfigError(f"{name} must be > 0, got {value!r}")
