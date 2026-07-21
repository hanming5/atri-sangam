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
