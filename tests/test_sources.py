"""Runner NMEA sources — all offline, no real sockets/serial/gpsd."""

from __future__ import annotations

import io
import pytest
from datetime import datetime, timezone

from atri_sangam.config import SiteConfig
from atri_sangam.runner.sources import NmeaSource, SimulatorSource
from atri_sangam.simulators.nmea_sim import Clean, Dropout, NmeaSimulator

SITE = SiteConfig(name="t", latitude_deg=51.5, longitude_deg=-0.0, altitude_m=10.0)
START = datetime(2026, 7, 18, 12, 0, tzinfo=timezone.utc)


class TestSimulatorSource:
    def test_yields_rmc_lines_for_clean_run(self):
        sim = NmeaSimulator(SITE, START, seed=1)
        src = SimulatorSource(sim, duration_s=5.0, scenario=Clean(), rate_hz=1.0)
        lines = list(src.lines())
        assert all(line.startswith("$") for line in lines)
        rmc = [ln for ln in lines if "RMC" in ln]
        gsv = [ln for ln in lines if "GSV" in ln]
        assert len(rmc) == 5              # one fix per frame
        assert gsv, "each frame also emits its GSV satellites-in-view cycle"
        src.close()

    def test_skips_dropout_frames(self):
        sim = NmeaSimulator(SITE, START, seed=1)
        # 10 s run, 4 s outage from t=2 → 4 silent frames dropped.
        src = SimulatorSource(
            sim, duration_s=10.0, scenario=Dropout(begin_at_s=2.0, duration_s=4.0)
        )
        lines = list(src.lines())
        # 6 non-dropout frames survive; dropout frames emit neither RMC nor GSV.
        assert len([ln for ln in lines if "RMC" in ln]) == 6

    def test_satisfies_protocol(self):
        sim = NmeaSimulator(SITE, START, seed=1)
        src = SimulatorSource(sim, duration_s=1.0, scenario=Clean())
        assert isinstance(src, NmeaSource)


class FakeSocket:
    """Minimal socket double: records sent bytes, serves canned recv lines."""

    def __init__(self, script: str):
        self.sent: list[bytes] = []
        self._fp = io.StringIO(script)

    def sendall(self, data: bytes) -> None:
        self.sent.append(data)

    def makefile(self, *_a, **_k):
        return self._fp

    def close(self) -> None:
        self._fp.close()


class TestGpsdSource:
    def test_yields_only_nmea_lines_and_sends_watch(self):
        from atri_sangam.runner.sources import GpsdSource

        script = (
            '{"class":"VERSION","release":"3.22"}\n'
            "$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX\n"
            '{"class":"TPV","mode":3}\n'
            "$GPGGA,120000.00,5128.00,N,00000.10,W,1,08,1.0,10.0,M,0.0,M,,*XX\n"
        )
        sock = FakeSocket(script)
        src = GpsdSource(connect=lambda: sock)
        lines = list(src.lines())
        assert lines == [
            "$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX",
            "$GPGGA,120000.00,5128.00,N,00000.10,W,1,08,1.0,10.0,M,0.0,M,,*XX",
        ]
        assert sock.sent, "must send a WATCH command"
        assert b"WATCH" in sock.sent[0]
        src.close()


class FakeSerial:
    """Serial handle double: readline() pops canned byte lines, then b''."""

    def __init__(self, chunks: list[bytes]):
        self._chunks = list(chunks)
        self.closed = False

    def readline(self, size: int = -1) -> bytes:
        """Pop a canned line, honouring a byte cap like io.IOBase.readline."""
        if not self._chunks:
            return b""
        chunk = self._chunks[0]
        if size is not None and 0 <= size < len(chunk):
            self._chunks[0] = chunk[size:]      # remainder waits for the next read
            return chunk[:size]
        return self._chunks.pop(0)

    def close(self) -> None:
        self.closed = True


class TestSerialSource:
    def test_yields_nmea_lines_until_stream_ends(self):
        from atri_sangam.runner.sources import SerialSource

        handle = FakeSerial([
            b"$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX\r\n",
            b"garbage not nmea\r\n",
            b"$GPGGA,120000.00,5128.00,N,00000.10,W,1,08,1.0,10.0,M,0.0,M,,*XX\r\n",
        ])
        src = SerialSource("/dev/ttyUSB0", open_serial=lambda: handle)
        lines = list(src.lines())
        assert lines == [
            "$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX",
            "$GPGGA,120000.00,5128.00,N,00000.10,W,1,08,1.0,10.0,M,0.0,M,,*XX",
        ]
        src.close()
        assert handle.closed

    def test_missing_pyserial_raises_configerror(self, monkeypatch):
        import builtins

        from atri_sangam.exceptions import ConfigError
        from atri_sangam.runner.sources import SerialSource

        real_import = builtins.__import__

        def no_serial(name, *args, **kwargs):
            if name == "serial":
                raise ImportError("no pyserial")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_serial)
        src = SerialSource("/dev/ttyUSB0")  # no open_serial → real path
        with pytest.raises(ConfigError):
            next(src.lines())


