"""Two-stream comparison demo — GPS-sim vs an independent NTP channel.

Deterministic and offline (injected honest NTP), proving the core concept: a
GPS spoof diverges on ``gps_time_offset`` while the independent ``ntp_time_offset``
stays flat, so the second stream catches it.
"""

from __future__ import annotations

from atri_sangam.compare import CompareRow, run_comparison
from atri_sangam.models import CH_GPS_TIME, CH_NTP_TIME, CH_ROUGHTIME_TIME


class TestRunComparison:
    def test_clean_scenario_no_alarms_on_either_channel(self):
        engine, rows = run_comparison("clean", 120.0)
        status = engine.status()
        assert status[CH_GPS_TIME]["alarms"] == 0
        assert status[CH_NTP_TIME]["alarms"] == 0
        assert rows and isinstance(rows[0], CompareRow)

    def test_time_walk_gps_alarms_while_ntp_stays_clean(self):
        engine, _ = run_comparison("time_walk", 180.0)
        status = engine.status()
        assert status[CH_GPS_TIME]["alarms"] > 0, "GPS spoof must alarm on gps_time_offset"
        assert status[CH_NTP_TIME]["alarms"] == 0, "independent NTP channel must stay clean"

    def test_independent_ntp_stream_stays_flat_under_spoof(self):
        _, rows = run_comparison("time_walk", 180.0)
        ntp_vals = [r.ntp_time_offset for r in rows if r.ntp_time_offset is not None]
        assert ntp_vals, "NTP stream must be populated"
        assert all(abs(v) < 0.05 for v in ntp_vals), "honest NTP offset stays near zero"

    def test_gps_offset_diverges_under_spoof(self):
        _, rows = run_comparison("time_walk", 180.0)
        gps_vals = [r.gps_time_offset for r in rows if r.gps_time_offset is not None]
        assert max(gps_vals) > 0.5, "the time-walk spoof drifts GPS well past the step threshold"

    def test_unknown_scenario_raises(self):
        import pytest

        with pytest.raises(ValueError):
            run_comparison("nope", 10.0)

    def test_injected_ntp_offset_fn_is_used(self):
        # A constant 2.0 s NTP offset should surface as the ntp_time_offset value.
        _, rows = run_comparison("clean", 30.0, ntp_offset_fn=lambda _now: 2.0)
        ntp_vals = [r.ntp_time_offset for r in rows if r.ntp_time_offset is not None]
        assert ntp_vals and all(abs(v - 2.0) < 1e-9 for v in ntp_vals)


class TestRoughtimeStream:
    def test_time_walk_roughtime_stays_clean_like_ntp(self):
        engine, rows = run_comparison("time_walk", 180.0)
        status = engine.status()
        assert status[CH_GPS_TIME]["alarms"] > 0        # GPS spoof caught
        assert status[CH_NTP_TIME]["alarms"] == 0       # NTP holds
        assert status[CH_ROUGHTIME_TIME]["alarms"] == 0  # Roughtime holds
        # the row carries the third series
        assert any(r.roughtime_time_offset is not None for r in rows)

    def test_roughtime_stream_stays_flat(self):
        _, rows = run_comparison("time_walk", 180.0)
        vals = [r.roughtime_time_offset for r in rows if r.roughtime_time_offset is not None]
        assert vals and all(abs(v) < 0.05 for v in vals)
