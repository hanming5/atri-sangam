"""Two-sided tabular CUSUM — catches slow-walk attacks.

A sophisticated spoofer drags time or position gradually, staying under any
instantaneous threshold. CUSUM accumulates deviations beyond a slack ``k``
per sample and alarms when the running sum crosses ``h``, detecting drifts
far smaller than the step threshold at the cost of some latency.

Spec: ``openspec/specs/anomaly-detection/spec.md`` (Requirement: slow-walk detection).
"""

from __future__ import annotations

from ..config import CusumConfig
from ..models import Alarm, Sample


class CusumDetector:
    """Two-sided tabular CUSUM on a single channel.

    Maintains::

        S+ = max(0, S+ + (x - target - k))
        S- = max(0, S- + (target - x - k))

    and alarms when either statistic exceeds ``h``.

    Args:
        config: Validated :class:`~atri_sangam.config.CusumConfig`.
        reset_on_alarm: When ``True`` (default) the statistics reset after an
            alarm so a sustained fault re-alarms periodically instead of
            saturating.
    """

    name = "cusum"

    def __init__(self, config: CusumConfig, *, reset_on_alarm: bool = True) -> None:
        self._cfg = config
        self._reset = reset_on_alarm
        self._s_pos = 0.0
        self._s_neg = 0.0

    @property
    def statistic(self) -> float:
        """Current decision statistic, ``max(S+, S-)``."""
        return max(self._s_pos, self._s_neg)

    def update(self, sample: Sample) -> Alarm | None:
        """Fold one sample into the statistics.

        Returns:
            An :class:`~atri_sangam.models.Alarm` when the decision statistic
            crosses ``h``, else ``None``.
        """
        x = sample.value
        self._s_pos = max(0.0, self._s_pos + (x - self._cfg.target - self._cfg.k))
        self._s_neg = max(0.0, self._s_neg + (self._cfg.target - x - self._cfg.k))
        stat = self.statistic
        if stat <= self._cfg.h:
            return None
        direction = "positive" if self._s_pos >= self._s_neg else "negative"
        alarm = Alarm(
            channel=sample.channel,
            timestamp=sample.timestamp,
            detector=self.name,
            value=stat,
            threshold=self._cfg.h,
            message=(
                f"{sample.channel}: {direction} drift accumulated to "
                f"{stat:.4g} (h={self._cfg.h:g}, k={self._cfg.k:g}) — "
                f"possible slow-walk"
            ),
        )
        if self._reset:
            self._s_pos = self._s_neg = 0.0
        return alarm
