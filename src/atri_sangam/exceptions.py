"""Typed exception hierarchy for atri-sangam.

Every error raised by this package derives from :class:`AtriSangamError`,
so callers can catch a single base class at service boundaries while still
being able to branch on precise failure modes.

Spec: ``openspec/specs/*/spec.md`` — each capability spec lists which of
these exceptions its requirements are allowed to raise.
"""

from __future__ import annotations


class AtriSangamError(Exception):
    """Base class for all errors raised by atri-sangam."""


class ConfigError(AtriSangamError):
    """Invalid site, detector, or engine configuration."""


# --------------------------------------------------------------------------
# Collector-side failures
# --------------------------------------------------------------------------
class CollectorError(AtriSangamError):
    """Base class for failures while acquiring data from a channel."""


class CollectorTimeout(CollectorError):
    """A collector did not receive a response within its deadline."""


class NmeaParseError(CollectorError):
    """An NMEA sentence was structurally invalid or had unparseable fields."""


class NmeaChecksumError(NmeaParseError):
    """An NMEA sentence failed checksum validation.

    Subclasses :class:`NmeaParseError` so ``except NmeaParseError`` catches
    both structural and integrity failures.
    """


class NtpQueryError(CollectorError):
    """An SNTP exchange failed or the response packet was invalid."""


class RoughtimeError(CollectorError):
    """A Roughtime response was malformed or failed cryptographic verification."""


class WwvbDecodeError(CollectorError):
    """A WWVB pulse width or time-code frame was invalid."""


class NtpConsensusError(CollectorError):
    """Too few NTP servers responded or agreed to form a consensus offset."""


class ModelNotReadyError(CollectorError):
    """A predictive model (e.g. clock holdover) has too little data to predict."""


# --------------------------------------------------------------------------
# Detection / analysis failures
# --------------------------------------------------------------------------
class DetectorError(AtriSangamError):
    """Base class for anomaly-detector failures."""


class ThresholdConfigError(DetectorError, ConfigError):
    """A detector was configured with a nonsensical threshold or parameter."""


# --------------------------------------------------------------------------
# Persistence / simulation failures
# --------------------------------------------------------------------------
class StorageError(AtriSangamError):
    """The time-series store could not read or write."""


class SimulationError(AtriSangamError):
    """A simulator scenario was configured inconsistently."""
