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

from ..config import MonitorConfig, SiteConfig
from ..exceptions import AtriSangamError
from ..storage.base import Store
from ..storage.store import SqliteStore

_STATUS_COLORS = {"ok": "#2e7d32", "alarm": "#c62828", "stale": "#f9a825"}


def create_app(store: Store, config: MonitorConfig, refresh_ms: int = 2000):
    """Build the Dash application bound to a store.

    Args:
        store: Store the collectors/engine are writing into.
        config: Monitor configuration (used for threshold bands).
        refresh_ms: UI poll interval.

    Returns:
        A ``dash.Dash`` instance (call ``.run()`` to serve).

    Raises:
        AtriSangamError: If the dashboard extra is not installed.
    """
    try:
        import dash
        from dash import Input, Output, dcc, html
        import plotly.graph_objects as go
    except ImportError as exc:
        raise AtriSangamError(
            "dashboard dependencies missing — install with"
            " `pip install atri-sangam[dashboard]`"
        ) from exc

    app = dash.Dash(__name__, title=f"Atri Sangam — {config.site.name}")
    app.layout = html.Div(
        style={"fontFamily": "system-ui, sans-serif", "margin": "1.5rem"},
        children=[
            html.H2(f"PNT integrity — {config.site.name}"),
            html.Div(id="health-matrix", style={"display": "flex", "gap": "0.75rem"}),
            html.Div(id="residual-strips"),
            html.H3("Event log"),
            html.Div(id="event-log", style={"fontFamily": "monospace"}),
            dcc.Interval(id="tick", interval=refresh_ms),
        ],
    )

    @app.callback(
        Output("health-matrix", "children"),
        Output("residual-strips", "children"),
        Output("event-log", "children"),
        Input("tick", "n_intervals"),
    )
    def _refresh(_n):  # pragma: no cover - exercised in browser, not unit tests
        try:
            channels = store.channels()
            alarms = store.alarms()
        except AtriSangamError as exc:
            err = html.Div(f"store error: {exc}", style={"color": "#c62828"})
            return [err], [], []

        alarmed = {a.channel for a in alarms}
        pills = []
        strips = []
        for ch in channels:
            samples = store.samples(ch)
            status = "alarm" if ch in alarmed else "ok"
            pills.append(
                html.Div(
                    f"{ch}: {status.upper()}",
                    style={
                        "background": _STATUS_COLORS[status],
                        "color": "white",
                        "padding": "0.4rem 0.8rem",
                        "borderRadius": "0.5rem",
                    },
                )
            )
            det = config.detector_for(ch)
            fig = go.Figure()
            fig.add_scatter(
                x=[s.timestamp for s in samples],
                y=[s.value for s in samples],
                mode="lines",
                name=ch,
            )
            for bound in (det.step.threshold, -det.step.threshold):
                fig.add_hline(y=bound, line_dash="dot", line_color="#c62828")
            ch_alarms = [a for a in alarms if a.channel == ch]
            if ch_alarms:
                fig.add_scatter(
                    x=[a.timestamp for a in ch_alarms],
                    y=[a.value for a in ch_alarms],
                    mode="markers",
                    marker={"color": "#c62828", "size": 9, "symbol": "x"},
                    name="alarms",
                )
            fig.update_layout(
                title=ch, height=260, margin={"l": 40, "r": 10, "t": 40, "b": 30}
            )
            strips.append(dcc.Graph(figure=fig))

        log = [
            html.Div(
                f"[{a.detector:>9s}] {a.channel}  value={a.value:.4g}"
                f"  threshold={a.threshold:g}  — {a.message}"
            )
            for a in reversed(alarms[-25:])
        ]
        return pills, strips, log or [html.Div("no alarms")]

    return app


def build_serve(argv: list[str] | None = None):
    """Parse live-dashboard args and assemble what :func:`create_app` needs.

    Opens the daemon's database read-only (fail-fast) via the selected backend
    and builds a matching config. Kept free of any Dash import so the wiring is
    unit-testable without the optional ``[dashboard]`` extra installed.

    Returns:
        ``(store, config, refresh_ms, port)``.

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
    args = parser.parse_args(argv)

    if args.store == "timescale":
        if not args.dsn:
            raise ConfigError("--store timescale requires --dsn")
        store = open_store("timescale", args.dsn, read_only=True)
    else:
        if not args.db:
            raise ConfigError("--store sqlite requires --db")
        store = open_store("sqlite", args.db, read_only=True)
    config = MonitorConfig(
        site=SiteConfig(name=args.name, latitude_deg=0.0, longitude_deg=0.0)
    )
    return store, config, args.refresh_ms, args.port


def serve_main(argv: list[str] | None = None) -> int:
    """Entry point for ``atri-sangam-dashboard`` — serve live daemon data."""
    store, config, refresh_ms, port = build_serve(argv)
    app = create_app(store, config, refresh_ms=refresh_ms)
    app.run(debug=False, port=port)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Serve a dashboard over a freshly simulated scenario."""
    import argparse

    from ..demo import DEMO_SITE, run_scenario

    parser = argparse.ArgumentParser(description="atri-sangam dashboard demo")
    parser.add_argument("--scenario", default="time_walk")
    parser.add_argument("--port", type=int, default=8050)
    args = parser.parse_args(argv)

    store = SqliteStore(":memory:")
    run_scenario(args.scenario, store=store)
    app = create_app(store, MonitorConfig(site=DEMO_SITE))
    app.run(debug=False, port=args.port)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
