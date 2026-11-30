"""Keeping and checking the optional unlock code without storing the code itself."""
from __future__ import annotations

import hashlib
import hmac
import secrets

_SCHEME = "pbkdf2_sha256"
_ITERATIONS = 200_000


def _derive(code: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", code.encode(), salt, iterations)


def make_verifier(code: str) -> str:
    """Return the form of `code` that is safe to keep in the integration's options."""
    salt = secrets.token_bytes(16)
    return f"{_SCHEME}${_ITERATIONS}${salt.hex()}${_derive(code, salt, _ITERATIONS).hex()}"


def code_matches(code: str | None, verifier: str | None) -> bool:
    """True only if `code` is the one `verifier` was made from."""
    if not code or not verifier:
        return False
    try:
        scheme, iterations, salt_hex, digest_hex = verifier.split("$")
        if scheme != _SCHEME:
            return False
        expected = bytes.fromhex(digest_hex)
        actual = _derive(code, bytes.fromhex(salt_hex), int(iterations))
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected)
