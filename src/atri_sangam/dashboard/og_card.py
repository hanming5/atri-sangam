"""The Open Graph card shown when a demo link is posted to a social platform.

The card is generated here and **committed** as an asset;
:mod:`~atri_sangam.dashboard.export` only copies it, exactly as it copies
``plotly.min.js``. That keeps Pillow off the export path, so exporting the demo
and every test that exercises it needs nothing new.

The trace is real: ``time_walk`` is seeded, so the same GPS drift the demo page
draws is what appears on the card. It is not an illustration of the product's
output, it is the output.

Spec: ``docs/superpowers/specs/2026-07-21-social-card-design.md``.
"""

from __future__ import annotations

from pathlib import Path

from ..models import CH_GPS_TIME, CH_NTP_TIME, CH_ROUGHTIME_TIME

CARD_VERSION = "v1"
CARD_NAME = f"og-card-{CARD_VERSION}.png"
CARD_PATH = Path(__file__).parent / "assets" / CARD_NAME
CARD_W = 1200
CARD_H = 630

CARD_ALT = (
    "A dark instrument panel: the Atri Sangam wordmark above a chart in which "
    "the GPS time trace walks away from flat network-time and Roughtime "
    "references, with a red ALARM indicator."
)

# The scenario whose shape makes the point. Measured on the real stores:
# position_jump leaves gps_time_offset flat at 0.0000 for all 180 samples --
# that attack is on position, and the time channels stay clean by design. Under
# time_walk, GPS climbs 0 -> +0.33s while the two references stay inside
# +/-0.0027s, so they read as flat while GPS departs.
_SCENARIO = "time_walk"

_TRACES = (
    (CH_GPS_TIME, "GPS", 0),
    (CH_NTP_TIME, "NTP", 1),
    (CH_ROUGHTIME_TIME, "Roughtime", 2),
)

_SCALE = 2  # Draw at 2x and downsample: Pillow's primitives do not antialias.

_FONT_DIRS = (
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/truetype/liberation",
    "/usr/share/fonts",
)
_FONT_FILES = {
    "bold": ("DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"),
    "regular": ("DejaVuSans.ttf", "LiberationSans-Regular.ttf"),
    "mono": ("DejaVuSansMono.ttf", "LiberationMono-Regular.ttf"),
}


def _font(kind: str, size: int):
    """Load a face by role, raising rather than falling back to a bitmap font.

    Pillow ships no fonts and its ``load_default()`` is a small bitmap face.
    Silently using it would produce a card that renders but is unusable at the
    size a feed displays, which is worse than a clear failure.

    Args:
        kind: One of ``bold``, ``regular``, ``mono``.
        size: Point size, already multiplied by the draw scale.

    Raises:
        AtriSangamError: No candidate font file was found on this system.
    """
    from PIL import ImageFont

    from ..exceptions import AtriSangamError

    for name in _FONT_FILES[kind]:
        for root in _FONT_DIRS:
            base = Path(root)
            if not base.is_dir():
                continue
            for path in sorted(base.rglob(name)):
                return ImageFont.truetype(str(path), size)
    raise AtriSangamError(
        f"no {kind} font found; looked for {_FONT_FILES[kind]} under "
        f"{_FONT_DIRS}. Install fonts-dejavu-core to generate the card."
    )


def _series() -> dict[str, list[tuple[float, float]]]:
    """The three time channels of the seeded ``time_walk`` replay."""
    from .export import build_demo_store

    store, _meta = build_demo_store(_SCENARIO)
    try:
        return {
            channel: [(s.timestamp, s.value) for s in store.samples(channel)]
            for channel, _label, _slot in _TRACES
        }
    finally:
        store.close()


