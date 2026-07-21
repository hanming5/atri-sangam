"""Channel documentation — complete, and resolving like the detector config."""

from __future__ import annotations

import pytest

from atri_sangam.dashboard.docs_registry import (
    CHANNEL_DOCS,
    DETECTOR_DOCS,
    TERMS,
    ChannelDoc,
    doc_for,
)


def test_exact_channels_resolve():
    doc = doc_for("gps_time_offset")
    assert isinstance(doc, ChannelDoc)
    assert "gps_time_offset" in doc.variable
    assert doc.formula


def test_cn0_family_resolves_by_suffix():
    """The demo renders glonass_cn0_spread; exact-name keying would miss it."""
    gps = doc_for("gps_cn0_spread")
    glonass = doc_for("glonass_cn0_spread")
    galileo = doc_for("galileo_cn0_spread")
    assert gps.formula == glonass.formula == galileo.formula
    assert "pstdev" in gps.formula


def test_an_unknown_channel_raises_rather_than_rendering_blank():
    with pytest.raises(KeyError, match="no documentation"):
        doc_for("totally_made_up_channel")


def test_every_field_is_populated():
    for channel, doc in CHANNEL_DOCS.items():
        for field in ("variable", "source", "description", "formula"):
            assert getattr(doc, field).strip(), f"{channel}.{field} is empty"


def test_the_three_detectors_are_documented():
    names = {name for name, _rule, _src in DETECTOR_DOCS}
    assert names == {"step", "cusum", "staleness"}


def test_terms_cover_the_acronyms_the_pages_use():
    keys = {term for term, _expansion, _meaning in TERMS}
    for expected in ("GNSS", "PNT", "C/N₀", "CUSUM", "NMEA 0183", "Roughtime",
                     "WWVB", "Marzullo"):
        assert expected in keys, f"{expected} missing from TERMS"


class TestCompleteness:
    """A channel the demo renders must never ship undocumented."""

    def test_every_demo_channel_is_documented(self):
        pytest.importorskip("plotly", reason="needs the [dashboard] extra")
        from atri_sangam.dashboard.export import SCENARIOS, build_demo_store

        undocumented = []
        for scenario in SCENARIOS:
            store, _meta = build_demo_store(scenario)
            try:
                for record in store.channel_statuses():
                    try:
                        doc_for(record.channel)
                    except KeyError:
                        undocumented.append(f"{scenario}:{record.channel}")
            finally:
                store.close()
        assert not undocumented, f"undocumented channels: {undocumented}"

    def test_every_configured_channel_is_documented(self):
        """Not just what the demo happens to emit — everything a site can run."""
        from atri_sangam.config import MonitorConfig, SiteConfig

        site = SiteConfig(name="t", latitude_deg=0.0, longitude_deg=0.0)
        missing = []
        for channel in MonitorConfig(site=site).detectors:
            try:
                doc_for(channel)
            except KeyError:
                missing.append(channel)
        assert not missing, f"configured but undocumented: {missing}"
