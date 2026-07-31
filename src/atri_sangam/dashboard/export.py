"""Static export of the dashboard for the public demo.

Renders the same figure the live dashboard draws into standalone HTML, one page
per scenario, so the demo needs no server. Dash is a server; a finished replay
is not, and standing up a container for one would add a process and an attack
surface for no gain.

Spec: ``docs/superpowers/specs/2026-07-21-public-demo-export-design.md``.
"""

from __future__ import annotations

import html as _html
import random
from dataclasses import dataclass

from ..compare import _honest_ntp
from ..config import MonitorConfig
from ..demo import DEMO_SITE, run_scenario
from ..models import CH_GPS_TIME, CH_NTP_TIME, CH_ROUGHTIME_TIME, Sample
from ..runner.publisher import StatusPublisher
from .app import _STATUS_ROLE
from ..storage.store import SqliteStore
from .docs_registry import DETECTOR_DOCS, TERMS, doc_for
from .og_card import CARD_ALT, CARD_H, CARD_NAME, CARD_PATH, CARD_W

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

# Rig Veda 5.40.9 — the verse the project is named for, and the oldest
# surviving record of a solar eclipse. `atrayah` is PLURAL: not one sage but
# the clan, together. Kept in Devanagari with an English rendering beneath,
# never a transliteration standing in for the original.
_SLOKA = """  <div class="sloka" lang="sa">
    <p class="sloka__line">यं वै सूर्यं स्वर्भानुस्तमसाविध्यदासुरः ।</p>
    <p class="sloka__line">अत्रयस्तमन्वविन्दन्नह्यन्ये अशक्नुवन् ॥</p>
    <p class="sloka__gloss" lang="en">The sun, whom the Asura Svarbh&#257;nu had
       enveloped with darkness, the Atris recovered; no others were able.</p>
    <p class="sloka__cite" lang="en">Rig Veda 5.40.9</p>
  </div>"""

_LEDE = (
    "A GPS receiver cannot audit itself. This monitor cross-checks it against "
    "references that do not come from the sky — network time, "
    "cryptographically signed time, radio time, the drift of the local clock — "
    "and watches for the moment they stop agreeing."
)


def _short(text: str, limit: int = 200) -> str:
    """Trim ``text`` to ``limit`` characters, preferring a sentence boundary.

    The page intros run 300-400 characters and ``og:description`` truncates
    near 200 in most clients. Deriving the short form mechanically keeps one
    source of truth: a second, hand-written set of blurbs would drift from the
    visible prose, which is the failure ``docs_registry`` exists to prevent.

    Args:
        text: The full paragraph.
        limit: Maximum length of the result.

    Returns:
        Whole sentences while they fit and fill at least half the budget;
        otherwise a word-boundary cut ending in an ellipsis.
    """
    text = " ".join(text.split())
    if len(text) <= limit:
        return text

    kept = ""
    for piece in text.split(". "):
        candidate = piece if not kept else f"{kept} {piece}"
        if not candidate.endswith("."):
            candidate += "."
        if len(candidate) > limit:
            break
        kept = candidate

    # A short opener followed by a very long sentence would otherwise strand a
    # fraction of the budget. The index lede is exactly that shape: sentence
    # preference alone yields 35 of 200 characters, which reads as a headline
    # where a description belongs.
    if len(kept) >= limit // 2:
        return kept

    cut = text[: limit - 1].rsplit(" ", 1)[0]
    return f"{cut}…"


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
 /* Devanagari has no glyphs in the Latin stack and falls back to a system
    face that renders optically smaller at the same nominal size. Size it up
    so the verse reads as the inscription it is. */
 .sloka{{border-left:3px solid {pal.series[0]};padding:.2rem 0 .2rem 1.1rem;
         margin:1.4rem 0 1.8rem;max-width:46rem}}
 .sloka__line{{font-size:1.35rem;line-height:1.85;margin:0;
               color:{pal.ink};font-family:Georgia,serif}}
 .sloka__gloss{{margin:.7rem 0 0;color:{pal.muted};font-style:italic}}
 .sloka__cite{{margin:.35rem 0 0;color:{pal.muted};font-size:.85rem;
               letter-spacing:.04em}}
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


