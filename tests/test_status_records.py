"""Records the daemon publishes for viewers: channel status and thresholds."""

from __future__ import annotations

import pytest

from atri_sangam.exceptions import StorageError, StoreSchemaError
from atri_sangam.models import ChannelStatus, ChannelStatusRecord, ChannelThresholds


def test_status_record_round_trips_its_fields():
    rec = ChannelStatusRecord(
        channel="gps_time_offset",
        status=ChannelStatus.ALARM,
        last_value=0.42,
        last_timestamp=1000.0,
        sample_count=7,
        alarm_count=2,
        updated_timestamp=1001.0,
    )
    assert rec.channel == "gps_time_offset"
    assert rec.status is ChannelStatus.ALARM
    assert rec.alarm_count == 2


def test_status_record_rejects_negative_counts():
    with pytest.raises(ValueError):
        ChannelStatusRecord(
            channel="c", status=ChannelStatus.OK, last_value=None,
            last_timestamp=None, sample_count=-1, alarm_count=0,
            updated_timestamp=1.0,
        )


def test_thresholds_carry_the_step_target():
    # C/N0 uses target=6.0, so a band drawn around 0 would be wrong by 6 dB-Hz.
    t = ChannelThresholds(
        channel="gps_cn0_spread", step_threshold=3.0, step_target=6.0,
        cusum_k=0.5, cusum_h=5.0, cusum_target=6.0, max_sample_age_s=30.0,
    )
    assert t.step_target == 6.0
    assert t.max_sample_age_s == 30.0


def test_thresholds_reject_non_positive_step_threshold():
    with pytest.raises(ValueError):
        ChannelThresholds(
            channel="c", step_threshold=0.0, step_target=0.0, cusum_k=0.5,
            cusum_h=5.0, cusum_target=0.0, max_sample_age_s=10.0,
        )


def test_store_schema_error_is_a_storage_error():
    assert issubclass(StoreSchemaError, StorageError)
