"""Open Graph metadata for the exported demo pages."""

from __future__ import annotations

from atri_sangam.dashboard.export import _INTROS, _short


def test_short_keeps_whole_sentences():
    text = "One. Two. Three."
    assert _short(text, limit=10) == "One. Two."


def test_short_returns_everything_when_it_fits():
    text = "Short enough."
    assert _short(text, limit=200) == "Short enough."


def test_short_word_truncates_a_single_over_long_sentence():
    text = "A sentence with no early full stop that runs on and on and on"
    out = _short(text, limit=20)
    assert out.endswith("…")
    assert len(out) <= 20
    assert not out.startswith(" ")
    # Cut at a word boundary, never mid-word.
    assert text.startswith(out[:-1].rstrip())


def test_short_fills_the_budget_when_sentences_would_waste_it():
    """A long second sentence must not strand a 30-character description.

    The index lede is exactly this shape: a short opener followed by a
    200-character sentence. Preferring whole sentences unconditionally would
    publish 18% of the available description and drop the substance.
    """
    text = "Short opener. " + ("word " * 60).strip() + "."
    out = _short(text, limit=200)
    assert len(out) > 100
    assert out.endswith("…")


def test_every_intro_yields_a_usable_description():
    """Measured 2026-07-21: clean 132, time_walk 120, position_jump 104,
    dropout 140, index lede 196 -- from raws of 234/300/242/265/250."""
    for scenario, intro in _INTROS.items():
        out = _short(intro)
        assert 60 < len(out) <= 200, f"{scenario}: {len(out)}"
        assert out.strip() == out
