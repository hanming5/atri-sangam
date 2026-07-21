"""The dashboard palette — validated values, not chosen ones."""

from __future__ import annotations

import pytest

from atri_sangam.dashboard.palette import Palette, palette_for


def test_both_modes_resolve():
    assert isinstance(palette_for("dark"), Palette)
    assert isinstance(palette_for("light"), Palette)


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError, match="unknown palette mode"):
        palette_for("sepia")


def test_exactly_three_series_slots():
    """Five overlaid references fail the all-pairs normal-vision floor, so the
    sangam plot is capped at three marks. The palette must not offer a fourth."""
    for mode in ("dark", "light"):
        assert len(palette_for(mode).series) == 3


def test_status_colours_are_mode_invariant_and_reserved():
    dark, light = palette_for("dark"), palette_for("light")
    assert dark.status == light.status
    assert set(dark.status) == {"good", "warning", "serious", "critical"}
    # A status colour must never double as a series hue.
    for mode in (dark, light):
        assert not set(mode.status.values()) & set(mode.series)


def test_dark_and_light_differ_where_they_must():
    dark, light = palette_for("dark"), palette_for("light")
    assert dark.surface != light.surface
    assert dark.ink != light.ink
    # Dark is a selected mode with its own steps, not an inversion.
    assert dark.series != light.series
