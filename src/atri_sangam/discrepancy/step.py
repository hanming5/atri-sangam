"""Instantaneous step detector — catches jumps and crude spoofing.

Spec: ``openspec/specs/anomaly-detection/spec.md`` (Requirement: step detection).
"""

from __future__ import annotations

from ..config import StepConfig
from ..models import Alarm, Sample


class StepDetector:
    """Alarm when a single sample deviates beyond a fixed threshold.

    Args:
        config: Validated :class:`~atri_sangam.config.StepConfig`.
    """

    name = "step"

    def __init__(self, config: StepConfig) -> None:
        self._cfg = config

    def update(self, sample: Sample) -> Alarm | None:
        """Evaluate one sample.

        Returns:
            An :class:`~atri_sangam.models.Alarm` when
            ``abs(value - target) > threshold``, else ``None``.
        """
        deviation = abs(sample.value - self._cfg.target)
        if deviation <= self._cfg.threshold:
            return None
        return Alarm(
            channel=sample.channel,
            timestamp=sample.timestamp,
            detector=self.name,
            value=sample.value,
            threshold=self._cfg.threshold,
            message=(
                f"{sample.channel}: step |{sample.value:+.4g} - "
                f"{self._cfg.target:g}| exceeds {self._cfg.threshold:g}"
            ),
        )
