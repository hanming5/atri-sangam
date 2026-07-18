"""Local-oscillator holdover model.

While GPS is healthy we learn the local clock's drift against GPS time with
a windowed least-squares fit. Afterwards, the *residual* between the observed
offset and the model's prediction is an integrity signal: a genuine local
oscillator drifts smoothly, so a sudden jump or rate change in the residual
is a classic spoofing signature.

Spec: ``openspec/specs/anomaly-detection/spec.md`` (holdover channel).
"""

from __future__ import annotations

from collections import deque

from ..exceptions import ConfigError, ModelNotReadyError
from ..models import CH_HOLDOVER, Sample


class HoldoverModel:
    """Windowed linear drift model of (GPS - local clock) offset.

    Args:
        window: Number of most-recent (t, offset) points retained for the
            fit. Must be >= 2.

    Raises:
        ConfigError: If ``window < 2``.
    """

    def __init__(self, window: int = 300) -> None:
        if window < 2:
            raise ConfigError(f"holdover window must be >= 2, got {window!r}")
        self._points: deque[tuple[float, float]] = deque(maxlen=window)

    @property
    def ready(self) -> bool:
        """True once at least two distinct-time points have been observed."""
        if len(self._points) < 2:
            return False
        t0 = self._points[0][0]
        return any(t != t0 for t, _ in self._points)

    def update(self, t: float, offset_s: float) -> None:
        """Record one trusted observation of the clock offset at time ``t``."""
        self._points.append((t, offset_s))

    def predict(self, t: float) -> float:
        """Predict the expected offset at time ``t`` from the fitted drift line.

        Raises:
            ModelNotReadyError: Fewer than two distinct-time observations.
        """
        if not self.ready:
            raise ModelNotReadyError(
                "holdover model needs >= 2 observations at distinct times"
            )
        n = len(self._points)
        sum_t = sum(t_ for t_, _ in self._points)
        sum_y = sum(y for _, y in self._points)
        mean_t, mean_y = sum_t / n, sum_y / n
        sxx = sum((t_ - mean_t) ** 2 for t_, _ in self._points)
        sxy = sum((t_ - mean_t) * (y - mean_y) for t_, y in self._points)
        slope = sxy / sxx
        intercept = mean_y - slope * mean_t
        return slope * t + intercept

    def residual_sample(self, t: float, observed_offset_s: float) -> Sample:
        """Observed-minus-predicted offset as a ``holdover_residual`` sample.

        Raises:
            ModelNotReadyError: Model has not seen enough data yet.
        """
        residual = observed_offset_s - self.predict(t)
        return Sample(CH_HOLDOVER, t, residual)
