"""TOTP (RFC 6238) MFA helpers.

The shared secret is encrypted at rest with Fernet using a key derived from the
application signing key. Verification is constant-time and enforces a one-time
time step (replay prevention) via the caller's stored ``totp_last_step``.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .security import signing_key

_ISSUER_DEFAULT = "AGROVA"
_PERIOD = 30
_DIGITS = 6


def _fernet() -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(signing_key()).digest())
    return Fernet(key)


def encrypt_secret(plain: str) -> str:
    return _fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError) as exc:
        raise ValueError("TOTP secret could not be decrypted") from exc


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def totp_uri(secret: str, username: str, issuer: str = _ISSUER_DEFAULT) -> str:
    from urllib.parse import quote

    label = f"{issuer}:{username}"
    return f"otpauth://totp/{quote(label, safe='')}?secret={secret}&issuer={quote(issuer, safe='')}&algorithm=SHA1&digits={_DIGITS}&period={_PERIOD}"


def _hotp(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * ((8 - len(secret) % 8) % 8))
    digest = hmac.new(key, struct_pack(counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = (digest[offset] & 0x7F) << 24
    binary |= (digest[offset + 1] & 0xFF) << 16
    binary |= (digest[offset + 2] & 0xFF) << 8
    binary |= digest[offset + 3] & 0xFF
    return str(binary % (10 ** _DIGITS)).zfill(_DIGITS)


def struct_pack(counter: int) -> bytes:
    import struct

    return struct.pack(">Q", counter)


def current_totp(secret: str, step_offset: int = 0) -> str:
    counter = int(time.time()) // _PERIOD + step_offset
    return _hotp(secret, counter)


def verify_totp(secret: str, code: str, last_step: int | None = None, window: int = 1) -> int | None:
    """Return the matched time step, or None.

    ``last_step`` is the previous successful step; a code equal to or older than
    it is rejected to prevent replay. ``window`` allows small clock skew.
    """
    code = str(code or "").strip()
    if len(code) != _DIGITS or not code.isdigit():
        return None
    now_step = int(time.time()) // _PERIOD
    for offset in range(-window, window + 1):
        step = now_step + offset
        if last_step is not None and step <= int(last_step):
            continue
        if hmac.compare_digest(_hotp(secret, step), code):
            return step
    return None


def mask_secret(secret: str) -> str:
    """For UI display: show only the last few characters."""
    if not secret:
        return ""
    return f"•••• {secret[-4:]}"


def generate_recovery_codes(count: int = 10) -> list[str]:
    """Return plaintext recovery codes once; callers store only their hashes."""
    import secrets as _secrets

    return [_secrets.token_hex(5) for _ in range(count)]


def hash_recovery_code(code: str) -> str:
    import hashlib

    return hashlib.sha256(code.strip().encode("utf-8")).hexdigest()