"""WWVB GPIO edge source: maps raw pin edges to the (ts, is_low) envelope stream
the capture receiver consumes, and drives the real decoder end to end.
"""

from __future__ import annotations

import pytest

from atri_sangam.collectors.wwvb_capture import WwvbCaptureReceiver
from atri_sangam.collectors.wwvb_gpio import GpioEdgeSource
from atri_sangam.exceptions import ConfigError


class _FakeReader:
    """Injected edge reader: yields raw (ts, is_rising) events."""

    def __init__(self, events):
        self._events = events
        self.closed = False

    def events(self):
        return iter(self._events)

    def close(self):
        self.closed = True


def test_falling_edge_is_carrier_reduced():
    # is_rising False -> pin low -> carrier reduced -> is_low True; rising -> False.
    reader = _FakeReader([(1.0, False), (1.2, True)])
    out = list(GpioEdgeSource("chip", 17, reader=reader).edges())
    assert out == [(1.0, True), (1.2, False)]


def test_invert_flips_polarity():
    reader = _FakeReader([(1.0, False), (1.2, True)])
    out = list(GpioEdgeSource("chip", 17, invert=True, reader=reader).edges())
    assert out == [(1.0, False), (1.2, True)]


def test_close_closes_reader():
    reader = _FakeReader([])
    GpioEdgeSource("chip", 17, reader=reader).close()
    assert reader.closed is True


def test_real_path_without_gpiod_fails_fast():
    # No injected reader and gpiod not installed -> actionable ConfigError.
    pytest.importorskip  # keep import local; assert only when gpiod is ABSENT
    try:
        import gpiod  # noqa: F401
    except ImportError:
        with pytest.raises(ConfigError):
            GpioEdgeSource("/dev/gpiochip0", 17)
    else:
        pytest.skip("gpiod installed; fail-fast path not exercised")


class TestGpioRunnerWiring:
    def _args(self, extra):
        from atri_sangam.runner.cli import build_args

        return build_args(
            ["--source", "sim", "--scenario", "clean", "--lat", "51.5", "--lon", "0.0",
             "--db", ":memory:", *extra]
        )

    def test_gpio_and_edge_source_are_mutually_exclusive(self):
        from atri_sangam.runner.cli import build_monitor

        args = self._args(["--wwvb-gpio-line", "17", "--wwvb-edge-source", "/tmp/x"])
        with pytest.raises(ConfigError):
            build_monitor(args)

    def test_gpio_line_without_gpiod_fails_fast_at_build(self):
        from atri_sangam.runner.cli import build_monitor

        try:
            import gpiod  # noqa: F401
        except ImportError:
            with pytest.raises(ConfigError):
                build_monitor(self._args(["--wwvb-gpio-line", "17"]))
        else:
            pytest.skip("gpiod installed; fail-fast build path not exercised")


def test_end_to_end_minute_decodes_through_gpio_source():
    from test_wwvb_capture import edges_for, encode_frame
    from atri_sangam.collectors.wwvb import Symbol

    # A leading marker (prior minute's second 59) then an aligned minute.
    symbols = [Symbol.MARKER] + encode_frame(minute=0, hour=12, doy=199, year2=26)
    records = edges_for(symbols, start=1000.0)          # [(ts, is_low)]
    raw = [(ts, not is_low) for ts, is_low in records]  # -> raw (ts, is_rising)

    src = GpioEdgeSource("chip", 17, reader=_FakeReader(raw))
    reading = WwvbCaptureReceiver(src).read()
    assert reading.local_unix_time == pytest.approx(1001.0)  # second-0 falling edge
