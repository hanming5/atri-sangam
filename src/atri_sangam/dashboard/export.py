"""Static export of the dashboard for the public demo.

Renders the same figure the live dashboard draws into standalone HTML, one page
per scenario, so the demo needs no server. Dash is a server; a finished replay
is not, and standing up a container for one would add a process and an attack
surface for no gain.

Spec: ``docs/superpowers/specs/2026-07-21-public-demo-export-design.md``.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from ..compare import _honest_ntp
from ..config import MonitorConfig
from ..demo import DEMO_SITE, run_scenario
from ..models import CH_NTP_TIME, CH_ROUGHTIME_TIME, Sample
from ..runner.publisher import StatusPublisher
from ..storage.store import SqliteStore

SCENARIOS = ("clean", "time_walk", "position_jump", "dropout")


@dataclass(frozen=True, slots=True)
class DemoMeta:
    """What a rendered page needs to know about its replay.

    Attributes:
        scenario: Scenario key.
        now: The replay's last instant — the window's right-hand edge. Using
            wall-clock time instead would draw a staleness gap stretching from
            the replay to today.
    """

    scenario: str
    now: float


def build_demo_store(scenario: str, seed: int = 7) -> tuple[SqliteStore, DemoMeta]:
    """Replay a scenario with independent time references, ready to render.

    The plain demo produces GPS and C/N0 channels only, so the consensus band
    has nothing to bound. This adds honest NTP and Roughtime references the way
    ``atri-sangam-compare`` does — seeded and offline, never a real server — so
    the band is a hairline on a clean run and fans open under a spoof.

    Args:
        scenario: One of :data:`SCENARIOS`.
        seed: Reference-noise seed; fixed so exports are byte-stable.

    Returns:
        ``(store, meta)``. The caller closes the store.

    Raises:
        AtriSangamError: Unknown scenario name.
    """
    store = SqliteStore(":memory:")
    config = MonitorConfig(site=DEMO_SITE)
    engine = run_scenario(scenario, store=store)

    rng = random.Random(seed)
    honest = _honest_ntp(rng)
    gps = store.samples("gps_time_offset")
    for sample in gps:
        t = sample.timestamp
        engine.ingest(Sample(CH_NTP_TIME, t, honest(t)))
        engine.ingest(Sample(CH_ROUGHTIME_TIME, t, honest(t)))

    publisher = StatusPublisher(store, config)
    publisher.publish_thresholds(config.detectors.keys())
    publisher.publish(engine.status())

    now = gps[-1].timestamp if gps else 0.0
    return store, DemoMeta(scenario=scenario, now=now)


_CAPTIONS = {
    "clean": "A healthy site. The consensus band is a hairline and GPS sits "
             "inside it — every reference telling the same story.",
    "time_walk": "A slow spoof. GPS drifts away from the band while the "
                 "independent references hold flat. Too gradual for a "
                 "threshold alone; CUSUM catches the accumulation.",
    "position_jump": "A crude spoof. The reported position jumps away from the "
                     "surveyed antenna, and the step detector fires at once.",
    "dropout": "An outage. The channels go silent, and the shaded gaps are the "
               "absence itself — jamming looks exactly like this.",
}

_NAV = [(s, s.replace("_", "-"), s.replace("_", " ").title()) for s in SCENARIOS]

_BANNER = (
    "This is a recorded replay of simulated data, not a live installation. "
    "Every value here comes from the red-team simulator."
)

_ABOUT = "https://mambakkam.net/work/atri-sangam"


def _page_html(scenario: str, view, store: SqliteStore, meta: DemoMeta, pal) -> str:
    """One standalone page: banner, hero, pills, figure, caption, nav."""
    from .figures import worst_status

    statuses = view.statuses
    agreed_at = None
    from .figures import last_agreement

    agreed_at = last_agreement(view.gps, view.envelope, view.tolerance)
    worst = worst_status(statuses)
    agreement = (
        "no agreement in this replay" if agreed_at is None
        else f"last agreed {max(0.0, meta.now - agreed_at):,.0f}s before the end"
    )
    pills = "".join(
        f'<span class="pill {s.status.value}">{s.channel}: '
        f"{s.status.value.upper()}</span>"
        for s in statuses
    )
    nav = " · ".join(f'<a href="{slug}.html">{label}</a>' for _s, slug, label in _NAV)
    body = view.figure.to_html(
        include_plotlyjs="directory", full_html=False,
        config={"displaylogo": False}, div_id=f"chart-{scenario}",
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Atri Sangam — {scenario.replace('_', ' ')} — demo</title>
<style>
 body{{background:{pal.page};color:{pal.ink};font-family:system-ui,sans-serif;
       margin:0;padding:1.5rem;max-width:1200px}}
 a{{color:{pal.series[0]}}}
 .banner{{background:{pal.surface};border-left:4px solid {pal.status['warning']};
          padding:.6rem .9rem;margin-bottom:1rem;color:{pal.muted}}}
 .hero{{font-size:2.2rem;font-weight:700;margin:.4rem 0}}
 .sub{{color:{pal.muted}}}
 .pill{{display:inline-block;padding:.3rem .7rem;border-radius:.5rem;
        margin:.2rem .3rem .2rem 0;font-weight:600;font-size:.85rem;color:#0b0b0b}}
 .ok{{background:{pal.status['good']};color:#fff}}
 .alarm{{background:{pal.status['critical']};color:#fff}}
 .stale{{background:{pal.status['warning']}}}
 nav{{margin:1rem 0}}
</style></head><body>
<p class="banner">{_BANNER}</p>
<h1>Atri Sangam — {scenario.replace('_', ' ')}</h1>
<nav>{nav} · <a href="{_ABOUT}">About Atri Sangam</a></nav>
<div class="hero">{worst.upper()}</div>
<p class="sub">{agreement}</p>
<div>{pills}</div>
<p class="sub">{_CAPTIONS[scenario]}</p>
{body}
</body></html>
"""



