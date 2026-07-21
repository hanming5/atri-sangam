"""Roughtime CLI wiring: repeated flags, index pairing, count-based dispatch."""

from __future__ import annotations

import base64

import pytest

from atri_sangam.collectors.roughtime import RoughtimeCollector
from atri_sangam.collectors.roughtime_consensus import MultiRoughtimeCollector
from atri_sangam.exceptions import ConfigError
from atri_sangam.runner.cli import _build_roughtime_collector

KEY_A = base64.b64encode(b"\x01" * 32).decode()
KEY_B = base64.b64encode(b"\x02" * 32).decode()

# A stub verifier: these tests exercise dispatch, pairing, validation, and
# host/port parsing, none of which need real Ed25519 verification. Passing
# a stub keeps this whole module's tests running in CI, which installs only
# [dev] and [dashboard] -- not [roughtime] -- so `cryptography` is normally
# unavailable here.
_STUB_VERIFY = lambda *_: True  # noqa: E731


def _build(servers, keys, *, port=2002, min_agreement=None, verify=_STUB_VERIFY):
    return _build_roughtime_collector(servers, keys, port, min_agreement, verify=verify)


class TestDispatch:
    def test_no_servers_disables_the_channel(self):
        assert _build(None, None) is None
        assert _build([], []) is None

    def test_one_server_builds_the_single_collector(self):
        collector = _build(["rt.example"], [KEY_A])
        assert isinstance(collector, RoughtimeCollector)

    def test_two_servers_build_the_consensus_collector(self):
        collector = _build(["a.example", "b.example"], [KEY_A, KEY_B])
        assert isinstance(collector, MultiRoughtimeCollector)


class TestPairingAndValidation:
    def test_mismatched_counts_fail_fast_naming_both(self):
        with pytest.raises(ConfigError) as exc_info:
            _build(["a.example", "b.example"], [KEY_A])
        message = str(exc_info.value)
        assert "2" in message and "1" in message

    def test_missing_key_fails_fast(self):
        with pytest.raises(ConfigError):
            _build(["a.example"], None)

    def test_invalid_base64_key_names_the_server(self):
        with pytest.raises(ConfigError) as exc_info:
            _build(["a.example", "b.example"], [KEY_A, "not!base64!"])
        assert "b.example" in str(exc_info.value)

    def test_wrong_key_length_names_the_server(self):
        short = base64.b64encode(b"\x03" * 16).decode()
        with pytest.raises(ConfigError) as exc_info:
            _build(["a.example", "b.example"], [KEY_A, short])
        assert "b.example" in str(exc_info.value)
        assert "16" in str(exc_info.value)


class TestHostPortParsing:
    def test_explicit_port_overrides_the_default(self):
        collector = _build(["a.example:2003", "b.example"], [KEY_A, KEY_B], port=2002)
        ports = [c._port for c in collector._clients]
        hosts = [c._server for c in collector._clients]
        assert ports == [2003, 2002]
        assert hosts == ["a.example", "b.example"]

    def test_non_numeric_port_fails_fast(self):
        with pytest.raises(ConfigError):
            _build(["a.example:https", "b.example"], [KEY_A, KEY_B])


class TestArgParsing:
    def test_flags_repeat_and_pair_by_index(self):
        from atri_sangam.runner.cli import build_args

        args = build_args([
            "--lat", "0", "--lon", "0",
            "--roughtime-server", "a.example",
            "--roughtime-pubkey", KEY_A,
            "--roughtime-server", "b.example:2003",
            "--roughtime-pubkey", KEY_B,
            "--roughtime-min-agreement", "2",
        ])
        assert args.roughtime_server == ["a.example", "b.example:2003"]
        assert args.roughtime_pubkey == [KEY_A, KEY_B]
        assert args.roughtime_min_agreement == 2
