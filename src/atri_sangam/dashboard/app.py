"""Live discrepancy dashboard (Plotly Dash).

Panels:
  * health matrix — one status pill per channel (OK / ALARM / STALE),
  * residual strips — per-channel time series with threshold bands,
  * event log — most recent alarms with full provenance.

Dash and Plotly are *optional* dependencies (``pip install atri-sangam[dashboard]``)
so the core monitor stays standard-library only; imports happen inside
:func:`create_app` and failures raise a clear, actionable error.

Run a self-contained demo with::

    python -m atri_sangam.dashboard.app --scenario time_walk

Spec: ``openspec/specs/anomaly-detection/spec.md`` (dashboard requirements
are folded into the alarm-provenance requirement).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from ..exceptions import AtriSangamError
from ..models import CH_GPS_TIME
from ..storage.base import Store
from .figures import (
    alarm_marks,
    consensus_envelope,
    last_agreement,
    staleness_gap,
    worst_status,
)
from .palette import palette_for




# Seconds-unit references independent of the satellite constellation. These
# form the consensus band; GPS is drawn against it, never inside it.
INDEPENDENT_TIME_CHANNELS = (
    "ntp_time_offset",
    "roughtime_time_offset",
    "wwvb_time_offset",
    "holdover_residual",
)

# Shape, not colour, distinguishes the three detector layers.
_MARKER_BY_DETECTOR = {"step": "x", "cusum": "triangle-up", "staleness": "square"}

_STATUS_GLYPH = {"ok": "\u25cf", "alarm": "\u25b2", "stale": "\u25fc", "unknown": "\u2014"}
_STATUS_ROLE = {"ok": "good", "alarm": "critical", "stale": "warning",
                "unknown": "serious"}


def _status_pills(statuses, pal, html):
    """One pill per channel: glyph + label + colour, never colour alone."""
    pills = []
    for record in statuses:
        value = record.status.value
        pills.append(
            html.Div(
                f"{_STATUS_GLYPH[value]}  {record.channel}: {value.upper()}",
                style={
                    "background": pal.status[_STATUS_ROLE[value]],
                    "color": "#0b0b0b" if value in ("alarm", "stale") else "#ffffff",
                    "padding": "0.4rem 0.8rem",
                    "borderRadius": "0.5rem",
                    "fontWeight": "600",
                },
            )
        )
    return pills


def _hero(statuses, gps, envelope, now, pal, html, tolerance=0.0):
    """The headline: worst status, and how long since GPS agreed with the assembly."""
    worst = worst_status(statuses)
    agreed_at = last_agreement(gps, envelope, tolerance)
    if agreed_at is None:
        agreement = "no agreement in this window"
    else:
        elapsed = max(0.0, now - agreed_at)
        agreement = (
            "agreeing now" if elapsed < 1.0
            else f"last agreed {elapsed:,.0f}s ago"
        )
    return html.Div(
        style={"display": "flex", "alignItems": "baseline", "gap": "1.5rem",
               "margin": "0.5rem 0 1rem"},
        children=[
            html.Span(
                f"{_STATUS_GLYPH[worst]} {worst.upper()}",
                style={"fontSize": "2.5rem", "fontWeight": "700",
                       "color": pal.status[_STATUS_ROLE[worst]]},
            ),
            html.Span(agreement, style={"fontSize": "1.1rem", "color": pal.muted}),
        ],
    )


@dataclass(frozen=True, slots=True)
class ViewData:
    """Everything one render of the dashboard needs, computed once."""

    figure: object          # plotly.graph_objects.Figure
    statuses: list
    gps: list
    envelope: object        # figures.EnvelopeSeries
    tolerance: float
    alarms: list
    now: float


def build_view(store: Store, window_s: float = 900.0, mode: str = "dark",
               now: float | None = None) -> ViewData:
    """Build everything one render needs, from a single pass over the store.

    Shared by the live callback and the static exporter, so there is exactly one
    implementation of the view — the same reason channel status is published
    rather than re-derived.

    Args:
        store: Store to read.
        window_s: Seconds of history to plot.
        mode: Palette mode, ``"dark"`` or ``"light"``.
        now: Right-hand edge of the window. Defaults to wall-clock time; the
            exporter passes the replay's own end instant, because a finished
            replay stamped in simulated time would otherwise show a staleness
            gap stretching to today.

    Returns:
        A :class:`ViewData`.

    Raises:
        AtriSangamError: If the dashboard extra is not installed.
    """
    try:
        import plotly.graph_objects as go  # noqa: F401 - used by the block below
        from plotly.subplots import make_subplots
    except ImportError as exc:
        raise AtriSangamError(
            "dashboard dependencies missing — install with"
            " `pip install atri-sangam[dashboard]`"
        ) from exc

    pal = palette_for(mode)
    if now is None:
        now = time.time()
    since = now - window_s
    statuses = store.channel_statuses()
    bands = {t.channel: t for t in store.channel_thresholds()}
    alarms = store.alarms(since=since)
    series = {s.channel: store.samples(s.channel, since=since) for s in statuses}

    envelope = consensus_envelope(
        {ch: series.get(ch, []) for ch in INDEPENDENT_TIME_CHANNELS}
    )
    gps = series.get(CH_GPS_TIME, [])
    gps_band = bands.get(CH_GPS_TIME)
    strip_channels = [s.channel for s in statuses if s.channel != CH_GPS_TIME]
    status_by_channel = {s.channel: s for s in statuses}

    fig = make_subplots(
        rows=1 + len(strip_channels), cols=1, shared_xaxes=True,
        vertical_spacing=0.03,
        subplot_titles=["GPS vs the assembly", *strip_channels],
    )

    # Row 1 — the sangam plot: exactly three marks.
    if envelope.timestamps:
        fig.add_scatter(
            x=envelope.timestamps, y=envelope.high, mode="lines",
            line={"width": 0}, hoverinfo="skip", showlegend=False,
            row=1, col=1,
        )
        fig.add_scatter(
            x=envelope.timestamps, y=envelope.low, mode="lines",
            line={"width": 0}, fill="tonexty", fillcolor=pal.band_fill,
            name="consensus range", row=1, col=1,
        )
        fig.add_scatter(
            x=envelope.timestamps, y=envelope.median, mode="lines",
            line={"color": pal.series[2], "width": 2},
            name="consensus median", row=1, col=1,
        )
    else:
        # Say so rather than drawing a lone GPS line that looks like a
        # verdict. With no independent reference there is nothing to
        # disagree with, and a bare trace would imply otherwise.
        fig.add_annotation(
            text=(
                "no independent reference in this window — "
                "configure NTP, Roughtime or WWVB for a consensus band"
            ),
            xref="x domain", yref="y domain", x=0.5, y=0.5,
            showarrow=False, font={"color": pal.muted, "size": 13},
            row=1, col=1,
        )
    fig.add_scatter(
        x=[s.timestamp for s in gps], y=[s.value for s in gps], mode="lines",
        line={"color": pal.series[0], "width": 2}, name="GPS", row=1, col=1,
    )

    # Rows 2+ — one channel per strip, one unit per strip.
    status_by_channel = {s.channel: s for s in statuses}
    for offset, channel in enumerate(strip_channels):
        row = 2 + offset
        samples = series.get(channel, [])
        fig.add_scatter(
            x=[s.timestamp for s in samples], y=[s.value for s in samples],
            mode="lines", line={"color": pal.series[0], "width": 2},
            name=channel, showlegend=False, row=row, col=1,
        )
        band = bands.get(channel)
        if band is not None:
            # Centred on the target, which is not always zero.
            for bound in (band.step_target + band.step_threshold,
                          band.step_target - band.step_threshold):
                fig.add_hline(
                    y=bound, line_dash="dot", line_width=1,
                    line_color=pal.status["critical"], row=row, col=1,
                )
        gap = staleness_gap(status_by_channel[channel], now)
        if gap is not None:
            fig.add_vrect(
                x0=gap.start, x1=gap.end, fillcolor=pal.stale_fill,
                line_width=0, row=row, col=1,
            )
        for detector, points in alarm_marks(
            [a for a in alarms if a.channel == channel]
        ).items():
            fig.add_scatter(
                x=[pt[0] for pt in points], y=[pt[1] for pt in points],
                mode="markers",
                marker={"color": pal.status["critical"], "size": 9,
                        "symbol": _MARKER_BY_DETECTOR.get(detector, "circle")},
                name=detector, showlegend=False, row=row, col=1,
            )

    fig.update_layout(
        template="plotly_dark" if mode == "dark" else "plotly_white",
        paper_bgcolor=pal.page, plot_bgcolor=pal.surface,
        font={"color": pal.ink, "family": "system-ui, sans-serif"},
        hovermode="x unified",
        height=220 * (1 + len(strip_channels)),
        margin={"l": 60, "r": 20, "t": 50, "b": 70},
        # Below the plots: a top legend collides with row 1's subplot title.
        legend={"orientation": "h", "yanchor": "top", "y": -0.04,
                "xanchor": "left", "x": 0},
    )
    fig.update_xaxes(gridcolor=pal.grid, zeroline=False)
    fig.update_yaxes(gridcolor=pal.grid, zeroline=False)

    return ViewData(
        figure=fig, statuses=statuses, gps=gps, envelope=envelope,
        # CUSUM's slack k, not the step threshold: k is the daemon's own
        # definition of "drift smaller than this is noise", while the step
        # threshold is an alarm level. A slow spoof stays under the step
        # threshold by design — that is what CUSUM exists to catch — so using
        # it here would report agreement throughout the very attack the page
        # is illustrating.
        tolerance=gps_band.cusum_k if gps_band else 0.0,
        alarms=alarms, now=now,
    )


def create_app(store: Store, title: str, refresh_ms: int = 2000,
               window_s: float = 900.0, mode: str = "dark"):
    """Build the Dash application bound to a store.

    Reads the daemon's published channel status and applied thresholds, so the
    view shows the monitor's own verdict and the bands it actually enforced —
    it derives neither.

    Args:
        store: Store the daemon is writing into.
        title: Site name for the page title and heading.
        refresh_ms: UI poll interval.
        window_s: Seconds of history to read and plot.

    Returns:
        A ``dash.Dash`` instance (call ``.run()`` to serve).

    Raises:
        AtriSangamError: If the dashboard extra is not installed.
    """
    try:
        import dash
        from dash import Input, Output, dcc, html
        import plotly.graph_objects as go
        from plotly.subplots import make_subplots
    except ImportError as exc:
        raise AtriSangamError(
            "dashboard dependencies missing — install with"
            " `pip install atri-sangam[dashboard]`"
        ) from exc

    pal = palette_for(mode)
    app = dash.Dash(__name__, title=f"Atri Sangam — {title}")
    app.layout = html.Div(
        style={"fontFamily": "system-ui, sans-serif", "margin": "1.5rem",
               "background": pal.page, "color": pal.ink, "minHeight": "100vh"},
        children=[
            html.H2(f"PNT integrity — {title}"),
            html.Div(id="hero"),
            html.Div(id="health-matrix",
                     style={"display": "flex", "gap": "0.75rem",
                            "flexWrap": "wrap", "margin": "1rem 0"}),
            dcc.Graph(id="chart"),
            html.H3("Event log"),
            html.Div(id="event-log", style={"fontFamily": "monospace"}),
            dcc.Interval(id="tick", interval=refresh_ms),
        ],
    )

    @app.callback(
        Output("hero", "children"),
        Output("health-matrix", "children"),
        Output("chart", "figure"),
        Output("event-log", "children"),
        Input("tick", "n_intervals"),
    )
    def _refresh(_n):  # pragma: no cover - exercised in browser, not unit tests
        try:
            view = build_view(store, window_s=window_s, mode=mode)
        except AtriSangamError as exc:
            err = html.Div(f"store error: {exc}",
                           style={"color": pal.status["critical"]})
            return err, [], go.Figure(), []

        log = [
            html.Div(
                f"[{a.detector:>9s}] {a.channel}  value={a.value:.4g}"
                f"  threshold={a.threshold:g} — {a.message}"
            )
            for a in reversed(view.alarms[-25:])
        ]
        return (
            _hero(view.statuses, view.gps, view.envelope, view.now, pal, html,
                  view.tolerance),
            _status_pills(view.statuses, pal, html),
            view.figure,
            log or [html.Div("no alarms")],
        )

    return app


def build_serve(argv: list[str] | None = None):
    """Parse live-dashboard args and open the daemon's store read-only.

    No ``MonitorConfig`` is constructed. Thresholds come from the store, so the
    bands drawn are the bands the daemon enforced. Kept free of any Dash import
    so the wiring is unit-testable without the optional ``[dashboard]`` extra.

    Returns:
        ``(store, refresh_ms, window_s, port, title)``.

    Raises:
        ConfigError: Missing target for the selected ``--store``, or a backend
            fail-fast (e.g. a missing optional extra).
        StorageError: The backend cannot be opened read-only.
    """
    import argparse

    from ..exceptions import ConfigError
    from ..storage.factory import open_store

    parser = argparse.ArgumentParser(
        prog="atri-sangam-dashboard",
        description="Live PNT-integrity dashboard over a running monitor's database.",
    )
    parser.add_argument("--db", default=None, help="SQLite path (--store sqlite)")
    parser.add_argument(
        "--store", choices=["sqlite", "timescale"], default="sqlite",
        help="persistence backend the daemon writes to (default sqlite)",
    )
    parser.add_argument("--dsn", default=None, help="Postgres DSN (--store timescale)")
    parser.add_argument("--name", default="site", help="site name shown in the title")
    parser.add_argument("--port", type=int, default=8050)
    parser.add_argument("--refresh-ms", type=int, default=2000, help="UI poll interval")
    parser.add_argument(
        "--window-s", type=float, default=900.0,
        help="seconds of history to read and plot (default 900)",
    )
    args = parser.parse_args(argv)

    if args.store == "timescale":
        if not args.dsn:
            raise ConfigError("--store timescale requires --dsn")
        store = open_store("timescale", args.dsn, read_only=True)
    else:
        if not args.db:
            raise ConfigError("--store sqlite requires --db")
        store = open_store("sqlite", args.db, read_only=True)
    return store, args.refresh_ms, args.window_s, args.port, args.name


def serve_main(argv: list[str] | None = None) -> int:
    """Entry point for ``atri-sangam-dashboard`` — serve live daemon data."""
    store, refresh_ms, window_s, port, title = build_serve(argv)
    app = create_app(store, title, refresh_ms=refresh_ms, window_s=window_s)
    app.run(debug=False, port=port)
    return 0


def build_demo(argv: list[str] | None = None):
    """Replay a scenario into a store and publish the state a daemon would.

    The demo has no daemon, so nothing would otherwise write channel status or
    thresholds and the dashboard would render no pills and no bands. Kept free
    of any Dash import so it is unit-testable without the ``[dashboard]`` extra.

    Returns:
        ``(store, title, port)``.

    Raises:
        AtriSangamError: Unknown scenario name.
    """
    import argparse

    from ..config import MonitorConfig
    from ..demo import DEMO_SITE, run_scenario
    from ..runner.publisher import StatusPublisher
    from ..storage.store import SqliteStore

    parser = argparse.ArgumentParser(description="atri-sangam dashboard demo")
    parser.add_argument("--scenario", default="time_walk")
    parser.add_argument("--port", type=int, default=8050)
    args = parser.parse_args(argv)

    store = SqliteStore(":memory:")
    config = MonitorConfig(site=DEMO_SITE)
    engine = run_scenario(args.scenario, store=store)
    publisher = StatusPublisher(store, config)
    publisher.publish_thresholds(config.detectors.keys())
    publisher.publish(engine.status())
    return store, DEMO_SITE.name, args.port


def main(argv: list[str] | None = None) -> int:
    """Serve a dashboard over a freshly simulated scenario."""
    store, title, port = build_demo(argv)
    # A finished replay: plot all of it rather than a trailing window.
    app = create_app(store, title, window_s=float("inf"))
    app.run(debug=False, port=port)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