class TestTransportLineBounds:
    """A stream that never sends a newline must not grow the read unbounded."""

    def test_gpsd_read_is_bounded(self):
        from atri_sangam.runner.sources import MAX_LINE_BYTES, GpsdSource

        # One '$' followed by a very long run with no newline anywhere.
        sock = FakeSocket("$" + "A" * (MAX_LINE_BYTES * 10))
        src = GpsdSource(connect=lambda: sock)
        lines = list(src.lines())
        assert lines, "the bounded read still yields what it managed to read"
        assert all(len(line) <= MAX_LINE_BYTES for line in lines)

    def test_serial_read_is_bounded(self):
        from atri_sangam.runner.sources import MAX_LINE_BYTES, SerialSource

        handle = FakeSerial([b"$" + b"A" * (MAX_LINE_BYTES * 10)])
        src = SerialSource("/dev/null", open_serial=lambda: handle)
        lines = list(src.lines())
        assert all(len(line) <= MAX_LINE_BYTES for line in lines)
        src.close()

    def test_serial_still_yields_normal_sentences(self):
        from atri_sangam.runner.sources import SerialSource

        handle = FakeSerial([
            b"$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX\r\n",
        ])
        src = SerialSource("/dev/null", open_serial=lambda: handle)
        assert list(src.lines()) == [
            "$GPRMC,120000.00,A,5128.00,N,00000.10,W,0.0,0.0,180726,,,A*XX"
        ]
        src.close()


class _FakeClock:
    """Monotonic clock double: advances a fixed step on every read."""

    def __init__(self, step: float = 0.0):
        self.now = 0.0
        self._step = step

    def __call__(self) -> float:
        value = self.now
        self.now += self._step
        return value


class TestSimulatorPacing:
    """Paced replay makes wall time agree with simulated time."""

    def _source(self, **kw):
        sim = NmeaSimulator(SITE, START, seed=1)
        return SimulatorSource(sim, duration_s=5.0, scenario=Clean(), rate_hz=1.0, **kw)

    def test_unpaced_never_sleeps(self):
        slept: list[float] = []
        src = self._source(sleep=slept.append, clock=_FakeClock())
        list(src.lines())
        assert slept == [], "the default path must stay fast for tests and demos"

    def test_paced_sleeps_once_per_frame_after_the_first(self):
        slept: list[float] = []
        src = self._source(paced=True, sleep=slept.append, clock=_FakeClock())
        list(src.lines())
        # Frame 0's target is the origin itself, so its delay is 0 and the
        # `if delay > 0` guard skips it: 5 frames, 4 sleeps.
        assert len(slept) == 4

    def test_paced_targets_a_fixed_origin(self):
        # A clock frozen at 0 means each frame's target is i / rate_hz.
        slept: list[float] = []
        src = self._source(paced=True, sleep=slept.append, clock=_FakeClock())
        list(src.lines())
        assert slept == pytest.approx([1.0, 2.0, 3.0, 4.0])

    def test_paced_does_not_sleep_negative_when_the_consumer_is_slow(self):
        # A clock running far ahead of the schedule must not rewind.
        slept: list[float] = []
        src = self._source(paced=True, sleep=slept.append, clock=_FakeClock(step=10.0))
        list(src.lines())
        assert all(d >= 0 for d in slept), f"negative sleep: {slept}"

    def test_paced_sleeps_for_silent_dropout_frames(self):
        """An outage must cost wall time, or staleness never fires for real."""
        sim = NmeaSimulator(SITE, START, seed=1)
        slept: list[float] = []
        src = SimulatorSource(
            sim, duration_s=10.0,
            scenario=Dropout(begin_at_s=2.0, duration_s=4.0),
            rate_hz=1.0, paced=True, sleep=slept.append, clock=_FakeClock(),
        )
        lines = list(src.lines())
        assert len([ln for ln in lines if "RMC" in ln]) == 6   # 4 frames dropped
        # 10 frames, 9 sleeps (frame 0 needs none) — the 4 silent ones included.
        assert len(slept) == 9, "silent frames must be paced too, not skipped"
