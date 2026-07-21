"""Roughtime channel tests — offline, crafted packets + a fake verifier."""

from __future__ import annotations

import struct

import pytest

from atri_sangam.collectors.roughtime import build_message, parse_message
from atri_sangam.exceptions import RoughtimeError

import hashlib

from atri_sangam.collectors.roughtime import (
    RoughtimeResult, merkle_root, verify_response,
    _DELE_CONTEXT, _SREP_CONTEXT,
    T_CERT, T_DELE, T_INDX, T_MAXT, T_MIDP, T_MINT, T_PATH, T_PUBK,
    T_RADI, T_ROOT, T_SIG, T_SREP,
)

_LTK = b"L" * 32          # stand-in long-term public key
_DELE_PUBK = b"P" * 32    # stand-in delegated public key
_NONCE = b"\x37" * 32


def craft_response(nonce=_NONCE, midp_us=1_700_000_000_000_000, mint=0, maxt=2**63 - 1, root=None):
    if root is None:
        root = hashlib.sha512(b"\x00" + nonce).digest()  # single-leaf tree
    srep = build_message({
        T_RADI: struct.pack("<I", 1_000_000),
        T_MIDP: struct.pack("<Q", midp_us),
        T_ROOT: root,
    })
    dele = build_message({
        T_MINT: struct.pack("<Q", mint),
        T_MAXT: struct.pack("<Q", maxt),
        T_PUBK: _DELE_PUBK,
    })
    cert = build_message({T_SIG: b"C" * 64, T_DELE: dele})
    return build_message({
        T_SIG: b"R" * 64, T_PATH: b"", T_SREP: srep, T_CERT: cert,
        T_INDX: struct.pack("<I", 0),
    })


def _accept_all(_pub, _sig, _msg):
    return True


class TestMerkle:
    def test_single_leaf_is_root(self):
        leaf = hashlib.sha512(b"\x00" + _NONCE).digest()
        assert merkle_root(leaf, 0, []) == leaf

    def test_two_leaf_left(self):
        leaf = hashlib.sha512(b"\x00" + _NONCE).digest()
        sib = b"\x22" * 64
        expected = hashlib.sha512(b"\x01" + leaf + sib).digest()
        assert merkle_root(leaf, 0, [sib]) == expected  # index bit 0 => we are left


class TestVerify:
    def test_happy_path_returns_time(self):
        result = verify_response(craft_response(), _NONCE, _LTK, _accept_all)
        assert isinstance(result, RoughtimeResult)
        assert result.midpoint_unix_s == pytest.approx(1_700_000_000.0)
        assert result.radius_s == pytest.approx(1.0)

    def test_bad_cert_signature_raises(self):
        # verify returns False for the delegation context only.
        def v(_pub, _sig, msg):
            return not msg.startswith(_DELE_CONTEXT)
        with pytest.raises(RoughtimeError):
            verify_response(craft_response(), _NONCE, _LTK, v)

    def test_bad_response_signature_raises(self):
        def v(_pub, _sig, msg):
            return not msg.startswith(_SREP_CONTEXT)
        with pytest.raises(RoughtimeError):
            verify_response(craft_response(), _NONCE, _LTK, v)

    def test_nonce_not_in_tree_raises(self):
        wrong_root = hashlib.sha512(b"\x00" + b"\x99" * 32).digest()
        with pytest.raises(RoughtimeError):
            verify_response(craft_response(root=wrong_root), _NONCE, _LTK, _accept_all)

    def test_midpoint_outside_validity_raises(self):
        with pytest.raises(RoughtimeError):
            verify_response(
                craft_response(midp_us=10, mint=1_000_000, maxt=2_000_000),
                _NONCE, _LTK, _accept_all,
            )

    def test_wrong_width_indx_raises_roughtime_error_not_struct_error(self):
        # INDX is 2 bytes instead of the required 4.
        root = hashlib.sha512(b"\x00" + _NONCE).digest()
        srep = build_message({
            T_RADI: struct.pack("<I", 1_000_000),
            T_MIDP: struct.pack("<Q", 1_700_000_000_000_000),
            T_ROOT: root,
        })
        dele = build_message({
            T_MINT: struct.pack("<Q", 0),
            T_MAXT: struct.pack("<Q", 2**63 - 1),
            T_PUBK: _DELE_PUBK,
        })
        cert = build_message({T_SIG: b"C" * 64, T_DELE: dele})
        response = build_message({
            T_SIG: b"R" * 64, T_PATH: b"", T_SREP: srep, T_CERT: cert,
            T_INDX: b"\x00\x00",  # wrong width: 2 bytes instead of 4
        })
        with pytest.raises(RoughtimeError):
            verify_response(response, _NONCE, _LTK, _accept_all)

    def test_wrong_width_midp_raises_roughtime_error_not_struct_error(self):
        # MIDP is 4 bytes instead of the required 8.
        root = hashlib.sha512(b"\x00" + _NONCE).digest()
        srep = build_message({
            T_RADI: struct.pack("<I", 1_000_000),
            T_MIDP: b"\x00\x00\x00\x00",  # wrong width: 4 bytes instead of 8
            T_ROOT: root,
        })
        dele = build_message({
            T_MINT: struct.pack("<Q", 0),
            T_MAXT: struct.pack("<Q", 2**63 - 1),
            T_PUBK: _DELE_PUBK,
        })
        cert = build_message({T_SIG: b"C" * 64, T_DELE: dele})
        response = build_message({
            T_SIG: b"R" * 64, T_PATH: b"", T_SREP: srep, T_CERT: cert,
            T_INDX: struct.pack("<I", 0),
        })
        with pytest.raises(RoughtimeError):
            verify_response(response, _NONCE, _LTK, _accept_all)