def _copy_plotly_runtime(out) -> None:
    """Place one shared ``plotly.min.js`` beside the pages.

    Self-hosted deliberately: a CDN would make every visitor request a third
    party to view a product page, and would break the demo if it went down.

    Raises:
        AtriSangamError: If the packaged runtime cannot be found.
    """
    import shutil
    from pathlib import Path

    import plotly

    from ..exceptions import AtriSangamError

    source = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"
    if not source.is_file():
        raise AtriSangamError(
            f"plotly runtime not found at {source}; cannot build a self-hosted "
            "demo without it"
        )
    shutil.copyfile(source, Path(out) / "plotly.min.js")


def export_demo(out_dir) -> list:
    """Render every scenario to standalone HTML in ``out_dir``.

    Returns:
        The written page paths. ``plotly.min.js`` is written beside them once,
        shared by all pages.
    """
    from pathlib import Path

    from .app import build_view
    from .palette import palette_for

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pal = palette_for("dark")

    # to_html(include_plotlyjs="directory") emits the <script src="plotly.min.js">
    # reference but cannot write the file — it returns a string and has no output
    # path. Only write_html materialises it, and this uses its own page template,
    # so copy the runtime from the installed package once for all pages.
    _copy_plotly_runtime(out)

    written = []
    for scenario in SCENARIOS:
        store, meta = build_demo_store(scenario)
        try:
            view = build_view(store, window_s=float("inf"), now=meta.now)
            page = out / f"{scenario.replace('_', '-')}.html"
            page.write_text(_page_html(scenario, view, store, meta, pal),
                            encoding="utf-8")
            written.append(page)
        finally:
            store.close()

    links = "".join(
        f'<li><a href="{slug}.html">{label}</a> — {_CAPTIONS[s]}</li>'
        for s, slug, label in _NAV
    )
    index = out / "index.html"
    index.write_text(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Atri Sangam — demo</title>
<style>body{{background:{pal.page};color:{pal.ink};
 font-family:system-ui,sans-serif;margin:0;padding:1.5rem;max-width:900px}}
 a{{color:{pal.series[0]}}} li{{margin:.6rem 0}}
 .banner{{background:{pal.surface};border-left:4px solid {pal.status['warning']};
  padding:.6rem .9rem;margin-bottom:1rem;color:{pal.muted}}}</style>
</head><body>
<p class="banner">{_BANNER}</p>
<h1>Atri Sangam — GPS/PNT integrity monitor</h1>
<p>Four replays: a healthy site, and the three shapes an attack takes.</p>
<ul>{links}</ul>
<p><a href="{_ABOUT}">About Atri Sangam</a></p>
</body></html>
""", encoding="utf-8")
    written.append(index)
    return written


def main(argv=None) -> int:
    """Entry point for ``atri-sangam-export-demo``."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="atri-sangam-export-demo",
        description="Render the dashboard demo to standalone HTML.",
    )
    parser.add_argument("--out", required=True, help="output directory")
    args = parser.parse_args(argv)
    for path in export_demo(args.out):
        print(path)
    return 0
