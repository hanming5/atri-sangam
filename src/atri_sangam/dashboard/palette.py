"""Validated colour values for the dashboard.

Every value here was produced by running the data-viz validator, not chosen by
eye. The series slots are capped at three because five overlaid time references
hard-fail the all-pairs normal-vision floor (ΔE 12.9, below the 15 minimum) —
indistinguishable even with full colour vision, which secondary encoding does
not excuse. That cap is why individual references get their own strips.

Deliberately free of Plotly imports so it is testable without the
``[dashboard]`` extra.

Spec: ``docs/superpowers/specs/2026-07-21-dashboard-visual-design.md`` §4.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True, slots=True)
class Palette:
    """One mode's resolved colours.

    Attributes:
        surface: Chart surface.
        page: Page plane behind the chart.
        ink: Primary text.
        muted: Axis labels and secondary text.
        grid: Hairline gridlines.
        series: Exactly three categorical slots — GPS, consensus median, and
            one spare. Validated all-pairs in both modes.
        band_fill: Translucent fill for the consensus envelope.
        stale_fill: Translucent fill for a staleness gap.
        status: good / warning / serious / critical. Mode-invariant and
            reserved: never reused as a series hue.
    """

    surface: str
    page: str
    ink: str
    muted: str
    grid: str
    series: tuple[str, str, str]
    band_fill: str
    stale_fill: str
    status: Mapping[str, str]


_STATUS = {
    "good": "#0ca30c",
    "warning": "#fab219",
    "serious": "#ec835a",
    "critical": "#d03b3b",
}

# Slots 1-3 of the reference categorical theme. Validated 2026-07-21:
# dark  --pairs all: CVD ΔE 9.4, normal-vision 20.9, all ≥3:1 on #1a1a19
# light --pairs all: CVD ΔE 9.2, normal-vision 24.0 (aqua 2.74:1 → relief rule)
_DARK = Palette(
    surface="#1a1a19",
    page="#0d0d0d",
    ink="#ffffff",
    muted="#898781",
    grid="#2c2c2a",
    series=("#3987e5", "#d95926", "#199e70"),
    band_fill="rgba(57,135,229,0.18)",
    stale_fill="rgba(250,178,25,0.14)",
    status=_STATUS,
)

_LIGHT = Palette(
    surface="#fcfcfb",
    page="#f9f9f7",
    ink="#0b0b0b",
    muted="#898781",
    grid="#e1e0d9",
    series=("#2a78d6", "#eb6834", "#1baf7a"),
    band_fill="rgba(42,120,214,0.16)",
    stale_fill="rgba(250,178,25,0.18)",
    status=_STATUS,
)

_MODES = {"dark": _DARK, "light": _LIGHT}


def palette_for(mode: str) -> Palette:
    """Resolve a mode name to its validated palette.

    Raises:
        ValueError: If ``mode`` is neither ``"dark"`` nor ``"light"``.
    """
    try:
        return _MODES[mode]
    except KeyError:
        raise ValueError(
            f"unknown palette mode {mode!r}; choose 'dark' or 'light'"
        ) from None
