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
        tol = {t.channel: t for t in store.channel_thresholds()}[CH_GPS_TIME].cusum_k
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


class TestExportDemo:
    def test_it_writes_a_page_per_scenario_and_one_runtime(self, tmp_path):
        from atri_sangam.dashboard.export import SCENARIOS, export_demo

        written = export_demo(tmp_path)
        names = {p.name for p in written}
        assert "index.html" in names
        assert len(names) == len(SCENARIOS) + 1
        assert (tmp_path / "plotly.min.js").exists(), "one shared runtime"

    def test_no_index_skips_the_landing_page_and_keeps_the_replays(self, tmp_path):
        """A destination site may render the landing page itself.

        mambakkam.net does, at the same path this would write, so exporting
        index.html there replaces the site's own page.
        """
        from atri_sangam.dashboard.export import SCENARIOS, export_demo

        written = export_demo(tmp_path, index=False)
        names = {p.name for p in written}
        assert "index.html" not in names
        assert not (tmp_path / "index.html").exists()
        assert len(names) == len(SCENARIOS)
        assert (tmp_path / "plotly.min.js").exists(), "runtime is still shared"

    def test_no_index_leaves_an_index_already_there_untouched(self, tmp_path):
        """Re-exporting must not disturb a landing page the site owns."""
        from atri_sangam.dashboard.export import export_demo

        theirs = tmp_path / "index.html"
        theirs.write_text("the site's own page", encoding="utf-8")

        export_demo(tmp_path, index=False)

        assert theirs.read_text(encoding="utf-8") == "the site's own page"

    def test_cli_no_index_flag(self, tmp_path):
        from atri_sangam.dashboard.export import main

        assert main(["--out", str(tmp_path), "--no-index"]) == 0
        assert not (tmp_path / "index.html").exists()
        assert (tmp_path / "clean.html").exists()

    def test_pages_reference_the_shared_runtime_not_a_cdn(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        assert 'src="plotly.min.js"' in page
        assert "cdn.plot.ly" not in page
        assert str(tmp_path) not in page, "no absolute local paths"

    def test_every_page_says_it_is_a_replay(self, tmp_path):
        from atri_sangam.dashboard.export import SCENARIOS, export_demo

        export_demo(tmp_path)
        for scenario in SCENARIOS:
            page = (tmp_path / f"{scenario.replace('_', '-')}.html").read_text(
                encoding="utf-8"
            )
            assert "recorded replay" in page.lower()

    def test_clean_page_carries_the_consensus_band(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        assert "consensus range" in page
        assert "no independent reference" not in page

    def test_exports_are_byte_stable(self, tmp_path):
        """A rebuild must not produce a spurious diff in the site repo."""
        from atri_sangam.dashboard.export import export_demo

        first = tmp_path / "a"
        second = tmp_path / "b"
        export_demo(first)
        export_demo(second)
        for name in ("clean.html", "time-walk.html"):
            assert (first / name).read_bytes() == (second / name).read_bytes()


    def test_a_slow_spoof_loses_agreement_well_before_the_end(self):
        """The step threshold would hide this: CUSUM exists to catch drift that
        stays under it, so an agreement clock keyed to the step threshold would
        report agreement throughout the attack it is illustrating."""
        from atri_sangam.dashboard.app import build_view
        from atri_sangam.dashboard.figures import last_agreement

        store, meta = _demo_store("time_walk")
        view = build_view(store, window_s=float("inf"), now=meta.now)
        agreed_at = last_agreement(view.gps, view.envelope, view.tolerance)
        assert agreed_at is not None
        assert meta.now - agreed_at > 60, (
            "a slow spoof must visibly lose agreement, not appear to agree "
            "until the final sample"
        )
        store.close()


class TestIndexPage:
    def test_it_carries_the_terms_table(self, tmp_path):
        from atri_sangam.dashboard.docs_registry import TERMS
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "index.html").read_text(encoding="utf-8")
        for term, _expansion, _meaning in TERMS:
            assert term in page, f"{term} missing from the index"

    def test_it_links_every_scenario(self, tmp_path):
        from atri_sangam.dashboard.export import SCENARIOS, export_demo

        export_demo(tmp_path)
        page = (tmp_path / "index.html").read_text(encoding="utf-8")
        for scenario in SCENARIOS:
            assert f'{scenario.replace("_", "-")}.html' in page

    def test_the_replay_banner_comes_before_the_content(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "index.html").read_text(encoding="utf-8")
        assert page.index("recorded replay") < page.index("<h1")


class TestScenarioPanels:
    def test_each_channel_gets_a_panel(self, tmp_path):
        from atri_sangam.dashboard.export import build_demo_store, export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        store, _meta = build_demo_store("clean")
        try:
            for record in store.channel_statuses():
                assert record.channel in page
        finally:
            store.close()
        assert page.count('class="panel"') >= 6

    def test_panels_carry_all_four_fields(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        for label in ("Variable", "Source", "Description", "Formula"):
            assert f"<dt>{label}</dt>" in page

    def test_formulas_appear_as_literal_text(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        assert "gps_utc − local_unix_time" in page
        assert "pstdev(per-satellite C/N₀)" in page

    def test_the_detector_rules_are_explained_once(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        assert "max(S⁺, S⁻) &gt; h" in page or "max(S⁺, S⁻) > h" in page
        assert "max_sample_age_s" in page

    def test_the_opening_paragraph_is_present(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "time-walk.html").read_text(encoding="utf-8")
        assert 'class="lede"' in page

    def test_angle_brackets_in_docs_survive_as_text(self, tmp_path):
        """<constellation> is placeholder text, not an HTML tag.

        Unescaped, the browser parses it as an unknown element and drops it,
        leaving a panel that reads '_cn0_spread' with the placeholder gone.
        """
        from atri_sangam.dashboard.export import export_demo

        export_demo(tmp_path)
        page = (tmp_path / "clean.html").read_text(encoding="utf-8")
        assert "&lt;constellation&gt;_cn0_spread" in page
        assert "<constellation>" not in page