class TestMessageCodec:
    def test_round_trip(self):
        fields = {b"NONC": b"\xaa" * 32, b"MIDP": struct.pack("<Q", 123456)}
        parsed = parse_message(build_message(fields))
        assert parsed[b"NONC"] == b"\xaa" * 32
        assert parsed[b"MIDP"] == struct.pack("<Q", 123456)

    def test_single_field(self):
        parsed = parse_message(build_message({b"ROOT": b"\x01" * 64}))
        assert parsed[b"ROOT"] == b"\x01" * 64

    def test_truncated_header_raises(self):
        with pytest.raises(RoughtimeError):
            parse_message(b"\x05\x00\x00\x00")  # claims 5 fields, no room

    def test_zero_fields_raises(self):
        with pytest.raises(RoughtimeError):
            parse_message(struct.pack("<I", 0))

    def test_out_of_bounds_offset_raises(self):
        # 2 fields, offset points past the values blob.
        data = struct.pack("<I", 2) + struct.pack("<I", 999) + b"AAAA" + b"BBBB" + b"\x00\x00\x00\x00"
        with pytest.raises(RoughtimeError):
            parse_message(data)


from atri_sangam.collectors.roughtime import (
    RoughtimeClient, RoughtimeCollector, build_request,
)
from atri_sangam.exceptions import CollectorTimeout
from atri_sangam.models import CH_ROUGHTIME_TIME


class _FakeUdp:
    def __init__(self, reply, *, timeout=False):
        self._reply = reply
        self._timeout = timeout
        self.sent = None
        self.closed = False

    def settimeout(self, _t):
        pass

    def sendto(self, data, _addr):
        self.sent = data

    def recvfrom(self, _n):
        if self._timeout:
            import socket as _s
            raise _s.timeout("no reply")
        return self._reply, ("127.0.0.1", 2002)

    def close(self):
        self.closed = True


class TestClient:
    def test_build_request_is_padded_and_carries_nonce(self):
        req = build_request(_NONCE)
        assert len(req) >= 1024
        assert _NONCE in req

    def test_query_returns_verified_time(self):
        sock = _FakeUdp(craft_response())
        client = RoughtimeClient(
            "test.invalid", _LTK,
            socket_factory=lambda: sock,
            verify=_accept_all,
            nonce_func=lambda: _NONCE,
        )
        result = client.query()
        assert result.midpoint_unix_s == pytest.approx(1_700_000_000.0)
        assert sock.closed

    def test_timeout_raises(self):
        client = RoughtimeClient(
            "test.invalid", _LTK,
            socket_factory=lambda: _FakeUdp(b"", timeout=True),
            verify=_accept_all,
            nonce_func=lambda: _NONCE,
        )
        with pytest.raises(CollectorTimeout):
            client.query()

    def test_collector_emits_offset_sample(self):
        sock = _FakeUdp(craft_response())
        client = RoughtimeClient(
            "test.invalid", _LTK,
            socket_factory=lambda: sock, verify=_accept_all, nonce_func=lambda: _NONCE,
            # Both exchange stamps land on the same instant, so their midpoint
            # equals it exactly — the collector's own time_func is unused
            # once the client supplies local stamps.
            time_func=lambda: 1_700_000_000.4,
        )
        collector = RoughtimeCollector(client, time_func=lambda: 1_700_000_000.4)
        sample = collector.collect()
        assert sample.channel == CH_ROUGHTIME_TIME
        assert sample.value == pytest.approx(-0.4, abs=1e-6)  # midpoint 1.7e9 minus local 1.7e9+0.4


