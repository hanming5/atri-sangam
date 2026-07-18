"""Detector tests: step thresholds, CUSUM slow-walk behaviour, holdover model."""

from __future__ import annotations

import random

import pytest

from atri_sangam.collectors.holdover import HoldoverModel
from atri_sangam.config import CusumConfig, SiteConfig, StepConfig
from atri_sangam.discrepancy.cusum import CusumDetector
from atri_sangam.discrepancy.step import StepDetector
from atri_sangam.exceptions import (
    ConfigError,
    ModelNotReadyError,
    ThresholdConfigError,
)
from atri_sangam.models import Sample


def s(value: float, t: float = 0.0, channel: str = "test") -> Sample:
    return Sample(channel, t, value)


class TestConfigValidation:
    @pytest.mark.parametrize("lat", [-91.0, 91.0])
    def test_bad_latitude_rejected(self, lat: float):
        with pytest.raises(ConfigError):
            SiteConfig("x", lat, 0.0)

    def test_bad_longitude_rejected(self):
        with pytest.raises(ConfigError):
            SiteConfig("x", 0.0, 200.0)

    @pytest.mark.parametrize("threshold", [0.0, -1.0])
    def test_step_threshold_must_be_positive(self, threshold: float):
        with pytest.raises(ThresholdConfigError):
            StepConfig(threshold=threshold)

    def test_cusum_params_validated(self):
        with pytest.raises(ThresholdConfigError):
            CusumConfig(k=-0.1, h=1.0)
        with pytest.raises(ThresholdConfigError):
            CusumConfig(k=0.1, h=0.0)


class TestStepDetector:
    def test_within_threshold_silent(self):
        det = StepDetector(StepConfig(threshold=1.0))
        assert det.update(s(0.99)) is None
        assert det.update(s(-0.99)) is None

    def test_exceeding_threshold_alarms_with_provenance(self):
        det = StepDetector(StepConfig(threshold=1.0))
        alarm = det.update(s(1.5, t=123.0, channel="gps_time_offset"))
        assert alarm is not None
        assert alarm.channel == "gps_time_offset"
        assert alarm.detector == "step"
        assert alarm.value == 1.5
        assert alarm.threshold == 1.0
        assert alarm.timestamp == 123.0
        assert "gps_time_offset" in alarm.message

    def test_target_offset_respected(self):
        det = StepDetector(StepConfig(threshold=1.0, target=10.0))
        assert det.update(s(10.5)) is None
        assert det.update(s(12.0)) is not None


class TestCusumDetector:
    def test_no_alarm_on_in_control_noise(self):
        """Zero-mean noise well under the slack must never alarm (seeded)."""
        rng = random.Random(7)
        det = CusumDetector(CusumConfig(k=0.05, h=1.0))
        for i in range(2000):
            assert det.update(s(rng.gauss(0.0, 0.01), t=float(i))) is None

    def test_slow_walk_below_step_threshold_is_caught(self):
        """A drift that never trips a 0.5 step threshold must trip CUSUM."""
        step = StepDetector(StepConfig(threshold=0.5))
        cusum = CusumDetector(CusumConfig(k=0.02, h=0.5))
        step_alarms, cusum_alarm_at = 0, None
        for i in range(200):
            x = 0.002 * i  # reaches only 0.4 — under the step threshold
            sample = s(x, t=float(i))
            if step.update(sample) is not None:
                step_alarms += 1
            if cusum.update(sample) is not None and cusum_alarm_at is None:
                cusum_alarm_at = i
        assert step_alarms == 0, "step detector must NOT fire on the slow walk"
        assert cusum_alarm_at is not None, "CUSUM must fire on the slow walk"
        assert cusum_alarm_at < 100, "CUSUM should fire in the first half"

    def test_negative_drift_detected(self):
        det = CusumDetector(CusumConfig(k=0.02, h=0.5))
        alarm = None
        for i in range(200):
            alarm = alarm or det.update(s(-0.002 * i, t=float(i)))
        assert alarm is not None
        assert "negative" in alarm.message

    def test_reset_on_alarm(self):
        det = CusumDetector(CusumConfig(k=0.0, h=1.0))
        assert det.update(s(1.5)) is not None
        assert det.statistic == 0.0


class TestHoldoverModel:
    def test_not_ready_raises(self):
        model = HoldoverModel(window=10)
        with pytest.raises(ModelNotReadyError):
            model.predict(0.0)
        model.update(0.0, 0.0)
        with pytest.raises(ModelNotReadyError):
            model.predict(1.0)

    def test_recovers_linear_drift(self):
        """Offsets on a known line: prediction and residual must be exact."""
        model = HoldoverModel(window=100)
        slope, intercept = 1e-5, 0.02  # 10 us/s drift
        for t in range(60):
            model.update(float(t), slope * t + intercept)
        assert model.predict(100.0) == pytest.approx(slope * 100 + intercept, abs=1e-9)
        residual = model.residual_sample(100.0, slope * 100 + intercept + 0.5)
        assert residual.channel == "holdover_residual"
        assert residual.value == pytest.approx(0.5, abs=1e-9)

    def test_window_too_small_rejected(self):
        with pytest.raises(ConfigError):
            HoldoverModel(window=1)
