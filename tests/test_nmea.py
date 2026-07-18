"""Unit tests for NMEA parsing (checksum, framing, field conversion)."""

from __future__ import annotations

from datetime import timezone

import pytest

from atri_sangam.collectors import nmea
from atri_sangam.exceptions import NmeaChecksumError, NmeaParseError

# A hand-checked RMC sentence: 2026-07-18 12:00:00 UTC at Greenwich.
RMC_PAYLOAD = "GPRMC,120000.00,A,5128.6740,N,00000.0900,W,0.0,0.0,180726,,,A"
GGA_PAYLOAD = "GPGGA,120000.00,5128.6740,N,00000.0900,W,1,08,1.0,46.0,M,0.0,M,,"


def wrap(payload: str) -> str:
    return f"${payload}*{nmea.compute_checksum(payload)}"


class TestChecksum:
    def test_known_value(self):
        # XOR checksum of a trivial payload, verifiable by hand.
        assert nmea.compute_checksum("A") == "41"

    def test_roundtrip(self):
        assert nmea.validate_sentence(wrap(RMC_PAYLOAD)) == RMC_PAYLOAD

    def test_corrupt_body_raises_checksum_error(self):
        good = wrap(RMC_PAYLOAD)
        corrupted = good.replace("5128", "5129", 1)
        with pytest.raises(NmeaChecksumError):
            nmea.validate_sentence(corrupted)

    def test_checksum_error_is_a_parse_error(self):
        """Callers catching NmeaParseError must also see checksum failures."""
        assert issubclass(NmeaChecksumError, NmeaParseError)

    @pytest.mark.parametrize("bad", ["GPRMC,no,dollar*00", "$GPRMC,missing,star"])
    def test_bad_framing_raises(self, bad: str):
        with pytest.raises(NmeaParseError):
            nmea.validate_sentence(bad)


class TestParseRmc:
    def test_fields(self):
        rmc = nmea.parse_rmc(wrap(RMC_PAYLOAD))
        assert rmc.valid
        assert rmc.time_utc.tzinfo == timezone.utc
        assert rmc.time_utc.isoformat() == "2026-07-18T12:00:00+00:00"
        assert rmc.latitude_deg == pytest.approx(51.4779, abs=1e-4)
        assert rmc.longitude_deg == pytest.approx(-0.0015, abs=1e-4)
        assert rmc.speed_knots == 0.0

    def test_void_status_flagged_invalid(self):
        payload = RMC_PAYLOAD.replace(",A,", ",V,", 1)
        assert nmea.parse_rmc(wrap(payload)).valid is False

    def test_wrong_sentence_type_raises(self):
        with pytest.raises(NmeaParseError):
            nmea.parse_rmc(wrap(GGA_PAYLOAD))

    def test_garbage_time_field_raises(self):
        payload = RMC_PAYLOAD.replace("120000.00", "12xx00.00", 1)
        with pytest.raises(NmeaParseError):
            nmea.parse_rmc(wrap(payload))

    def test_southern_western_hemispheres(self):
        payload = RMC_PAYLOAD.replace(",N,", ",S,").replace(",W,", ",E,")
        rmc = nmea.parse_rmc(wrap(payload))
        assert rmc.latitude_deg < 0
        assert rmc.longitude_deg > 0


class TestParseGga:
    def test_fields(self):
        gga = nmea.parse_gga(wrap(GGA_PAYLOAD))
        assert gga.fix_quality == 1
        assert gga.num_satellites == 8
        assert gga.hdop == pytest.approx(1.0)
        assert gga.altitude_m == pytest.approx(46.0)

    def test_wrong_type_raises(self):
        with pytest.raises(NmeaParseError):
            nmea.parse_gga(wrap(RMC_PAYLOAD))


class TestStaticLog:
    def test_mock_log_parses_with_one_corrupt_line(self, sample_nmea_log):
        """The bundled mock log: 10 good sentences, exactly 1 checksum failure."""
        ok, bad = 0, 0
        for line in sample_nmea_log:
            try:
                nmea.validate_sentence(line)
                ok += 1
            except NmeaParseError:
                bad += 1
        assert ok == 10
        assert bad == 1
