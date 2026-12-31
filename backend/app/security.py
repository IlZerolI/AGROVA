"""Password hashing and signed session tokens.

* Passwords: PBKDF2-HMAC-SHA256, 260,000 iterations, 16-byte per-user salt,
  constant-time verification. No plaintext or reversible storage.
* Tokens: HMAC-SHA256 signed compact tokens (base64url payload + signature),
  expiry enforced, no server-side session store. The signing key is generated
  once and stored outside source control (data/secret.key, mode 0600 where the
  OS supports it).

This is a single-user/local-first deployment pattern. For multi-tenant hosted
deployment, add MFA, refresh-token rotation and a central identity provider and
review SECRET_KEY management.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import settings

PBKDF2_ITERATIONS = 260_000
ALGORITHM = "pbkdf2_sha256"


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _load_secret_key() -> str:
    path = settings.secret_key_file
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    key = secrets.token_hex(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(key, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


_SECRET_KEY = _load_secret_key()


def signing_key() -> bytes:
    """Return the process signing key for local encryption (TOTP secrets)."""
    return _SECRET_KEY.encode("utf-8")


def hash_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"{ALGORITHM}${PBKDF2_ITERATIONS}${_b64encode(salt)}${_b64encode(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iterations, salt_text, digest_text = stored.split("$")
        if algorithm != ALGORITHM:
            return False
        salt = _b64decode(salt_text)
        expected = _b64decode(digest_text)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def create_token(
    user_id: str,
    minutes: int | None = None,
    purpose: str = "access",
    token_version: int = 0,
) -> str:
    minutes = settings.access_token_minutes if minutes is None else minutes
    now = int(time.time())
    payload = {
        "sub": user_id,
        "iat": now,
        "exp": now + minutes * 60,
        "jti": secrets.token_hex(8),
        "purpose": purpose,
        "tv": token_version,
    }
    body = _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = hmac.new(_SECRET_KEY.encode("utf-8"), body.encode("ascii"), hashlib.sha256)
    return f"{body}.{_b64encode(signature.digest())}"


def create_mfa_token(user_id: str, token_version: int = 0, minutes: int = 5) -> str:
    """Short-lived token exchanged for an access token after TOTP verification."""
    return create_token(user_id, minutes=minutes, purpose="mfa", token_version=token_version)


def is_access_token(payload: dict[str, Any] | None, user_token_version: int) -> bool:
    if not payload:
        return False
    purpose = payload.get("purpose", "access")
    if purpose not in ("access", None):
        return False
    try:
        return int(payload.get("tv", 0)) == int(user_token_version)
    except (TypeError, ValueError):
        return False


def decode_token(token: str) -> dict[str, Any] | None:
    try:
        body, signature = token.split(".", 1)
        expected = hmac.new(_SECRET_KEY.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64decode(signature)):
            return None
        payload = json.loads(_b64decode(body))
        if int(payload.get("exp", 0)) < time.time():
            return None
        return payload
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def token_expiry_minutes() -> int:
    return settings.access_token_minutes