_INTROS = {
    "clean": "This is what a healthy fixed site looks like. Every reference "
             "agrees, so the consensus band stays a hairline and GPS sits "
             "inside it. Nothing here alarms — which is the point: a monitor "
             "that cries wolf on a good day is worse than none.",
    "time_walk": "A slow time spoof. GPS is dragged away a few milliseconds "
                 "per second — gently enough that no single reading looks "
                 "wrong. Watch the gap open between the GPS trace and the "
                 "consensus band, and note which detector catches it: the "
                 "step threshold never trips, but CUSUM accumulates the "
                 "drift until it does.",
    "position_jump": "A crude spoof. The reported position leaps away from "
                     "the surveyed antenna, which cannot physically move. The "
                     "step detector fires on the first bad fix, and the time "
                     "channels stay clean — telling you the attack is on "
                     "position, not on the clock.",
    "dropout": "An outage. The receiver goes silent, and silence is the one "
               "thing a line chart cannot show by drawing a line — so the gap "
               "is shaded instead. Jamming looks exactly like this, which is "
               "why absence is treated as an anomaly in its own right rather "
               "than as missing data.",
}


def _panel_html(channel: str) -> str:
    """The variable / source / description / formula block for one chart.

    Every field is HTML-escaped. The C/N0 entry's variable is literally
    ``<constellation>_cn0_spread``; unescaped, a browser parses that as an
    unknown element and silently drops it, leaving a panel that reads
    ``_cn0_spread`` with the placeholder gone.
    """
    doc = doc_for(channel)
    return (
        '<div class="panel"><dl>'
        f"<dt>Variable</dt><dd><code>{_html.escape(doc.variable)}</code></dd>"
        f"<dt>Source</dt><dd>{_html.escape(doc.source)}</dd>"
        f"<dt>Description</dt><dd>{_html.escape(doc.description)}</dd>"
        f'<dt>Formula</dt><dd class="formula">{_html.escape(doc.formula)}</dd>'
        "</dl></div>"
    )


def _detectors_html() -> str:
    """The three detector rules, stated once per page."""
    rows = "".join(
        f"<tr><td><strong>{name}</strong></td>"
        f'<td class="mono">{_html.escape(rule)}</td>'
        f'<td class="mono">{_html.escape(src)}</td></tr>'
        for name, rule, src in DETECTOR_DOCS
    )
    return (
        "<h2>How every channel is judged</h2>"
        '<p class="lede">The same three detectors run on every channel above. '
        "Thresholds are per channel and are the ones the daemon actually "
        "applied — the dotted bands on each chart are drawn from them.</p>"
        "<table><thead><tr><th>Detector</th><th>Rule</th><th>Source</th></tr>"
        f"</thead><tbody>{rows}</tbody></table>"
    )


