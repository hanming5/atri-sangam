"""Shared fixtures: demo site, simulator factory, and mock NMEA data."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from atri_sangam.config import MonitorConfig, SiteConfig
from atri_sangam.simulators.nmea_sim import NmeaSimulator

FIXTURES = Path(__file__).parent / "fixtures"

START = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def site() -> SiteConfig:
    """Surveyed demo site (Royal Observatory, Greenwich)."""
    return SiteConfig(
        name="Greenwich (test)",
        latitude_deg=51.4779,
        longitude_deg=-0.0015,
        altitude_m=46.0,
    )


@pytest.fixture
def monitor_config(site: SiteConfig) -> MonitorConfig:
    return MonitorConfig(site=site)


@pytest.fixture
def simulator(site: SiteConfig) -> NmeaSimulator:
    """Deterministic simulator anchored at the demo site."""
    return NmeaSimulator(site, START, seed=42)


@pytest.fixture
def sample_nmea_log() -> list[str]:
    """Static mock NMEA log (10 valid sentences + 1 corrupted)."""
    return (FIXTURES / "sample_nmea.log").read_text().splitlines()
