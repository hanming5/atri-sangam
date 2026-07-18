"""Discrepancy engine — the referee between channels.

Ingests residual samples from any registered channel, runs the per-channel
detector bundle (step + CUSUM), tracks per-channel health for the dashboard,
raises staleness alarms for silent channels (jamming looks like *absence* of
data), and optionally persists everything to a store.

Spec: ``openspec/specs/anomaly-detection/spec.md``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..config import MonitorConfig
from ..models import Alarm, ChannelStatus, Sample
from ..storage.store import SqliteStore
from .cusum import CusumDetector
from .step import StepDetector


@dataclass
class _ChannelState:
    """Mutable per-channel bookkeeping (internal)."""

    step: StepDetector
    cusum: CusumDetector
    max_sample_age_s: float
    last_sample: Sample | None = None
    sample_count: int = 0
    alarm_count: int = 0
    alarms: list[Alarm] = field(default_factory=list)
    stale: bool = False


class DiscrepancyEngine:
    """Route samples to detectors and aggregate channel health.

    Channels are auto-registered on first sample using the configuration's
    per-channel detector bundle (or the fallback bundle for unknown names).

    Args:
        config: Engine configuration (site + detector bundles).
        store: Optional :class:`~atri_sangam.storage.store.SqliteStore`; when
            provided, every sample and alarm is persisted.
    """

    def __init__(self, config: MonitorConfig, store: SqliteStore | None = None) -> None:
        self._config = config
        self._store = store
        self._channels: dict[str, _ChannelState] = {}

    # ------------------------------------------------------------------
    def _state_for(self, channel: str) -> _ChannelState:
        state = self._channels.get(channel)
        if state is None:
            det = self._config.detector_for(channel)
            state = _ChannelState(
                step=StepDetector(det.step),
                cusum=CusumDetector(det.cusum),
                max_sample_age_s=det.max_sample_age_s,
            )
            self._channels[channel] = state
        return state

    # ------------------------------------------------------------------
    def ingest(self, sample: Sample) -> list[Alarm]:
        """Process one sample through the channel's detector bundle.

        Args:
            sample: Residual measurement.

        Returns:
            Alarms raised by this sample (possibly empty). Each carries full
            provenance: channel, detector, value, threshold.

        Raises:
            StorageError: If persistence is enabled and the write fails —
                an integrity monitor that silently drops its evidence trail
                is worse than one that stops loudly.
        """
        state = self._state_for(sample.channel)
        state.last_sample = sample
        state.sample_count += 1
        state.stale = False

        alarms = [
            a
            for a in (state.step.update(sample), state.cusum.update(sample))
            if a is not None
        ]
        state.alarm_count += len(alarms)
        state.alarms.extend(alarms)

        if self._store is not None:
            self._store.add_sample(sample)
            for alarm in alarms:
                self._store.add_alarm(alarm)
        return alarms

    # ------------------------------------------------------------------
    def check_staleness(self, now: float) -> list[Alarm]:
        """Raise staleness alarms for channels that have gone silent.

        Jamming and receiver failure both look like *no data*, so silence is
        treated as an anomaly in its own right. A channel alarms once per
        outage (the flag resets when data resumes).

        Args:
            now: Current Unix time.

        Returns:
            One alarm per newly-stale channel.
        """
        alarms: list[Alarm] = []
        for channel, state in self._channels.items():
            if state.last_sample is None or state.stale:
                continue
            age = now - state.last_sample.timestamp
            if age <= state.max_sample_age_s:
                continue
            state.stale = True
            alarm = Alarm(
                channel=channel,
                timestamp=now,
                detector="staleness",
                value=age,
                threshold=state.max_sample_age_s,
                message=(
                    f"{channel}: no data for {age:.1f}s "
                    f"(limit {state.max_sample_age_s:g}s) — outage or jamming"
                ),
            )
            state.alarm_count += 1
            state.alarms.append(alarm)
            alarms.append(alarm)
            if self._store is not None:
                self._store.add_alarm(alarm)
        return alarms

    # ------------------------------------------------------------------
    def status(self) -> dict[str, dict[str, object]]:
        """Snapshot of per-channel health for the dashboard.

        Returns:
            Mapping of channel name to a dict with keys ``status``
            (:class:`~atri_sangam.models.ChannelStatus` value), ``last_value``,
            ``last_timestamp``, ``samples``, ``alarms``.
        """
        out: dict[str, dict[str, object]] = {}
        for channel, state in self._channels.items():
            if state.stale:
                status = ChannelStatus.STALE
            elif state.alarm_count > 0:
                status = ChannelStatus.ALARM
            else:
                status = ChannelStatus.OK
            out[channel] = {
                "status": status.value,
                "last_value": state.last_sample.value if state.last_sample else None,
                "last_timestamp": (
                    state.last_sample.timestamp if state.last_sample else None
                ),
                "samples": state.sample_count,
                "alarms": state.alarm_count,
            }
        return out

    # ------------------------------------------------------------------
    @property
    def alarms(self) -> list[Alarm]:
        """All alarms raised so far, in ingest order."""
        result: list[Alarm] = []
        for state in self._channels.values():
            result.extend(state.alarms)
        result.sort(key=lambda a: a.timestamp)
        return result
