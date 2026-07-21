"""Publish engine state to the store for viewers.

The engine computes per-channel health in memory; the dashboard is a separate
process reading the database. This is the one place that bridges them, so
there is exactly one implementation of "what the viewer is told" — the class
of divergence that produced a permanently-red channel in the first place.

Writes are change-gated: status is republished only when a channel's status
transitions, so write volume is bounded by transitions rather than sample rate.

Spec: ``docs/superpowers/specs/2026-07-21-dashboard-status-publishing-design.md``
"""

from __future__ import annotations

import time
from typing import Callable, Iterable, Mapping

from ..config import MonitorConfig
from ..models import ChannelStatus, ChannelStatusRecord, ChannelThresholds
from ..storage.base import Store


class StatusPublisher:
    """Mirror engine status and applied thresholds into the store.

    Args:
        store: Destination store (the same one the engine writes to).
        config: Monitor configuration, used to resolve each channel's
            applied detector bundle via ``detector_for``.
        time_func: Clock for ``updated_timestamp`` (injectable for tests).
    """

    def __init__(
        self,
        store: Store,
        config: MonitorConfig,
        *,
        time_func: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._config = config
        self._time = time_func
        self._published_thresholds: set[str] = set()
        self._last_status: dict[str, str] = {}

    def publish_thresholds(self, channels: Iterable[str]) -> None:
        """Publish applied detector settings for any channel not yet published.

        Resolution goes through ``MonitorConfig.detector_for`` so the C/N0 and
        fallback rules are captured *as applied*, never re-derived by a reader.
        """
        for channel in channels:
            if channel in self._published_thresholds:
                continue
            detector = self._config.detector_for(channel)
            self._store.set_channel_thresholds(
                ChannelThresholds(
                    channel=channel,
                    step_threshold=detector.step.threshold,
                    step_target=detector.step.target,
                    cusum_k=detector.cusum.k,
                    cusum_h=detector.cusum.h,
                    cusum_target=detector.cusum.target,
                    max_sample_age_s=detector.max_sample_age_s,
                )
            )
            self._published_thresholds.add(channel)

    def publish(self, status_map: Mapping[str, Mapping[str, object]]) -> None:
        """Publish any channel whose status changed since the last call.

        Args:
            status_map: Output of ``DiscrepancyEngine.status()``.
        """
        self.publish_thresholds(status_map.keys())
        now = self._time()
        for channel, info in status_map.items():
            status = str(info["status"])
            if self._last_status.get(channel) == status:
                continue
            self._store.set_channel_status(
                ChannelStatusRecord(
                    channel=channel,
                    status=ChannelStatus(status),
                    last_value=info["last_value"],  # type: ignore[arg-type]
                    last_timestamp=info["last_timestamp"],  # type: ignore[arg-type]
                    sample_count=int(info["samples"]),  # type: ignore[call-overload]
                    alarm_count=int(info["alarms"]),  # type: ignore[call-overload]
                    updated_timestamp=now,
                )
            )
            self._last_status[channel] = status
