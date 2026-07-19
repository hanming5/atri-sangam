"""Real Ed25519 verification for Roughtime (the ``[roughtime]`` extra).

Isolated so the stdlib-only core never imports ``cryptography`` at load time:
``ed25519_verify`` imports it lazily, and ``default_verify`` turns its absence
into a loud ``ConfigError`` rather than a silent trust-everything fallback.
"""

from __future__ import annotations

from typing import Callable

from ..exceptions import ConfigError


def ed25519_verify(pubkey: bytes, sig: bytes, msg: bytes) -> bool:
    """Return ``True`` iff ``sig`` is a valid Ed25519 signature of ``msg``."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        Ed25519PublicKey.from_public_bytes(pubkey).verify(sig, msg)
        return True
    except (InvalidSignature, ValueError):
        return False


def default_verify() -> Callable[[bytes, bytes, bytes], bool]:
    """Return the Ed25519 verifier, or raise if the ``[roughtime]`` extra is absent."""
    try:
        import cryptography  # noqa: F401
    except ImportError as exc:
        raise ConfigError(
            "Roughtime verification needs the [roughtime] extra: "
            "pip install 'atri-sangam[roughtime]'"
        ) from exc
    return ed25519_verify
