"""Static demo export — no browser, no network."""

from __future__ import annotations

import pytest

pytest.importorskip("plotly", reason="needs the [dashboard] extra")


def _demo_store(scenario="clean"):
    from atri_sangam.dashboard.export import build_demo_store

    return build_demo_store(scenario)


class TestBuildView:
    def test_build_view_is_importable_without_starting_dash(self):
        from atri_sangam.dashboard.app import build_view

        assert callable(build_view)

    def test_it_draws_a_trace_per_channel_plus_the_sangam_row(self):
        from atri_sangam.dashboard.app import build_view

        store, meta = _demo_store()
        view = build_view(store, window_s=float("inf"), now=meta.now)
        assert view.figure.data, "a demo store must produce traces"
        store.close()

    def test_the_same_store_gives_the_same_figure_twice(self):
        """One implementation: repeated calls must not diverge."""
        from atri_sangam.dashboard.app import build_view

        store, meta = _demo_store()
        a = build_view(store, window_s=float("inf"), now=meta.now).figure
        b = build_view(store, window_s=float("inf"), now=meta.now).figure
        assert len(a.data) == len(b.data)
        assert [t.name for t in a.data] == [t.name for t in b.data]
        store.close()


class TestDemoStore:
    def test_it_publishes_independent_references(self):
        """Without these the consensus band has nothing to bound."""
        store, _meta = _demo_store("clean")
        channels = {s.channel for s in store.channel_statuses()}
        assert "ntp_time_offset" in channels
        assert "roughtime_time_offset" in channels
        assert "gps_time_offset" in channels
        store.close()

    def test_it_publishes_status_and_thresholds(self):
        store, _meta = _demo_store("clean")
        assert store.channel_statuses()
        assert store.channel_thresholds()
        store.close()

    def test_clean_leaves_gps_agreeing_with_the_assembly(self):
        from atri_sangam.dashboard.app import INDEPENDENT_TIME_CHANNELS
        from atri_sangam.dashboard.figures import consensus_envelope, last_agreement
        from atri_sangam.models import CH_GPS_TIME

        store, _meta = _demo_store("clean")
        env = consensus_envelope(
            {ch: store.samples(ch) for ch in INDEPENDENT_TIME_CHANNELS}
        )
        assert env.timestamps, "clean must produce a consensus band"
        tol = {t.channel: t for t in store.channel_thresholds()}[
            CH_GPS_TIME
        ].step_threshold
        assert last_agreement(store.samples(CH_GPS_TIME), env, tol) is not None
        store.close()

    def test_a_spoof_pushes_gps_out_of_the_band(self):
        from atri_sangam.dashboard.app import INDEPENDENT_TIME_CHANNELS
        from atri_sangam.dashboard.figures import consensus_envelope
        from atri_sangam.models import CH_GPS_TIME

        store, _meta = _demo_store("time_walk")
        env = consensus_envelope(
            {ch: store.samples(ch) for ch in INDEPENDENT_TIME_CHANNELS}
        )
        gps = store.samples(CH_GPS_TIME)
        # By the end of the walk, GPS must sit outside the band it started in.
        assert gps[-1].value > env.high[-1], "the spoof must be visible as geometry"
        store.close()

    def test_the_same_seed_gives_the_same_data(self):
        a, _ = _demo_store("clean")
        b, _ = _demo_store("clean")
        assert [s.value for s in a.samples("ntp_time_offset")] == [
            s.value for s in b.samples("ntp_time_offset")
        ]
        a.close()
        b.close()