def _plot(draw, series, pal, box) -> None:
    """Draw the three traces into ``box`` on a shared axis.

    One axis for all three deliberately: two scales would make the references
    look as lively as the drift, which is the opposite of the point.

    Args:
        draw: An ``ImageDraw`` bound to the 2x canvas.
        series: Channel name to ``(timestamp, value)`` pairs.
        pal: The dark :class:`~atri_sangam.dashboard.palette.Palette`.
        box: ``(x0, y0, x1, y1)`` in 2x device pixels.
    """
    x0, y0, x1, y1 = box
    points = [p for pairs in series.values() for p in pairs]
    t_lo = min(t for t, _v in points)
    t_hi = max(t for t, _v in points)
    v_lo = min(v for _t, v in points)
    v_hi = max(v for _t, v in points)
    t_span = (t_hi - t_lo) or 1.0
    pad = ((v_hi - v_lo) or 1.0) * 0.12
    v_lo, v_hi = v_lo - pad, v_hi + pad
    v_span = v_hi - v_lo

    for step in range(1, 4):
        y = y0 + (y1 - y0) * step / 4
        draw.line([(x0, y), (x1, y)], fill=pal.grid, width=_SCALE)

    for channel, _label, slot in _TRACES:
        pixels = [
            (
                x0 + (x1 - x0) * (t - t_lo) / t_span,
                y1 - (y1 - y0) * (v - v_lo) / v_span,
            )
            for t, v in series[channel]
        ]
        # NTP and Roughtime genuinely coincide at this scale -- that agreement
        # is the point -- so the one drawn last would hide the other entirely
        # and the legend would promise a trace nobody can see. Widening the
        # under-trace lets it show as a halo without moving a single value.
        width = (5 if slot < 2 else 3) * _SCALE
        draw.line(pixels, fill=pal.series[slot], width=width, joint="curve")


def render_card():
    """Compose the card and return it at its final size.

    Returns:
        A ``PIL.Image.Image`` of exactly ``CARD_W`` x ``CARD_H``.
    """
    from PIL import Image, ImageDraw

    from .palette import palette_for

    pal = palette_for("dark")
    s = _SCALE
    img = Image.new("RGB", (CARD_W * s, CARD_H * s), pal.page)
    draw = ImageDraw.Draw(img)

    draw.text((60 * s, 48 * s), "ATRI SANGAM",
              font=_font("bold", 54 * s), fill=pal.ink, anchor="la")
    draw.text((1140 * s, 62 * s), "GPS/PNT integrity monitor",
              font=_font("regular", 26 * s), fill=pal.muted, anchor="ra")

    draw.rounded_rectangle(
        [60 * s, 140 * s, 1140 * s, 452 * s], radius=10 * s, fill=pal.surface,
    )
    _plot(draw, _series(), pal, (100 * s, 176 * s, 880 * s, 416 * s))

    legend_font = _font("regular", 24 * s)
    for row, (_channel, label, slot) in enumerate(_TRACES):
        y = (208 + row * 46) * s
        draw.rounded_rectangle(
            [920 * s, y, 964 * s, y + 8 * s], radius=4 * s,
            fill=pal.series[slot],
        )
        draw.text((980 * s, y + 4 * s), label,
                  font=legend_font, fill=pal.ink, anchor="lm")

    draw.text((60 * s, 492 * s),
              "When the sky disagrees with everything else",
              font=_font("regular", 34 * s), fill=pal.ink, anchor="la")
    draw.text((60 * s, 548 * s), "mambakkam.net/demos/atri-sangam",
              font=_font("mono", 24 * s), fill=pal.muted, anchor="la")

    dot = 9 * s
    cy = 560 * s
    draw.ellipse([1000 * s - dot, cy - dot, 1000 * s + dot, cy + dot],
                 fill=pal.status["critical"])
    draw.text((1028 * s, cy), "ALARM",
              font=_font("bold", 26 * s), fill=pal.ink, anchor="lm")

    return img.resize((CARD_W, CARD_H), Image.LANCZOS)


def write_card(path=None) -> Path:
    """Render the card and write it as a PNG.

    Args:
        path: Destination. Defaults to the committed asset path.

    Returns:
        The path written.
    """
    target = Path(path) if path is not None else CARD_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    image = render_card()
    try:
        image.save(target, format="PNG", optimize=True)
    finally:
        image.close()
    return target


def main(argv=None) -> int:
    """Entry point for ``atri-sangam-og-card``."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="atri-sangam-og-card",
        description="Regenerate the demo's Open Graph card.",
    )
    parser.add_argument(
        "--out", default=None,
        help=f"output path (default: the committed {CARD_NAME})",
    )
    args = parser.parse_args(argv)
    print(write_card(args.out))
    return 0
