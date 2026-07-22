"""Open Graph metadata for the exported demo pages."""

from __future__ import annotations

import pytest

from atri_sangam.dashboard.export import _INTROS, _short

BASE = "https://mambakkam.net"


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


@pytest.fixture(scope="module")
def social_export(tmp_path_factory):
    pytest.importorskip("plotly", reason="needs the [dashboard] extra")
    from atri_sangam.dashboard.export import export_demo

    out = tmp_path_factory.mktemp("social")
    export_demo(out, base_url=BASE)
    return out


@pytest.fixture(scope="module")
def plain_export(tmp_path_factory):
    pytest.importorskip("plotly", reason="needs the [dashboard] extra")
    from atri_sangam.dashboard.export import export_demo

    out = tmp_path_factory.mktemp("plain")
    export_demo(out)
    return out


def test_every_page_carries_the_card(social_export):
    from atri_sangam.dashboard.og_card import CARD_NAME

    for name in ("index", "clean", "time-walk", "position-jump", "dropout"):
        page = (social_export / f"{name}.html").read_text(encoding="utf-8")
        assert 'property="og:image"' in page, name
        assert f"{BASE}/demos/atri-sangam/{CARD_NAME}" in page, name
        assert 'name="twitter:card" content="summary_large_image"' in page
        assert 'property="og:image:alt"' in page, name


def test_urls_are_absolute(social_export):
    page = (social_export / "time-walk.html").read_text(encoding="utf-8")
    assert (
        f'property="og:url" content="{BASE}/demos/atri-sangam/time-walk.html"'
    ) in page


def test_each_scenario_describes_itself(social_export):
    walk = (social_export / "time-walk.html").read_text(encoding="utf-8")
    drop = (social_export / "dropout.html").read_text(encoding="utf-8")
    assert _short(_INTROS["time_walk"])[:60] in walk
    assert _short(_INTROS["time_walk"])[:60] not in drop
    assert "Time Walk" in walk


def test_the_card_file_is_copied(social_export):
    from atri_sangam.dashboard.og_card import CARD_NAME

    assert (social_export / CARD_NAME).is_file()


def test_without_a_base_url_nothing_changes(plain_export):
    from atri_sangam.dashboard.og_card import CARD_NAME

    for page in plain_export.glob("*.html"):
        assert "og:" not in page.read_text(encoding="utf-8"), page.name
    assert not (plain_export / CARD_NAME).exists()


def test_a_missing_card_fails_loudly(tmp_path, monkeypatch):
    pytest.importorskip("plotly", reason="needs the [dashboard] extra")
    from atri_sangam.dashboard import export as export_mod
    from atri_sangam.exceptions import AtriSangamError

    monkeypatch.setattr(
        export_mod, "CARD_PATH", tmp_path / "absent.png", raising=True,
    )
    with pytest.raises(AtriSangamError, match="social card"):
        export_mod.export_demo(tmp_path / "out", base_url=BASE)


def test_the_index_carries_the_sloka_under_the_title(plain_export):
    # The verse the project is named for, on the demo's front page. Pinned
    # because it is the one piece of the page a reader meets before any
    # explanation, and it is easy to lose in a template edit.
    page = (plain_export / "index.html").read_text(encoding="utf-8")
    heading = page.index("<h1>")
    lede = page.index('<p class="lede">')
    sloka = page.index('class="sloka"')
    assert heading < sloka < lede, "the sloka must sit between the title and the lede"

    # Devanagari original, not a transliteration standing in for it.
    assert "अत्रयस्तमन्वविन्दन्नह्यन्ये अशक्नुवन्" in page
    # English rendering and attribution travel with it.
    assert "the Atris recovered; no others were able" in page
    assert "Rig Veda 5.40.9" in page
    # Tagged so a screen reader does not read Sanskrit as English.
    assert '<div class="sloka" lang="sa">' in page


def test_only_the_index_carries_the_sloka(plain_export):
    # Scenario pages are working replays, not the front door. Keeping the
    # verse to one page stops it becoming furniture.
    for name in ("clean", "time-walk", "position-jump", "dropout"):
        page = (plain_export / f"{name}.html").read_text(encoding="utf-8")
        assert 'class="sloka"' not in page, name
