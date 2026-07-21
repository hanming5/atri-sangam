"""The publisher writes channel state to the store, only when it changes."""

from __future__ import annotations

from atri_sangam.config import MonitorConfig, SiteConfig
from atri_sangam.models import ChannelStatus
from atri_sangam.runner.publisher import StatusPublisher
from atri_sangam.storage.store import SqliteStore

SITE = SiteConfig(name="test", latitude_deg=12.9, longitude_deg=79.9)


def _publisher(store, now=lambda: 100.0):
    return StatusPublisher(store, MonitorConfig(site=SITE), time_func=now)


def _status(channel, status, samples=1, alarms=0):
    return {
        channel: {
            "status": status, "last_value": 0.2, "last_timestamp": 50.0,
            "samples": samples, "alarms": alarms,
        }
    }


def test_publishes_thresholds_for_configured_channels():
    store = SqliteStore(":memory:")
    _publisher(store).publish_thresholds(["gps_time_offset"])
    rows = store.channel_thresholds()
    assert [r.channel for r in rows] == ["gps_time_offset"]
    assert rows[0].step_threshold == 0.5  # the configured default for this channel


def test_thresholds_carry_the_configured_target_not_zero():
    """C/N0's detector uses target=6.0; a viewer must get 6.0, not 0.0."""
    store = SqliteStore(":memory:")
    _publisher(store).publish_thresholds(["gps_cn0_spread"])
    row = store.channel_thresholds()[0]
    expected = MonitorConfig(site=SITE).detector_for("gps_cn0_spread")
    assert row.step_target == expected.step.target
    assert row.step_threshold == expected.step.threshold


def test_thresholds_are_published_once_per_channel():
    store = SqliteStore(":memory:")
    pub = _publisher(store)
    pub.publish_thresholds(["gps_time_offset"])
    pub.publish_thresholds(["gps_time_offset"])
    assert len(store.channel_thresholds()) == 1


def test_status_is_written_on_first_sight():
    store = SqliteStore(":memory:")
    _publisher(store).publish(_status("gps_time_offset", "ok"))
    rows = store.channel_statuses()
    assert len(rows) == 1
    assert rows[0].status is ChannelStatus.OK
    assert rows[0].sample_count == 1
    assert rows[0].updated_timestamp == 100.0


def test_status_is_not_rewritten_when_unchanged():
    store = SqliteStore(":memory:")
    pub = _publisher(store)
    pub.publish(_status("gps_time_offset", "ok", samples=1))
    pub.publish(_status("gps_time_offset", "ok", samples=9))
    # Unchanged status must not be republished, so the stale count survives.
    assert store.channel_statuses()[0].sample_count == 1


def test_status_is_rewritten_on_transition():
    store = SqliteStore(":memory:")
    pub = _publisher(store)
    pub.publish(_status("gps_time_offset", "ok"))
    pub.publish(_status("gps_time_offset", "alarm"))
    assert store.channel_statuses()[0].status is ChannelStatus.ALARM


def test_a_runtime_channel_gets_fallback_thresholds_on_first_appearance():
    """Channels the engine auto-registers must still get bands published."""
    store = SqliteStore(":memory:")
    _publisher(store).publish(_status("some_third_party_channel", "ok"))
    rows = store.channel_thresholds()
    expected = MonitorConfig(site=SITE).detector_for("some_third_party_channel")
    assert [r.channel for r in rows] == ["some_third_party_channel"]
    assert rows[0].step_threshold == expected.step.threshold