def _page_html(scenario: str, view, meta: DemoMeta, pal, base_url=None) -> str:
    """One standalone page: banner, intro, hero, pills, figure, panels, nav."""
    from .figures import last_agreement, worst_status

    statuses = view.statuses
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
    nav = "".join(
        f'<a class="{"here" if name == scenario else ""}" href="{slug}.html">'
        f"{label}</a>"
        for name, slug, label in _NAV
    )
    ordered = [CH_GPS_TIME] + [
        s.channel for s in statuses if s.channel != CH_GPS_TIME
    ]
    panels = "".join(
        f"<h3><code>{channel}</code></h3>{_panel_html(channel)}"
        for channel in ordered
    )
    body = view.figure.to_html(
        include_plotlyjs="directory", full_html=False,
        config={"displaylogo": False}, div_id=f"chart-{scenario}",
    )
    title = scenario.replace("_", " ")
    og = _og_html(
        base_url, f"{scenario.replace('_', '-')}.html",
        f"Atri Sangam — {title.title()} — demo", _short(_INTROS[scenario]),
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Atri Sangam — {title} — demo</title>
{og}
<style>{_stylesheet(pal)}</style>
</head><body>
<div class="wrap">
  <p class="banner">{_BANNER}</p>
  <nav class="scenarios">{nav}<a href="index.html">Index</a></nav>
  <h1>{title}</h1>
  <p class="lede">{_INTROS[scenario]}</p>

  <div class="hero-status" style="color:{pal.status[_STATUS_ROLE[worst]]}">
    {worst.upper()}</div>
  <p class="sub">{agreement}</p>
  <div class="pills">{pills}</div>

  {body}

  <h2>What each chart shows</h2>
  <p class="lede">Every formula below is the one the code runs, with its
     source location. Thresholds are not repeated here — they come from the
     daemon's own published settings.</p>
  {panels}

  {_detectors_html()}

  <footer><a href="{_ABOUT}">About Atri Sangam</a> ·
    <a href="index.html">All four replays</a> · source code is private
  </footer>
</div>
</body></html>
"""


_SITE_NAME = "Mambakkam"
_DEMO_PATH = "/demos/atri-sangam"


def _og_html(base_url, page: str, title: str, description: str) -> str:
    """The Open Graph block for one page, or nothing without a base URL.

    ``og:image`` and ``og:url`` must be absolute, and this exporter otherwise
    emits only relative links — which is what keeps its output portable. The
    flag is the seam: given a host, the pages become site-specific on purpose;
    without one they stay host-neutral.

    Args:
        base_url: Site origin, e.g. ``https://mambakkam.net``. ``None`` returns
            an empty string.
        page: File name, e.g. ``time-walk.html``.
        title: Page title.
        description: Already shortened to fit ``og:description``.
    """
    if not base_url:
        return ""
    root = f"{base_url.rstrip('/')}{_DEMO_PATH}"
    tags = (
        ("og:type", "website"),
        ("og:site_name", _SITE_NAME),
        ("og:title", title),
        ("og:description", description),
        ("og:url", f"{root}/{page}"),
        ("og:image", f"{root}/{CARD_NAME}"),
        ("og:image:width", str(CARD_W)),
        ("og:image:height", str(CARD_H)),
        ("og:image:alt", CARD_ALT),
    )
    meta = "".join(
        f'<meta property="{prop}" content="{_html.escape(value)}">'
        for prop, value in tags
    )
    return (
        meta
        + '<meta name="twitter:card" content="summary_large_image">'
        + f'<meta name="description" content="{_html.escape(description)}">'
    )


def _copy_social_card(out) -> None:
    """Place the committed card beside the pages.

    Raises:
        AtriSangamError: The asset is missing. Writing pages that point at an
            image which is not there would look identical to a working export
            while producing bare links everywhere they are posted.
    """
    import shutil
    from pathlib import Path

    from ..exceptions import AtriSangamError

    if not CARD_PATH.is_file():
        raise AtriSangamError(
            f"social card not found at {CARD_PATH}; regenerate it with "
            "atri-sangam-og-card (needs the [og] extra)"
        )
    shutil.copyfile(CARD_PATH, Path(out) / CARD_NAME)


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


def _rel(now: float, timestamp: float) -> float:
    """Seconds before the replay's end, to millisecond precision.

    A finished replay has no meaningful absolute time, and relative time is what
    a reader is shown (``T−60s``). It also keeps re-exports byte-stable, so
    republishing a demo does not churn the diff with new epoch stamps.
    """
    return round(now - timestamp, 3)


def _num(value):
    """A measurement at the precision anything downstream can actually use.

    Full double repr costs about ten characters a sample — ``5.655473012931809``
    where a chart plots six pixels and a tooltip prints two decimals. Six
    decimal places is far past either, and past the simulator's own noise, while
    roughly halving the file.
    """
    return None if value is None else round(value, 6)


def demo_json(scenario: str) -> dict:
    """One scenario's replay as plain data.

    Everything a viewer needs to draw the replay and justify what it drew: the
    series, the thresholds the daemon actually applied, each channel's
    documentation, and the detector rules. A site rendering from this file
    states no number of its own.

    Imports nothing from Plotly. ``figures`` is deliberately free of it, so the
    data export works without the ``[dashboard]`` extra installed — only the
    HTML export needs a charting library.

    Args:
        scenario: One of :data:`SCENARIOS`.

    Returns:
        A JSON-serialisable dict. Sample times are seconds before the end, in
        chronological order, so ``t`` descends to zero.
    """
    from .app import INDEPENDENT_TIME_CHANNELS
    from .figures import consensus_envelope, last_agreement, worst_status

    store, meta = build_demo_store(scenario)
    try:
        statuses = store.channel_statuses()
        bands = {t.channel: t for t in store.channel_thresholds()}
        series = {s.channel: store.samples(s.channel) for s in statuses}

        envelope = consensus_envelope(
            {ch: series.get(ch, []) for ch in INDEPENDENT_TIME_CHANNELS}
        )
        gps = series.get(CH_GPS_TIME, [])
        gps_band = bands.get(CH_GPS_TIME)
        agreed_at = last_agreement(
            gps, envelope, gps_band.cusum_k if gps_band else 0.0
        )

        channels = []
        for status in statuses:
            band = bands.get(status.channel)
            doc = doc_for(status.channel)
            channels.append({
                "name": status.channel,
                "status": status.status.value,
                # The step rule is abs(value - target) > threshold, so the band
                # is the target plus and minus it. Carried rather than assumed
                # symmetric about zero: the target is not always zero.
                "target": _num(band.step_target) if band else None,
                "thresholds": None if band is None else {
                    "upper": _num(band.step_target + band.step_threshold),
                    "lower": _num(band.step_target - band.step_threshold),
                },
                "maxSampleAgeS": band.max_sample_age_s if band else None,
                "doc": {
                    "variable": doc.variable,
                    "source": doc.source,
                    "description": doc.description,
                    "formula": doc.formula,
                },
                "samples": [
                    [_rel(meta.now, s.timestamp), _num(s.value)]
                    for s in series.get(status.channel, [])
                ],
            })

        spans = [c["samples"][0][0] for c in channels if c["samples"]]
        return {
            "scenario": scenario,
            "caption": _CAPTIONS[scenario],
            "status": worst_status(statuses),
            # None when GPS never agreed with the assembly in this replay,
            # which is a real outcome and not a missing value.
            "lastAgreedS": (
                None if agreed_at is None else max(0.0, _rel(meta.now, agreed_at))
            ),
            "windowS": round(max(spans)) if spans else 0,
            "channels": channels,
            "consensus": {
                "band": [
                    [_rel(meta.now, t), _num(lo), _num(hi)]
                    for t, lo, hi in zip(
                        envelope.timestamps, envelope.low, envelope.high
                    )
                ],
                "median": [
                    [_rel(meta.now, t), _num(m)]
                    for t, m in zip(envelope.timestamps, envelope.median)
                ],
                "gps": [[_rel(meta.now, s.timestamp), _num(s.value)] for s in gps],
            },
            "detectors": [
                {"name": name, "rule": rule, "source": src}
                for name, rule, src in DETECTOR_DOCS
            ],
        }
    finally:
        store.close()


def export_demo_json(out_dir) -> list:
    """Write ``<scenario>.json`` for every scenario in ``out_dir``.

    The data half of the demo export, for a site that draws the replay itself.
    No ``plotly.min.js``, no social card and no landing page — a site taking
    this route renders all three from its own source.

    Args:
        out_dir: Destination directory, created if absent.

    Returns:
        The written paths.
    """
    import json
    from pathlib import Path

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    written = []
    for scenario in SCENARIOS:
        path = out / f"{scenario.replace('_', '-')}.json"
        path.write_text(
            json.dumps(
                demo_json(scenario),
                separators=(",", ":"),
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        written.append(path)
    return written


def export_demo(out_dir, base_url=None, index=True) -> list:
    """Render every scenario to standalone HTML in ``out_dir``.

    Args:
        out_dir: Destination directory, created if absent.
        base_url: Site origin. Given, the pages carry Open Graph metadata and
            the social card is copied beside them; omitted, the output is
            host-neutral and identical to what it was before.
        index: Write the landing page listing the four replays. Pass ``False``
            when the destination site owns that page itself — mambakkam.net
            renders it from its own source, and an exported ``index.html``
            lands on the same path and silently replaces it.

    Returns:
        The written page paths. ``plotly.min.js`` is written beside them once,
        shared by all pages. ``index.html`` is last, and absent when
        ``index`` is false.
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
    if base_url:
        _copy_social_card(out)

    written = []
    for scenario in SCENARIOS:
        store, meta = build_demo_store(scenario)
        try:
            view = build_view(store, window_s=float("inf"), now=meta.now)
            page = out / f"{scenario.replace('_', '-')}.html"
            page.write_text(_page_html(scenario, view, meta, pal, base_url),
                            encoding="utf-8")
            written.append(page)
        finally:
            store.close()

    if not index:
        return written

    terms_rows = "".join(
        f"<tr><td><strong>{_html.escape(term)}</strong></td>"
        f"<td>{_html.escape(expansion)}</td>"
        f"<td>{_html.escape(meaning)}</td></tr>"
        for term, expansion, meaning in TERMS
    )
    cards = "".join(
        f'<a class="card" href="{slug}.html"><h3>{label}</h3>'
        f"<p>{_CAPTIONS[s]}</p></a>"
        for s, slug, label in _NAV
    )
    index_og = _og_html(
        base_url, "index.html",
        "Atri Sangam — GPS/PNT integrity monitor — demo", _short(_LEDE),
    )
    index = out / "index.html"
    index.write_text(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Atri Sangam — GPS/PNT integrity monitor — demo</title>
{index_og}
<style>{_stylesheet(pal, branded=True)}</style>
</head><body>
<div class="wrap front">
  <p class="banner">{_BANNER}</p>
  <p class="eyebrow">Fixed-site GNSS integrity monitoring</p>
  <h1>Atri Sangam — <span class="grad">the assembly that notices
      when the sky goes dark</span></h1>
{_SLOKA}
  <p class="lede">{_LEDE}</p>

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
    parser.add_argument(
        "--base-url", default=None,
        help="site origin (e.g. https://mambakkam.net); enables Open Graph tags",
    )
    parser.add_argument(
        "--no-index", action="store_true",
        help="skip index.html, for sites that render their own landing page",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="write <scenario>.json instead of HTML, for a site that draws the "
             "replay itself",
    )
    args = parser.parse_args(argv)
    if args.json:
        paths = export_demo_json(args.out)
    else:
        paths = export_demo(args.out, args.base_url, index=not args.no_index)
    for path in paths:
        print(path)
    return 0
