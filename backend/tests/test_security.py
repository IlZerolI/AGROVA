"""Authentication and token security tests."""
from __future__ import annotations

import pytest

from app import security


def test_password_hash_roundtrip_and_rejection():
    hashed = security.hash_password("correct horse battery staple")
    assert hashed != "correct horse battery staple"
    assert security.verify_password("correct horse battery staple", hashed) is True
    assert security.verify_password("wrong password", hashed) is False


def test_hash_salts_are_unique():
    assert security.hash_password("same-password") != security.hash_password("same-password")


def test_signed_token_decodes():
    token = security.create_token("user-123", 300)
    payload = security.decode_token(token)
    assert payload["sub"] == "user-123"


def test_tampered_token_is_rejected():
    token = security.create_token("user-123", 300)
    parts = token.split(".")
    assert len(parts) == 2
    tampered_payload = ("A" if parts[1][0] != "A" else "B") + parts[1][1:]
    assert security.decode_token(f"{parts[0]}.{tampered_payload}") is None


def test_expired_token_is_rejected():
    token = security.create_token("user-123", -10)
    assert security.decode_token(token) is None