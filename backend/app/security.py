"""Passwords (argon2) and opaque bearer tokens (only the SHA-256 is stored)."""

import hashlib
import secrets

from pwdlib import PasswordHash

TOKEN_PREFIX = "twg_"

_hasher = PasswordHash.recommended()
# Verified against when the email is unknown, so login time does not reveal which emails exist.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if password_hash is None:
        _hasher.verify(password, _DUMMY_HASH)
        return False
    return _hasher.verify(password, password_hash)


def new_token() -> str:
    """256 bits of randomness with a recognisable prefix (helps secret scanners)."""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()
