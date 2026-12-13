"""Stateless HMAC-SHA256 signed tokens for authenticating Web UI sessions."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import time


def _b64_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


def create_web_token(
    user_id: int,
    secret: str,
    ttl_sec: int = 86400,
    *,
    now: int | None = None,
) -> str:
    """Create a signed URL-safe token bound to user_id and expiration timestamp."""
    if user_id <= 0:
        raise ValueError("user_id must be positive")
    if not secret:
        raise ValueError("secret must not be empty")
    current = int(time.time()) if now is None else int(now)
    expires_at = current + max(1, int(ttl_sec))
    payload = f"{user_id}:{expires_at}".encode("utf-8")
    mac = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    return f"{_b64_encode(payload)}.{_b64_encode(mac)}"


def verify_web_token(
    token: str,
    secret: str,
    *,
    now: int | None = None,
) -> int | None:
    """Verify token signature and expiration; return user_id or None if invalid."""
    if not token or not secret or "." not in token:
        return None
    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    payload_b64, mac_b64 = parts
    try:
        payload = _b64_decode(payload_b64)
        given_mac = _b64_decode(mac_b64)
        decoded = payload.decode("utf-8")
        user_str, exp_str = decoded.split(":", 1)
        user_id = int(user_str)
        expires_at = int(exp_str)
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None

    expected_mac = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    if not hmac.compare_digest(given_mac, expected_mac):
        return None

    current = int(time.time()) if now is None else int(now)
    if user_id <= 0 or current > expires_at:
        return None
    return user_id
