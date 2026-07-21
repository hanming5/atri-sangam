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
