"""The committed social card, and the generator that produces it."""

from __future__ import annotations

import struct

import pytest

from atri_sangam.dashboard.og_card import (
    CARD_ALT,
    CARD_H,
    CARD_NAME,
    CARD_PATH,
    CARD_W,
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _png_size(data: bytes) -> tuple[int, int]:
    """Width and height straight out of the IHDR chunk.

    Reading the header with struct keeps this check free of Pillow, so CI
    verifies the shipped asset without installing the [og] extra. A test that
    can only run where an optional dependency exists reports the same green
    when it silently skips.
    """
    assert data[:8] == _PNG_SIGNATURE, "not a PNG"
    assert data[12:16] == b"IHDR", "IHDR is not the first chunk"
    return struct.unpack(">II", data[16:24])


class TestCommittedAsset:
    """Runs everywhere, including CI without Pillow."""

    def test_the_card_is_committed(self):
        assert CARD_PATH.is_file(), f"{CARD_PATH} is missing"

    def test_the_card_is_a_png_of_the_right_size(self):
        assert _png_size(CARD_PATH.read_bytes()) == (CARD_W, CARD_H)

    def test_the_name_is_versioned(self):
        """Platforms cache by URL; an unversioned name can never be replaced."""
        assert CARD_NAME.startswith("og-card-v")
        assert CARD_NAME.endswith(".png")

    def test_the_alt_text_describes_the_image(self):
        assert len(CARD_ALT) > 40
        assert "ALARM" in CARD_ALT


class TestGeneration:
    """Needs the [og] extra."""

    def test_rendering_is_reproducible(self, tmp_path):
        pytest.importorskip("PIL", reason="needs the [og] extra")
        from atri_sangam.dashboard.og_card import write_card

        first = write_card(tmp_path / "a.png")
        second = write_card(tmp_path / "b.png")
        assert first.read_bytes() == second.read_bytes()

    def test_the_generated_card_matches_the_committed_one(self, tmp_path):
        pytest.importorskip("PIL", reason="needs the [og] extra")
        from atri_sangam.dashboard.og_card import write_card

        fresh = write_card(tmp_path / "fresh.png")
        assert fresh.read_bytes() == CARD_PATH.read_bytes(), (
            "the committed card is stale; regenerate with atri-sangam-og-card"
        )

    def test_the_size_is_what_the_meta_tags_promise(self, tmp_path):
        pytest.importorskip("PIL", reason="needs the [og] extra")
        from PIL import Image

        from atri_sangam.dashboard.og_card import write_card

        with Image.open(write_card(tmp_path / "c.png")) as img:
            assert img.size == (CARD_W, CARD_H)
