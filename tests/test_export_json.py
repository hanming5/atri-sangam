"""The data half of the demo export.

Deliberately in its own module with no ``importorskip("plotly")``. The point of
exporting data rather than rendered pages is that a site can draw the replay
itself, and that path must not need a charting library — so these run in the CI
jobs that install without the ``[dashboard]`` extra, where the HTML export tests
are skipped.
"""

from __future__ import annotations

import builtins
import json

import pytest


class TestDemoJson:
    def test_it_needs_no_charting_library(self):
        """The reason this file exists, asserted rather than assumed.

        ``figures`` is free of Plotly by design and ``build_view`` imports it
        lazily, so the data path stays usable without the extra. A stray
        top-level import in the chain would break that silently — the HTML
        tests would still pass, and only a deploy without the extra would find
        it.
        """
        import sys

        real = builtins.__import__

        def blocked(name, *args, **kwargs):
            if name.split(".")[0] in {"plotly", "dash"}:
                raise ImportError(f"blocked for this test: {name}")
            return real(name, *args, **kwargs)

        for module in [m for m in sys.modules if m.split(".")[0] in {"plotly", "dash"}]:
            del sys.modules[module]

        builtins.__import__ = blocked
        try:
            from atri_sangam.dashboard.export import demo_json

            assert demo_json("clean")["channels"], "ran with plotly unavailable"
        finally:
            builtins.__import__ = real

    def test_the_replay_carries_its_own_verdict(self):
        """A clean run is nominal; a slow spoof alarms and stops agreeing.

        The real outcomes, not just the shape. Exporting data instead of
        drawing invented traces only means something if these are the
        simulator's own numbers.
        """
        from atri_sangam.dashboard.export import demo_json

        clean = demo_json("clean")
        walk = demo_json("time_walk")

        assert clean["status"] == "ok"
        assert clean["lastAgreedS"] == 0.0, "a healthy site agrees at the end"
        assert walk["status"] == "alarm"
        assert walk["lastAgreedS"] > 0, "the spoof breaks agreement before the end"

    def test_bands_come_from_the_thresholds_the_daemon_applied(self):
        """The pages claim the dotted bands are the applied thresholds.

        Derived from ``step_target`` +/- ``step_threshold`` rather than assumed
        symmetric about zero, because the target is not always zero.
        """
        from atri_sangam.dashboard.export import demo_json

        by_name = {c["name"]: c for c in demo_json("clean")["channels"]}
        cn0 = by_name["glonass_cn0_spread"]

        assert cn0["target"] != 0, "this channel's target is not zero"
        assert cn0["thresholds"]["upper"] > cn0["target"]
        assert cn0["thresholds"]["lower"] < cn0["target"]
        assert (cn0["thresholds"]["upper"] - cn0["target"]) == pytest.approx(
            cn0["target"] - cn0["thresholds"]["lower"]
        )

    def test_sample_times_count_backwards_from_the_end(self):
        """A finished replay has no meaningful absolute time.

        Relative seconds are what the reader is shown, and they keep re-exports
        stable instead of stamping every sample with a fresh epoch.
        """
        from atri_sangam.dashboard.export import demo_json

        replay = demo_json("clean")
        times = [t for t, _ in replay["channels"][0]["samples"]]

        assert times[-1] == 0.0, "the last sample is the end of the replay"
        assert times == sorted(times, reverse=True), "chronological, so t descends"
        assert max(times) <= replay["windowS"] + 1

    def test_every_channel_carries_its_documentation(self):
        """``docs_registry`` is the authority; a copy in the site would drift."""
        from atri_sangam.dashboard.export import demo_json

        for channel in demo_json("clean")["channels"]:
            assert set(channel["doc"]) == {
                "variable",
                "source",
                "description",
                "formula",
            }
            assert all(channel["doc"].values())

    def test_dropout_goes_silent_rather_than_reporting_zeros(self):
        """An outage is absent samples, not a channel flatlining at zero.

        A viewer draws the gap from the missing time, so exporting zeros would
        turn 'no signal' into 'signal reading nothing'.
        """
        from atri_sangam.dashboard.export import demo_json

        dropout = demo_json("dropout")
        clean = demo_json("clean")

        def most_samples(replay):
            return max(len(c["samples"]) for c in replay["channels"])

        assert most_samples(dropout) < most_samples(clean)


class TestExportDemoJsonFiles:
    def test_it_writes_one_file_per_scenario_and_nothing_else(self, tmp_path):
        from atri_sangam.dashboard.export import SCENARIOS, export_demo_json

        written = export_demo_json(tmp_path)

        assert {p.name for p in written} == {
            f"{s.replace('_', '-')}.json" for s in SCENARIOS
        }
        assert not (tmp_path / "plotly.min.js").exists(), "no runtime to ship"
        assert not (tmp_path / "index.html").exists(), "the site owns its pages"

    def test_the_files_are_valid_json(self, tmp_path):
        from atri_sangam.dashboard.export import export_demo_json

        for path in export_demo_json(tmp_path):
            loaded = json.loads(path.read_text(encoding="utf-8"))
            assert loaded["scenario"]
            assert loaded["channels"]
            assert loaded["detectors"]

    def test_it_is_stable_across_exports(self, tmp_path):
        """Republishing unchanged data must not churn the diff."""
        from atri_sangam.dashboard.export import export_demo_json

        first, second = tmp_path / "a", tmp_path / "b"
        export_demo_json(first)
        export_demo_json(second)

        assert (first / "clean.json").read_bytes() == (
            second / "clean.json"
        ).read_bytes()

    def test_cli_json_flag(self, tmp_path):
        from atri_sangam.dashboard.export import main

        assert main(["--out", str(tmp_path), "--json"]) == 0
        assert (tmp_path / "clean.json").exists()
        assert not (tmp_path / "clean.html").exists()
