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
from .docs_registry import TERMS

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



def _stylesheet(pal, branded: bool = False) -> str:
    """CSS shared by every demo page.

    Borrows the site's own measure and type scale from ``/mentible`` — a 64rem
    wrap, clamped headings — so the demo sits in the same visual family. The
    gradient accent is gated behind ``branded`` and used only on the index: the
    dashboard design rejects decoration that competes with the charts, and the
    scenario pages are where the charts live.

    Args:
        pal: A :class:`~atri_sangam.dashboard.palette.Palette`.
        branded: Include the front-door treatment.

    Returns:
        The contents of a ``<style>`` element.
    """
    base = f"""
 *,*::before,*::after{{box-sizing:border-box}}
 body{{background:{pal.page};color:{pal.ink};margin:0;
       font-family:system-ui,-apple-system,"Segoe UI",sans-serif;
       line-height:1.6;-webkit-font-smoothing:antialiased}}
 .wrap{{max-width:64rem;margin:0 auto;padding:0 1.25rem}}
 a{{color:{pal.series[0]};text-decoration:none}}
 a:hover{{text-decoration:underline}}
 h1{{font-size:clamp(2rem,5vw,3rem);line-height:1.1;letter-spacing:-0.02em;
     font-weight:700;margin:0 0 .3rem}}
 h2{{font-size:clamp(1.3rem,2.6vw,1.7rem);letter-spacing:-0.01em;
     font-weight:600;margin:2.5rem 0 .6rem}}
 h3{{font-size:1rem;font-weight:600;margin:1.8rem 0 .4rem}}
 p{{margin:.6rem 0}}
 .lede{{font-size:1.05rem;color:{pal.muted};max-width:46rem}}
 .banner{{background:{pal.surface};border-left:4px solid {pal.status['warning']};
          padding:.7rem 1rem;margin:0 0 1.5rem;color:{pal.muted};
          font-size:.92rem;border-radius:0 .4rem .4rem 0}}
 nav.scenarios{{display:flex;flex-wrap:wrap;gap:.5rem;margin:1rem 0 1.5rem}}
 nav.scenarios a{{background:{pal.surface};padding:.4rem .8rem;
                  border-radius:.4rem;font-size:.9rem}}
 nav.scenarios a.here{{background:{pal.series[0]};color:#fff}}
 .hero-status{{font-size:2.4rem;font-weight:700;line-height:1.1}}
 .sub{{color:{pal.muted}}}
 .pills{{display:flex;flex-wrap:wrap;gap:.4rem;margin:1rem 0}}
 .pill{{padding:.3rem .7rem;border-radius:.5rem;font-weight:600;
        font-size:.82rem;color:#0b0b0b}}
 .ok{{background:{pal.status['good']};color:#fff}}
 .alarm{{background:{pal.status['critical']};color:#fff}}
 .stale{{background:{pal.status['warning']}}}
 table{{border-collapse:collapse;width:100%;margin:1rem 0;font-size:.93rem}}
 th,td{{text-align:left;padding:.55rem .7rem;
        border-bottom:1px solid {pal.grid};vertical-align:top}}
 th{{color:{pal.muted};font-weight:600;font-size:.82rem;
     text-transform:uppercase;letter-spacing:.04em}}
 code,.mono{{font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:.88em}}
 .panel{{background:{pal.surface};border:1px solid {pal.grid};
         border-radius:.5rem;padding:.9rem 1.1rem;margin:.2rem 0 2rem}}
 .panel dl{{display:grid;grid-template-columns:7.5rem 1fr;gap:.45rem .9rem;
            margin:0}}
 .panel dt{{color:{pal.muted};font-size:.78rem;text-transform:uppercase;
            letter-spacing:.04em;font-weight:600;padding-top:.15rem}}
 .panel dd{{margin:0}}
 .panel .formula{{font-family:ui-monospace,"SF Mono",Menlo,monospace;
                  font-size:.85rem;color:{pal.series[2]};word-break:break-word}}
 footer{{margin:3rem 0 2rem;padding-top:1.2rem;
         border-top:1px solid {pal.grid};color:{pal.muted};font-size:.9rem}}
 @media (max-width:36rem){{.panel dl{{grid-template-columns:1fr;gap:.15rem}}
   .panel dt{{margin-top:.5rem}}}}
"""
    if not branded:
        return base
    return base + f"""
 .front{{padding:3.5rem 0 1rem}}
 .eyebrow{{text-transform:uppercase;letter-spacing:.14em;font-size:.78rem;
           color:{pal.muted};margin:0 0 .5rem}}
 .grad{{background:linear-gradient(100deg,{pal.series[0]},{pal.series[2]} 55%,
        {pal.status['warning']});-webkit-background-clip:text;
        background-clip:text;color:transparent}}
 .cards{{display:grid;gap:.9rem;grid-template-columns:repeat(auto-fit,
         minmax(15rem,1fr));margin:1.5rem 0}}
 .card{{background:{pal.surface};border:1px solid {pal.grid};
        border-radius:.6rem;padding:1.1rem;display:block}}
 .card:hover{{border-color:{pal.series[0]};text-decoration:none}}
 .card h3{{margin:0 0 .35rem;font-size:1.02rem;color:{pal.ink}}}
 .card p{{margin:0;color:{pal.muted};font-size:.9rem}}
"""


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

    terms_rows = "".join(
        f"<tr><td><strong>{term}</strong></td><td>{expansion}</td>"
        f"<td>{meaning}</td></tr>"
        for term, expansion, meaning in TERMS
    )
    cards = "".join(
        f'<a class="card" href="{slug}.html"><h3>{label}</h3>'
        f"<p>{_CAPTIONS[s]}</p></a>"
        for s, slug, label in _NAV
    )
    index = out / "index.html"
    index.write_text(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Atri Sangam — GPS/PNT integrity monitor — demo</title>
<style>{_stylesheet(pal, branded=True)}</style>
</head><body>
<div class="wrap front">
  <p class="banner">{_BANNER}</p>
  <p class="eyebrow">Fixed-site GNSS integrity monitoring</p>
  <h1>Atri Sangam — <span class="grad">the assembly that notices
      when the sky goes dark</span></h1>
  <p class="lede">A GPS receiver cannot audit itself. This monitor cross-checks
     it against references that do not come from the sky — network time,
     cryptographically signed time, radio time, the drift of the local clock —
     and watches for the moment they stop agreeing.</p>

  <h2>Four replays</h2>
  <p class="lede">A healthy site, and the three shapes an attack takes.</p>
  <div class="cards">{cards}</div>

  <h2>Terms used on these pages</h2>
  <table>
    <thead><tr><th>Term</th><th>Stands for</th><th>What it means here</th></tr>
    </thead>
    <tbody>{terms_rows}</tbody>
  </table>

  <footer>
    <a href="{_ABOUT}">About Atri Sangam</a> · source code is private
  </footer>
</div>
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