class TestDefaultVerify:
    def test_missing_cryptography_raises_configerror(self, monkeypatch):
        import builtins

        from atri_sangam.collectors.roughtime_ed25519 import default_verify
        from atri_sangam.exceptions import ConfigError

        real_import = builtins.__import__

        def no_crypto(name, *args, **kwargs):
            if name == "cryptography" or name.startswith("cryptography."):
                raise ImportError("no cryptography")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_crypto)
        with pytest.raises(ConfigError):
            default_verify()

    def test_ed25519_verify_rejects_a_bad_signature(self):
        pytest.importorskip("cryptography")
        from atri_sangam.collectors.roughtime_ed25519 import ed25519_verify

        # 32-byte junk key, 64-byte junk sig → must return False, not raise.
        assert ed25519_verify(b"\x00" * 32, b"\x00" * 64, b"hello") is False

    def test_ed25519_verify_rejects_wrong_length_pubkey(self):
        pytest.importorskip("cryptography")
        from atri_sangam.collectors.roughtime_ed25519 import ed25519_verify

        # 31-byte key (wrong length) → must return False, not raise.
        assert ed25519_verify(b"\x00" * 31, b"\x00" * 64, b"hello") is False


class TestTransportErrorIsDistinct:
    def test_socket_failure_raises_transport_error(self):
        from atri_sangam.exceptions import RoughtimeError, RoughtimeTransportError

        class ExplodingSocket:
            def settimeout(self, _t): pass
            def sendto(self, _d, _a): raise OSError("network is unreachable")
            def recvfrom(self, _n): raise AssertionError("never reached")
            def close(self): pass

        client = RoughtimeClient(
            "rt.example", b"\x00" * 32, socket_factory=ExplodingSocket, verify=lambda *_: True
        )
        with pytest.raises(RoughtimeTransportError):
            client.query()
        # Subclassing keeps every existing `except RoughtimeError` caller working.
        assert issubclass(RoughtimeTransportError, RoughtimeError)


class TestConsensusErrorCarriesEvidence:
    def test_defaults_to_no_samples(self):
        from atri_sangam.exceptions import RoughtimeConsensusError

        assert RoughtimeConsensusError("nope").samples == ()

    def test_carries_samples_for_the_monitor(self):
        from atri_sangam.exceptions import RoughtimeConsensusError
        from atri_sangam.models import Sample

        evidence = (Sample("roughtime_verify_failures", 100.0, 2.0),)
        exc = RoughtimeConsensusError("nope", samples=evidence)
        assert exc.samples == evidence


class TestExchangeTimestamps:
    def _client_returning(self, midpoint_us, clock_values):
        """A client whose verify step is stubbed and whose clock is scripted."""
        clock = iter(clock_values)

        class FakeSocket:
            def settimeout(self, _t): pass
            def sendto(self, _d, _a): pass
            def recvfrom(self, _n): return (b"canned", ("rt.example", 2002))
            def close(self): pass

        client = RoughtimeClient(
            "rt.example",
            b"\x00" * 32,
            socket_factory=FakeSocket,
            time_func=lambda: next(clock),
            verify=lambda *_: True,
        )
        return client

    def test_query_stamps_send_and_receive_times(self, monkeypatch):
        import atri_sangam.collectors.roughtime as rt

        monkeypatch.setattr(
            rt, "verify_response",
            lambda *_a, **_k: rt.RoughtimeResult(midpoint_unix_s=1000.0, radius_s=1.0),
        )
        client = self._client_returning(1000.0, [100.0, 100.4])
        result = client.query()

        assert result.local_send_s == 100.0
        assert result.local_recv_s == 100.4
        # verify_response stays pure — it never sees a clock.
        assert result.midpoint_unix_s == 1000.0

    def test_collector_offsets_against_the_exchange_midpoint(self, monkeypatch):
        import atri_sangam.collectors.roughtime as rt

        monkeypatch.setattr(
            rt, "verify_response",
            lambda *_a, **_k: rt.RoughtimeResult(midpoint_unix_s=1000.0, radius_s=1.0),
        )
        client = self._client_returning(1000.0, [100.0, 100.4])
        sample = rt.RoughtimeCollector(client).collect()

        # Midpoint of the exchange is 100.2, not the post-round-trip 100.4.
        assert sample.timestamp == pytest.approx(100.2)
        assert sample.value == pytest.approx(899.8)

    def test_collector_falls_back_when_timestamps_absent(self):
        import atri_sangam.collectors.roughtime as rt

        class StubClient:
            def query(self):
                return rt.RoughtimeResult(midpoint_unix_s=1000.0, radius_s=1.0)

        sample = rt.RoughtimeCollector(StubClient(), time_func=lambda: 100.0).collect()
        assert sample.timestamp == pytest.approx(100.0)
        assert sample.value == pytest.approx(900.0)
