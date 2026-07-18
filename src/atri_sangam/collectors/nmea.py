"""Minimal, dependency-free NMEA 0183 parsing (RMC + GGA).

Only the sentences and fields the integrity monitor needs are implemented;
the point is auditable correctness, not full NMEA coverage. All failures
raise typed exceptions so the collector loop can count/parse-fail without
crashing.

Spec: ``openspec/specs/nmea-ingestion/spec.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from ..exceptions import NmeaChecksumError, NmeaParseError


def compute_checksum(payload: str) -> str:
    """XOR checksum of an NMEA payload (text between ``$`` and ``*``).

    Args:
        payload: Sentence body, e.g. ``"GPRMC,120000.00,A,..."``.

    Returns:
        Two-character uppercase hex string, e.g. ``"6A"``.
    """
    cs = 0
    for ch in payload:
        cs ^= ord(ch)
    return f"{cs:02X}"


def validate_sentence(sentence: str) -> str:
    """Validate framing + checksum and return the payload.

    Args:
        sentence: Full sentence, e.g. ``"$GPRMC,...*6A"`` (trailing CR/LF ok).

    Returns:
        The payload between ``$`` and ``*``.

    Raises:
        NmeaParseError: If framing (``$``/``*``) is malformed.
        NmeaChecksumError: If the checksum does not match the payload.
    """
    s = sentence.strip()
    if not s.startswith("$"):
        raise NmeaParseError(f"sentence does not start with '$': {s[:20]!r}")
    star = s.rfind("*")
    if star == -1 or len(s) < star + 3:
        raise NmeaParseError(f"sentence missing '*XX' checksum: {s[:30]!r}")
    payload, claimed = s[1:star], s[star + 1 : star + 3].upper()
    actual = compute_checksum(payload)
    if claimed != actual:
        raise NmeaChecksumError(
            f"checksum mismatch: claimed {claimed}, computed {actual}: {s[:30]!r}"
        )
    return payload


def _parse_latlon(value: str, hemi: str) -> float:
    """Convert NMEA ``ddmm.mmmm``/``dddmm.mmmm`` + hemisphere to signed degrees.

    Raises:
        NmeaParseError: On empty/invalid fields or bad hemisphere letters.
    """
    if not value or hemi not in ("N", "S", "E", "W"):
        raise NmeaParseError(f"invalid lat/lon field: {value!r} {hemi!r}")
    try:
        raw = float(value)
    except ValueError as exc:
        raise NmeaParseError(f"non-numeric lat/lon field: {value!r}") from exc
    degrees = int(raw // 100)
    minutes = raw - degrees * 100
    if minutes >= 60:
        raise NmeaParseError(f"minutes >= 60 in lat/lon field: {value!r}")
    deg = degrees + minutes / 60.0
    return -deg if hemi in ("S", "W") else deg


def _parse_time_date(hhmmss: str, ddmmyy: str) -> datetime:
    """Combine RMC time + date fields into an aware UTC datetime.

    Raises:
        NmeaParseError: On malformed fields.
    """
    try:
        hh, mm = int(hhmmss[0:2]), int(hhmmss[2:4])
        ss = float(hhmmss[4:])
        day, mon, yy = int(ddmmyy[0:2]), int(ddmmyy[2:4]), int(ddmmyy[4:6])
        whole = int(ss)
        micros = round((ss - whole) * 1e6)
        return datetime(
            2000 + yy, mon, day, hh, mm, whole, micros, tzinfo=timezone.utc
        )
    except (ValueError, IndexError) as exc:
        raise NmeaParseError(
            f"invalid time/date fields: {hhmmss!r} {ddmmyy!r}"
        ) from exc


@dataclass(frozen=True, slots=True)
class RmcData:
    """Parsed ``$xxRMC`` — recommended minimum fix.

    Attributes:
        time_utc: GPS-reported timestamp (aware, UTC).
        latitude_deg: Signed latitude.
        longitude_deg: Signed longitude.
        valid: ``True`` when status field is ``"A"`` (active fix).
        speed_knots: Speed over ground; ``None`` if absent.
    """

    time_utc: datetime
    latitude_deg: float
    longitude_deg: float
    valid: bool
    speed_knots: float | None


@dataclass(frozen=True, slots=True)
class GgaData:
    """Parsed ``$xxGGA`` — fix quality metadata.

    Attributes:
        fix_quality: 0 = no fix, 1 = GPS, 2 = DGPS, ...
        num_satellites: Satellites used in solution.
        hdop: Horizontal dilution of precision; ``None`` if absent.
        altitude_m: Antenna altitude above MSL; ``None`` if absent.
    """

    fix_quality: int
    num_satellites: int
    hdop: float | None
    altitude_m: float | None


def parse_rmc(sentence: str) -> RmcData:
    """Parse an RMC sentence.

    Args:
        sentence: Full ``$xxRMC`` sentence with valid checksum.

    Returns:
        :class:`RmcData`.

    Raises:
        NmeaParseError: Wrong sentence type or malformed fields.
        NmeaChecksumError: Bad checksum.
    """
    payload = validate_sentence(sentence)
    f = payload.split(",")
    if len(f) < 10 or not f[0].endswith("RMC"):
        raise NmeaParseError(f"not an RMC sentence: {payload[:20]!r}")
    time_utc = _parse_time_date(f[1], f[9])
    valid = f[2] == "A"
    lat = _parse_latlon(f[3], f[4])
    lon = _parse_latlon(f[5], f[6])
    speed: float | None
    try:
        speed = float(f[7]) if f[7] else None
    except ValueError as exc:
        raise NmeaParseError(f"invalid speed field: {f[7]!r}") from exc
    return RmcData(time_utc, lat, lon, valid, speed)


def parse_gga(sentence: str) -> GgaData:
    """Parse a GGA sentence.

    Args:
        sentence: Full ``$xxGGA`` sentence with valid checksum.

    Returns:
        :class:`GgaData`.

    Raises:
        NmeaParseError: Wrong sentence type or malformed fields.
        NmeaChecksumError: Bad checksum.
    """
    payload = validate_sentence(sentence)
    f = payload.split(",")
    if len(f) < 10 or not f[0].endswith("GGA"):
        raise NmeaParseError(f"not a GGA sentence: {payload[:20]!r}")
    try:
        quality = int(f[6]) if f[6] else 0
        sats = int(f[7]) if f[7] else 0
        hdop = float(f[8]) if f[8] else None
        alt = float(f[9]) if f[9] else None
    except ValueError as exc:
        raise NmeaParseError(f"invalid GGA numeric fields: {payload!r}") from exc
    return GgaData(quality, sats, hdop, alt)
